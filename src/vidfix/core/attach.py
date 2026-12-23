"""Attach existing streams onto a video: external audio and/or a subtitle file.

Subtitles go in as a soft (toggle-able) track by default, or burned into the
picture with ``burn=True``. The video is stream-copied when the source codec and
both containers allow it cleanly; otherwise (or when burning) it is re-encoded.
Audio is always encoded for the output container.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING

from vidfix.core.capabilities import (
    can_copy_video,
    validate_audio_stream_count,
    validate_channels,
    validate_fps,
)
from vidfix.core.duration import Resolution
from vidfix.core.ffmpeg import (
    FFmpegRunner,
    ProgressCallback,
    audio_codec_args,
    default_codec_for,
    video_codec_args,
)
from vidfix.exceptions import InvalidSpecError

if TYPE_CHECKING:
    from vidfix.core.convert import ConvertPlan
    from vidfix.core.probe import MediaInfo

SUBTITLE_CODECS = {
    ".mp4": "mov_text",
    ".mov": "mov_text",
    ".m4v": "mov_text",
    ".mkv": "srt",
    ".webm": "webvtt",
}


SUBTITLE_EXTS = frozenset({".srt", ".vtt", ".ass", ".ssa"})


SUBTITLE_MARKERS = {".srt": "-->", ".vtt": "-->", ".ass": "Dialogue:", ".ssa": "Dialogue:"}


def check_subtitle_file(path: str | Path) -> None:
    """Refuse an empty or non-subtitle file before FFmpeg chokes on it."""
    marker = SUBTITLE_MARKERS.get(Path(path).suffix.lower())
    if marker is None:
        return
    data = Path(path).read_bytes()
    if not data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise InvalidSpecError(
                f"{path} isn't saved as UTF-8 text; open it in a text editor, "
                "save it with UTF-8 encoding, and try again."
            ) from exc
    if marker.encode() not in data and marker.encode("utf-16-le") not in data:
        example = "00:00:01,000 --> 00:00:02,000" if marker == "-->" else "'Dialogue:' lines"
        raise InvalidSpecError(f"{path} has no subtitles in it; expected timings like {example}.")


def subtitle_codec(output: str) -> str:
    """The soft-subtitle codec the output container wants (mov_text/srt/…)."""
    return SUBTITLE_CODECS.get(Path(output).suffix.lower(), "copy")


AUDIO_GAP = 0.1


def length_warnings(video_seconds: float, audio_seconds: dict[str, float]) -> list[str]:
    """Say when an audio file ends before the video, or is cut to fit it."""
    warnings = []
    for name, seconds in audio_seconds.items():
        if seconds < video_seconds - AUDIO_GAP:
            warnings.append(
                f"{name} is {seconds:.1f} s and the video is {video_seconds:.1f} s; "
                "the rest of the video has no sound from it."
            )
        elif seconds > video_seconds + AUDIO_GAP:
            warnings.append(
                f"{name} is {seconds:.1f} s; it is cut to the video's {video_seconds:.1f} s."
            )
    return warnings


def build_attach_args(
    video: str,
    output: str,
    audios: list[str] | None = None,
    subs: str | None = None,
    burn: bool = False,
    video_codec: str | None = None,
    channels: int | None = None,
    source: MediaInfo | None = None,
) -> list[str]:
    """The FFmpeg argument list of :func:`plan_attach`."""
    return plan_attach(video, output, audios, subs, burn, video_codec, channels, source).args


def plan_attach(
    video: str,
    output: str,
    audios: list[str] | None = None,
    subs: str | None = None,
    burn: bool = False,
    video_codec: str | None = None,
    channels: int | None = None,
    source: MediaInfo | None = None,
) -> ConvertPlan:
    """Pure planner for attach: the FFmpeg arguments, and warnings for anything lost.

    ``audios`` maps to one output audio track per file, in the order given.
    ``video_codec`` is the source video codec (vidfix name) when known; ``channels`` is
    the most channels of any kept track (sets the AAC bitrate). With ``source`` (the
    probed video), a re-encode keeps its codec, pixel format, interlacing and timecode,
    and with no audio file every source audio track is kept. The source's text subtitles
    stay, and the video's length decides: longer audio files are cut to it.
    """
    from vidfix.core.convert import (
        PROGRESSIVE_WARNING,
        ConvertPlan,
        audio_maps,
        keep_video,
        kept_audio_codec,
        source_codec,
        subtitle_maps,
    )
    from vidfix.core.formats import VIDEO_EXTS, validate_output_ext
    from vidfix.core.generate import escape_filter_path
    from vidfix.core.keep import (
        even_vf,
        is_interlaced,
        kept_timecode,
        output_pix_fmt,
        picture_warnings,
        scan_vf,
    )

    audios = audios or None
    if audios is None and subs is None:
        raise InvalidSpecError("Nothing to attach: pass an audio file, a subtitle file, or both.")

    validate_output_ext(output, VIDEO_EXTS)
    out_ext = Path(output).suffix.lower()
    if out_ext == ".gif":
        raise InvalidSpecError(
            "GIF can't hold audio or subtitle tracks; attach to a video container "
            "like .mp4/.mkv/.mov instead."
        )
    if subs is not None and Path(subs).suffix.lower() not in SUBTITLE_EXTS:
        raise InvalidSpecError(
            f"{subs} isn't a subtitle file; use one of: "
            f"{', '.join(sorted(e.lstrip('.') for e in SUBTITLE_EXTS))}."
        )
    if subs is not None and not burn and out_ext not in SUBTITLE_CODECS:
        raise InvalidSpecError(
            f"{out_ext} can't hold a soft subtitle track; use .mp4/.mov/.mkv/.webm, "
            "or add --burn to burn the subtitles into the picture."
        )
    if audios is not None and len(audios) > 1:
        validate_audio_stream_count(len(audios), output)

    warnings: list[str] = []
    limit: list[str] = []
    if source is not None:
        limit = ["-t", f"{source.video_duration or source.duration}"]
    args = ["-i", video]
    idx = 1
    audio_indices: list[int] = []
    subs_idx = None
    if audios is not None:
        for track in audios:
            args += [*limit, "-i", track]
            audio_indices.append(idx)
            idx += 1
    if subs is not None and not burn:
        args += ["-i", subs]
        subs_idx = idx
        idx += 1

    args += ["-map", "0:V:0"]
    if audio_indices:
        for ai in audio_indices:
            args += ["-map", f"{ai}:a:0"]
    elif source is not None:
        kept, audio_warnings = audio_maps(source, output)
        args += kept
        warnings += audio_warnings
    else:
        args += ["-map", "0:a:0?"]
    sub_codec: list[str] = []
    if source is not None:
        sub_maps, sub_warnings = subtitle_maps(source, output)
        args += sub_maps[:-2]
        sub_codec = sub_maps[-2:]
        warnings += sub_warnings
    if subs_idx is not None:
        args += ["-map", f"{subs_idx}:s:0"]
        sub_codec = ["-c:s", subtitle_codec(output)]

    vf = [f"subtitles='{escape_filter_path(subs)}'"] if burn and subs is not None else []
    if not vf and can_copy_video(video, output, video_codec):
        args += ["-c:v", "copy"]
    elif source is None:
        args += [
            *(["-vf", vf[0]] if vf else []),
            *video_codec_args(default_codec_for(output), output),
        ]
    else:
        size = Resolution(source.width, source.height)
        codec = source_codec(source, output, size, source.fps_fraction)
        codec_args, interlaced = keep_video(source, output, size, source.fps_fraction)
        crop, crop_warnings = even_vf(size, codec, output_pix_fmt(codec_args))
        vf = [*scan_vf(source, interlaced), *crop, *vf]
        vf += ["setfield=tff"] if interlaced else []
        if is_interlaced(source) and not interlaced:
            warnings.append(PROGRESSIVE_WARNING)
        warnings += [*picture_warnings(source, codec, codec_args, chosen=False), *crop_warnings]
        args += [*(["-vf", ",".join(vf)] if vf else []), *codec_args]
    if source is not None:
        tc_args, tc_warnings = kept_timecode(source, output, source.fps_fraction)
        args += tc_args
        warnings += tc_warnings

    if source is not None and not audio_indices:
        args += kept_audio_codec(source, output, channels)
    else:
        args += audio_codec_args(output, channels)
    if audio_indices and source is None:
        args += ["-shortest"]

    args += [*sub_codec, output]
    return ConvertPlan(args=args, stream_copy="copy" in args, warnings=warnings)


def attach(
    video: str | Path,
    output: str | Path,
    audio: Sequence[str | Path] | str | Path | None = None,
    subs: str | Path | None = None,
    burn: bool = False,
    runner: FFmpegRunner | None = None,
    on_progress: ProgressCallback | None = None,
    on_warning: Callable[[str], None] | None = None,
) -> Path:
    """Mux audio file(s) and/or a subtitle onto a video (burn subs when ``burn``).

    ``audio`` may be a single path or a list of paths (one output track each).
    The video keeps its full length whatever the audio's. ``on_warning`` is called with a
    message for each thing the output can't keep.
    """
    from vidfix.core.ffmpeg import CODEC_PROBE_NAMES
    from vidfix.core.formats import prepare_output, write_output
    from vidfix.core.probe import probe, with_video_duration

    runner = runner or FFmpegRunner()
    if audio is None:
        audios = None
    elif isinstance(audio, (str, Path)):
        audios = [str(audio)]
    else:
        audios = [str(a) for a in audio]
    for extra in [*(audios or []), *([str(subs)] if subs is not None else [])]:
        if not Path(extra).is_file():
            raise InvalidSpecError(f"File not found: {extra}")
    if subs is not None:
        check_subtitle_file(subs)
    source = probe(video, runner=runner)
    if source.video_codec == "none":
        raise InvalidSpecError(f"{video} has no video to attach onto.")
    validate_fps(Fraction(source.fps), str(output))
    kept = [source.audio] if not audios and source.audio is not None else []
    lengths: dict[str, float] = {}
    if audios:
        source = with_video_duration(source, runner)
    for track in audios or []:
        track_info = probe(track, runner=runner)
        track_audio = track_info.audio
        if track_audio is None:
            raise InvalidSpecError(f"{track} has no audio track to attach.")
        kept.append(track_audio)
        lengths[track] = track_info.duration
    for info in kept:
        validate_channels(info.channels or 0, str(output))
    by_probe_name = {probed: name for name, probed in CODEC_PROBE_NAMES.items()}
    plan = plan_attach(
        str(video),
        str(output),
        audios=audios,
        subs=str(subs) if subs is not None else None,
        burn=burn,
        video_codec=by_probe_name.get(source.video_codec),
        channels=max((info.channels or 0 for info in kept), default=0) or None,
        source=source,
    )
    prepare_output(output, video, *(audios or []), *([subs] if subs is not None else []))
    if burn:
        from vidfix.core.generate import drawtext_runner

        runner = drawtext_runner(runner)
    write_output(runner, plan.args, on_progress)
    lost = length_warnings(source.video_duration or source.duration, lengths)
    if on_warning is not None:
        for warning in [*plan.warnings, *lost]:
            on_warning(warning)
    return Path(output)
