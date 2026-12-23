"""Per-container capability limits.

Each output format can only hold certain codecs, frame rates, channel counts,
and pixel dimensions. FFmpeg rejects invalid combinations with cryptic errors —
or, for a few containers, writes a silently broken file (exit 0, no decodable
stream). vidfix validates against these tables up front and explains the limit,
and the wizard uses them to offer only the choices a format can actually make.
"""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

from vidfix.core.duration import Resolution
from vidfix.exceptions import InvalidSpecError

CONTAINER_ALLOWED_CODECS: dict[str, frozenset[str]] = {
    ".mp4": frozenset({"h264", "h265", "vp9", "mpeg2"}),
    ".m4v": frozenset({"h264"}),
    ".mov": frozenset({"h264", "h265", "prores", "mpeg2"}),
    ".mkv": frozenset({"h264", "h265", "vp9", "prores", "mpeg2", "theora"}),
    ".webm": frozenset({"vp9"}),
    ".avi": frozenset({"h264", "h265", "vp9", "prores", "mpeg2", "theora"}),
    ".ts": frozenset({"h264", "h265", "mpeg2"}),
    ".mxf": frozenset({"prores", "mpeg2", "xdcam"}),
    ".mpg": frozenset({"mpeg2"}),
    ".mpeg": frozenset({"mpeg2"}),
    ".ogv": frozenset({"theora"}),
    ".flv": frozenset({"h264", "vp9"}),
    ".wmv": frozenset({"h264", "vp9", "mpeg2", "theora"}),
    ".3gp": frozenset({"h264"}),
}

CONTAINER_MAX_CHANNELS: dict[str, int] = {
    ".mpg": 2,
    ".mpeg": 2,
    ".mp3": 2,
    ".aac": 6,
}

_MXF_FPS = frozenset({23.976, 24.0, 25.0, 29.97, 30.0, 48.0, 50.0, 59.94, 60.0})
CONTAINER_FPS: dict[str, frozenset[float]] = {".mxf": _MXF_FPS}

XDCAM_SIZES = frozenset({Resolution(1920, 1080), Resolution(1280, 720)})

XDCAM_FPS: dict[int, frozenset[Fraction]] = {
    1080: frozenset({Fraction(24000, 1001), Fraction(25), Fraction(30000, 1001)}),
    720: frozenset({Fraction(50), Fraction(60000, 1001)}),
}

INTERLACED_FPS = frozenset({Fraction(25), Fraction(30000, 1001)})

INTERLACED_CODECS: dict[str, frozenset[str]] = {
    "h264": frozenset({".mp4", ".mov", ".ts", ".avi"}),
    "mpeg2": frozenset({".mxf", ".mpg", ".mpeg", ".ts"}),
    "xdcam": frozenset({".mxf"}),
}

CONTAINER_MAX_AUDIO_STREAMS: dict[str, int] = {
    ".flv": 1,
}


def _ext(output: str) -> str:
    return Path(output).suffix.lower()


def allowed_codecs(output: str) -> frozenset[str] | None:
    """Codecs the container can hold, or None if it imposes no restriction."""
    return CONTAINER_ALLOWED_CODECS.get(_ext(output))


NO_COPY_SOURCES = frozenset({".avi", ".wmv", ".mpg", ".mpeg"})

NO_COPY_TARGETS = frozenset({".avi", ".mpg", ".mpeg"})


def can_copy_video(source: str, output: str, codec: str | None) -> bool:
    """True when the source video stream can be copied into ``output`` cleanly.

    avi/wmv/mpg sources carry no reliable timestamps, and avi/mpg targets want
    start-code h264; copying across those writes broken timing or drops frames.
    """
    allowed = allowed_codecs(output)
    return (
        codec is not None
        and (allowed is None or codec in allowed)
        and _ext(source) not in NO_COPY_SOURCES
        and _ext(output) not in NO_COPY_TARGETS
    )


def allowed_fps(output: str) -> frozenset[float] | None:
    """Frame rates (as floats) the container restricts to, or None if any go."""
    return CONTAINER_FPS.get(_ext(output))


