"""Synthetic test-video generation from FFmpeg lavfi sources (no input file)."""

from __future__ import annotations

import re
import shutil
import subprocess
from datetime import date
from fractions import Fraction
from functools import lru_cache
from pathlib import Path

from vidfix.core.duration import (
    Resolution,
    fps_to_ffmpeg,
    parse_duration,
    parse_fps,
    parse_resolution,
)
from vidfix.core.ffmpeg import (
    FFmpegRunner,
    ProgressCallback,
    audio_codec_args,
    default_codec_for,
    interlaced_args,
    video_codec_args,
    xdcam_gop,
)
from vidfix.core.formats import AUDIO_EXTS, IMAGE_EXTS
from vidfix.exceptions import ConversionError, FFmpegNotFoundError, InvalidSpecError

PATTERN_SOURCES: dict[str, str] = {
    "smpte": "smptebars",
    "color-bars": "smptehdbars",
    "testsrc": "testsrc2",
    "gradient": "gradients",
}

AUDIO_MODES = ("tone", "silence", "none")

AUDIO_LAYOUTS: dict[str, int] = {"mono": 1, "stereo": 2, "5.1": 6, "7.1": 8}

PAN_LAYOUTS: dict[str, str] = {"left": "pan=stereo|FL=c0", "right": "pan=stereo|FR=c0"}

AUDIO_EXTENSIONS = AUDIO_EXTS

SAMPLE_RATE = 48000

TONE_HZ = 1000
DEFAULT_TONE_LEVEL = -18.0
TONE_LEVEL_RANGE = (-60.0, 0.0)

SLATE_SECONDS = 2.0

HD_HEIGHT = 720


def color_vf(height: int, full_range: bool = False, by_field: bool = False) -> str:
    """Tag video as HD standard (BT.709) from 720 lines up, SD standard (SMPTE 170M) below.

    Broadcast range (16-235) unless ``full_range`` keeps a full-range (0-255) source full.
    ``by_field`` converts the two fields of interlaced video apart.
    """
    std, matrix = ("bt709", "bt709") if height >= HD_HEIGHT else ("smpte170m", "bt601")
    level = "pc" if full_range else "tv"
    return (
        f"scale=out_color_matrix={matrix}:out_range={level}{':interl=1' if by_field else ''},"
        f"setparams=colorspace={std}:color_primaries={std}:color_trc={std}:range={level}"
    )


BT709_VF = color_vf(HD_HEIGHT)


def check_tone_level(level: float) -> float:
    """Line-up tone level in dBFS (peak of the sine), -60 to 0."""
    low, high = TONE_LEVEL_RANGE
    if not low <= level <= high:
        raise InvalidSpecError(
            f"Tone level {level:g} dBFS is out of range; use {low:g} to {high:g} "
            "(e.g. -18 for EBU, -20 for SMPTE)."
        )
    return level


def tone_source(duration: float, level: float | None = None, layout: str | None = None) -> str:
    """Lavfi source for a 1 kHz line-up tone with every channel at ``level`` dBFS.

    One expression per channel, so stereo/5.1/7.1 don't lose level to an upmix.
    """
    amplitude = 10 ** (check_tone_level(DEFAULT_TONE_LEVEL if level is None else level) / 20)
    name = layout if layout in AUDIO_LAYOUTS else "mono"
    expr = f"{amplitude:.6f}*sin(2*PI*{TONE_HZ}*t)"
    channels = "|".join([expr] * AUDIO_LAYOUTS[name])
    return f"aevalsrc={channels}:c={name}:s={SAMPLE_RATE}:d={duration}"


def slate_text(
    name: str,
    res: Resolution,
    fps: Fraction,
    start_tc: str | None,
    interlaced: bool,
    day: str,
) -> str:
    """The lines a slate card shows: name, date, start timecode, size / rate / scan."""
    scan = "interlaced (top field first)" if interlaced else "progressive"
    return "\n".join(
        [
            name,
            day,
            f"TC {start_tc or '00:00:00:00'}",
            f"{res} / {float(fps):.5g} fps / {scan}",
        ]
    )


def slate_filter(textfile: str, duration: float, font: str | None) -> str:
    """Black card with the slate text for the first SLATE_SECONDS (or the whole clip)."""
    from vidfix.core.caption import caption_filter

    end = min(SLATE_SECONDS, duration)
    enable = f"enable='lt(t,{end})'"
    card = f"drawbox=x=0:y=0:w=iw:h=ih:color=black:t=fill:{enable}"
    text = caption_filter(textfile, position="center", size="h/14", font=font)
    return f"{card},{text}:{enable}"


