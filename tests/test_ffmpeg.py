"""Unit tests for FFmpeg runner plumbing (no real FFmpeg invocation)."""

from __future__ import annotations

import shutil
from fractions import Fraction
from pathlib import Path

import pytest

from vidfix.core.ffmpeg import (
    BASE_FLAGS,
    CODEC_PROBE_NAMES,
    FFmpegRunner,
    ProgressEvent,
    audio_codec_args,
    default_codec_for,
    find_ffprobe,
    interlaced_args,
    parse_progress_line,
    progress_events,
    video_codec_args,
    xdcam_gop,
)
from vidfix.exceptions import ConversionError, InvalidSpecError, stderr_tail


class TestVideoCodecArgs:
    def test_prores_rejected_in_mp4(self) -> None:
        with pytest.raises(InvalidSpecError, match="can't hold prores"):
            video_codec_args("prores", "out.mp4")

    def test_prores_allowed_in_mov(self) -> None:
        assert "prores_ks" in video_codec_args("prores", "out.mov")

    def test_output_optional(self) -> None:
        assert "libx264" in video_codec_args("h264")

    def test_new_codecs_have_args(self) -> None:
        assert "mpeg2video" in video_codec_args("mpeg2")
        assert "libtheora" in video_codec_args("theora")

    def test_gif_output_redirects_to_format(self) -> None:
        with pytest.raises(InvalidSpecError, match="vidfix format"):
            video_codec_args("h264", "out.gif")


class TestDefaultCodecFor:
    @pytest.mark.parametrize(
        ("output", "codec"),
        [
            ("out.mp4", "h264"),
            ("out.mov", "h264"),
            ("out.webm", "vp9"),
            ("out.ogv", "theora"),
            ("out.mpg", "mpeg2"),
            ("out.mpeg", "mpeg2"),
            ("out.mxf", "mpeg2"),
            ("out.UNKNOWN", "h264"),
        ],
    )
    def test_container_picks_codec(self, output: str, codec: str) -> None:
        assert default_codec_for(output) == codec


class TestAudioCodecArgs:
    @pytest.mark.parametrize(
        ("output", "encoder"),
        [
            ("out.mp4", "aac"),
            ("out.webm", "libopus"),
            ("out.ogv", "libvorbis"),
            ("out.mpg", "mp2"),
            ("out.mxf", "pcm_s24le"),
        ],
    )
    def test_container_picks_audio(self, output: str, encoder: str) -> None:
        assert encoder in audio_codec_args(output)

    def test_mxf_forces_48k(self) -> None:
        args = audio_codec_args("out.mxf")
        assert args[args.index("-ar") + 1] == "48000"


class TestBroadcastVideoArgs:
    def test_xdcam_hd422_profile(self) -> None:
        args = video_codec_args("xdcam", "out.mxf")
        pairs = dict(zip(args[::2], args[1::2], strict=True))
        assert pairs["-c:v"] == "mpeg2video"
        assert pairs["-pix_fmt"] == "yuv422p"
        assert (pairs["-profile:v"], pairs["-level:v"]) == ("0", "2")
        assert pairs["-b:v"] == pairs["-minrate"] == pairs["-maxrate"] == "50M"
        assert (pairs["-g"], pairs["-bf"], pairs["-flags"]) == ("12", "2", "+cgop")

    @pytest.mark.parametrize(
        ("fps", "gop"),
        [
            (Fraction(25), "12"),
            (Fraction(50), "12"),
            (Fraction(30000, 1001), "15"),
            (Fraction(60000, 1001), "15"),
            (Fraction(24000, 1001), "15"),
        ],
    )
    def test_xdcam_gop_follows_rate(self, fps: Fraction, gop: str) -> None:
        base = video_codec_args("xdcam", "out.mxf")
        args = xdcam_gop(base, fps)
        assert args[args.index("-g") + 1] == gop
        assert base[base.index("-g") + 1] == "12"

    def test_xdcam_probe_name(self) -> None:
        assert CODEC_PROBE_NAMES["xdcam"] == "mpeg2video"

    def test_interlaced_joins_existing_flags(self) -> None:
        args = interlaced_args(video_codec_args("xdcam", "out.mxf"))
        assert args[args.index("-flags") + 1] == "+cgop+ildct+ilme"
        assert args.count("-flags") == 1

    def test_interlaced_adds_flags(self) -> None:
        base = video_codec_args("h264", "out.mp4")
        args = interlaced_args(base)
        assert args[-2:] == ["-flags", "+ildct+ilme"]
        assert "-flags" not in base


