"""What a re-encode does to the picture and timecode it was not asked to change.

Filters that keep fields, shape and size right, the start timecode at a new frame
rate, and the warnings for anything an output can't keep.
"""

from __future__ import annotations

import re
from fractions import Fraction

from vidfix.core.duration import Resolution
from vidfix.core.probe import MediaInfo

INTERLACED_ORDERS = frozenset({"tff", "bff"})

EVEN_SIZE_CODECS = frozenset({"h264", "h265"})

_PIX_FMT_RE = re.compile(r"^yuva?j?4(?P<w>\d)(?P<h>\d)p(?P<depth>\d*)")

_TIMECODE_RE = re.compile(r"^(\d{2}:\d{2}:\d{2})([:;])(\d{2})$")

CLEAR_TIMECODE = ("-metadata", "timecode=", "-metadata:s:v", "timecode=")


def is_interlaced(source: MediaInfo) -> bool:
    return source.field_order in INTERLACED_ORDERS


def scan_vf(source: MediaInfo, interlaced: bool) -> list[str]:
    """Filters that turn the source's fields into what the output is tagged as.

    Whole-frame output of an interlaced source is deinterlaced. Interlaced output is
    always top field first, so bottom-field-first pictures have their fields reordered.
    """
    if not is_interlaced(source):
        return []
    if not interlaced:
        return [f"bwdif=mode=send_frame:parity={source.field_order}:deint=all"]
    return ["setfield=bff,fieldorder=tff"] if source.field_order == "bff" else []


def fit_vf(res: Resolution, stretch: bool, by_field: bool) -> str:
    """Resize to ``res``: stretched, or fitted by display shape with black bars.

    ``by_field`` scales the two fields apart and moves the picture in steps of four
    lines, so lines never change field. A source already at ``res`` keeps its pixel shape.
    """
    width, height = res
    interl = ":interl=1" if by_field else ""
    if stretch:
        return f"scale={width}:{height}{interl},setsar=1"
    step = 4 if by_field else 2
    same = f"eq(iw,{width})*eq(ih,{height})"
    fit_w = f"max({step},round(min({width},{height}*dar)/{step})*{step})"
    fit_h = f"max({step},round(min({height},{width}/dar)/{step})*{step})"
    top = "trunc((oh-ih)/8)*4" if by_field else "(oh-ih)/2"
    return (
        f"scale=w='if({same},{width},min({width},{fit_w}))'"
        f":h='if({same},{height},min({height},{fit_h}))'{interl},"
        f"pad={width}:{height}:(ow-iw)/2:{top}:color=black,"
        "setsar='if(lt(abs(sar-1),0.02),1,sar)'"
    )


def output_pix_fmt(codec_args: list[str]) -> str:
    return codec_args[codec_args.index("-pix_fmt") + 1] if "-pix_fmt" in codec_args else "yuv420p"


def even_vf(size: Resolution, codec: str, pix_fmt: str) -> tuple[list[str], list[str]]:
    """Crop an odd width or height to even where the encoder needs it, plus a warning."""
    odd = size.width % 2 or size.height % 2
    if not odd or codec not in EVEN_SIZE_CODECS or pix_fmt.startswith("yuv444"):
        return [], []
    even = Resolution(size.width // 2 * 2, size.height // 2 * 2)
    return ["crop=trunc(iw/2)*2:trunc(ih/2)*2:0:0"], [
        f"{codec} needs an even width and height; the size is now {even}, not {size}."
    ]


def _color_detail(pix_fmt: str | None) -> tuple[int, int] | None:
    """(chroma detail, bit depth) of a YUV pixel format; None for anything else."""
    match = _PIX_FMT_RE.match(pix_fmt or "")
    if match is None:
        return None
    return int(match["w"]) + int(match["h"]), int(match["depth"] or 8)


def picture_warnings(
    source: MediaInfo, codec: str, codec_args: list[str], chosen: bool
) -> list[str]:
    """Warn when the source's codec can't be written, or color detail is lost.

    ``chosen`` means the user picked the codec, so the codec change is no surprise.
    """
    from vidfix.core.convert import KEEP_CODECS

    warnings: list[str] = []
    if not chosen and source.video_codec not in {*KEEP_CODECS, "gif"}:
        warnings.append(
            f"{source.video_codec} video can't be written by vidfix; the output is {codec}."
        )
    pix_fmt = output_pix_fmt(codec_args)
    before, after = _color_detail(source.pix_fmt), _color_detail(pix_fmt)
    if before and after and (after[0] < before[0] or after[1] < before[1]):
        warnings.append(f"color detail drops from {source.pix_fmt} to {pix_fmt} in this output.")
    return warnings


def timecode_at(source: MediaInfo, fps: Fraction) -> str | None:
    """The source's start timecode written for ``fps``; None if there is none to carry.

    The frame number is rescaled to the new rate, and drop-frame notation (';')
    becomes ':' at rates that have no drop-frame timecode.
    """
    from vidfix.core.generate import DROP_FRAME_TC_RATES

    match = _TIMECODE_RE.match(source.timecode or "")
    if match is None or source.fps_fraction <= 0:
        return None
    clock, separator, frames = match.groups()
    frame = int(frames) * round(fps) // round(source.fps_fraction)
    if fps not in DROP_FRAME_TC_RATES:
        separator = ":"
    return f"{clock}{separator}{frame:02d}"


def kept_timecode(source: MediaInfo, output: str, fps: Fraction) -> tuple[list[str], list[str]]:
    """Arguments carrying the source's start timecode, plus a warning if it changes or goes.

    A timecode that can't be kept is cleared: FFmpeg would otherwise copy the old tag.
    """
    from vidfix.core.generate import check_start_tc
    from vidfix.exceptions import InvalidSpecError

    if source.timecode is None:
        return [], []
    moved = timecode_at(source, fps)
    try:
        check_start_tc(moved or source.timecode, fps, output)
    except InvalidSpecError as exc:
        return [*CLEAR_TIMECODE], [f"the start timecode {source.timecode} is left out: {exc}"]
    warnings = (
        [
            f"the start timecode {source.timecode} is drop-frame, which {float(fps):.5g} fps "
            f"doesn't have; it is written as {moved}."
        ]
        if ";" in source.timecode and ";" not in str(moved)
        else []
    )
    return ["-timecode", str(moved)], warnings
