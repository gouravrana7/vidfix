"""Convert an existing video to exact specs (fps, duration, resolution, codec)."""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

from vidfix.core.duration import (
    Resolution,
    fps_to_ffmpeg,
    parse_duration,
    parse_fps,
    parse_resolution,
)
from vidfix.core.ffmpeg import (
    CODEC_PROBE_NAMES,
    FFmpegRunner,
    ProgressCallback,
    audio_codec_args,
    default_codec_for,
    interlaced_args,
    video_codec_args,
    xdcam_gop,
)
from vidfix.core.generate import (
    AUDIO_LAYOUTS,
    PAN_LAYOUTS,
    SAMPLE_RATE,
    check_start_tc,
    check_tone_level,
    color_vf,
    tone_source,
    validate_layout,
)
from vidfix.core.keep import (
    even_vf,
    fit_vf,
    is_interlaced,
    kept_timecode,
    output_pix_fmt,
    picture_warnings,
    scan_vf,
    timecode_at,
)
from vidfix.core.probe import MediaInfo, probe, with_video_duration
from vidfix.exceptions import InvalidSpecError

EXTEND_MODES = ("freeze", "loop")

AUDIO_CONVERT_MODES = ("keep", "tone", "silence", "none")


@dataclass(frozen=True)
class ConvertPlan:
    """A fully-built FFmpeg invocation plus how it was decided."""

    args: list[str]
    stream_copy: bool
    warnings: list[str] = field(default_factory=list)


KEEP_CODECS: dict[str, str] = {
    "h264": "h264",
    "hevc": "h265",
    "prores": "prores",
    "vp9": "vp9",
    "mpeg2video": "mpeg2",
    "theora": "theora",
}

YUV_PIX_FMTS = frozenset(
    {"yuv420p", "yuv422p", "yuv444p", "yuv420p10le", "yuv422p10le", "yuv444p10le"}
)

KEEP_PIX_FMTS: dict[str, frozenset[str]] = {
    "h264": YUV_PIX_FMTS,
    "h265": YUV_PIX_FMTS,
    "mpeg2": frozenset({"yuv420p", "yuv422p"}),
    "prores": frozenset({"yuv422p10le", "yuv444p10le"}),
    "vp9": frozenset({"yuv420p", "yuv420p10le"}),
}

LAYOUT_BY_CHANNELS = {1: "mono", 2: "stereo", 6: "5.1", 8: "7.1"}


def _fits(check: Callable[[], object]) -> bool:
    try:
        check()
    except InvalidSpecError:
        return False
    return True


def source_codec(source: MediaInfo, output: str, size: Resolution, fps: Fraction) -> str:
    """The source's own codec when ``output`` can hold it, else the container default.

    MPEG-2 4:2:2 going into .mxf at an XDCAM size and rate stays XDCAM HD422.
    """
    from vidfix.core.capabilities import validate_codec, validate_xdcam

    name = KEEP_CODECS.get(source.video_codec)
    if name is None or not _fits(lambda: validate_codec(name, output)):
        return default_codec_for(output)
    xdcam = (
        name == "mpeg2"
        and source.pix_fmt == "yuv422p"
        and Path(output).suffix.lower() == ".mxf"
        and _fits(lambda: validate_xdcam(size, fps))
    )
    return "xdcam" if xdcam else name


PIX_FMT_ALIASES = {"yuv444p12le": "yuv444p10le", "yuv422p12le": "yuv422p10le"}

HIGH_DEPTH_CODECS = frozenset({"h265", "vp9"})

PCM_BOXES = frozenset({".mov", ".mkv"})


def keep_pix_fmt(codec_args: list[str], codec: str, source: MediaInfo) -> list[str]:
    """Keep the source's chroma and bit depth (4:2:2, 4:4:4, 10-bit) when the codec can.

    Same codec: any format it can write. Another codec: only to H.265/VP9, which keep
    10-bit (HDR) sources 10-bit. ProRes 4:4:4 is written as ProRes 4444.
    """
    pix_fmt = str(source.pix_fmt).replace("yuvj", "yuv")
    pix_fmt = PIX_FMT_ALIASES.get(pix_fmt, pix_fmt)
    same = CODEC_PROBE_NAMES[codec] == source.video_codec
    kept_fmts = YUV_PIX_FMTS if same and codec == "vp9" else KEEP_PIX_FMTS.get(codec, frozenset())
    if (
        not (same or codec in HIGH_DEPTH_CODECS)
        or pix_fmt not in kept_fmts
        or "-pix_fmt" not in codec_args
    ):
        return codec_args
    at = codec_args.index("-pix_fmt") + 1
    kept = [*codec_args[:at], pix_fmt, *codec_args[at + 1 :]]
    if codec == "prores" and pix_fmt.startswith("yuv444"):
        at = kept.index("-profile:v") + 1
        kept = [*kept[:at], "4", *kept[at + 1 :]]
    return kept


