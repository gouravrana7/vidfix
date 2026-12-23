"""Assert that a media file matches expected specs (CI-friendly)."""

from __future__ import annotations

import math
import re
from fractions import Fraction
from pathlib import Path

from pydantic import BaseModel

from vidfix.core.detect import Span, detect_black, detect_freeze, detect_silence
from vidfix.core.duration import Resolution, parse_duration, parse_fps, parse_resolution
from vidfix.core.ffmpeg import CODEC_PROBE_NAMES, FFmpegRunner
from vidfix.core.legal import LevelReport, check_levels, legal_range
from vidfix.core.probe import MediaInfo, probe, with_video_duration
from vidfix.exceptions import InvalidSpecError, ProbeError, VidfixError

DEFAULT_FPS_TOLERANCE = 0.01
DEFAULT_DURATION_TOLERANCE = 0.1
FIELD_ORDER_CHOICES = ("progressive", "tff", "bff")
XDCAM_PIX_FMT = "yuv422p"
DEFAULT_LOUDNESS_TOLERANCE = 1.0
COLOR_CHOICES = ("bt709", "smpte170m")
COLOR_NAMES: dict[str, tuple[set[str], set[str], set[str]]] = {
    "bt709": ({"bt709"}, {"bt709"}, {"bt709"}),
    "smpte170m": ({"smpte170m", "bt470bg"}, {"smpte170m", "bt470bg"}, {"smpte170m", "bt709"}),
}
RANGE_CHOICES = ("tv", "pc")
_LEVEL = r'\s*:\s*"(-?(?:\d+(?:\.\d+)?|inf))"'
_LOUDNESS_RE = re.compile(r'"input_i"' + _LEVEL)
_TRUE_PEAK_RE = re.compile(r'"input_tp"' + _LEVEL)


def _measure_track(path: str | Path, runner: FFmpegRunner, track: int) -> tuple[float, float]:
    result = runner.run(
        [
            *("-nostats", "-i", str(path), "-map", f"0:a:{track}"),
            *("-af", "loudnorm=print_format=json", "-f", "null", "-"),
        ]
    )
    loudness = _LOUDNESS_RE.findall(result.stderr)
    peak = _TRUE_PEAK_RE.findall(result.stderr)
    if not loudness or not peak:
        raise ProbeError(f"Could not measure the loudness of {path}.")
    return float(loudness[-1]), float(peak[-1])


def measure_audio(
    path: str | Path, runner: FFmpegRunner, tracks: int = 1
) -> tuple[float, float, tuple[int, ...]]:
    """Integrated loudness (LUFS) of the first audio track, the highest true peak (dBTP)
    across the first ``tracks`` audio tracks, and the 1-based tracks after the first
    that could not be measured (e.g. Dolby E carried as PCM).

    EBU R128 / ITU BS.1770, measured with the loudnorm filter: the ebur128 filter
    misreads 5.1 and 7.1.
    """
    loudness, peak = _measure_track(path, runner, 0)
    skipped: list[int] = []
    for k in range(1, tracks):
        try:
            peak = max(peak, _measure_track(path, runner, k)[1])
        except VidfixError:
            skipped.append(k + 1)
    return loudness, peak, tuple(skipped)


