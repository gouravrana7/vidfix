"""Unit tests for the countdown leader and mono tracks inside generate (no FFmpeg run)."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import pytest

import vidfix.core.generate as gen
from vidfix.core.countdown import countdown_audio_filter, countdown_video_filter
from vidfix.core.duration import Resolution
from vidfix.core.generate import SAMPLE_RATE, build_generate_args, tone_source
from vidfix.exceptions import InvalidSpecError

FPS25 = Fraction(25)
RES = Resolution(1280, 720)


def _args(output: str = "out.mp4", duration: float = 12.0, **kwargs: object) -> list[str]:
    return build_generate_args(output, FPS25, duration, RES, **kwargs)  # type: ignore[arg-type]


def _after(args: list[str], flag: str) -> str:
    return args[args.index(flag) + 1]


class TestCountdown:
    def test_video_filter_first_and_audio_filter(self) -> None:
        args = _args(countdown=10, timecode=True, font="/f.ttf")
        vf = _after(args, "-vf")
        assert vf.startswith(countdown_video_filter(10, "/f.ttf") + ",drawtext=")
        assert _after(args, "-af") == countdown_audio_filter(10, SAMPLE_RATE)

    def test_pan_layout_comes_before_countdown(self) -> None:
        args = _args(countdown=5, layout="left")
        assert _after(args, "-af") == f"pan=stereo|FL=c0,{countdown_audio_filter(5)}"
        assert args.count("-af") == 1

    def test_audio_none_has_video_only(self) -> None:
        args = _args(countdown=5, audio="none")
        assert "-af" not in args
        assert "-an" in args
        assert _after(args, "-vf").startswith("drawbox=")

    def test_audio_only_gets_pips_only(self) -> None:
        args = _args("out.wav", countdown=5, layout="5.1")
        assert "-vf" not in args
        assert _after(args, "-af") == countdown_audio_filter(5)
        assert _after(args, "-ac") == "6"

    def test_picture_refused(self) -> None:
        with pytest.raises(InvalidSpecError, match="not a picture"):
            _args("out.png", countdown=5)

    def test_slate_refused(self) -> None:
        with pytest.raises(InvalidSpecError, match="Pick a slate or a countdown, not both"):
            _args(countdown=5, slate_vf="drawbox")

    def test_too_short_clip_refused(self) -> None:
        with pytest.raises(InvalidSpecError, match="longer clip"):
            _args(duration=10.0, countdown=10)

    def test_out_of_range_refused(self) -> None:
        with pytest.raises(InvalidSpecError, match="3 to 30"):
            _args(countdown=2)


class TestTracks:
    def test_eight_mono_tracks_in_mxf(self) -> None:
        args = _args("out.mxf", mono_tracks=8, tone_level=-20.0)
        source = tone_source(12.0, -20.0, "mono")
        assert args.count(source) == 8
        maps = [args[i + 1] for i, a in enumerate(args) if a == "-map"]
        assert maps == ["0:v", *(f"{k}:a" for k in range(1, 9))]
        assert "-ac" not in args

    def test_silence_tracks(self) -> None:
        args = _args("out.mov", mono_tracks=4, audio="silence")
        assert args.count(f"anullsrc=r={SAMPLE_RATE}:cl=mono") == 4

    def test_audio_only_starts_at_input_zero(self) -> None:
        args = _args("out.m4a", mono_tracks=2)
        assert "-vf" not in args
        maps = [args[i + 1] for i, a in enumerate(args) if a == "-map"]
        assert maps == ["0:a", "1:a"]

    def test_countdown_applies_to_every_track(self) -> None:
        args = _args("out.mov", mono_tracks=4, countdown=5)
        assert _after(args, "-af") == countdown_audio_filter(5)

    def test_layout_refused(self) -> None:
        with pytest.raises(InvalidSpecError, match="drop --audio-layout"):
            _args(mono_tracks=2, layout="stereo")

    @pytest.mark.parametrize(("output", "audio"), [("out.mp4", "none"), ("out.png", "tone")])
    def test_needs_sound(self, output: str, audio: str) -> None:
        with pytest.raises(InvalidSpecError, match="need sound"):
            _args(output, mono_tracks=2, audio=audio)

    def test_container_limit(self) -> None:
        with pytest.raises(InvalidSpecError, match="at most 1"):
            _args("out.flv", mono_tracks=2)


class TestGenerateWiring:
    @pytest.mark.parametrize(("name", "drawtext"), [("clip.mp4", True), ("clip.wav", False)])
    def test_countdown_runner_and_args(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str, drawtext: bool
    ) -> None:
        seen: list[list[str]] = []
        swapped: list[bool] = []

        class Fake:
            def run(self, args: list[str], on_progress: object = None) -> None:
                seen.append(args)
                Path(args[-1]).touch()

        def fake_drawtext(runner: object) -> object:
            swapped.append(True)
            return runner

        monkeypatch.setattr(gen, "drawtext_runner", fake_drawtext)
        gen.generate(
            tmp_path / name,
            duration="12s",
            countdown=10,
            mono_tracks=2 if drawtext else None,
            runner=Fake(),  # type: ignore[arg-type]
        )
        assert swapped == ([True] if drawtext else [])
        assert ("-vf" in seen[0]) is drawtext
        assert _after(seen[0], "-af") == countdown_audio_filter(10)

    def test_pips_follow_tone_level(self) -> None:
        args = _args("clip.mp4", audio="tone", tone_level=-20.0, countdown=10)
        assert _after(args, "-af") == countdown_audio_filter(10, SAMPLE_RATE, -20.0)

    @pytest.mark.parametrize(("name", "drawtext"), [("clip.mp4", True), ("clip.wav", False)])
    def test_slate_asks_drawtext_only_for_video(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str, drawtext: bool
    ) -> None:
        swapped: list[bool] = []

        class Fake:
            def run(self, args: list[str], on_progress: object = None) -> None:
                Path(args[-1]).touch()

        def fake_drawtext(runner: object) -> object:
            swapped.append(True)
            return runner

        monkeypatch.setattr(gen, "drawtext_runner", fake_drawtext)
        out = tmp_path / name
        if drawtext:
            gen.generate(out, duration="3s", slate=True, runner=Fake())  # type: ignore[arg-type]
        else:
            with pytest.raises(InvalidSpecError, match="slate needs a moving video"):
                gen.generate(out, duration="3s", slate=True, runner=Fake())  # type: ignore[arg-type]
        assert swapped == ([True] if drawtext else [])


class TestAudioOnlyCodec:
    def test_wav_is_24_bit(self) -> None:
        args = _args("tone.wav")
        assert _after(args, "-c:a") == "pcm_s24le"

    @pytest.mark.parametrize("output", ["tone.mp3", "tone.flac", "tone.m4a", "tone.ogg"])
    def test_other_audio_keeps_defaults(self, output: str) -> None:
        assert "-c:a" not in _args(output)