def kept_audio_codec(source: MediaInfo, output: str, channels: int | None) -> list[str]:
    """PCM stays PCM in boxes that hold it (.mov/.mkv); otherwise the container's codec."""
    codec = source.audio.codec if source.audio is not None else ""
    if codec.startswith("pcm_") and Path(output).suffix.lower() in PCM_BOXES:
        return ["-c:a", codec]
    return audio_codec_args(output, channels)


def wide_color_args(source: MediaInfo) -> list[str]:
    """Carry wide-color tags (BT.2020, PQ, HLG) that a re-encode would otherwise drop."""
    tags = (
        ("-color_primaries", source.color_primaries),
        ("-color_trc", source.color_transfer),
        ("-colorspace", source.color_space),
    )
    if not {value for _, value in tags} & WIDE_COLOR:
        return []
    return [arg for flag, value in tags if value for arg in (flag, value)]


PROGRESSIVE_WARNING = (
    "the source is interlaced, but this output can't carry interlaced video "
    "at this size, rate or codec; it is written progressive (whole frames)."
)


def keep_video(
    source: MediaInfo, output: str, size: Resolution, fps: Fraction
) -> tuple[list[str], bool]:
    """Video encoder arguments that keep the source's codec, pixel format and interlacing."""
    from vidfix.core.capabilities import validate_interlaced

    codec = source_codec(source, output, size, fps)
    interlaced = is_interlaced(source) and _fits(
        lambda: validate_interlaced(codec, output, size, fps)
    )
    codec_args = keep_pix_fmt(video_codec_args(codec, output), codec, source)
    if codec == "xdcam":
        codec_args = xdcam_gop(codec_args, fps)
    if interlaced:
        codec_args = interlaced_args(codec_args)
    return [*codec_args, *wide_color_args(source)], interlaced


def audio_maps(source: MediaInfo, output: str) -> tuple[list[str], list[str]]:
    """Maps for every source audio track the output can hold, plus a warning if some drop."""
    from vidfix.core.tracks import MAX_TRACKS

    count = source.audio_track_count or (1 if source.audio else 0)
    limit = min(count, MAX_TRACKS.get(Path(output).suffix.lower(), count))
    maps = [arg for k in range(limit) for arg in ("-map", f"0:a:{k}")]
    if limit < count:
        return maps, [
            f"{Path(output).suffix.lower()} holds {limit} audio track(s); "
            f"kept the first {limit} of {count}."
        ]
    return maps, []


TEXT_SUBTITLES = frozenset({"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text"})


def subtitle_maps(source: MediaInfo, output: str) -> tuple[list[str], list[str]]:
    """Carry text subtitles over when the output box holds them (picture subtitles can't
    be turned into text), plus a warning for any left out."""
    from vidfix.core.attach import SUBTITLE_CODECS

    sub = SUBTITLE_CODECS.get(Path(output).suffix.lower())
    text = [k for k, name in enumerate(source.subtitle_codecs) if name in TEXT_SUBTITLES]
    if sub is None:
        text = []
    maps = [a for k in text for a in ("-map", f"0:s:{k}")]
    dropped = len(source.subtitle_codecs) - len(maps) // 2
    warnings = (
        [
            f"left out {dropped} subtitle track(s) this output can't hold (picture subtitles "
            "or a file type without soft subtitles)."
        ]
        if dropped
        else []
    )
    return [*maps, *(["-c:s", str(sub)] if maps else [])], warnings


WIDE_COLOR = frozenset(
    {
        *("bt2020", "bt2020nc", "bt2020c", "smpte431", "smpte432"),
        *("smpte2084", "arib-std-b67", "bt2020-10", "bt2020-12"),
    }
)


