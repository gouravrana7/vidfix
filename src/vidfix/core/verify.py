"""Assert that a media file matches expected specs (CI-friendly)."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

from pydantic import BaseModel

from vidfix.core.duration import Resolution, parse_duration, parse_fps, parse_resolution
from vidfix.core.ffmpeg import CODEC_PROBE_NAMES, FFmpegRunner
from vidfix.core.probe import MediaInfo, probe
from vidfix.exceptions import InvalidSpecError

DEFAULT_FPS_TOLERANCE = 0.01
DEFAULT_DURATION_TOLERANCE = 0.1
FIELD_ORDER_CHOICES = ("progressive", "tff", "bff")
XDCAM_PIX_FMT = "yuv422p"


class PropertyCheck(BaseModel):
    """One verified property: expected vs actual."""

    name: str
    expected: str
    actual: str
    passed: bool


class VerifyResult(BaseModel):
    """Outcome of verifying a file against expected specs."""

    path: str
    passed: bool
    checks: list[PropertyCheck]


def check_specs(
    info: MediaInfo,
    fps: Fraction | None = None,
    duration: float | None = None,
    res: Resolution | None = None,
    codec: str | None = None,
    fps_tolerance: float = DEFAULT_FPS_TOLERANCE,
    duration_tolerance: float = DEFAULT_DURATION_TOLERANCE,
    channels: int | None = None,
    sample_rate: int | None = None,
    audio_tracks: int | None = None,
    pix_fmt: str | None = None,
    start_tc: str | None = None,
    field_order: str | None = None,
) -> VerifyResult:
    """Pure comparison of probed metadata against expected specs."""
    if fps_tolerance < 0 or duration_tolerance < 0:
        raise InvalidSpecError("Tolerances can't be negative.")
    if field_order is not None and field_order not in FIELD_ORDER_CHOICES:
        raise InvalidSpecError(
            f"Unknown field order {field_order!r}; expected one of: progressive, tff, bff."
        )
    checks: list[PropertyCheck] = []

    if fps is not None:
        delta = abs(info.fps_float - float(fps))
        checks.append(
            PropertyCheck(
                name="fps",
                expected=f"{float(fps):.3f} (±{fps_tolerance})",
                actual=f"{info.fps_float:.3f} ({info.fps})",
                passed=delta <= fps_tolerance,
            )
        )
    if duration is not None:
        delta = abs(info.duration - duration)
        checks.append(
            PropertyCheck(
                name="duration",
                expected=f"{duration:.3f}s (±{duration_tolerance}s)",
                actual=f"{info.duration:.3f}s",
                passed=delta <= duration_tolerance,
            )
        )
    if res is not None:
        checks.append(
            PropertyCheck(
                name="resolution",
                expected=str(res),
                actual=info.resolution,
                passed=(info.width, info.height) == (res.width, res.height),
            )
        )
    if codec is not None:
        expected_name = CODEC_PROBE_NAMES.get(codec, codec)
        actual_name = info.video_codec
        if codec == "xdcam":
            expected_name = f"{expected_name} ({XDCAM_PIX_FMT})"
            actual_name = f"{actual_name} ({info.pix_fmt or 'unknown'})"
        checks.append(
            PropertyCheck(
                name="codec",
                expected=expected_name,
                actual=actual_name,
                passed=actual_name == expected_name,
            )
        )

    audio = info.audio
    exact: list[tuple[str, object, object]] = [
        ("channels", channels, audio.channels if audio else "no audio"),
        ("sample rate", sample_rate, audio.sample_rate if audio else "no audio"),
        ("audio tracks", audio_tracks, info.audio_track_count),
        ("pix_fmt", pix_fmt, info.pix_fmt or "unknown"),
        ("start timecode", start_tc, info.timecode or "none"),
        ("field order", field_order, info.field_order or "unknown"),
    ]
    checks += [
        PropertyCheck(name=name, expected=str(want), actual=str(got), passed=want == got)
        for name, want, got in exact
        if want is not None
    ]

    return VerifyResult(path=info.path, passed=all(c.passed for c in checks), checks=checks)


def verify(
    input_path: str | Path,
    fps: str | float | Fraction | None = None,
    duration: str | float | None = None,
    res: str | Resolution | None = None,
    codec: str | None = None,
    fps_tolerance: float = DEFAULT_FPS_TOLERANCE,
    duration_tolerance: float = DEFAULT_DURATION_TOLERANCE,
    channels: int | None = None,
    sample_rate: int | None = None,
    audio_tracks: int | None = None,
    pix_fmt: str | None = None,
    start_tc: str | None = None,
    field_order: str | None = None,
    runner: FFmpegRunner | None = None,
) -> VerifyResult:
    """Probe a file and check it against the given specs.

    Specs take the same forms as the CLI: ``fps="29.97"``, ``duration="2s"``,
    ``res="720p"`` (or already-parsed values).
    """
    info = probe(input_path, runner=runner)
    return check_specs(
        info,
        fps=parse_fps(fps) if fps is not None else None,
        duration=parse_duration(duration) if duration is not None else None,
        res=res if isinstance(res, Resolution) or res is None else parse_resolution(res),
        codec=codec,
        fps_tolerance=fps_tolerance,
        duration_tolerance=duration_tolerance,
        channels=channels,
        sample_rate=sample_rate,
        audio_tracks=audio_tracks,
        pix_fmt=pix_fmt,
        start_tc=start_tc,
        field_order=field_order,
    )
