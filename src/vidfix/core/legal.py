"""Check that picture levels stay inside broadcast-legal range.

Broadcast (limited, "tv") range keeps luma in 16..235 and chroma in 16..240 at
8 bits; every extra bit shifts both ends up (10-bit: 64..940 and 64..960).
FFmpeg's ``signalstats`` filter measures each frame's lowest and highest values
and the share of its pixels outside that range. Like EBU R103, a frame may have up
to ``PIXEL_ALLOWANCE`` (1%) of its pixels outside: test-bar black strips and
encoder overshoot at sharp edges stay well under it.
"""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from vidfix.core.ffmpeg import FFmpegRunner
from vidfix.core.generate import escape_filter_path
from vidfix.core.probe import probe
from vidfix.exceptions import InvalidSpecError, ProbeError

PIXEL_ALLOWANCE = 0.01
_STAT_RE = re.compile(r"^lavfi\.signalstats\.([YUV](?:MIN|MAX)|BRNG)=([\d.e+-]+)", re.MULTILINE)
_BIT_DEPTH_RE = re.compile(r"(?:p|gray)(\d+)(?:le|be)?$")


@dataclass(frozen=True)
class LevelReport:
    """Lowest and highest picture levels found, and how many frames went out of range."""

    frames: int
    bad_frames: int
    ymin: int
    ymax: int
    cmin: int
    cmax: int
    bit_depth: int
    tolerance: float = 0.0

    @property
    def legal(self) -> bool:
        """No frame out of range, or no more than ``tolerance`` (share of frames) of them."""
        return self.bad_frames == 0 or self.bad_share <= self.tolerance

    @property
    def bad_share(self) -> float:
        return self.bad_frames / self.frames if self.frames else 0.0


def legal_range(bit_depth: int) -> tuple[int, int, int, int]:
    """Luma low/high and chroma low/high of the broadcast range at a bit depth."""
    shift = bit_depth - 8
    return 16 << shift, 235 << shift, 16 << shift, 240 << shift


def bit_depth_of(pix_fmt: str | None) -> int:
    """Bits per sample read from a pixel format name (yuv422p10le -> 10, yuv420p -> 8)."""
    found = _BIT_DEPTH_RE.search(pix_fmt or "")
    return int(found.group(1)) if found else 8


def parse_signalstats(stderr: str, bit_depth: int, tolerance: float = 0.0) -> LevelReport:
    """Build a report from ``signalstats`` + ``metadata=print`` output (one block a frame)."""
    frames = []
    for block in re.split(r"^frame:", stderr, flags=re.MULTILINE)[1:]:
        stats = {key: float(value) for key, value in _STAT_RE.findall(block)}
        if len(stats) == 7:
            frames.append(stats)
    if not frames:
        raise ProbeError("Could not read the picture levels (no frames were measured).")
    bad = sum(f["BRNG"] > PIXEL_ALLOWANCE for f in frames)
    return LevelReport(
        frames=len(frames),
        bad_frames=bad,
        ymin=int(min(f["YMIN"] for f in frames)),
        ymax=int(max(f["YMAX"] for f in frames)),
        cmin=int(min(min(f["UMIN"], f["VMIN"]) for f in frames)),
        cmax=int(max(max(f["UMAX"], f["VMAX"]) for f in frames)),
        bit_depth=bit_depth,
        tolerance=tolerance,
    )


def measure_format(pix_fmt: str | None) -> str:
    """Filter that puts a non-YUV picture (RGB, gray) into YUV at its own bit depth first,
    so the measured levels are on the scale the report expects; YUV passes as is."""
    if (pix_fmt or "").startswith("yuv"):
        return ""
    depth = bit_depth_of(pix_fmt)
    return f"format=yuv444p{depth}le," if depth in (10, 12, 16) else "format=yuv444p,"


def check_levels(
    path: str | Path, runner: FFmpegRunner | None = None, tolerance: float = 0.0
) -> LevelReport:
    """Measure every frame's picture levels against the broadcast-legal range.

    A frame is out of range when more than 1% of its pixels are outside it.
    ``tolerance`` is the share of frames (0..1) allowed out of range before the
    report stops being ``legal``. A file with no picture raises InvalidSpecError.
    """
    if not 0 <= tolerance <= 1:
        raise InvalidSpecError(
            f"Allowed share of out-of-range frames must be between 0 and 1 (got {tolerance})."
        )
    runner = runner or FFmpegRunner()
    info = probe(path, runner=runner)
    if info.video_codec == "none":
        raise InvalidSpecError(f"{path} has no picture to check levels on.")
    with tempfile.NamedTemporaryFile(suffix=".txt", delete=False) as handle:
        stats_file = handle.name
    try:
        runner.run(
            [
                "-i",
                str(path),
                "-map",
                "0:V:0",
                "-an",
                "-vf",
                f"{measure_format(info.pix_fmt)}signalstats=stat=brng,metadata=mode=print:file='{escape_filter_path(stats_file)}'",
                "-f",
                "null",
                "-",
            ]
        )
        text = Path(stats_file).read_text(encoding="utf-8")
    finally:
        os.unlink(stats_file)
    return parse_signalstats(text, bit_depth_of(info.pix_fmt), tolerance)