def validate_layout(layout: str | None, output: str | None = None) -> None:
    """Reject an unknown layout name, or one with more channels than ``output`` holds."""
    if layout is None:
        return
    if layout not in AUDIO_LAYOUTS and layout not in PAN_LAYOUTS:
        raise InvalidSpecError(
            f"Unknown audio layout {layout!r}; expected one of: {(*AUDIO_LAYOUTS, *PAN_LAYOUTS)}."
        )
    if output is not None and layout in AUDIO_LAYOUTS:
        from vidfix.core.capabilities import validate_channels

        validate_channels(AUDIO_LAYOUTS[layout], output)


_COLOR_RE = re.compile(r"^[0-9a-zA-Z#]+$")

_FONT_CANDIDATES = (
    "/System/Library/Fonts/Supplemental/Courier New.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/usr/share/fonts/dejavu/DejaVuSansMono.ttf",
    "C:\\Windows\\Fonts\\consola.ttf",
    "C:\\Windows\\Fonts\\arial.ttf",
)


def find_font() -> str | None:
    """First available system font for drawtext, or None to rely on fontconfig."""
    for candidate in _FONT_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    return None


@lru_cache(maxsize=8)
def _has_drawtext(ffmpeg_path: str) -> bool:
    out = subprocess.run(
        [ffmpeg_path, "-hide_banner", "-filters"], capture_output=True, text=True, check=False
    )
    return "drawtext" in out.stdout


def drawtext_runner(runner: FFmpegRunner) -> FFmpegRunner:
    """A runner whose binary has drawtext; imageio-ffmpeg's Linux/Windows static
    builds lack freetype, so fall back to a system ffmpeg when needed."""
    if _has_drawtext(runner.ffmpeg_path):
        return runner
    system = shutil.which("ffmpeg")
    if system and _has_drawtext(system):
        return FFmpegRunner(ffmpeg_path=system)
    raise ConversionError(
        "--timecode needs FFmpeg's drawtext filter, which the bundled FFmpeg build "
        "lacks on this platform; install a full ffmpeg on your PATH and retry."
    )


def drawtext_available() -> bool:
    """Whether any usable FFmpeg on this machine supports drawtext."""
    try:
        drawtext_runner(FFmpegRunner())
    except (ConversionError, FFmpegNotFoundError):
        return False
    return True


def video_source(pattern: str, fps: Fraction, duration: float, res: Resolution) -> str:
    """Build the lavfi video source spec for a pattern name."""
    options = f"size={res.width}x{res.height}:rate={fps_to_ffmpeg(fps)}:duration={duration}"
    if pattern.startswith("solid:"):
        color = pattern.split(":", 1)[1]
        if not color or not _COLOR_RE.match(color):
            raise InvalidSpecError(
                f"Invalid solid color {color!r}; expected e.g. 'red' or '#ff0000'."
            )
        return f"color=color={color}:{options}"
    if pattern in PATTERN_SOURCES:
        return f"{PATTERN_SOURCES[pattern]}={options}"
    supported = ", ".join([*sorted(PATTERN_SOURCES), "solid:COLOR"])
    raise InvalidSpecError(f"Unknown pattern {pattern!r}; expected one of: {supported}.")


def escape_filter_path(path: str) -> str:
    """Escape a file path for use inside a quoted drawtext option value.

    Windows drive colons need BOTH the option-level escape and graph-level quotes.
    """
    return path.replace("\\", "/").replace(":", "\\:")


DROP_FRAME_TC_RATES = frozenset({Fraction(30000, 1001), Fraction(60000, 1001)})


_START_TC_RE = re.compile(r"^(\d{2}):(\d{2}):(\d{2})([:;])(\d{2})$")

TIMECODE_EXTS = (".mp4", ".mov", ".mxf", ".mkv", ".webm", ".avi", ".flv", ".wmv", ".ogv")


