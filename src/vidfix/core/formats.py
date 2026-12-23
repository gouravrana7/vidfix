"""Universal format conversion: any picture or video to any other format.

Routing is by file extension: image↔image, video→any container (codec picked
per container), video→gif (two-pass palette in one filter graph), video→image
(first-frame grab), and video→audio (extract the audio track).
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable
from pathlib import Path

from vidfix.core.ffmpeg import (
    FFmpegRunner,
    ProgressCallback,
    audio_codec_args,
    default_codec_for,
    video_codec_args,
)
from vidfix.exceptions import ConversionError, InvalidSpecError

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".tif"}
AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".flac", ".ogg", ".opus", ".aac"}
VIDEO_EXTS = {
    ".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".ts", ".gif",
    ".mxf", ".mpg", ".mpeg", ".ogv", ".flv", ".wmv", ".3gp",
}  # fmt: skip

_GIF_FILTER = (
    "fps=12,scale='min(480,iw)':-1:flags=lanczos,split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse"
)


def validate_output_ext(output: str, allowed: set[str], what: str = "output") -> None:
    """Reject an output whose extension isn't one the command can write."""
    ext = Path(output).suffix.lower()
    if ext not in allowed:
        got = f"extension {ext!r}" if ext else "no extension"
        raise InvalidSpecError(
            f"Can't tell the {what} format of {output!r} ({got}); "
            f"use one of: {', '.join(sorted(e.lstrip('.') for e in allowed))}."
        )


def prepare_output(output: str | Path, *inputs: str | Path) -> None:
    """Refuse to overwrite an input, and create the output's folder if missing."""
    out = Path(output).resolve()
    if any(Path(src).resolve() == out for src in inputs):
        raise InvalidSpecError(f"Output {output} is one of the input files; pick a new name.")
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise InvalidSpecError(f"Can't create the folder for {output}: {exc.strerror}.") from exc


def check_overwrite(overwrite: bool, *outputs: str | Path, inputs: tuple[str | Path, ...]) -> None:
    """Refuse to replace an existing file unless ``overwrite`` is set.

    An output that is also an input is left to :func:`prepare_output`, which always refuses it.
    """
    sources = {Path(src).resolve() for src in inputs}
    for output in outputs:
        if not overwrite and Path(output).exists() and Path(output).resolve() not in sources:
            raise InvalidSpecError(
                f"{output} already exists; add --overwrite to replace it, or pick a new name."
            )


def write_output(
    runner: FFmpegRunner, args: list[str], on_progress: ProgressCallback | None = None
) -> None:
    """Run FFmpeg into a temporary file, then move it to the output path (``args[-1]``).

    A failed or interrupted run leaves no broken file and never touches an existing one.
    """
    target = Path(args[-1]).resolve()
    temp = target.with_name(f".vidfix-{uuid.uuid4().hex}{target.suffix}")
    try:
        runner.run([*args[:-1], str(temp)], on_progress=on_progress)
        os.replace(temp, target)
    except OSError as exc:
        raise ConversionError(f"Can't write {args[-1]}: {exc.strerror}.") from exc
    finally:
        temp.unlink(missing_ok=True)


def media_kind(path: str) -> str:
    """Classify a path as 'image', 'audio', or 'video' by extension."""
    ext = Path(path).suffix.lower()
    if ext in IMAGE_EXTS:
        return "image"
    if ext in AUDIO_EXTS:
        return "audio"
    if ext in VIDEO_EXTS:
        return "video"
    supported = ", ".join(sorted(IMAGE_EXTS | AUDIO_EXTS | VIDEO_EXTS))
    raise InvalidSpecError(f"Unsupported format {ext!r} for {path}; supported: {supported}.")


def build_format_args(
    input_path: str,
    output: str,
    channels: int | None = None,
    tracks: list[str] | None = None,
) -> list[str]:
    """Pure builder for a format-conversion FFmpeg argument list.

    ``tracks`` holds the ``-map`` arguments of the audio tracks an audio output keeps.
    """
    src, dst = media_kind(input_path), media_kind(output)
    out_ext = Path(output).suffix.lower()
    args = ["-i", input_path]

    if dst == "image":
        if src == "audio":
            raise InvalidSpecError("Audio has no picture to save; pick a video or image source.")
        if src == "video":
            args += ["-frames:v", "1"]
        if out_ext in (".jpg", ".jpeg"):
            args += ["-q:v", "2"]
        return [*args, output]

    if dst == "audio":
        if src == "image":
            raise InvalidSpecError(
                "Can only extract audio from a video or audio file, not from an image."
            )
        wav = audio_codec_args(output) if out_ext == ".wav" else []
        return [*args, *(tracks or []), "-vn", *wav, output]

    if src in ("image", "audio"):
        raise InvalidSpecError(
            f"{src.capitalize()} → video is not a format conversion; "
            "use 'vidfix generate' for test videos."
        )

    if out_ext == ".gif":
        return [*args, "-filter_complex", _GIF_FILTER, "-an", output]

    codec = default_codec_for(output)
    return [*args, *video_codec_args(codec, output), *audio_codec_args(output, channels), output]


def to_format(
    input_path: str | Path,
    output: str | Path,
    runner: FFmpegRunner | None = None,
    on_progress: ProgressCallback | None = None,
    on_warning: Callable[[str], None] | None = None,
) -> Path:
    """Convert any picture or video to the format implied by ``output``'s extension.

    ``on_warning`` is called with a message for each thing the output can't keep.
    """
    from vidfix.core.convert import audio_maps, build_convert_plan
    from vidfix.core.probe import probe

    runner = runner or FFmpegRunner()
    source = probe(input_path, runner=runner)
    channels = source.audio.channels if source.audio else None
    tracks, warnings = audio_maps(source, str(output))
    args = build_format_args(str(input_path), str(output), channels, tracks)
    video_to_video = media_kind(str(input_path)) == media_kind(str(output)) == "video"
    if video_to_video and Path(output).suffix.lower() != ".gif":
        plan = build_convert_plan(str(input_path), str(output), source)
        args, warnings = plan.args, plan.warnings
    elif media_kind(str(output)) != "audio":
        warnings = []
    if media_kind(str(output)) == "audio" and source.audio is None:
        raise InvalidSpecError(f"{input_path} has no audio track to extract.")
    prepare_output(output, input_path)
    write_output(runner, args, on_progress)
    if on_warning is not None:
        for warning in warnings:
            on_warning(warning)
    return Path(output)
