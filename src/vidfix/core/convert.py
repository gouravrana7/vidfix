"""Convert an existing video to exact specs (fps, duration, resolution, codec)."""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path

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
from vidfix.core.probe import MediaInfo, probe
from vidfix.exceptions import InvalidSpecError

EXTEND_MODES = ("freeze", "loop")

AUDIO_CONVERT_MODES = ("keep", "tone", "silence", "none")


@dataclass(frozen=True)
class ConvertPlan:
    """A fully-built FFmpeg invocation plus how it was decided."""

    args: list[str]
    stream_copy: bool
    warnings: list[str] = field(default_factory=list)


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
    interlaced: bool = False,
    tone_level: float | None = None,
) -> ConvertPlan:
    """Pure planner: decide stream-copy vs re-encode and build the argument list.

    ``overlay_vf`` holds already-built drawtext filters (caption, timecode) to
    draw over the video; supplying any forces a re-encode. ``start_tc`` is
    written as the file's start timecode, checked against the output frame rate.
    ``interlaced`` re-encodes as top-field-first interlaced video.
    """
    overlay_vf = overlay_vf or []
    if extend_mode not in EXTEND_MODES:
        raise InvalidSpecError(
            f"Unknown extend mode {extend_mode!r}; expected one of: {EXTEND_MODES}."
        )
    codec = codec or default_codec_for(output)
    video_codec_args(codec, output)
    validate_layout(layout, output)
    from vidfix.core.capabilities import validate_fps, validate_interlaced, validate_xdcam

    if fps is not None:
        validate_fps(fps, output)
    size = res or Resolution(source.width, source.height)
    if codec == "xdcam":
        validate_xdcam(size, fps or source.fps_fraction)
    if interlaced:
        validate_interlaced(codec, output, size, fps or source.fps_fraction)
    tc_args = []
    if start_tc is not None:
        check_start_tc(start_tc, fps or source.fps_fraction, output)
        tc_args = ["-timecode", start_tc]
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
        and not interlaced
        and duration is not None
        and duration < source.duration
    )
    from vidfix.core.capabilities import can_copy_video

    copy_ok = Path(input_path).suffix.lower() == Path(output).suffix.lower() and can_copy_video(
        input_path, output, codec
    )
    if only_trim and same_codec and copy_ok and not precise and codec != "xdcam":
        assert duration is not None
        args = ["-i", input_path, "-t", f"{duration}", "-c", "copy"]
        if no_audio:
            args.append("-an")
        args += [*tc_args, output]
        return ConvertPlan(
            args=args,
            stream_copy=True,
            warnings=[
                "stream-copy trim cuts on keyframes, so the cut point may be off by up to "
                "one GOP; use --precise for a frame-accurate re-encode."
            ],
        )

    extending = duration is not None and duration > source.duration
    args = []
    if extending and extend_mode == "loop":
        args += ["-stream_loop", "-1"]
    args += ["-i", input_path]

    if audio_tone:
        tone_duration = duration if duration is not None else source.duration
        args += ["-f", "lavfi", "-i", tone_source(tone_duration, tone_level, layout)]
        args += ["-map", "0:v", "-map", "1:a"]
    elif audio_silence:
        args += [
            "-f",
            "lavfi",
            "-i",
            f"anullsrc=r={SAMPLE_RATE}:cl=mono",
            "-map",
            "0:v",
            "-map",
            "1:a",
        ]

    vf: list[str] = []
    if res is not None:
        if stretch:
            vf.append(f"scale={res.width}:{res.height},setsar=1")
        else:
            vf.append(
                f"scale={res.width}:{res.height}:force_original_aspect_ratio=decrease,"
                f"pad={res.width}:{res.height}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1"
            )
    if fps is not None:
        rate = fps_to_ffmpeg(fps)
        if smooth:
            vf.append(f"minterpolate=fps={rate}:mi_mode=mci")
        else:
            vf.append(f"fps=fps={rate}")
    elif extending and extend_mode == "loop" and source.fps_fraction > 0:
        vf.append(f"fps=fps={fps_to_ffmpeg(source.fps_fraction)}")
    if duration is not None and duration > source.duration and extend_mode == "freeze":
        vf.append(f"tpad=stop_mode=clone:stop_duration={duration - source.duration}")
    vf += overlay_vf
    if not {source.color_space, source.color_primaries, source.color_transfer} & WIDE_COLOR:
        vf.append(color_vf(res.height if res is not None else source.height))
    if interlaced:
        vf.append("setfield=tff")
    if vf:
        args += ["-vf", ",".join(vf)]

    codec_args = video_codec_args(codec)
    if codec == "xdcam":
        codec_args = xdcam_gop(codec_args, fps or source.fps_fraction)
    args += interlaced_args(codec_args) if interlaced else codec_args

    if no_audio:
        args.append("-an")
    elif source.audio is not None or audio_tone or audio_silence:
        channels = AUDIO_LAYOUTS.get(layout or "") or (
            source.audio.channels if source.audio and not audio_tone and not audio_silence else None
        )
        args += audio_codec_args(output, channels)
        if layout in AUDIO_LAYOUTS:
            args += ["-ac", str(AUDIO_LAYOUTS[layout])]
        af: list[str] = []
        if layout in PAN_LAYOUTS:
            af.append(PAN_LAYOUTS[layout])
        if extending and extend_mode == "freeze" and not audio_tone and not audio_silence:
            af.append("apad")
        if af:
            args += ["-af", ",".join(af)]

    if duration is not None:
        args += ["-t", f"{duration}"]
    elif audio_silence:
        args.append("-shortest")
    args += [*tc_args, output]
    return ConvertPlan(args=args, stream_copy=False)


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
    interlaced: bool = False,
    tone_level: float | None = None,
    runner: FFmpegRunner | None = None,
    on_progress: ProgressCallback | None = None,
) -> ConvertPlan:
    """Convert a video to exact specs; returns the executed plan (with warnings).

    ``audio`` is the unified audio type (keep/tone/silence/none), matching
    ``generate``; the legacy ``no_audio``/``audio_tone`` flags still work.
    ``tone_level`` sets the 1 kHz tone in dBFS (default -18) when ``audio`` is tone.
    """
    from vidfix.core.caption import caption_filter, validate_color, write_caption_file
    from vidfix.core.formats import VIDEO_EXTS, prepare_output, validate_output_ext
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
    if text or timecode:
        runner = drawtext_runner(runner)

    parsed_fps = parse_fps(fps) if fps is not None else None
    textfile = write_caption_file(text) if text else None
    try:
        overlay_vf: list[str] = []
        rate = parsed_fps if parsed_fps is not None else source.fps_fraction
        if start_tc is not None:
            drop_frame = check_start_tc(start_tc, rate, str(output), drop_frame)
        if timecode:
            overlay_vf.append(timecode_filter(rate, find_font(), drop_frame, start_tc))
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
        runner.run(plan.args, on_progress=on_progress)
    finally:
        if textfile is not None:
            Path(textfile).unlink(missing_ok=True)
    return plan
