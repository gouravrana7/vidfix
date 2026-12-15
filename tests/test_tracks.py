from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import pytest

from vidfix.core.ffmpeg import (
    FFmpegRunner,
    audio_codec_args,
    interlaced_args,
    video_codec_args,
    xdcam_gop,
)
from vidfix.core.generate import tone_source
from vidfix.core.tracks import MAX_TRACKS, check_mono_tracks, mono_track_args
from vidfix.exceptions import InvalidSpecError

MANY = [".mxf", ".mov", ".mp4", ".mkv", ".m4v", ".avi", ".ts", ".webm", ".ogv", ".m4a", ".ogg"]


@pytest.mark.parametrize("ext", MANY)
@pytest.mark.parametrize("count", [1, 4, 8, 16])
def test_check_accepts_up_to_sixteen(ext: str, count: int) -> None:
    check_mono_tracks(count, f"out{ext}")


@pytest.mark.parametrize("ext", MANY)
@pytest.mark.parametrize("count", [0, -1, 17, 32])
def test_check_rejects_outside_one_to_sixteen(ext: str, count: int) -> None:
    with pytest.raises(InvalidSpecError, match="use 1 to 16"):
        check_mono_tracks(count, f"out{ext}")


@pytest.mark.parametrize(("ext", "limit"), sorted(MAX_TRACKS.items()))
def test_check_container_limit(ext: str, limit: int) -> None:
    check_mono_tracks(limit, f"out{ext.upper()}")
    with pytest.raises(InvalidSpecError, match=f"hold at most {limit} audio track"):
        check_mono_tracks(limit + 1, f"out{ext}")


def test_limits_measured() -> None:
    assert MAX_TRACKS[".mpg"] == 8
    assert MAX_TRACKS[".flv"] == 1
    assert MAX_TRACKS[".wav"] == 1


def test_zero_on_limited_container_says_range() -> None:
    with pytest.raises(InvalidSpecError, match="use 1 to 16"):
        check_mono_tracks(0, "out.mpg")


@pytest.mark.parametrize("count", [1, 4, 8, 16])
@pytest.mark.parametrize("first", [0, 1])
def test_tone_inputs_and_maps(count: int, first: int) -> None:
    inputs, maps = mono_track_args(count, first, True, -20.0, 3.0)
    source = tone_source(3.0, -20.0, "mono")
    assert inputs == ["-f", "lavfi", "-i", source] * count
    assert maps == [a for k in range(count) for a in ("-map", f"{first + k}:a")]


def test_tone_default_level_and_rate() -> None:
    inputs, _ = mono_track_args(2, 1, True, None, 5.0)
    assert inputs[3] == "aevalsrc=0.125893*sin(2*PI*1000*t):c=mono:s=48000:d=5.0"


@pytest.mark.parametrize("count", [1, 8])
def test_silence_inputs(count: int) -> None:
    inputs, maps = mono_track_args(count, 1, False, None, 5.0)
    assert inputs == ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono"] * count
    assert maps[-1] == f"{count}:a"


def test_bad_tone_level_rejected() -> None:
    with pytest.raises(InvalidSpecError, match="Tone level"):
        mono_track_args(8, 1, True, 5.0, 1.0)


def _command(output: Path, count: int, tone: bool) -> list[str]:
    out = str(output)
    xdcam = output.suffix == ".mxf"
    size, rate = ("1920x1080", 25) if xdcam else ("320x240", 25)
    check_mono_tracks(count, out)
    inputs, maps = mono_track_args(count, 1, tone, None, 1.0)
    video = video_codec_args("xdcam" if xdcam else "h264", out, fast=True)
    if xdcam:
        video = interlaced_args(xdcam_gop(video, Fraction(rate)))
    return [
        "-f", "lavfi", "-i", f"smptebars=size={size}:rate={rate}:duration=1",
        *inputs,
        *(["-vf", "setfield=tff"] if xdcam else []),
        *video,
        "-map", "0:v", *maps,
        *audio_codec_args(out, 1),
        "-t", "1", out,
    ]  # fmt: skip


@pytest.mark.integration
@pytest.mark.parametrize(
    ("name", "count", "tone"),
    [
        ("x.mxf", 8, True),
        ("x.mxf", 16, False),
        ("x.mov", 4, True),
        ("x.mp4", 4, False),
        ("x.mkv", 4, True),
    ],
)
def test_real_mono_tracks(tmp_path: Path, name: str, count: int, tone: bool) -> None:
    from vidfix import probe

    output = tmp_path / name
    runner = FFmpegRunner()
    runner.run(_command(output, count, tone))
    info = probe(output)
    assert info.audio_track_count == count
    assert info.audio is not None
    assert info.audio.channels == 1
    assert info.audio.sample_rate == 48000
    result = runner.run(["-v", "error", "-i", str(output), "-f", "null", "-"], check=False)
    assert result.returncode == 0
    assert not result.stderr.strip()
