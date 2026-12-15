"""Tests for broadcast-legal picture level checks."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from vidfix.core.ffmpeg import FFmpegResult, FFmpegRunner
from vidfix.core.legal import (
    LevelReport,
    bit_depth_of,
    check_levels,
    legal_range,
    measure_format,
    parse_signalstats,
)
from vidfix.core.probe import MediaInfo
from vidfix.exceptions import InvalidSpecError, ProbeError


def _frame(
    n: int, ymin: int, ymax: int, umin: int, umax: int, vmin: int, vmax: int, brng: float = 0
) -> str:
    return (
        f"frame:{n}    pts:{n * 512}     pts_time:{n / 30:g}\n"
        f"lavfi.signalstats.YMIN={ymin}\n"
        f"lavfi.signalstats.YLOW={ymin}\n"
        "lavfi.signalstats.YAVG=95.3696\n"
        f"lavfi.signalstats.YMAX={ymax}\n"
        f"lavfi.signalstats.UMIN={umin}\n"
        f"lavfi.signalstats.UMAX={umax}\n"
        f"lavfi.signalstats.VMIN={vmin}\n"
        f"lavfi.signalstats.VMAX={vmax}\n"
        "lavfi.signalstats.SATMIN=0\n"
        "lavfi.signalstats.SATMAX=108\n"
        f"lavfi.signalstats.BRNG={brng:g}\n"
        "lavfi.signalstats.YBITDEPTH=8\n"
    )


SMPTE_BARS_H264 = _frame(0, 13, 238, 43, 213, 43, 212, 0.000852623)
GRAY_8BIT = _frame(0, 126, 126, 128, 128, 128, 128) + _frame(1, 126, 126, 128, 128, 128, 128)
WHITE_FULL_RANGE = _frame(0, 255, 255, 128, 128, 128, 128, 1)
PRORES_10BIT = _frame(0, 63, 938, 177, 847, 177, 845, 4.82253e-07)


def test_legal_range_scales_with_bit_depth() -> None:
    assert legal_range(8) == (16, 235, 16, 240)
    assert legal_range(10) == (64, 940, 64, 960)


@pytest.mark.parametrize(
    ("pix_fmt", "depth"),
    [
        ("yuv420p", 8),
        ("yuv422p10le", 10),
        ("yuv422p12be", 12),
        ("yuvj420p", 8),
        (None, 8),
        ("gray", 8),
        ("gray10le", 10),
        ("gbrp12le", 12),
        ("rgb48le", 8),
    ],
)
def test_bit_depth_of(pix_fmt: str | None, depth: int) -> None:
    assert bit_depth_of(pix_fmt) == depth


def test_all_legal_8bit() -> None:
    report = parse_signalstats(GRAY_8BIT, 8)
    assert report == LevelReport(2, 0, 126, 126, 128, 128, 8)
    assert report.legal
    assert report.bad_share == 0.0


def test_some_frames_bad() -> None:
    report = parse_signalstats(GRAY_8BIT + WHITE_FULL_RANGE.replace("frame:0", "frame:2"), 8)
    assert (report.frames, report.bad_frames, report.ymax) == (3, 1, 255)
    assert not report.legal
    assert report.bad_share == pytest.approx(1 / 3)


def test_tolerance_allows_a_share_of_bad_frames() -> None:
    text = GRAY_8BIT + WHITE_FULL_RANGE.replace("frame:0", "frame:2")
    assert parse_signalstats(text, 8, tolerance=0.5).legal
    assert not parse_signalstats(text, 8, tolerance=0.2).legal


@pytest.mark.parametrize(
    ("brng", "bad"),
    [(0, 0), (0.001, 0), (0.01, 0), (0.0101, 1), (0.5, 1), (1, 1), (1e-07, 0)],
)
def test_frame_bad_only_past_one_percent_of_pixels(brng: float, bad: int) -> None:
    frame = _frame(0, 0, 255, 0, 255, 0, 255, brng)
    assert parse_signalstats(frame, 8).bad_frames == bad


def test_chroma_min_max_across_u_and_v() -> None:
    report = parse_signalstats(SMPTE_BARS_H264, 8)
    assert (report.ymin, report.ymax, report.cmin, report.cmax) == (13, 238, 43, 213)
    assert report.legal


def test_10bit_reads_10bit_values() -> None:
    report = parse_signalstats(PRORES_10BIT, 10)
    assert report.legal and (report.ymin, report.ymax) == (63, 938)


def test_incomplete_block_is_skipped() -> None:
    text = "frame:0    pts:0       pts_time:0\nlavfi.signalstats.YMIN=16\n" + GRAY_8BIT
    assert parse_signalstats(text, 8).frames == 2


@pytest.mark.parametrize("text", ["", "random ffmpeg noise\n"])
def test_no_frames_is_an_error(text: str) -> None:
    with pytest.raises(ProbeError, match="no frames"):
        parse_signalstats(text, 8)


def test_empty_report_share_is_zero() -> None:
    assert LevelReport(0, 0, 0, 0, 0, 0, 8).bad_share == 0.0


@pytest.mark.parametrize("tolerance", [-0.1, 1.5])
def test_tolerance_validated(tolerance: float) -> None:
    with pytest.raises(InvalidSpecError, match="between 0 and 1"):
        check_levels("x.mp4", tolerance=tolerance)


def _info(codec: str = "h264", pix_fmt: str | None = "yuv422p10le") -> MediaInfo:
    return MediaInfo(path="x", container="mp4", duration=1.0, video_codec=codec, pix_fmt=pix_fmt)


def test_no_video_is_refused() -> None:
    with (
        patch("vidfix.core.legal.probe", return_value=_info("none", None)),
        pytest.raises(InvalidSpecError, match="no picture"),
    ):
        check_levels("song.wav", runner=MagicMock())


def test_check_levels_reads_stats_file_and_removes_it() -> None:
    seen: list[Path] = []

    def fake_run(args: list[str]) -> FFmpegResult:
        vf = args[args.index("-vf") + 1]
        assert vf.startswith("signalstats=stat=brng,metadata=mode=print:file='")
        stats = Path(vf.split("file='", 1)[1].rstrip("'").replace("\\:", ":"))
        stats.write_text(PRORES_10BIT, encoding="utf-8")
        seen.append(stats)
        return FFmpegResult(tuple(args), 0, "")

    runner = MagicMock()
    runner.run.side_effect = fake_run
    with patch("vidfix.core.legal.probe", return_value=_info()):
        report = check_levels("in.mov", runner=runner, tolerance=1.0)
    assert (report.bit_depth, report.bad_frames, report.legal) == (10, 0, True)
    assert not seen[0].exists()


def test_stats_file_removed_when_ffmpeg_fails() -> None:
    seen: list[Path] = []

    def failing_run(args: list[str]) -> FFmpegResult:
        vf = args[args.index("-vf") + 1]
        stats = Path(vf.split("file='", 1)[1].rstrip("'").replace("\\:", ":"))
        assert stats.exists()
        seen.append(stats)
        raise RuntimeError("boom")

    runner = MagicMock()
    runner.run.side_effect = failing_run
    with (
        patch("vidfix.core.legal.probe", return_value=_info()),
        pytest.raises(RuntimeError, match="boom"),
    ):
        check_levels("in.mov", runner=runner)
    assert len(seen) == 1
    assert not seen[0].exists()


def _lavfi(tmp_path: Path, name: str, source: str, *extra: str) -> Path:
    out = tmp_path / name
    ffmpeg = FFmpegRunner().ffmpeg_path
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-f", "lavfi", "-i", source, *extra, str(out)]
    subprocess.run(cmd, check=True, capture_output=True)
    return out


@pytest.mark.integration
def test_real_gray_is_legal(tmp_path: Path) -> None:
    clip = _lavfi(tmp_path, "gray.mp4", "color=gray:s=320x240:d=1", "-pix_fmt", "yuv420p")
    report = check_levels(clip)
    assert report.legal
    assert report.frames == 25
    assert report.bit_depth == 8


@pytest.mark.integration
def test_real_full_range_white_is_not_legal(tmp_path: Path) -> None:
    clip = _lavfi(
        tmp_path,
        "white.mp4",
        "color=white:s=320x240:d=1",
        "-vf",
        "scale=out_range=pc,format=yuvj420p",
    )
    report = check_levels(clip)
    assert report.ymax == 255
    assert report.bad_frames == report.frames == 25
    assert not report.legal


@pytest.mark.integration
def test_real_10bit_prores_reads_as_10bit(tmp_path: Path) -> None:
    clip = _lavfi(
        tmp_path,
        "gray.mov",
        "color=gray:s=320x240:d=0.2",
        "-c:v",
        "prores_ks",
        "-pix_fmt",
        "yuv422p10le",
    )
    report = check_levels(clip)
    assert report.bit_depth == 10
    assert report.ymin > 255
    assert report.legal


@pytest.mark.parametrize(
    ("pix_fmt", "chain"),
    [("yuv420p", ""), ("yuv422p10le", ""), (None, "format=yuv444p,"), ("rgb24", "format=yuv444p,"),
     ("gbrp10le", "format=yuv444p10le,"), ("gray12le", "format=yuv444p12le,"),
     ("rgb48le", "format=yuv444p,")],
)  # fmt: skip
def test_measure_format(pix_fmt: str | None, chain: str) -> None:
    assert measure_format(pix_fmt) == chain


@pytest.mark.integration
def test_real_10bit_rgb_reads_on_the_10bit_scale(tmp_path: Path) -> None:
    clip = _lavfi(
        tmp_path,
        "rgb.mkv",
        "color=gray:s=320x240:d=0.2",
        "-c:v",
        "ffv1",
        "-pix_fmt",
        "gbrp10le",
    )
    report = check_levels(clip)
    assert report.bit_depth == 10 and report.ymin > 255 and report.legal