def check_start_tc(
    start_tc: str, fps: Fraction, output: str, drop_frame: bool | None = None
) -> bool:
    """Validate a start timecode for ``fps`` and ``output``; return whether it is drop-frame.

    ``HH:MM:SS:FF`` is non-drop, ``HH:MM:SS;FF`` drop-frame (29.97/59.94 only).
    Only containers that keep a start timecode are accepted.
    """
    suffix = Path(output).suffix.lower()
    if suffix not in TIMECODE_EXTS:
        allowed = ", ".join(ext.lstrip(".") for ext in TIMECODE_EXTS)
        raise InvalidSpecError(
            f"{suffix or output} files can't store a start timecode; use one of: {allowed}."
        )
    match = _START_TC_RE.match(start_tc)
    if match is None:
        raise InvalidSpecError(
            f"Invalid start timecode {start_tc!r}; expected HH:MM:SS:FF, "
            "or HH:MM:SS;FF for drop-frame (e.g. 01:00:00;00)."
        )
    hours, minutes, seconds, frames = (int(match.group(i)) for i in (1, 2, 3, 5))
    drop = match.group(4) == ";"
    nominal = round(fps)
    for value, limit, name in (
        (hours, 24, "hours"),
        (minutes, 60, "minutes"),
        (seconds, 60, "seconds"),
    ):
        if value >= limit:
            raise InvalidSpecError(f"Start timecode {start_tc!r}: {name} must be below {limit}.")
    if frames >= nominal:
        raise InvalidSpecError(
            f"Start timecode {start_tc!r}: frame must be below {nominal} "
            f"at {fps_to_ffmpeg(fps)} fps."
        )
    if drop and fps not in DROP_FRAME_TC_RATES:
        raise InvalidSpecError(
            f"Drop-frame timecode (';') is only defined for 29.97/59.94 fps, "
            f"not {fps_to_ffmpeg(fps)}; use ':' before the frames."
        )
    if drop_frame is not None and drop_frame != drop:
        kind = "drop-frame (';FF')" if drop else "non-drop (':FF')"
        raise InvalidSpecError(
            f"Start timecode {start_tc!r} is {kind}, but "
            f"{'drop-frame' if drop_frame else 'non-drop'} timecode was asked for."
        )
    skipped = nominal // 15
    if drop and seconds == 0 and minutes % 10 and frames < skipped:
        raise InvalidSpecError(
            f"Start timecode {start_tc!r} does not exist: drop-frame skips frames "
            f"00-{skipped - 1:02d} at the start of each minute not divisible by 10."
        )
    return drop


def timecode_filter(
    fps: Fraction, font: str | None, drop_frame: bool | None = None, start: str | None = None
) -> str:
    """drawtext filter burning in a running broadcast timecode.

    Drop-frame timecode renders semicolon notation (HH:MM:SS;FF), non-drop
    colon notation (HH:MM:SS:FF). When ``drop_frame`` is None, NTSC 29.97 and
    59.94 default to drop-frame per broadcast convention. ``start`` is an
    already-checked start timecode; the count begins at 00:00:00:00 without it.
    No ``text`` option: drawtext skips %{...} expansion when ``timecode`` is
    set, so a frame counter would print literally (the FF field counts frames).
    """
    if drop_frame is None:
        drop_frame = fps in DROP_FRAME_TC_RATES
    elif drop_frame and fps not in DROP_FRAME_TC_RATES:
        raise InvalidSpecError(
            f"Drop-frame timecode is only defined for 29.97/59.94 fps, not {fps_to_ffmpeg(fps)}."
        )
    hours, minutes, seconds, frames = re.split("[:;]", start or "00:00:00:00")
    separator = "\\;" if drop_frame else "\\:"
    fontfile = f"fontfile='{escape_filter_path(font)}':" if font else ""
    return (
        f"drawtext={fontfile}"
        f"timecode='{hours}\\:{minutes}\\:{seconds}{separator}{frames}':rate={fps_to_ffmpeg(fps)}:"
        "fontsize=h/8:fontcolor=white:box=1:boxcolor=black@0.6:x=10:y=h-th-10"
    )


def _check_countdown(seconds: int, duration: float, image: bool, slate_vf: str | None) -> None:
    from vidfix.core.countdown import check_countdown

    if image:
        raise InvalidSpecError("A countdown needs a moving video or sound, not a picture.")
    if slate_vf:
        raise InvalidSpecError("Pick a slate or a countdown, not both.")
    check_countdown(seconds, duration)


def _check_tracks(count: int, output: str, audio: str, layout: str | None, image: bool) -> None:
    from vidfix.core.tracks import check_mono_tracks

    if layout is not None:
        raise InvalidSpecError("--mono-tracks makes separate mono tracks; drop --audio-layout.")
    if image or audio == "none":
        raise InvalidSpecError(
            "Separate mono tracks need sound: use --audio tone or silence, and a video "
            "or audio output (not a picture)."
        )
    check_mono_tracks(count, output)


