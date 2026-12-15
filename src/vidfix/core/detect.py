"""Find problem spans in a media file: black picture, frozen picture, silent audio."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from pathlib import Path

from vidfix.core.ffmpeg import FFmpegRunner
from vidfix.core.probe import probe
from vidfix.exceptions import InvalidSpecError

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_NUMBER = r"(-?\d+(?:\.\d+)?)"


@dataclass(frozen=True)
class Span:
    """A stretch of the file, in seconds from the start (``track``: 1-based audio track)."""

    start: float
    end: float
    track: int | None = None

    @property
    def duration(self) -> float:
        return self.end - self.start


def _file_duration(stderr: str) -> float | None:
    found = _DURATION_RE.search(stderr)
    if found is None:
        return None
    hours, minutes, seconds = found.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def _parse_spans(stderr: str, prefix: str) -> list[Span]:
    """Pair ``<prefix>_start`` with ``<prefix>_end``; an open span runs to the file end."""
    spans: list[Span] = []
    start: float | None = None
    for kind, value in re.findall(rf"{prefix}_(start|end):\s*{_NUMBER}", stderr):
        if kind == "start":
            start = max(float(value), 0.0)
        elif start is not None:
            spans.append(Span(start, float(value)))
            start = None
    if start is not None:
        end = _file_duration(stderr)
        spans.append(Span(start, max(end, start) if end is not None else start))
    return spans


def parse_black(stderr: str) -> list[Span]:
    """Black spans from blackdetect output (``black_start:1 black_end:2 ...``)."""
    return _parse_spans(stderr, "black")


def parse_freeze(stderr: str) -> list[Span]:
    """Frozen spans from freezedetect output (``lavfi.freezedetect.freeze_start: 4``)."""
    return _parse_spans(stderr, "freeze")


def parse_silence(stderr: str) -> list[Span]:
    """Silent spans from silencedetect output (``silence_start: 2.0``, ``silence_end: 4.0``)."""
    return _parse_spans(stderr, "silence")


def _detect(
    path: str | Path, runner: FFmpegRunner | None, min_seconds: float, flag: str, filt: str
) -> list[str]:
    """Run the filter once per stream it applies to (every audio track for ``-af``)."""
    if not min_seconds > 0:
        raise InvalidSpecError(
            f"The shortest span to look for must be above 0 seconds, got {min_seconds}."
        )
    runner = runner or FFmpegRunner()
    info = probe(path, runner)
    if flag == "-af" and info.audio is None:
        raise InvalidSpecError(f"{path} has no sound, so there is no silence to look for.")
    if flag == "-vf" and info.video_codec == "none":
        raise InvalidSpecError(
            f"{path} has no picture, so there is nothing to check for black or frozen frames."
        )
    maps = (
        [["-map", f"0:a:{k}"] for k in range(max(info.audio_track_count, 1))]
        if flag == "-af"
        else [[]]
    )
    return [
        runner.run(["-nostats", "-i", str(path), *m, flag, filt, "-f", "null", "-"]).stderr
        for m in maps
    ]


def detect_black(
    path: str | Path, runner: FFmpegRunner | None = None, min_seconds: float = 0.5
) -> list[Span]:
    """Spans where the picture is black for at least ``min_seconds``."""
    return parse_black(
        _detect(path, runner, min_seconds, "-vf", f"blackdetect=d={min_seconds}:pix_th=0.10")[0]
    )


def detect_freeze(
    path: str | Path, runner: FFmpegRunner | None = None, min_seconds: float = 2.0
) -> list[Span]:
    """Spans where the picture does not change for at least ``min_seconds``."""
    return parse_freeze(
        _detect(path, runner, min_seconds, "-vf", f"freezedetect=n=-60dB:d={min_seconds}")[0]
    )


def detect_silence(
    path: str | Path, runner: FFmpegRunner | None = None, min_seconds: float = 1.0
) -> list[Span]:
    """Spans where any audio track stays below -60 dB for at least ``min_seconds``."""
    outputs = _detect(
        path, runner, min_seconds, "-af", f"silencedetect=noise=-60dB:d={min_seconds}"
    )
    spans = [
        replace(span, track=k + 1) if len(outputs) > 1 else span
        for k, stderr in enumerate(outputs)
        for span in parse_silence(stderr)
    ]
    return sorted(spans, key=lambda span: (span.start, span.end))
