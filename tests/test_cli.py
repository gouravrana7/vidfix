"""CLI-level tests: every command runs via CliRunner with the FFmpeg layer mocked."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from vidfix import cli
from vidfix.core.convert import ConvertPlan
from vidfix.core.matrix import MatrixJob, MatrixResult
from vidfix.core.probe import AudioInfo, MediaInfo
from vidfix.core.verify import PropertyCheck, VerifyResult
from vidfix.exceptions import ConversionError

runner = CliRunner()

INFO = MediaInfo(
    path="in.mp4",
    container="mp4",
    duration=1.0,
    width=160,
    height=120,
    fps="30",
    video_codec="h264",
    audio=AudioInfo(codec="aac", sample_rate=44100, channels=2),
)


class Recorder:
    """Stand-in for a core function; records the call and returns a canned result."""

    def __init__(self, result: Any = None) -> None:
        self.args: tuple[Any, ...] = ()
        self.kwargs: dict[str, Any] = {}
        self.result = result

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.args, self.kwargs = args, kwargs
        return self.result


def combined_output(result: Any) -> str:
    """stdout + stderr regardless of click version's capture split."""
    try:
        return str(result.output) + str(result.stderr)
    except ValueError:
        return str(result.output)


@pytest.fixture()
def fake_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli.probe_mod, "probe", lambda _: INFO)