def build_generate_args(
    output: str,
    fps: Fraction,
    duration: float,
    res: Resolution,
    pattern: str = "smpte",
    codec: str | None = None,
    audio: str = "tone",
    layout: str | None = None,
    timecode: bool = False,
    drop_frame: bool | None = None,
    font: str | None = None,
    caption_vf: str | None = None,
    start_tc: str | None = None,
    interlaced: bool = False,
    tone_level: float | None = None,
    slate_vf: str | None = None,
    countdown: int | None = None,
    mono_tracks: int | None = None,
) -> list[str]:
    """Pure builder for the FFmpeg argument list (after base flags).

    ``interlaced`` writes top-field-first interlaced video (e.g. 1080i): the pattern is drawn
    at twice the rate and woven, so the two fields of a frame show two moments. HD video (720
    lines and up) is written as BT.709, broadcast range. ``slate_vf`` is a built slate.
    ``countdown`` opens with a leader of that many seconds; ``mono_tracks`` writes that many
    separate mono audio tracks instead of one track.
    """
    if audio not in AUDIO_MODES:
        raise InvalidSpecError(f"Unknown audio mode {audio!r}; expected one of: {AUDIO_MODES}.")
    if tone_level is not None and audio != "tone":
        raise InvalidSpecError("--tone-level sets the tone; it needs --audio tone.")
    validate_layout(layout, output)
    codec = codec or default_codec_for(output)
    suffix = Path(output).suffix.lower()
    audio_only = suffix in AUDIO_EXTENSIONS
    if audio_only and audio == "none":
        raise InvalidSpecError(f"{output!r} is audio-only; --audio none leaves nothing to write.")
    if audio_only and (timecode or caption_vf):
        raise InvalidSpecError("Timecode and captions draw on video, not on audio-only outputs.")
    image = suffix in IMAGE_EXTS
    if image and timecode:
        raise InvalidSpecError("Timecode needs a moving video; a picture has only one frame.")
    if image and (layout or tone_level is not None):
        raise InvalidSpecError(
            "A picture has no sound; drop --audio-layout/--tone-level, or pick a video "
            "or audio file type."
        )
    if interlaced and (audio_only or image):
        raise InvalidSpecError("Interlaced output needs a moving video, not audio or a picture.")
    if slate_vf and (audio_only or image):
        raise InvalidSpecError("A slate needs a moving video, not audio or a picture.")
    if countdown is not None:
        _check_countdown(countdown, duration, image, slate_vf)
    if mono_tracks is not None:
        _check_tracks(mono_tracks, output, audio, layout, image)
    if image:
        audio = "none"
    if not audio_only and not image:
        from vidfix.core.capabilities import validate_fps, validate_interlaced, validate_xdcam

        validate_fps(fps, output)
        if codec == "xdcam":
            validate_xdcam(res, fps)
        if interlaced:
            validate_interlaced(codec, output, res, fps)
    if start_tc is not None:
        drop_frame = check_start_tc(start_tc, fps, output, drop_frame)

    drawn = fps * 2 if interlaced else fps
    args = [] if audio_only else ["-f", "lavfi", "-i", video_source(pattern, drawn, duration, res)]
    if mono_tracks is not None:
        from vidfix.core.tracks import mono_track_args

        inputs, maps = mono_track_args(
            mono_tracks, 0 if audio_only else 1, audio == "tone", tone_level, duration
        )
        args += [*inputs, *([] if audio_only else ["-map", "0:v"]), *maps]
    elif audio == "tone":
        args += ["-f", "lavfi", "-i", tone_source(duration, tone_level, layout)]
    elif audio == "silence":
        args += ["-f", "lavfi", "-i", f"anullsrc=r={SAMPLE_RATE}:cl=mono"]

    if not audio_only:
        vf = ["tinterlace=interleave_top"] if interlaced else []
        if countdown is not None:
            from vidfix.core.countdown import countdown_video_filter

            vf.append(countdown_video_filter(countdown, font))
        if timecode:
            vf.append(timecode_filter(fps, font, drop_frame, start_tc))
        if caption_vf:
            vf.append(caption_vf)
        if slate_vf:
            vf.append(slate_vf)
        if not image:
            vf.append(color_vf(res.height, by_field=interlaced))
        if interlaced:
            vf.append("setfield=tff")
        if vf:
            args += ["-vf", ",".join(vf)]
        if image:
            args += ["-frames:v", "1"]
            if suffix in (".jpg", ".jpeg"):
                args += ["-q:v", "2"]
        else:
            codec_args = video_codec_args(codec, output, fast=True)
            if codec == "xdcam":
                codec_args = xdcam_gop(codec_args, fps)
            args += interlaced_args(codec_args) if interlaced else codec_args

    if audio == "none":
        args += ["-an"]
    else:
        channels = 1 if mono_tracks is not None else AUDIO_LAYOUTS.get(layout or "")
        if not audio_only or suffix == ".wav":
            args += audio_codec_args(output, channels)
        if layout in AUDIO_LAYOUTS:
            args += ["-ac", str(AUDIO_LAYOUTS[layout])]
        af = [PAN_LAYOUTS[layout]] if layout in PAN_LAYOUTS else []
        if countdown is not None:
            from vidfix.core.countdown import countdown_audio_filter

            af.append(countdown_audio_filter(countdown, SAMPLE_RATE, tone_level))
        if af:
            args += ["-af", ",".join(af)]
    if start_tc is not None:
        args += ["-timecode", start_tc]
    args += [output] if image else ["-t", f"{duration}", output]
    return args