def _spans_text(spans: list[Span]) -> str:
    if not spans:
        return "none"
    shown = ", ".join(
        f"{f'track {s.track}: ' if s.track else ''}{s.start:.1f}-{s.end:.1f}s" for s in spans[:3]
    )
    more = f" (+{len(spans) - 3} more)" if len(spans) > 3 else ""
    return f"{len(spans)} found: {shown}{more}"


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
    loudness: float | None = None,
    loudness_tolerance: float = DEFAULT_LOUDNESS_TOLERANCE,
    measured_loudness: float | None = None,
    color: str | None = None,
    color_range: str | None = None,
    true_peak: float | None = None,
    measured_true_peak: float | None = None,
    unmeasured_tracks: tuple[int, ...] = (),
    black: list[Span] | None = None,
    freeze: list[Span] | None = None,
    silence: list[Span] | None = None,
    levels: LevelReport | None = None,
    legal: bool = False,
) -> VerifyResult:
    """Pure comparison of probed metadata against expected specs.

    ``measured_loudness`` is the file's integrated loudness (None: no audio), compared
    with ``loudness`` in LUFS. ``color`` must match matrix, primaries and transfer; for
    smpte170m (SD) the BT.601 names MXF writes (bt470bg, bt709 transfer) count too.
    """
    if fps_tolerance < 0 or duration_tolerance < 0 or loudness_tolerance < 0:
        raise InvalidSpecError("Tolerances can't be negative.")
    numbers = (fps_tolerance, duration_tolerance, loudness_tolerance, loudness, true_peak)
    if any(n is not None and not math.isfinite(n) for n in numbers):
        raise InvalidSpecError("Numbers must be real values, not nan or inf.")
    if color is not None and color not in COLOR_CHOICES:
        raise InvalidSpecError(
            f"Unknown color standard {color!r}; expected one of: {', '.join(COLOR_CHOICES)}."
        )
    if color_range is not None and color_range not in RANGE_CHOICES:
        raise InvalidSpecError(
            f"Unknown range {color_range!r}; expected tv (broadcast) or pc (full)."
        )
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
        picture = info.duration if info.video_duration is None else info.video_duration
        off = abs(picture - duration) > duration_tolerance
        checks.append(
            PropertyCheck(
                name="duration",
                expected=f"{duration:.3f}s (±{duration_tolerance}s)",
                actual=f"{info.duration:.3f}s" + (f" (picture {picture:.3f}s)" if off else ""),
                passed=not off and abs(info.duration - duration) <= duration_tolerance,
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

    if loudness is not None:
        checks.append(
            PropertyCheck(
                name="loudness",
                expected=f"{loudness:.1f} LUFS (±{loudness_tolerance} LU)",
                actual="no audio" if measured_loudness is None else f"{measured_loudness:.1f} LUFS",
                passed=measured_loudness is not None
                and abs(measured_loudness - loudness) <= loudness_tolerance,
            )
        )

    if true_peak is not None:
        checks.append(
            PropertyCheck(
                name="true peak",
                expected=f"at most {true_peak:.1f} dBTP",
                actual="no audio"
                if measured_true_peak is None
                else f"{measured_true_peak:.1f} dBTP"
                + (
                    f" (could not read track {', '.join(map(str, unmeasured_tracks))})"
                    if unmeasured_tracks
                    else ""
                ),
                passed=measured_true_peak is not None and measured_true_peak <= true_peak,
            )
        )

    checks += [
        PropertyCheck(name=name, expected="none", actual=_spans_text(spans), passed=not spans)
        for name, spans in (("black", black), ("frozen", freeze), ("silent", silence))
        if spans is not None
    ]

    if legal and levels is None:
        checks.append(
            PropertyCheck(
                name="levels", expected="broadcast range", actual="no picture", passed=False
            )
        )
    if levels is not None:
        y_low, y_high, c_low, c_high = legal_range(levels.bit_depth)
        checks.append(
            PropertyCheck(
                name="levels",
                expected=f"brightness {y_low}-{y_high}, color {c_low}-{c_high} "
                "(luma/chroma, 1% leeway)",
                actual=f"brightness {levels.ymin}-{levels.ymax}, color {levels.cmin}-{levels.cmax}"
                + (
                    f" ({levels.bad_frames} of {levels.frames} frames out)"
                    if levels.bad_frames
                    else ""
                ),
                passed=levels.legal,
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
        ("range", color_range, info.color_range or "unknown"),
    ]
    checks += [
        PropertyCheck(name=name, expected=str(want), actual=str(got), passed=want == got)
        for name, want, got in exact
        if want is not None
    ]

    if color is not None:
        parts = (info.color_space, info.color_primaries, info.color_transfer)
        checks.append(
            PropertyCheck(
                name="color",
                expected="/".join([color] * 3),
                actual=info.color,
                passed=all(p in ok for p, ok in zip(parts, COLOR_NAMES[color], strict=True)),
            )
        )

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
    loudness: float | None = None,
    loudness_tolerance: float = DEFAULT_LOUDNESS_TOLERANCE,
    color: str | None = None,
    color_range: str | None = None,
    true_peak: float | None = None,
    no_black: bool = False,
    no_freeze: bool = False,
    no_silence: bool = False,
    legal: bool = False,
    runner: FFmpegRunner | None = None,
) -> VerifyResult:
    """Probe a file and check it against the given specs.

    Specs take the same forms as the CLI: ``fps="29.97"``, ``duration="2s"``,
    ``res="720p"`` (or already-parsed values). ``loudness`` (LUFS) measures the first
    audio track (EBU R128); ``color`` (bt709, smpte170m) and ``color_range`` (tv, pc)
    read the file's color tags. ``true_peak`` is the highest allowed dBTP. ``no_black``,
    ``no_freeze`` and ``no_silence`` fail on black (0.5 s+), frozen (2 s+) or silent
    (1 s+) stretches; a file with no picture or no sound counts as all black or silent.
    Loudness is the first audio track's; true peak is the highest of every track.
    ``legal`` checks every frame's picture levels (luma per EBU R103, chroma 16-240).
    """
    runner = runner or FFmpegRunner()
    info = probe(input_path, runner=runner)
    if duration is not None:
        info = with_video_duration(info, runner)
    tracks = info.audio_track_count if true_peak is not None else 1
    measured: tuple[float | None, float | None, tuple[int, ...]] = (
        measure_audio(input_path, runner, tracks)
        if (loudness is not None or true_peak is not None) and info.audio is not None
        else (None, None, ())
    )
    whole = [Span(0.0, info.duration)]
    has_video = info.video_codec != "none"
    black = (detect_black(input_path, runner) if has_video else whole) if no_black else None
    freeze = (detect_freeze(input_path, runner) if has_video else whole) if no_freeze else None
    silence = (detect_silence(input_path, runner) if info.audio else whole) if no_silence else None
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
        loudness=loudness,
        loudness_tolerance=loudness_tolerance,
        measured_loudness=measured[0],
        color=color,
        color_range=color_range,
        true_peak=true_peak,
        measured_true_peak=measured[1],
        unmeasured_tracks=measured[2],
        black=black,
        freeze=freeze,
        silence=silence,
        levels=check_levels(input_path, runner) if legal and has_video else None,
        legal=legal,
    )
