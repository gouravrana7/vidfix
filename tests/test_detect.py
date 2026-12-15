from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from vidfix.core import detect
from vidfix.core.detect import (
    Span,
    detect_black,
    detect_freeze,
    detect_silence,
    parse_black,
    parse_freeze,
    parse_silence,
)
from vidfix.core.ffmpeg import FFmpegResult, FFmpegRunner, find_ffmpeg
from vidfix.core.probe import AudioInfo, MediaInfo
from vidfix.exceptions import InvalidSpecError

DURATION_LINE = "  Duration: 00:00:08.00, start: 0.000000, bitrate: 65 kb/s\n"

BLACK = (
    DURATION_LINE
    + "[Parsed_blackdetect_0 @ 0x13180abf0] black_start:1 black_end:2 black_duration:1\n"
    + "[Parsed_blackdetect_0 @ 0x13180abf0] black_start:7 black_end:7.96 black_duration:0.96\n"
)
FREEZE = (
    DURATION_LINE
    + "[Parsed_freezedetect_0 @ 0x13a307d00] lavfi.freezedetect.freeze_start: 4\n"
    + "[Parsed_freezedetect_0 @ 0x13a307d00] lavfi.freezedetect.freeze_duration: 3\n"
    + "[Parsed_freezedetect_0 @ 0x13a307d00] lavfi.freezedetect.freeze_end: 7\n"
)
FREEZE_OPEN = (
    "  Duration: 00:00:04.00, start: 0.000000, bitrate: 21 kb/s\n"
    "[Parsed_freezedetect_0 @ 0x12b204310] lavfi.freezedetect.freeze_start: 1\n"
)
SILENCE = (
    DURATION_LINE
    + "[Parsed_silencedetect_0 @ 0x13f9052b0] silence_start: 2.001633\n"
    + "[Parsed_silencedetect_0 @ 0x13f9052b0] silence_end: 4.000023 | silence_duration: 1.99839\n"
    + "[Parsed_silencedetect_0 @ 0x13f9052b0] silence_start: 6.002721\n"
    + "[Parsed_silencedetect_0 @ 0x13f9052b0] silence_end: 8 | silence_duration: 1.997279\n"
)


class TestParsers:
    def test_none_found(self) -> None:
        assert parse_black(DURATION_LINE) == []
        assert parse_freeze("") == []
        assert parse_silence(DURATION_LINE) == []

    def test_black_many(self) -> None:
        assert parse_black(BLACK) == [Span(1.0, 2.0), Span(7.0, 7.96)]

    def test_freeze_one(self) -> None:
        assert parse_freeze(FREEZE) == [Span(4.0, 7.0)]

    def test_silence_many(self) -> None:
        assert parse_silence(SILENCE) == [Span(2.001633, 4.000023), Span(6.002721, 8.0)]

    def test_open_span_runs_to_file_end(self) -> None:
        assert parse_freeze(FREEZE_OPEN) == [Span(1.0, 4.0)]

    def test_open_span_without_duration_line(self) -> None:
        stderr = FREEZE_OPEN.replace("Duration: 00:00:04.00", "Duration: N/A")
        assert parse_freeze(stderr) == [Span(1.0, 1.0)]

    def test_hours_in_duration_line(self) -> None:
        stderr = "  Duration: 01:02:03.50, start: 0\n[x] silence_start: 3600\n"
        assert parse_silence(stderr) == [Span(3600.0, 3723.5)]

    def test_negative_start_clamped_and_stray_end_ignored(self) -> None:
        stderr = "[x] silence_end: 1\n[x] silence_start: -0.01\n[x] silence_end: 2\n"
        assert parse_silence(stderr) == [Span(0.0, 2.0)]

    def test_other_filter_lines_ignored(self) -> None:
        assert parse_silence(BLACK + FREEZE) == []

    def test_span_duration(self) -> None:
        assert Span(1.5, 4.0).duration == 2.5


class FakeRunner(FFmpegRunner):
    def __init__(self, stderr: str) -> None:
        self.stderr = stderr
        self.calls: list[list[str]] = []

    def run(self, args: list[str], on_progress: object = None, check: bool = True) -> FFmpegResult:
        self.calls.append(args)
        return FFmpegResult(args=tuple(args), returncode=0, stderr=self.stderr)


def _info(audio: bool = True, video: bool = True) -> MediaInfo:
    return MediaInfo(
        path="clip.mp4",
        container="mp4",
        duration=8.0,
        video_codec="h264" if video else "none",
        audio=AudioInfo(codec="aac", sample_rate=48000, channels=2) if audio else None,
    )


@pytest.fixture
def media(monkeypatch: pytest.MonkeyPatch) -> list[MediaInfo]:
    found = [_info()]
    monkeypatch.setattr(detect, "probe", lambda path, runner: found[0])
    return found