class TestGenerateCli:
    def test_defaults(self, monkeypatch: pytest.MonkeyPatch) -> None:
        rec = Recorder()
        monkeypatch.setattr(cli.generate_mod, "generate", rec)
        result = runner.invoke(cli.app, ["generate", "-o", "out.mp4"])
        assert result.exit_code == 0
        assert "wrote out.mp4" in result.output
        assert rec.kwargs["fps"] == "30"
        assert rec.kwargs["drop_frame"] is None

    @pytest.mark.parametrize(
        ("preset", "fps", "drop_frame"),
        [
            ("df30", "30000/1001", True),
            ("ndf30", "30000/1001", False),
            ("pal25", "25", False),
            ("ndf25", "25", False),
            ("film23976", "24000/1001", False),
        ],
    )
    def test_preset_sets_fps_and_drop_frame(
        self, monkeypatch: pytest.MonkeyPatch, preset: str, fps: str, drop_frame: bool
    ) -> None:
        rec = Recorder()
        monkeypatch.setattr(cli.generate_mod, "generate", rec)
        result = runner.invoke(cli.app, ["generate", "-o", "o.mp4", "--preset", preset])
        assert result.exit_code == 0
        assert rec.kwargs["fps"] == fps
        assert rec.kwargs["drop_frame"] is drop_frame

    @pytest.mark.parametrize(
        ("preset", "fps", "expected_fps"),
        [
            ("df30", "30", "30"),
            ("df30", "29.97", "29.97"),
            ("ndf30", "25", "25"),
            ("pal25", "30", "30"),
            (None, "29.97", "29.97"),
        ],
    )
    def test_explicit_fps_drops_preset_timecode_hint(
        self,
        monkeypatch: pytest.MonkeyPatch,
        preset: str | None,
        fps: str,
        expected_fps: str,
    ) -> None:
        """Explicit --fps wins; timecode counting then follows the real rate (no error)."""
        rec = Recorder()
        monkeypatch.setattr(cli.generate_mod, "generate", rec)
        args = ["generate", "-o", "o.mp4", "--fps", fps, "--timecode"]
        if preset:
            args += ["--preset", preset]
        result = runner.invoke(cli.app, args)
        assert result.exit_code == 0
        assert rec.kwargs["fps"] == expected_fps
        assert rec.kwargs["drop_frame"] is None

    def test_error_exits_2(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def boom(*args: Any, **kwargs: Any) -> None:
            raise ConversionError("ffmpeg exploded")

        monkeypatch.setattr(cli.generate_mod, "generate", boom)
        result = runner.invoke(cli.app, ["generate", "-o", "o.mp4"])
        assert result.exit_code == 1
        assert "ffmpeg exploded" in combined_output(result)

    def test_all_options_reach_core(self, monkeypatch: pytest.MonkeyPatch) -> None:
        rec = Recorder()
        monkeypatch.setattr(cli.generate_mod, "generate", rec)
        result = runner.invoke(
            cli.app,
            ["generate", "-o", "o.mp4", "--pattern", "testsrc", "--codec", "h265",
             "--audio", "silence", "--audio-layout", "5.1", "--timecode", "--text", "Take 1"],
        )  # fmt: skip
        assert result.exit_code == 0
        assert rec.kwargs["pattern"] == "testsrc"
        assert rec.kwargs["codec"] == "h265"
        assert rec.kwargs["audio"] == "silence"
        assert rec.kwargs["layout"] == "5.1"
        assert rec.kwargs["timecode"] is True
        assert rec.kwargs["text"] == "Take 1"

    @pytest.mark.parametrize("output", ["tone.wav", "card.png"])
    def test_audio_only_and_picture_outputs(
        self, monkeypatch: pytest.MonkeyPatch, output: str
    ) -> None:
        rec = Recorder()
        monkeypatch.setattr(cli.generate_mod, "generate", rec)
        result = runner.invoke(cli.app, ["generate", "-o", output])
        assert result.exit_code == 0
        assert f"wrote {output}" in result.output
        assert rec.args[0] == Path(output)


class TestStartTimecodeCli:
    def test_generate_passes_start_tc(self, monkeypatch: pytest.MonkeyPatch) -> None:
        rec = Recorder()
        monkeypatch.setattr(cli.generate_mod, "generate", rec)
        args = ["generate", "-o", "o.mov", "--preset", "df30", "--start-tc", "01:00:00:00"]
        result = runner.invoke(cli.app, args)
        assert result.exit_code == 0
        assert rec.kwargs["start_tc"] == "01:00:00:00"
        assert rec.kwargs["drop_frame"] is None

    def test_generate_bad_start_tc_is_friendly(self, tmp_path: Path) -> None:
        out = tmp_path / "o.ts"
        result = runner.invoke(cli.app, ["generate", "-o", str(out), "--start-tc", "01:00:00:00"])
        assert result.exit_code == 1
        assert "start timecode" in combined_output(result)
        assert not out.exists()

    def test_convert_passes_start_tc(
        self, monkeypatch: pytest.MonkeyPatch, fake_probe: None
    ) -> None:
        rec = Recorder(ConvertPlan(args=[], stream_copy=False))
        monkeypatch.setattr(cli.convert_mod, "convert", rec)
        args = ["convert", "in.mp4", "-o", "out.mov", "--start-tc", "10:00:00:00"]
        result = runner.invoke(cli.app, args)
        assert result.exit_code == 0
        assert rec.kwargs["start_tc"] == "10:00:00:00"


class TestInterlacedCli:
    @pytest.mark.parametrize(
        ("extra", "expected"),
        [
            ([], False),
            (["--interlaced"], True),
            (["--preset", "broadcast-1080i"], True),
            (["--preset", "xdcam-1080i5994"], True),
            (["--preset", "pal25"], False),
            (["--preset", "broadcast-1080i", "--progressive"], False),
            (["--preset", "pal25", "--interlaced"], True),
        ],
    )
    def test_generate_interlaced_from_flag_or_preset(
        self, monkeypatch: pytest.MonkeyPatch, extra: list[str], expected: bool
    ) -> None:
        rec = Recorder()
        monkeypatch.setattr(cli.generate_mod, "generate", rec)
        result = runner.invoke(cli.app, ["generate", "-o", "o.mxf", *extra])
        assert result.exit_code == 0
        assert rec.kwargs["interlaced"] is expected

    def test_xdcam_preset_sets_codec_and_size(self, monkeypatch: pytest.MonkeyPatch) -> None:
        rec = Recorder()
        monkeypatch.setattr(cli.generate_mod, "generate", rec)
        runner.invoke(cli.app, ["generate", "-o", "o.mxf", "--preset", "xdcam-1080i50"])
        assert (rec.kwargs["codec"], rec.kwargs["res"], rec.kwargs["fps"]) == (
            "xdcam",
            "1920x1080",
            "25",
        )
        assert rec.kwargs["drop_frame"] is False

    def test_convert_interlaced(self, monkeypatch: pytest.MonkeyPatch, fake_probe: None) -> None:
        rec = Recorder(ConvertPlan(args=[], stream_copy=False))
        monkeypatch.setattr(cli.convert_mod, "convert", rec)
        args = ["convert", "in.mp4", "-o", "out.ts", "--interlaced"]
        assert runner.invoke(cli.app, args).exit_code == 0
        assert rec.kwargs["interlaced"] is True

    def test_convert_preset_interlaced(
        self, monkeypatch: pytest.MonkeyPatch, fake_probe: None
    ) -> None:
        rec = Recorder(ConvertPlan(args=[], stream_copy=False))
        monkeypatch.setattr(cli.convert_mod, "convert", rec)
        args = ["convert", "in.mp4", "-o", "out.mxf", "--preset", "xdcam-1080i50"]
        assert runner.invoke(cli.app, args).exit_code == 0
        assert rec.kwargs["interlaced"] is True
        assert rec.kwargs["codec"] == "xdcam"


class TestConvertCli:
    def test_stream_copy(self, monkeypatch: pytest.MonkeyPatch, fake_probe: None) -> None:
        rec = Recorder(ConvertPlan(args=[], stream_copy=True, warnings=["lossy trim"]))
        monkeypatch.setattr(cli.convert_mod, "convert", rec)
        result = runner.invoke(cli.app, ["convert", "in.mp4", "-o", "out.mp4", "--preset", "pal25"])
        assert result.exit_code == 0
        assert "stream copy" in result.output
        assert "lossy trim" in combined_output(result)
        assert rec.kwargs["fps"] == "25"

    def test_reencode(self, monkeypatch: pytest.MonkeyPatch, fake_probe: None) -> None:
        rec = Recorder(ConvertPlan(args=[], stream_copy=False))
        monkeypatch.setattr(cli.convert_mod, "convert", rec)
        result = runner.invoke(cli.app, ["convert", "in.mp4", "-o", "out.mp4", "--fps", "60"])
        assert result.exit_code == 0
        assert "re-encode" in result.output
        assert rec.kwargs["fps"] == "60"

    def test_all_options_reach_core(
        self, monkeypatch: pytest.MonkeyPatch, fake_probe: None
    ) -> None:
        rec = Recorder(ConvertPlan(args=[], stream_copy=False))
        monkeypatch.setattr(cli.convert_mod, "convert", rec)
        result = runner.invoke(
            cli.app,
            ["convert", "in.mp4", "-o", "out.mp4", "--fps", "60", "--duration", "10s",
             "--res", "720p", "--codec", "h265", "--smooth", "--extend-mode", "loop",
             "--stretch", "--audio-tone", "--audio-layout", "mono", "--precise"],
        )  # fmt: skip
        assert result.exit_code == 0
        assert rec.kwargs["duration"] == "10s"
        assert rec.kwargs["res"] == "720p"
        assert rec.kwargs["codec"] == "h265"
        assert rec.kwargs["smooth"] is True
        assert rec.kwargs["extend_mode"] == "loop"
        assert rec.kwargs["stretch"] is True
        assert rec.kwargs["audio"] == "tone"
        assert rec.kwargs["layout"] == "mono"
        assert rec.kwargs["precise"] is True

    def test_error_exits_2(self, monkeypatch: pytest.MonkeyPatch, fake_probe: None) -> None:
        def boom(*args: Any, **kwargs: Any) -> None:
            raise ConversionError("bad input")

        monkeypatch.setattr(cli.convert_mod, "convert", boom)
        result = runner.invoke(cli.app, ["convert", "in.mp4", "-o", "out.mp4"])
        assert result.exit_code == 1
        assert "bad input" in combined_output(result)


class TestCaptionCli:
    def test_passthrough(self, monkeypatch: pytest.MonkeyPatch, fake_probe: None) -> None:
        rec = Recorder()
        monkeypatch.setattr(cli.caption_mod, "caption", rec)
        result = runner.invoke(
            cli.app,
            ["caption", "in.mp4", "-o", "out.mp4", "--text", "Take 42",
             "--position", "top", "--start", "1", "--end", "3"],
        )  # fmt: skip
        assert result.exit_code == 0
        assert "wrote out.mp4" in result.output
        assert rec.args[2] == "Take 42"
        assert rec.kwargs["position"] == "top"
        assert rec.kwargs["start"] == 1.0
        assert rec.kwargs["end"] == 3.0


class TestCaptionErrorCli:
    def test_error_exits_2(self, monkeypatch: pytest.MonkeyPatch, fake_probe: None) -> None:
        def boom(*args: Any, **kwargs: Any) -> None:
            raise ConversionError("drawtext missing")

        monkeypatch.setattr(cli.caption_mod, "caption", boom)
        result = runner.invoke(cli.app, ["caption", "in.mp4", "-o", "out.mp4", "--text", "x"])
        assert result.exit_code == 1
        assert "drawtext missing" in combined_output(result)


class TestAttachCli:
    def test_passthrough(self, monkeypatch: pytest.MonkeyPatch, fake_probe: None) -> None:
        rec = Recorder()
        monkeypatch.setattr(cli.attach_mod, "attach", rec)
        result = runner.invoke(
            cli.app,
            ["attach", "in.mp4", "-o", "out.mkv",
             "--audio", "a.m4a", "--subs", "s.srt", "--burn"],
        )  # fmt: skip
        assert result.exit_code == 0
        assert "wrote out.mkv" in result.output
        assert [str(a) for a in rec.kwargs["audio"]] == ["a.m4a"]
        assert str(rec.kwargs["subs"]) == "s.srt"
        assert rec.kwargs["burn"] is True

    def test_multiple_audio_tracks(self, monkeypatch: pytest.MonkeyPatch, fake_probe: None) -> None:
        rec = Recorder()
        monkeypatch.setattr(cli.attach_mod, "attach", rec)
        result = runner.invoke(
            cli.app,
            ["attach", "in.mp4", "-o", "out.mkv", "--audio", "en.wav", "--audio", "hi.mp3"],
        )
        assert result.exit_code == 0
        assert [str(a) for a in rec.kwargs["audio"]] == ["en.wav", "hi.mp3"]

    def test_error_exits_2(self, monkeypatch: pytest.MonkeyPatch, fake_probe: None) -> None:
        def boom(*args: Any, **kwargs: Any) -> None:
            raise ConversionError("nothing to attach")

        monkeypatch.setattr(cli.attach_mod, "attach", boom)
        result = runner.invoke(cli.app, ["attach", "in.mp4", "-o", "out.mp4"])
        assert result.exit_code == 1
        assert "nothing to attach" in combined_output(result)


class TestFormatCli:
    def test_image_to_image(self, monkeypatch: pytest.MonkeyPatch) -> None:
        rec = Recorder()
        monkeypatch.setattr(cli.formats_mod, "to_format", rec)
        result = runner.invoke(cli.app, ["format", "photo.png", "-o", "photo.webp"])
        assert result.exit_code == 0
        assert "wrote photo.webp" in result.output

    def test_video_to_video(self, monkeypatch: pytest.MonkeyPatch, fake_probe: None) -> None:
        rec = Recorder()
        monkeypatch.setattr(cli.formats_mod, "to_format", rec)
        result = runner.invoke(cli.app, ["format", "clip.mov", "-o", "clip.mp4"])
        assert result.exit_code == 0
        assert "wrote clip.mp4" in result.output

    def test_error_exits_2(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def boom(*args: Any, **kwargs: Any) -> None:
            raise ConversionError("unsupported format")

        monkeypatch.setattr(cli.formats_mod, "to_format", boom)
        result = runner.invoke(cli.app, ["format", "photo.png", "-o", "photo.xyz"])
        assert result.exit_code == 1
        assert "unsupported format" in combined_output(result)


class TestVerifyCli:
    @staticmethod
    def _result(passed: bool) -> VerifyResult:
        check = PropertyCheck(name="fps", expected="25.000", actual="25.000", passed=passed)
        return VerifyResult(path="f.mp4", passed=passed, checks=[check])

    def test_pass_table(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(cli.verify_mod, "verify", Recorder(self._result(True)))
        result = runner.invoke(cli.app, ["verify", "f.mp4", "--fps", "25"])
        assert result.exit_code == 0
        assert "PASS" in result.output

    def test_fail_table_and_exit_code(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(cli.verify_mod, "verify", Recorder(self._result(False)))
        result = runner.invoke(cli.app, ["verify", "f.mp4", "--fps", "25"])
        assert result.exit_code == 1
        assert "FAIL" in result.output

    def test_json(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(cli.verify_mod, "verify", Recorder(self._result(True)))
        result = runner.invoke(cli.app, ["verify", "f.mp4", "--fps", "25", "--json"])
        assert result.exit_code == 0
        assert '"passed"' in result.output

    def test_error_exits_2(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def boom(*args: Any, **kwargs: Any) -> None:
            raise ConversionError("probe failed")

        monkeypatch.setattr(cli.verify_mod, "verify", boom)
        result = runner.invoke(cli.app, ["verify", "f.mp4", "--fps", "25"])
        assert result.exit_code == 2
        assert "probe failed" in combined_output(result)

    def test_audio_picture_and_timecode_specs_reach_core(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rec = Recorder(self._result(True))
        monkeypatch.setattr(cli.verify_mod, "verify", rec)
        args = ["verify", "f.mxf", "--channels", "2", "--sample-rate", "48000"]
        args += ["--audio-tracks", "4", "--pix-fmt", "yuv422p", "--start-tc", "01:00:00;00"]
        result = runner.invoke(cli.app, args)
        assert result.exit_code == 0
        assert rec.kwargs["channels"] == 2
        assert rec.kwargs["sample_rate"] == 48000
        assert rec.kwargs["audio_tracks"] == 4
        assert rec.kwargs["pix_fmt"] == "yuv422p"
        assert rec.kwargs["start_tc"] == "01:00:00;00"

    @pytest.mark.parametrize(
        "spec", [["--channels", "2"], ["--sample-rate", "48000"], ["--audio-tracks", "0"]]
    )
    def test_any_single_new_spec_is_enough(
        self, monkeypatch: pytest.MonkeyPatch, spec: list[str]
    ) -> None:
        monkeypatch.setattr(cli.verify_mod, "verify", Recorder(self._result(True)))
        assert runner.invoke(cli.app, ["verify", "f.mp4", *spec]).exit_code == 0

    def test_field_order_reaches_core(self, monkeypatch: pytest.MonkeyPatch) -> None:
        rec = Recorder(self._result(True))
        monkeypatch.setattr(cli.verify_mod, "verify", rec)
        assert runner.invoke(cli.app, ["verify", "f.mxf", "--field-order", "tff"]).exit_code == 0
        assert rec.kwargs["field_order"] == "tff"

    def test_zero_channels_rejected(self) -> None:
        assert runner.invoke(cli.app, ["verify", "f.mp4", "--channels", "0"]).exit_code == 2

    def test_nothing_to_verify(self) -> None:
        result = runner.invoke(cli.app, ["verify", "f.mp4"])
        assert result.exit_code == 2
        assert "Nothing to verify" in combined_output(result)


class TestInfoCli:
    @pytest.mark.parametrize(
        ("field_order", "shown"),
        [
            ("tff", "interlaced (top field first)"),
            ("bff", "interlaced (bottom field first)"),
            ("progressive", "progressive (whole frames)"),
        ],
    )
    def test_scan_row(self, monkeypatch: pytest.MonkeyPatch, field_order: str, shown: str) -> None:
        info = INFO.model_copy(update={"field_order": field_order})
        monkeypatch.setattr(cli.probe_mod, "probe", lambda _: info)
        assert shown in runner.invoke(cli.app, ["info", "in.mp4"]).output

    def test_start_timecode_row(self, monkeypatch: pytest.MonkeyPatch) -> None:
        info = INFO.model_copy(update={"timecode": "01:00:00;00"})
        monkeypatch.setattr(cli.probe_mod, "probe", lambda _: info)
        result = runner.invoke(cli.app, ["info", "in.mp4"])
        assert "start timecode" in result.output
        assert "01:00:00;00" in result.output

    def test_table(self, fake_probe: None) -> None:
        result = runner.invoke(cli.app, ["info", "in.mp4"])
        assert result.exit_code == 0
        for expected in ("type", "mp4 video", "1.00 seconds", "160x120", "h264"):
            assert expected in result.output
        assert "stereo (left+right)" in result.output
        assert "normal quality (44100 Hz)" in result.output
        assert "container" not in result.output
        assert "2ch" not in result.output
        assert "start timecode" not in result.output
        assert "scan" not in result.output

    def test_table_friendly_long_duration_and_layout(self, monkeypatch: pytest.MonkeyPatch) -> None:
        info = INFO.model_copy(
            update={
                "duration": 90.0,
                "width": 1280,
                "height": 720,
                "pix_fmt": "yuv420p",
                "audio": AudioInfo(codec="aac", sample_rate=48000, channels=6),
            }
        )
        monkeypatch.setattr(cli.probe_mod, "probe", lambda _: info)
        result = runner.invoke(cli.app, ["info", "in.mp4"])
        assert "1m 30s (90.00 seconds)" in result.output
        assert "720p (1280x720)" in result.output
        assert "standard (yuv420p)" in result.output
        assert "normal quality (48000 Hz)" in result.output
        assert "5.1 surround" in result.output

    def test_json(self, fake_probe: None) -> None:
        result = runner.invoke(cli.app, ["info", "in.mp4", "--json"])
        assert result.exit_code == 0
        assert '"container"' in result.output

    def test_error_exits_2(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def boom(*args: Any, **kwargs: Any) -> None:
            raise ConversionError("cannot read file")

        monkeypatch.setattr(cli.probe_mod, "probe", boom)
        result = runner.invoke(cli.app, ["info", "nope.mp4"])
        assert result.exit_code == 1
        assert "cannot read file" in combined_output(result)

    def test_audio_only_file_rows(self, monkeypatch: pytest.MonkeyPatch) -> None:
        info = INFO.model_copy(
            update={
                "video_codec": "none",
                "width": 0,
                "height": 0,
                "fps": "0",
                "audio": AudioInfo(codec="pcm_s16le", sample_rate=None, channels=None),
            }
        )
        monkeypatch.setattr(cli.probe_mod, "probe", lambda _: info)
        result = runner.invoke(cli.app, ["info", "tone.wav"])
        assert result.exit_code == 0
        assert "none" in result.output
        assert "?" in result.output

    def test_no_audio_track_row(self, monkeypatch: pytest.MonkeyPatch) -> None:
        info = INFO.model_copy(update={"audio": None, "bitrate": None})
        monkeypatch.setattr(cli.probe_mod, "probe", lambda _: info)
        result = runner.invoke(cli.app, ["info", "mute.mp4"])
        assert result.exit_code == 0
        assert "audio" in result.output and "none" in result.output

    def test_multiple_audio_tracks_row(self, monkeypatch: pytest.MonkeyPatch) -> None:
        info = INFO.model_copy(
            update={
                "audio_track_count": 2,
                "audio": AudioInfo(codec="aac", sample_rate=None, channels=None),
            }
        )
        monkeypatch.setattr(cli.probe_mod, "probe", lambda _: info)
        result = runner.invoke(cli.app, ["info", "multi.mkv"])
        assert result.exit_code == 0
        assert "2 tracks" in result.output

    def test_probe_alias_still_works(self, fake_probe: None) -> None:
        result = runner.invoke(cli.app, ["probe", "in.mp4"])
        assert result.exit_code == 0
        assert "mp4" in result.output

    def test_help_shows_new_names_hides_old(self) -> None:
        result = runner.invoke(cli.app, ["--help"])
        assert "info" in result.output and "variants" in result.output
        assert "probe" not in result.output and "matrix" not in result.output


class TestVariantsCli:
    @staticmethod
    def _results(all_ok: bool) -> list[MatrixResult]:
        ok_job = MatrixJob(fps="30", res="720p", output=Path("out/in_30fps_720p.mp4"))
        bad_job = MatrixJob(fps="60", res="720p", output=Path("out/in_60fps_720p.mp4"))
        results = [MatrixResult(job=ok_job, ok=True)]
        if not all_ok:
            results.append(MatrixResult(job=bad_job, ok=False, error="boom"))
        return results

    def test_all_ok(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(cli.matrix_mod, "run_matrix", Recorder(self._results(True)))
        result = runner.invoke(
            cli.app, ["variants", "in.mp4", "-o", "out", "--fps", "30", "--res", "720p"]
        )
        assert result.exit_code == 0
        assert "OK" in result.output

    def test_any_failure_exits_1(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(cli.matrix_mod, "run_matrix", Recorder(self._results(False)))
        result = runner.invoke(
            cli.app, ["variants", "in.mp4", "-o", "out", "--fps", "30,60", "--res", "720p"]
        )
        assert result.exit_code == 1
        assert "FAIL" in result.output
        assert "boom" in result.output

    def test_matrix_alias_still_works(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(cli.matrix_mod, "run_matrix", Recorder(self._results(True)))
        result = runner.invoke(
            cli.app, ["matrix", "in.mp4", "-o", "out", "--fps", "30", "--res", "720p"]
        )
        assert result.exit_code == 0


class TestVariantsErrorCli:
    def test_error_exits_2(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def boom(*args: Any, **kwargs: Any) -> None:
            raise ConversionError("plan failed")

        monkeypatch.setattr(cli.matrix_mod, "run_matrix", boom)
        result = runner.invoke(
            cli.app, ["variants", "in.mp4", "--fps", "30", "--res", "720p", "-o", "out"]
        )
        assert result.exit_code == 1
        assert "plan failed" in combined_output(result)


class TestPresetCli:
    def test_list_shows_broadcast_family(self) -> None:
        result = runner.invoke(cli.app, ["preset", "list"])
        assert result.exit_code == 0
        for name in ("pal25", "pal50", "ndf25", "ndf30", "ndf60", "film24", "film23976"):
            assert name in result.output
        assert "alias" in result.output

    def test_show_resolves_alias(self) -> None:
        result = runner.invoke(cli.app, ["preset", "show", "ndf25"])
        assert result.exit_code == 0
        assert "25" in result.output
        assert "ndf" in result.output

    def test_show_unknown(self) -> None:
        result = runner.invoke(cli.app, ["preset", "show", "nope"])
        assert result.exit_code == 1
        assert "Unknown preset" in combined_output(result)


class TestWizardDispatchCli:
    def test_no_args_runs_wizard_argv(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import vidfix.interactive

        monkeypatch.setattr(vidfix.interactive, "wizard", lambda: ["preset", "list"])
        result = runner.invoke(cli.app, [])
        assert result.exit_code == 0
        assert "df30" in result.output


class TestPresetListErrorCli:
    def test_error_exits_2(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def boom() -> None:
            raise ConversionError("bad user presets.yaml")

        monkeypatch.setattr(cli.presets_mod, "load_presets", boom)
        result = runner.invoke(cli.app, ["preset", "list"])
        assert result.exit_code == 1
        assert "bad user presets.yaml" in combined_output(result)


class TestInterlacedFlagMatrix:
    @pytest.mark.parametrize("preset", [None, "broadcast-1080i", "pal25"])
    @pytest.mark.parametrize("flag", [None, "--interlaced", "--progressive"])
    @pytest.mark.parametrize("command", ["generate", "convert"])
    def test_explicit_flag_beats_preset(
        self,
        monkeypatch: pytest.MonkeyPatch,
        fake_probe: None,
        command: str,
        flag: str | None,
        preset: str | None,
    ) -> None:
        if command == "generate":
            rec = Recorder()
            monkeypatch.setattr(cli.generate_mod, "generate", rec)
            args = ["generate", "-o", "o.mp4"]
        else:
            rec = Recorder(ConvertPlan(args=[], stream_copy=False))
            monkeypatch.setattr(cli.convert_mod, "convert", rec)
            args = ["convert", "in.mp4", "-o", "o.mp4"]
        args += [*(["--preset", preset] if preset else []), *([flag] if flag else [])]
        assert runner.invoke(cli.app, args).exit_code == 0
        follows_source = command == "convert" and flag is None and preset != "broadcast-1080i"
        expected = (
            None
            if follows_source
            else {"--interlaced": True, "--progressive": False}.get(
                flag or "", preset == "broadcast-1080i"
            )
        )
        assert rec.kwargs["interlaced"] is expected


class TestBroadcastQcCli:
    @staticmethod
    def _ok() -> VerifyResult:
        check = PropertyCheck(name="loudness", expected="-23", actual="-23", passed=True)
        return VerifyResult(path="f.mp4", passed=True, checks=[check])

    @pytest.mark.parametrize(
        ("args", "key", "value"),
        [(["--loudness", "-23"], "loudness", -23.0),
         (["--loudness", "-24", "--loudness-tolerance", "2"], "loudness_tolerance", 2.0),
         (["--color", "bt709"], "color", "bt709"),
         (["--range", "tv"], "color_range", "tv")],
    )  # fmt: skip
    def test_verify_specs_reach_core(
        self, monkeypatch: pytest.MonkeyPatch, args: list[str], key: str, value: object
    ) -> None:
        rec = Recorder(self._ok())
        monkeypatch.setattr(cli.verify_mod, "verify", rec)
        assert runner.invoke(cli.app, ["verify", "f.mp4", *args]).exit_code == 0
        assert rec.kwargs[key] == value

    def test_nothing_to_verify_names_new_specs(self) -> None:
        out = combined_output(runner.invoke(cli.app, ["verify", "f.mp4"]))
        assert "--loudness/--color/--range" in out

    @pytest.mark.parametrize(
        ("args", "tone_level", "slate"),
        [([], None, False), (["--tone-level", "-20"], -20.0, False), (["--slate"], None, True),
         (["--slate", "--tone-level", "-18"], -18.0, True)],
    )  # fmt: skip
    def test_generate_passes_tone_and_slate(
        self,
        monkeypatch: pytest.MonkeyPatch,
        args: list[str],
        tone_level: float | None,
        slate: bool,
    ) -> None:
        rec = Recorder()
        monkeypatch.setattr(cli.generate_mod, "generate", rec)
        assert runner.invoke(cli.app, ["generate", "-o", "o.mp4", *args]).exit_code == 0
        assert (rec.kwargs["tone_level"], rec.kwargs["slate"]) == (tone_level, slate)

    def test_convert_passes_tone_level(
        self, monkeypatch: pytest.MonkeyPatch, fake_probe: None
    ) -> None:
        rec = Recorder(ConvertPlan(args=[], stream_copy=False))
        monkeypatch.setattr(cli.convert_mod, "convert", rec)
        result = runner.invoke(
            cli.app, ["convert", "in.mp4", "-o", "o.mp4", "--audio", "tone", "--tone-level", "-20"]
        )
        assert result.exit_code == 0
        assert rec.kwargs["tone_level"] == -20.0

    @pytest.mark.parametrize(
        ("update", "shown"),
        [({"color_space": "bt709", "color_primaries": "bt709", "color_transfer": "bt709",
           "color_range": "tv"}, "HD standard (bt709/bt709/bt709), broadcast range (tv)"),
         ({"color_space": "smpte170m", "color_primaries": "smpte170m",
           "color_transfer": "smpte170m", "color_range": "pc"},
          "SD standard (smpte170m/smpte170m/smpte170m), full range (pc)"),
         ({"color_space": "bt470bg"}, "SD standard (PAL) (bt470bg/unknown/unknown)"),
         ({"color_space": "fcc", "color_range": "tv"}, "fcc/unknown/unknown, broadcast range"),
         ({"color_range": "tv"}, "not tagged, broadcast range (tv)")],
    )  # fmt: skip
    def test_info_color_row(
        self, monkeypatch: pytest.MonkeyPatch, update: dict[str, str], shown: str
    ) -> None:
        info = INFO.model_copy(update=update)
        monkeypatch.setattr(cli.probe_mod, "probe", lambda _: info)
        result = runner.invoke(cli.app, ["info", "in.mp4"], terminal_width=200)
        assert "color standard" in result.output
        flat = " ".join(result.output.replace("│", " ").split())
        assert shown in flat

    def test_info_no_color_row_when_untagged(self, fake_probe: None) -> None:
        assert "color standard" not in runner.invoke(cli.app, ["info", "in.mp4"]).output