def generate(
    output: str | Path,
    fps: str | float | Fraction = "30",
    duration: str | float = "5s",
    res: str = "1280x720",
    pattern: str = "smpte",
    codec: str | None = None,
    audio: str = "tone",
    layout: str | None = None,
    timecode: bool = False,
    drop_frame: bool | None = None,
    text: str | None = None,
    position: str = "bottom",
    size: str = "h/12",
    color: str = "white",
    start: float | None = None,
    end: float | None = None,
    start_tc: str | None = None,
    interlaced: bool = False,
    tone_level: float | None = None,
    slate: bool = False,
    countdown: int | None = None,
    mono_tracks: int | None = None,
    runner: FFmpegRunner | None = None,
    on_progress: ProgressCallback | None = None,
) -> Path:
    """Generate a synthetic test video matching the given specs exactly.

    ``tone_level`` sets the 1 kHz line-up tone in dBFS (default -18); ``slate`` shows a
    card with the name, date, start timecode and format for the first two seconds.
    ``countdown`` opens with a leader of that many seconds (numbers and a pip each second);
    ``mono_tracks`` writes that many separate mono audio tracks (8 is the broadcast norm).
    """
    from vidfix.core.caption import caption_filter, validate_color, write_caption_file
    from vidfix.core.formats import VIDEO_EXTS, prepare_output, validate_output_ext, write_output

    validate_output_ext(str(output), VIDEO_EXTS | AUDIO_EXTS | IMAGE_EXTS)
    out = Path(output)
    runner = runner or FFmpegRunner()
    on_video = (countdown is not None or slate) and out.suffix.lower() in VIDEO_EXTS
    if timecode or text is not None or on_video:
        runner = drawtext_runner(runner)
    if pattern.startswith("solid:"):
        validate_color(pattern.split(":", 1)[1], runner)

    fps_value, duration_value, res_value = (
        parse_fps(fps),
        parse_duration(duration),
        parse_resolution(res),
    )
    textfile = write_caption_file(text) if text is not None else None
    slatefile = (
        write_caption_file(
            slate_text(
                out.stem, res_value, fps_value, start_tc, interlaced, date.today().isoformat()
            )
        )
        if slate
        else None
    )
    try:
        caption_vf = (
            caption_filter(
                textfile,
                position=position,
                size=size,
                color=color,
                font=find_font(),
                start=start,
                end=end,
            )
            if textfile is not None
            else None
        )
        args = build_generate_args(
            output=str(out),
            fps=fps_value,
            duration=duration_value,
            res=res_value,
            pattern=pattern,
            codec=codec,
            audio=audio,
            layout=layout,
            timecode=timecode,
            drop_frame=drop_frame,
            font=find_font() if timecode or on_video else None,
            caption_vf=caption_vf,
            start_tc=start_tc,
            interlaced=interlaced,
            tone_level=tone_level,
            slate_vf=slate_filter(slatefile, duration_value, find_font()) if slatefile else None,
            countdown=countdown,
            mono_tracks=mono_tracks,
        )
        if text is not None:
            validate_color(color, runner)
        prepare_output(out)
        write_output(runner, args, on_progress)
    finally:
        for temp in (textfile, slatefile):
            if temp is not None:
                Path(temp).unlink(missing_ok=True)
    return out