class TestDetect:
    def test_black(self, media: list[MediaInfo]) -> None:
        runner = FakeRunner(BLACK)
        assert detect_black("clip.mp4", runner) == [Span(1.0, 2.0), Span(7.0, 7.96)]
        assert runner.calls == [
            [
                "-nostats",
                "-i",
                "clip.mp4",
                "-vf",
                "blackdetect=d=0.5:pix_th=0.10",
                "-f",
                "null",
                "-",
            ]
        ]

    def test_freeze(self, media: list[MediaInfo]) -> None:
        runner = FakeRunner(FREEZE)
        assert detect_freeze(Path("clip.mp4"), runner, min_seconds=3) == [Span(4.0, 7.0)]
        assert runner.calls[0][4] == "freezedetect=n=-60dB:d=3"

    def test_silence(self, media: list[MediaInfo]) -> None:
        runner = FakeRunner(SILENCE)
        assert len(detect_silence("clip.mp4", runner)) == 2
        assert runner.calls[0][3:7] == ["-map", "0:a:0", "-af", "silencedetect=noise=-60dB:d=1.0"]

    def test_silence_every_track(self, media: list[MediaInfo]) -> None:
        media[0] = media[0].model_copy(update={"audio_track_count": 2})
        runner = FakeRunner(SILENCE)
        spans = detect_silence("clip.mp4", runner)
        assert [call[4] for call in runner.calls] == ["0:a:0", "0:a:1"]
        assert [span.start for span in spans] == [2.001633, 2.001633, 6.002721, 6.002721]
        assert [span.track for span in spans] == [1, 2, 1, 2]

    def test_default_runner(self, media: list[MediaInfo], monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(detect, "FFmpegRunner", lambda: FakeRunner(SILENCE))
        assert detect_silence("clip.mp4")[0].start == 2.001633

    def test_no_audio(self, media: list[MediaInfo]) -> None:
        media[0] = _info(audio=False)
        with pytest.raises(InvalidSpecError, match="no sound"):
            detect_silence("clip.mp4", FakeRunner(""))

    def test_no_video(self, media: list[MediaInfo]) -> None:
        media[0] = _info(video=False)
        for check in (detect_black, detect_freeze):
            with pytest.raises(InvalidSpecError, match="no picture"):
                check("clip.mp4", FakeRunner(""))

    @pytest.mark.parametrize("bad", [0, -1, float("nan")])
    def test_min_seconds_must_be_positive(self, media: list[MediaInfo], bad: float) -> None:
        runner = FakeRunner("")
        with pytest.raises(InvalidSpecError, match="above 0 seconds"):
            detect_black("clip.mp4", runner, min_seconds=bad)
        assert runner.calls == []


def _make(path: Path, *args: str) -> Path:
    subprocess.run([find_ffmpeg(), "-v", "error", "-y", *args, str(path)], check=True)
    return path


def _close(found: list[Span], expected: list[tuple[float, float]]) -> None:
    assert len(found) == len(expected), found
    for span, (start, end) in zip(found, expected, strict=True):
        assert span.start == pytest.approx(start, abs=0.1)
        assert span.end == pytest.approx(end, abs=0.1)


SIZE = "s=320x240:r=25"


@pytest.mark.integration
class TestRealFFmpeg:
    def test_black_freeze_silence(self, tmp_path: Path) -> None:
        clip = _make(
            tmp_path / "mixed.mp4",
            *("-f", "lavfi", "-i", f"testsrc=d=1:{SIZE}"),
            *("-f", "lavfi", "-i", f"color=black:d=1:{SIZE}"),
            *("-f", "lavfi", "-i", f"testsrc=d=2:{SIZE}"),
            *("-f", "lavfi", "-i", f"color=red:d=3:{SIZE}"),
            *("-f", "lavfi", "-i", f"color=black:d=1:{SIZE}"),
            *("-f", "lavfi", "-i", "sine=d=2"),
            *("-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=2"),
            *("-f", "lavfi", "-i", "sine=d=2"),
            *("-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=2"),
            "-filter_complex",
            "[0:v][1:v][2:v][3:v][4:v]concat=n=5:v=1:a=0[v];[5:a][6:a][7:a][8:a]concat=n=4:v=0:a=1[a]",
            *("-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-pix_fmt", "yuv420p"),
        )
        _close(detect_black(clip), [(1, 2), (7, 8)])
        _close(detect_freeze(clip), [(4, 7)])
        _close(detect_silence(clip), [(2, 4), (6, 8)])

    def test_freeze_open_at_end(self, tmp_path: Path) -> None:
        clip = _make(
            tmp_path / "still.mp4",
            *("-f", "lavfi", "-i", f"testsrc=d=1:{SIZE}"),
            *("-f", "lavfi", "-i", f"color=red:d=3:{SIZE}"),
            *("-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]", "-map", "[v]"),
            *("-c:v", "libx264", "-pix_fmt", "yuv420p"),
        )
        _close(detect_freeze(clip), [(1, 4)])
        _close(detect_black(clip), [])
        with pytest.raises(InvalidSpecError, match="no sound"):
            detect_silence(clip)

    def test_silent_second_track(self, tmp_path: Path) -> None:
        clip = _make(
            tmp_path / "tracks.mkv",
            *("-f", "lavfi", "-i", "sine=d=3"),
            *("-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=3"),
            *("-map", "0:a", "-map", "1:a", "-t", "3"),
        )
        _close(detect_silence(clip), [(0, 3)])
        assert [span.track for span in detect_silence(clip)] == [2]

    def test_clean_audio_only(self, tmp_path: Path) -> None:
        clip = _make(tmp_path / "tone.wav", "-f", "lavfi", "-i", "sine=d=2")
        _close(detect_silence(clip), [])
        with pytest.raises(InvalidSpecError, match="no picture"):
            detect_black(clip)