class TestParseProgressLine:
    def test_key_value(self) -> None:
        assert parse_progress_line("frame=42\n") == ("frame", "42")

    def test_blank_and_garbage(self) -> None:
        assert parse_progress_line("") is None
        assert parse_progress_line("no equals here") is None


class TestProgressEvents:
    def test_block_yields_event(self) -> None:
        lines = [
            "frame=120",
            "out_time_us=4000000",
            "speed=2.5x",
            "progress=continue",
            "frame=240",
            "out_time_us=8000000",
            "speed=3.0x",
            "progress=end",
        ]
        events = list(progress_events(lines))
        assert events == [
            ProgressEvent(seconds=4.0, frame=120, speed=2.5, done=False),
            ProgressEvent(seconds=8.0, frame=240, speed=3.0, done=True),
        ]

    def test_negative_out_time_clamped(self) -> None:
        events = list(progress_events(["out_time_us=-100", "progress=continue"]))
        assert events[0].seconds == 0.0

    def test_bad_speed_ignored(self) -> None:
        events = list(progress_events(["speed=N/Ax", "progress=end"]))
        assert events[0].speed is None


class TestBuildCommand:
    def test_base_flags_prepended(self) -> None:
        runner = FFmpegRunner(ffmpeg_path="/fake/ffmpeg")
        command = runner.build_command(["-i", "in.mp4", "out.mp4"])
        assert command[0] == "/fake/ffmpeg"
        assert tuple(command[1 : 1 + len(BASE_FLAGS)]) == BASE_FLAGS
        assert command[-3:] == ["-i", "in.mp4", "out.mp4"]

    def test_progress_flags(self) -> None:
        runner = FFmpegRunner(ffmpeg_path="/fake/ffmpeg")
        command = runner.build_command(["out.mp4"], with_progress=True)
        assert "-progress" in command
        assert command[command.index("-progress") + 1] == "pipe:1"


class TestStderrTail:
    def test_keeps_last_lines(self) -> None:
        stderr = "\n".join(f"line {i}" for i in range(40))
        tail = stderr_tail(stderr, max_lines=5)
        assert tail.splitlines() == [f"line {i}" for i in range(35, 40)]

    def test_skips_blank_lines(self) -> None:
        assert stderr_tail("a\n\n\nb\n", max_lines=5) == "a\nb"


class TestConversionError:
    def test_includes_stderr_tail(self) -> None:
        err = ConversionError("boom", stderr="x\nencoder failed\n", returncode=1)
        assert "encoder failed" in str(err)
        assert err.returncode == 1

    def test_no_stderr(self) -> None:
        assert str(ConversionError("boom")) == "boom"


