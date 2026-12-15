"""Countdown leader builders, plus real FFmpeg runs of the leader."""

from __future__ import annotations

import array
import re
import subprocess
from pathlib import Path

import pytest

from vidfix.core.countdown import (
    COUNTDOWN_RANGE,
    check_countdown,
    countdown_audio_filter,
    countdown_video_filter,
)
from vidfix.core.ffmpeg import FFmpegRunner
from vidfix.core.generate import drawtext_available, drawtext_runner, find_font, tone_source
from vidfix.exceptions import InvalidSpecError

SECONDS = list(range(COUNTDOWN_RANGE[0], COUNTDOWN_RANGE[1] + 1))


class TestCheckCountdown:
    @pytest.mark.parametrize("seconds", SECONDS)
    def test_accepts_range(self, seconds: int) -> None:
        check_countdown(seconds, seconds + 0.1)

    @pytest.mark.parametrize("seconds", [-1, 0, 1, 2, 31, 60])
    def test_rejects_out_of_range(self, seconds: int) -> None:
        with pytest.raises(InvalidSpecError, match="from 3 to 30"):
            check_countdown(seconds, 100)

    @pytest.mark.parametrize("seconds", [True, 10.0, "10"])
    def test_rejects_non_int(self, seconds: object) -> None:
        with pytest.raises(InvalidSpecError, match="whole number"):
            check_countdown(seconds, 100)  # type: ignore[arg-type]

    @pytest.mark.parametrize(("seconds", "duration"), [(10, 10), (10, 9.5), (3, 0), (30, 30)])
    def test_needs_program_after(self, seconds: int, duration: float) -> None:
        with pytest.raises(InvalidSpecError, match="longer clip"):
            check_countdown(seconds, duration)


class TestVideoFilter:
    @pytest.mark.parametrize("seconds", SECONDS)
    def test_numbers_and_windows(self, seconds: int) -> None:
        vf = countdown_video_filter(seconds, None)
        assert vf.startswith(
            f"drawbox=x=0:y=0:w=iw:h=ih:color=black:t=fill:enable='lt(t,{seconds})',"
        )
        shown = re.findall(r"text='(\d+)'.*?enable='gte\(t,([\d.]+)\)\*lt\(t,([\d.]+)\)'", vf)
        expected = [(str(seconds - k), str(k), str(k + 1)) for k in range(seconds - 2)]
        expected.append(("2", str(seconds - 2), f"{seconds - 2 + 0.04:g}"))
        assert shown == expected
        assert "between(" not in vf
        assert vf.count("expansion=none") == seconds - 1
        assert "fontfile" not in vf

    def test_three_seconds_is_3_then_pop(self) -> None:
        vf = countdown_video_filter(3, None)
        assert "text='3'" in vf and "text='2'" in vf and "text='1'" not in vf
        assert "enable='gte(t,1)*lt(t,1.04)'" in vf

    def test_font_is_escaped(self) -> None:
        vf = countdown_video_filter(5, "C:\\Windows\\Fonts\\arial.ttf")
        assert vf.count("fontfile='C\\:/Windows/Fonts/arial.ttf':") == 4

    @pytest.mark.parametrize("seconds", [2, 31])
    def test_rejects_out_of_range(self, seconds: int) -> None:
        with pytest.raises(InvalidSpecError):
            countdown_video_filter(seconds, None)


class TestAudioFilter:
    def test_default_ten(self) -> None:
        assert countdown_audio_filter(10) == (
            "aeval=exprs='if(lt(n,480000),0.125893*sin(2*PI*1000*t)"
            "*lt(mod(n,48000),1920)*lt(n,432000),val(ch))':c=same"
        )

    @pytest.mark.parametrize(("level", "amplitude"), [(-20.0, "0.100000"), (0.0, "1.000000")])
    def test_level_follows_tone(self, level: float, amplitude: str) -> None:
        assert f"{amplitude}*sin(2*PI*1000*t)" in countdown_audio_filter(10, 48000, level)

    @pytest.mark.parametrize("seconds", SECONDS)
    @pytest.mark.parametrize("rate", [44100, 48000, 96000])
    def test_gates_by_sample(self, seconds: int, rate: int) -> None:
        af = countdown_audio_filter(seconds, rate)
        assert f"lt(n,{seconds * rate})" in af
        assert f"lt(mod(n,{rate}),{rate * 40 // 1000})" in af
        assert f"lt(n,{(seconds - 1) * rate})" in af
        assert af.endswith(",val(ch))':c=same")

    @pytest.mark.parametrize("seconds", [0, 2, 31])
    def test_rejects_out_of_range(self, seconds: int) -> None:
        with pytest.raises(InvalidSpecError):
            countdown_audio_filter(seconds)


def _yavg(ff: str, path: Path, at: float) -> float:
    out = subprocess.run(
        [ff, "-ss", str(at), "-i", str(path), "-frames:v", "1", "-vf", "signalstats,"
         "metadata=print:key=lavfi.signalstats.YAVG", "-f", "null", "-"],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return float(re.findall(r"YAVG=([\d.]+)", out.stderr)[0])


def _loud_starts(ff: str, path: Path) -> list[float]:
    pcm = subprocess.run(
        [ff, "-v", "error", "-i", str(path), "-ac", "1", "-ar", "48000", "-f", "s16le", "-"],
        capture_output=True,
        check=True,
    ).stdout
    samples = array.array("h")
    samples.frombytes(pcm)
    win = 480
    loud = [
        i
        for i in range(len(samples) // win)
        if max(map(abs, samples[i * win : (i + 1) * win])) > 1000
    ]
    return [i / 100 for n, i in enumerate(loud) if n == 0 or i - loud[n - 1] > 1]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("seconds", "fps", "layout"), [(10, "25", "stereo"), (3, "30000/1001", "5.1")]
)
def test_real_leader(tmp_path: Path, seconds: int, fps: str, layout: str) -> None:
    if not drawtext_available():
        pytest.skip("No FFmpeg with drawtext on this machine.")
    ff = drawtext_runner(FFmpegRunner()).ffmpeg_path
    total = seconds + 2
    out = tmp_path / "leader.mp4"
    subprocess.run(
        [ff, "-v", "error", "-y",
         "-f", "lavfi", "-i", f"smptebars=size=1920x1080:rate={fps}:duration={total}",
         "-f", "lavfi", "-i", tone_source(total, layout=layout),
         "-vf", countdown_video_filter(seconds, find_font()),
         "-af", countdown_audio_filter(seconds),
         "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac",
         "-shortest", str(out)],
        check=True,
    )  # fmt: skip
    decode = subprocess.run(
        [ff, "-v", "error", "-i", str(out), "-f", "null", "-"], capture_output=True, text=True
    )
    assert decode.stderr == ""
    assert 16.5 < _yavg(ff, out, 0.5) < 25
    assert _yavg(ff, out, seconds - 0.5) < 16.5
    assert _yavg(ff, out, total - 0.5) > 60
    assert _loud_starts(ff, out) == [*range(seconds - 1), seconds]