def build_convert_plan(
    input_path: str,
    output: str,
    source: MediaInfo,
    fps: Fraction | None = None,
    duration: float | None = None,
    res: Resolution | None = None,
    codec: str | None = None,
    smooth: bool = False,
    extend_mode: str = "freeze",
    stretch: bool = False,
    no_audio: bool = False,
    audio_tone: bool = False,
    audio_silence: bool = False,
    layout: str | None = None,
    precise: bool = False,
    overlay_vf: list[str] | None = None,
    start_tc: str | None = None,
    interlaced: bool | None = None,
    tone_level: float | None = None,
) -> ConvertPlan:
    """Pure planner: decide stream-copy vs re-encode and build the argument list.

    ``overlay_vf`` holds already-built drawtext filters (caption, timecode) to
    draw over the video; supplying any forces a re-encode. ``start_tc`` is
    written as the file's start timecode, checked against the output frame rate.
    ``interlaced`` re-encodes as top-field-first interlaced video; ``None`` follows
    the source. With no ``codec`` the source's codec and pixel format are kept when
    the output can hold them, and every audio and subtitle track is carried over.
    """
    overlay_vf = overlay_vf or []
    if extend_mode not in EXTEND_MODES:
        raise InvalidSpecError(
            f"Unknown extend mode {extend_mode!r}; expected one of: {EXTEND_MODES}."
        )
    from vidfix.core.capabilities import validate_fps, validate_interlaced, validate_xdcam

    if fps is not None:
        validate_fps(fps, output)
    if smooth and fps is not None and source.duration * source.fps_fraction < 2:
        raise InvalidSpecError(
            f"{input_path} has a single frame; smooth motion needs at least two to blend. "
            "Drop --smooth."
        )
    size = res or Resolution(source.width, source.height)
    rate = fps or source.fps_fraction
    asked_codec = codec
    codec = codec or source_codec(source, output, size, rate)
    video_codec_args(codec, output)
    validate_layout(layout, output)
    if codec == "xdcam":
        validate_xdcam(size, rate)
    warnings: list[str] = []
    source_interlaced = is_interlaced(source)
    if interlaced is None:
        interlaced = source_interlaced and _fits(
            lambda: validate_interlaced(codec, output, size, rate)
        )
        if source_interlaced and not interlaced:
            warnings.append(PROGRESSIVE_WARNING)
    elif interlaced:
        validate_interlaced(codec, output, size, rate)
    if start_tc is not None:
        check_start_tc(start_tc, rate, output)
        tc_args = ["-timecode", start_tc]
    else:
        tc_args, tc_warnings = kept_timecode(source, output, rate)
        warnings += tc_warnings
    picture = source.duration if source.video_duration is None else source.video_duration
    half_frame = 0.5 / float(rate) if rate > 0 else 0.0
    extending = duration is not None and duration > picture + (
        half_frame if source.video_duration is not None else 0
    )
    if layout and no_audio:
        raise InvalidSpecError("--audio-layout conflicts with --no-audio.")
    if tone_level is not None:
        if not audio_tone:
            raise InvalidSpecError("--tone-level sets the tone; it needs --audio tone.")
        check_tone_level(tone_level)
    if layout and source.audio is None and not audio_tone:
        raise InvalidSpecError(
            f"{input_path} has no audio track to reshape; add one with --audio tone."
        )

    same_codec = CODEC_PROBE_NAMES[codec] == source.video_codec
    only_trim = (
        fps is None
        and res is None
        and not smooth
        and not audio_tone
        and not audio_silence
        and layout is None
        and not overlay_vf
        and interlaced == source_interlaced
        and not extending
        and duration is not None
        and duration < source.duration
    )
    from vidfix.core.capabilities import can_copy_video

    copy_ok = Path(input_path).suffix.lower() == Path(output).suffix.lower() and can_copy_video(
        input_path, output, codec
    )
    if Path(output).suffix.lower() == ".mxf" and codec in ("mpeg2", "xdcam"):
        copy_ok = False
    kept_audio, audio_warnings = audio_maps(source, output)
    if only_trim and same_codec and copy_ok and not precise and asked_codec != "xdcam":
        assert duration is not None
        args = ["-i", input_path, "-map", "0:V:0", *([] if no_audio else kept_audio)]
        args += ["-map", "0:s?", "-t", f"{duration}", "-c", "copy", *(["-an"] if no_audio else [])]
        args += [*tc_args, output]
        return ConvertPlan(
            args=args,
            stream_copy=True,
            warnings=[
                *warnings,
                *([] if no_audio else audio_warnings),
                "stream-copy trim cuts on keyframes, so the cut point may be off by up to "
                "one GOP; use --precise for a frame-accurate re-encode.",
            ],
        )

    args = []
    if extending and extend_mode == "loop":
        args += ["-stream_loop", "-1", "-t", f"{duration}"]
    args += ["-i", input_path]

    length = duration if duration is not None else picture
    if audio_tone or audio_silence:
        tracks = max(len(kept_audio) // 2, 1)
        shape = layout or LAYOUT_BY_CHANNELS.get(
            (source.audio.channels or 1) if source.audio else 1
        )
        made = (
            tone_source(length, tone_level, shape)
            if audio_tone
            else f"anullsrc=r={SAMPLE_RATE}:cl={shape if shape in AUDIO_LAYOUTS else 'mono'}"
        )
        args += ["-f", "lavfi", "-i", made] * tracks
        args += ["-map", "0:V:0", *(a for k in range(tracks) for a in ("-map", f"{k + 1}:a"))]
        warnings += audio_warnings
    else:
        args += ["-map", "0:V:0", *([] if no_audio else kept_audio)]
        warnings += [] if no_audio else audio_warnings
    sub_maps, sub_warnings = subtitle_maps(source, output)
    args += sub_maps
    warnings += sub_warnings

    codec_args = keep_pix_fmt(video_codec_args(codec, output), codec, source)
    warnings += picture_warnings(source, codec, codec_args, chosen=asked_codec is not None)
    by_field = source_interlaced and interlaced
    vf = scan_vf(source, interlaced)
    if res is not None:
        vf.append(fit_vf(res, stretch, by_field))
    else:
        crop, crop_warnings = even_vf(size, codec, output_pix_fmt(codec_args))
        vf += crop
        warnings += crop_warnings
    if fps is not None:
        fps_text = fps_to_ffmpeg(fps)
        if smooth:
            blend = f"minterpolate=fps={fps_text}:mi_mode=mci"
            looped = extending and extend_mode == "loop"
            vf.append(
                blend if looped else f"tpad=stop=2:stop_mode=clone,{blend},trim=end={picture:.6f}"
            )
        else:
            vf.append(f"fps=fps={fps_text}")
    elif extending and extend_mode == "loop" and source.fps_fraction > 0:
        vf.append(f"fps=fps={fps_to_ffmpeg(source.fps_fraction)}")
    if extending and extend_mode == "loop" and picture < source.duration:
        vf.append("tpad=stop_mode=clone:stop=-1")
    if extending and extend_mode == "freeze":
        vf.append(f"tpad=stop_mode=clone:stop_duration={length - picture}")
    vf += overlay_vf
    if not {source.color_space, source.color_primaries, source.color_transfer} & WIDE_COLOR:
        height = res.height if res is not None else source.height
        vf.append(color_vf(height, full_range=source.color_range == "pc", by_field=by_field))
    if interlaced:
        vf.append("setfield=tff")
    if vf:
        args += ["-vf", ",".join(vf)]

    if codec == "xdcam":
        codec_args = xdcam_gop(codec_args, rate)
    args += interlaced_args(codec_args) if interlaced else codec_args
    args += wide_color_args(source)

    if no_audio:
        args.append("-an")
    elif source.audio is not None or audio_tone or audio_silence:
        channels = AUDIO_LAYOUTS.get(layout or "") or (
            source.audio.channels if source.audio else None
        )
        if audio_tone or audio_silence or layout:
            args += audio_codec_args(output, channels)
        else:
            args += kept_audio_codec(source, output, channels)
        if layout in AUDIO_LAYOUTS:
            args += ["-ac", str(AUDIO_LAYOUTS[layout])]
        af: list[str] = []
        if layout in PAN_LAYOUTS:
            af.append(PAN_LAYOUTS[layout])
        if extending and extend_mode == "freeze" and not audio_tone and not audio_silence:
            af.append("apad")
        if af:
            args += ["-af", ",".join(af)]

    if duration is not None or audio_tone or audio_silence:
        args += ["-t", f"{length}"]
    args += [*tc_args, output]
    return ConvertPlan(args=args, stream_copy=False, warnings=warnings)


def convert(
    input_path: str | Path,
    output: str | Path,
    fps: str | float | Fraction | None = None,
    duration: str | float | None = None,
    res: str | None = None,
    codec: str | None = None,
    smooth: bool = False,
    extend_mode: str = "freeze",
    stretch: bool = False,
    audio: str = "keep",
    no_audio: bool = False,
    audio_tone: bool = False,
    layout: str | None = None,
    precise: bool = False,
    text: str | None = None,
    position: str = "bottom",
    size: str = "h/12",
    color: str = "white",
    start: float | None = None,
    end: float | None = None,
    timecode: bool = False,
    drop_frame: bool | None = None,
    start_tc: str | None = None,
    interlaced: bool | None = None,
    tone_level: float | None = None,
    runner: FFmpegRunner | None = None,
    on_progress: ProgressCallback | None = None,
) -> ConvertPlan:
    """Convert a video to exact specs; returns the executed plan (with warnings).

    ``audio`` is the unified audio type (keep/tone/silence/none), matching
    ``generate``; the legacy ``no_audio``/``audio_tone`` flags still work.
    ``tone_level`` sets the 1 kHz tone in dBFS (default -18) when ``audio`` is tone.
    ``interlaced`` None follows the source's scan.
    """
    from vidfix.core.caption import caption_filter, validate_color, write_caption_file
    from vidfix.core.formats import VIDEO_EXTS, prepare_output, validate_output_ext, write_output
    from vidfix.core.generate import drawtext_runner, find_font, timecode_filter

    validate_output_ext(str(output), VIDEO_EXTS)
    if audio not in AUDIO_CONVERT_MODES:
        raise InvalidSpecError(
            f"Unknown audio type {audio!r}; expected one of: {AUDIO_CONVERT_MODES}."
        )
    no_audio = no_audio or audio == "none"
    audio_tone = audio_tone or audio == "tone"
    audio_silence = audio == "silence"

    runner = runner or FFmpegRunner()
    source = probe(input_path, runner=runner)
    if source.video_codec == "none":
        raise InvalidSpecError(
            f"{input_path} has no video; use 'vidfix format' to convert audio files."
        )
    asks = (fps, duration, res, codec, layout, text, start_tc, interlaced, tone_level)
    changes_audio = no_audio or audio_tone or audio_silence
    same_box = Path(input_path).suffix.lower() == Path(output).suffix.lower()
    if same_box and not timecode and not changes_audio and all(a is None for a in asks):
        raise InvalidSpecError(
            "Nothing to change: give what to change (--fps, --duration, --res, --codec, "
            "--audio, ...), or a different file type to convert into."
        )
    length = parse_duration(duration) if duration is not None else source.duration
    if text is not None and start is not None and start >= length:
        raise InvalidSpecError(
            f"The caption starts at {start:g} s, but the video ends at {length:g} s; "
            "pick an earlier --start."
        )
    if duration is not None or smooth or audio_tone or audio_silence:
        source = with_video_duration(source, runner)
    if text is not None or timecode:
        runner = drawtext_runner(runner)

    parsed_fps = parse_fps(fps) if fps is not None else None
    textfile = write_caption_file(text) if text is not None else None
    try:
        overlay_vf: list[str] = []
        rate = parsed_fps if parsed_fps is not None else source.fps_fraction
        if start_tc is not None:
            drop_frame = check_start_tc(start_tc, rate, str(output), drop_frame)
        if timecode:
            burn_tc = start_tc
            carried = timecode_at(source, rate)
            if start_tc is None and carried is not None and drop_frame in (None, ";" in carried):
                burn_tc, drop_frame = carried, ";" in carried
            overlay_vf.append(timecode_filter(rate, find_font(), drop_frame, burn_tc))
        if textfile is not None:
            overlay_vf.append(
                caption_filter(
                    textfile,
                    position=position,
                    size=size,
                    color=color,
                    font=find_font(),
                    start=start,
                    end=end,
                )
            )
        plan = build_convert_plan(
            input_path=str(input_path),
            output=str(output),
            source=source,
            fps=parsed_fps,
            duration=parse_duration(duration) if duration is not None else None,
            res=parse_resolution(res) if res is not None else None,
            codec=codec,
            smooth=smooth,
            extend_mode=extend_mode,
            stretch=stretch,
            no_audio=no_audio,
            audio_tone=audio_tone,
            audio_silence=audio_silence,
            layout=layout,
            precise=precise,
            overlay_vf=overlay_vf,
            start_tc=start_tc,
            interlaced=interlaced,
            tone_level=tone_level,
        )
        if text:
            validate_color(color, runner)
        prepare_output(output, input_path)
        write_output(runner, plan.args, on_progress)
    finally:
        if textfile is not None:
            Path(textfile).unlink(missing_ok=True)
    return plan
