"""Integration tests: countdown leader and mono tracks written by the real FFmpeg."""

from __future__ import annotations

from pathlib import Path

import pytest

from vidfix import generate, probe
from vidfix.core.ffmpeg import FFmpegRunner
from vidfix.core.generate import drawtext_available

pytestmark = pytest.mark.integration


def _peak_db(path: Path, track: int, start: float, length: float) -> float:
    window = ["-ss", str(start), "-t", str(length), "-i", str(path), "-map", f"0:a:{track}"]
    result = FFmpegRunner().run([*window, "-af", "volumedetect", "-f", "null", "-"], check=False)
    return float(result.stderr.split("max_volume: ")[1].split(" dB")[0])


def _decodes(path: Path) -> bool:
    result = FFmpegRunner().run(["-v", "error", "-i", str(path), "-f", "null", "-"], check=False)
    return result.returncode == 0 and not result.stderr.strip()


@pytest.mark.skipif(not drawtext_available(), reason="needs FFmpeg drawtext")
def test_eight_mono_tracks_with_countdown(tmp_path: Path) -> None:
    out = generate(
        tmp_path / "leader.mxf",
        fps="25",
        duration="7s",
        res="1920x1080",
        codec="xdcam",
        interlaced=True,
        countdown=5,
        mono_tracks=8,
        tone_level=-20,
    )
    info = probe(out)
    assert info.audio_track_count == 8
    assert info.audio is not None
    assert info.audio.channels == 1
    assert _decodes(out)
    for track in (0, 7):
        assert _peak_db(out, track, 3.0, 0.04) == pytest.approx(-20, abs=0.5)
        assert _peak_db(out, track, 3.5, 1.4) < -80
        assert _peak_db(out, track, 5.5, 1.0) == pytest.approx(-20, abs=0.5)


def test_countdown_on_audio_only(tmp_path: Path) -> None:
    out = generate(tmp_path / "leader.wav", duration="6s", layout="5.1", countdown=4)
    audio = probe(out).audio
    assert audio is not None
    assert audio.channels == 6
    assert _peak_db(out, 0, 2.0, 0.04) == pytest.approx(-18, abs=0.5)
    assert _peak_db(out, 0, 2.1, 1.8) < -80
    assert _peak_db(out, 0, 4.5, 1.0) == pytest.approx(-18, abs=0.5)


@pytest.mark.parametrize("layout", ["mono", "stereo"])
@pytest.mark.parametrize("level", [-18.0, -3.0, -0.5])
def test_wav_tone_probes_as_wav(tmp_path: Path, layout: str, level: float) -> None:
    out = generate(tmp_path / "tone.wav", duration="2s", layout=layout, tone_level=level)
    info = probe(out)
    assert info.audio is not None
    assert info.audio.sample_rate == 48000
    assert info.audio.channels == {"mono": 1, "stereo": 2}[layout]
    assert _decodes(out)


@pytest.mark.parametrize(
    ("name", "options"),
    [
        ("tone.mpg", {"layout": "stereo"}),
        ("tracks.mpeg", {"mono_tracks": 8}),
        ("silent.mpg", {"audio": "silence", "res": "1920x1080"}),
    ],
)
def test_long_mpg_audio_decodes_clean(
    tmp_path: Path, name: str, options: dict[str, object]
) -> None:
    out = generate(tmp_path / name, fps="29.97", duration="10s", **options)  # type: ignore[arg-type]
    assert _decodes(out)