def max_channels(output: str) -> int | None:
    """Highest channel count the container's audio can carry, or None."""
    return CONTAINER_MAX_CHANNELS.get(_ext(output))


def validate_codec(codec: str, output: str) -> None:
    """Reject a codec the output container can't hold, naming the ones it can."""
    allowed = allowed_codecs(output)
    if allowed is not None and codec not in allowed:
        raise InvalidSpecError(
            f"{_ext(output)} files can't hold {codec}; use one of: {', '.join(sorted(allowed))}."
        )


def validate_fps(fps: Fraction, output: str) -> None:
    """Reject a frame rate a broadcast container (MXF) won't accept."""
    allowed = allowed_fps(output)
    if allowed is not None and not any(abs(float(fps) - rate) < 0.05 for rate in allowed):
        nice = ", ".join(f"{rate:g}" for rate in sorted(allowed))
        raise InvalidSpecError(
            f"{_ext(output)} needs a standard broadcast frame rate ({nice}); "
            f"{float(fps):g} isn't one."
        )


def max_audio_streams(output: str) -> int | None:
    """Highest number of audio tracks the container can hold, or None."""
    return CONTAINER_MAX_AUDIO_STREAMS.get(_ext(output))


def validate_audio_stream_count(count: int, output: str) -> None:
    """Reject attaching more audio tracks than the container can hold."""
    cap = max_audio_streams(output)
    if cap is not None and count > cap:
        raise InvalidSpecError(
            f"{_ext(output)} holds at most {cap} audio track(s); you attached {count}. "
            "Use .mkv/.mp4/.mov."
        )


def validate_channels(channels: int, output: str) -> None:
    """Reject a channel count above what the container's audio codec allows."""
    cap = max_channels(output)
    if cap is not None and channels > cap:
        raise InvalidSpecError(
            f"{_ext(output)} audio holds at most {cap} channels; you asked for {channels}."
        )


def validate_xdcam(res: Resolution, fps: Fraction | None = None) -> None:
    """XDCAM HD422 is 1920x1080 or 1280x720, each at its own set of frame rates."""
    if res not in XDCAM_SIZES:
        raise InvalidSpecError(
            f"XDCAM HD422 is 1920x1080 or 1280x720, not {res}; add --res 1080p or --res 720p."
        )
    rates = XDCAM_FPS[res.height]
    if fps is not None and fps not in rates:
        allowed = ", ".join(f"{float(rate):.5g}" for rate in sorted(rates))
        raise InvalidSpecError(
            f"XDCAM HD422 {res.height} lines runs at {allowed} fps, not {float(fps):.5g}."
        )


def validate_interlaced(
    codec: str, output: str, res: Resolution | None = None, fps: Fraction | None = None
) -> None:
    """Reject interlaced output where the field order would not read back correctly,
    720-line video (broadcast defines it as progressive only), and frame rates other
    than 25 (1080i50) and 29.97 (1080i59.94)."""
    if _ext(output) not in INTERLACED_CODECS.get(codec, frozenset()):
        raise InvalidSpecError(
            f"Interlaced {codec} in {_ext(output)} is not supported; use h264 in mp4/mov/ts/avi, "
            "mpeg2 in mxf/mpg/ts, or xdcam in mxf (or --progressive for whole frames)."
        )
    if res is not None and res.height == 720:
        raise InvalidSpecError(
            "720-line video is progressive only (720p); use 1080 lines for interlaced (1080i)."
        )
    if codec == "h264" and res is not None and res.height % 4:
        raise InvalidSpecError(
            f"Interlaced h264 needs a height divisible by 4, not {res.height}; "
            "pick another --res (or --progressive)."
        )
    if fps is not None and fps not in INTERLACED_FPS:
        raise InvalidSpecError(
            f"Interlaced video runs at 25 fps (1080i50) or 29.97 fps (1080i59.94), "
            f"not {float(fps):.5g}; use --fps 25 or --fps 29.97 (or --progressive)."
        )