class TestRunnerDiscovery:
    def test_explicit_paths_used(self) -> None:
        runner = FFmpegRunner(ffmpeg_path="/a/ffmpeg", ffprobe_path="/a/ffprobe")
        assert runner.ffmpeg_path == "/a/ffmpeg"
        assert runner.ffprobe_path == "/a/ffprobe"

    @pytest.mark.parametrize("suffix", ["", ".exe"])
    def test_ffprobe_next_to_ffmpeg_wins(self, tmp_path: Path, suffix: str) -> None:
        ffmpeg = tmp_path / f"ffmpeg{suffix}"
        ffprobe = tmp_path / f"ffprobe{suffix}"
        ffmpeg.touch()
        ffprobe.touch()
        assert find_ffprobe(str(ffmpeg)) == str(ffprobe)
        assert FFmpegRunner(ffmpeg_path=str(ffmpeg)).ffprobe_path == str(ffprobe)

    def test_ffprobe_falls_back_to_path(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
        assert find_ffprobe(str(tmp_path / "ffmpeg")) == "/usr/bin/ffprobe"
        assert find_ffprobe() == "/usr/bin/ffprobe"

    @pytest.mark.parametrize(
        ("ffmpeg_name", "ffprobe_name"),
        [("ffmpeg-macos-aarch64-v9.0", "ffprobe"), ("ffmpeg-win-x86_64-v7.1.EXE", "ffprobe.exe")],
    )
    def test_ffprobe_beside_versioned_ffmpeg(
        self, tmp_path: Path, ffmpeg_name: str, ffprobe_name: str
    ) -> None:
        (tmp_path / ffmpeg_name).touch()
        (tmp_path / ffprobe_name).touch()
        assert find_ffprobe(str(tmp_path / ffmpeg_name)) == str(tmp_path / ffprobe_name)

    def test_run_missing_binary_raises(self) -> None:
        runner = FFmpegRunner(ffmpeg_path="/definitely/not/here/ffmpeg")
        with pytest.raises(Exception) as excinfo:
            runner.run(["-i", "in.mp4", "out.mp4"])
        assert "ffmpeg" in str(excinfo.value).lower()


class TestFindFfmpegFallback:
    def test_imageio_failure_falls_back_to_path(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import imageio_ffmpeg

        import vidfix.core.ffmpeg as fm

        monkeypatch.setattr(
            imageio_ffmpeg, "get_ffmpeg_exe", lambda: (_ for _ in ()).throw(RuntimeError("boom"))
        )
        monkeypatch.setattr(fm.shutil, "which", lambda _: "/usr/local/bin/ffmpeg")
        assert fm.find_ffmpeg() == "/usr/local/bin/ffmpeg"

    def test_nothing_found_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import imageio_ffmpeg

        import vidfix.core.ffmpeg as fm
        from vidfix.exceptions import FFmpegNotFoundError

        monkeypatch.setattr(
            imageio_ffmpeg, "get_ffmpeg_exe", lambda: (_ for _ in ()).throw(RuntimeError("boom"))
        )
        monkeypatch.setattr(fm.shutil, "which", lambda _: None)
        with pytest.raises(FFmpegNotFoundError):
            fm.find_ffmpeg()


class TestProgressEventsSkipsUnparseable:
    def test_junk_lines_ignored(self) -> None:
        events = list(progress_events(["garbage", "out_time_us=1000000", "progress=end"]))
        assert events[-1].done is True


class TestRunFailure:
    def test_nonzero_exit_raises_conversion_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import subprocess

        import vidfix.core.ffmpeg as fm

        def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(cmd, returncode=3, stdout="", stderr="boom")

        monkeypatch.setattr(fm.subprocess, "run", fake_run)
        runner = FFmpegRunner(ffmpeg_path="/fake/ffmpeg")
        with pytest.raises(ConversionError) as excinfo:
            runner.run(["-i", "nope"])
        assert "boom" in (excinfo.value.stderr or "")


class TestFfprobeBesideFfmpegMatrix:
    @pytest.mark.parametrize("beside", [True, False])
    @pytest.mark.parametrize(
        ("ffmpeg_name", "ffprobe_name"),
        [
            ("ffmpeg", "ffprobe"),
            ("ffmpeg.exe", "ffprobe.exe"),
            ("ffmpeg.EXE", "ffprobe.exe"),
            ("ffmpeg-macos-aarch64-v9.0", "ffprobe"),
            ("ffmpeg-linux-x86_64-v7.0.2", "ffprobe"),
            ("ffmpeg-win-x86_64-v7.1.exe", "ffprobe.exe"),
        ],
    )
    def test_names(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        ffmpeg_name: str,
        ffprobe_name: str,
        beside: bool,
    ) -> None:
        monkeypatch.setattr(shutil, "which", lambda name: None)
        (tmp_path / ffmpeg_name).touch()
        if beside:
            (tmp_path / ffprobe_name).touch()
        found = find_ffprobe(str(tmp_path / ffmpeg_name))
        assert found == (str(tmp_path / ffprobe_name) if beside else None)


class TestAacBitratePerChannel:
    @pytest.mark.parametrize(
        ("channels", "kbps"), [(None, "128k"), (1, "128k"), (2, "128k"), (6, "768k"), (8, "1024k")]
    )
    def test_aac_scales(self, channels: int | None, kbps: str) -> None:
        assert audio_codec_args("o.mp4", channels) == ["-c:a", "aac", "-b:a", kbps]

    @pytest.mark.parametrize("output", ["o.webm", "o.ogv", "o.mpg", "o.mxf"])
    def test_other_codecs_unchanged(self, output: str) -> None:
        assert audio_codec_args(output, 6) == audio_codec_args(output)
