"""Unit tests for verify tolerance logic (no FFmpeg execution)."""

from __future__ import annotations

from fractions import Fraction

import pytest

from vidfix.core.detect import Span
from vidfix.core.duration import Resolution
from vidfix.core.legal import LevelReport, legal_range
from vidfix.core.probe import AudioInfo, MediaInfo
from vidfix.core.verify import check_specs
from vidfix.exceptions import InvalidSpecError

INFO = MediaInfo(
    path="clip.mp4",
    container="mp4",
    duration=30.03,
    width=1280,
    height=720,
    fps="30000/1001",
    video_codec="h264",
)


class TestFpsTolerance:
    def test_within_default_tolerance(self) -> None:
        result = check_specs(INFO, fps=Fraction(2997, 100))
        assert result.passed

    def test_outside_tolerance(self) -> None:
        result = check_specs(INFO, fps=Fraction(30))
        assert not result.passed

    def test_custom_tolerance(self) -> None:
        result = check_specs(INFO, fps=Fraction(30), fps_tolerance=0.05)
        assert result.passed


class TestDurationTolerance:
    def test_within_default(self) -> None:
        assert check_specs(INFO, duration=30.0).passed

    def test_outside_default(self) -> None:
        assert not check_specs(INFO, duration=29.0).passed

    def test_custom(self) -> None:
        assert check_specs(INFO, duration=29.0, duration_tolerance=2.0).passed


class TestResolutionAndCodec:
    def test_resolution_exact(self) -> None:
        assert check_specs(INFO, res=Resolution(1280, 720)).passed
        assert not check_specs(INFO, res=Resolution(1920, 1080)).passed

    def test_codec_name_mapping(self) -> None:
        assert check_specs(INFO, codec="h264").passed
        hevc = INFO.model_copy(update={"video_codec": "hevc"})
        assert check_specs(hevc, codec="h265").passed
        assert not check_specs(INFO, codec="vp9").passed

    def test_xdcam_needs_422_mpeg2(self) -> None:
        mpeg2 = INFO.model_copy(update={"video_codec": "mpeg2video", "pix_fmt": "yuv420p"})
        result = check_specs(mpeg2, codec="xdcam")
        assert not result.passed
        assert result.checks[0].actual == "mpeg2video (yuv420p)"
        assert result.checks[0].expected == "mpeg2video (yuv422p)"
        assert check_specs(mpeg2.model_copy(update={"pix_fmt": "yuv422p"}), codec="xdcam").passed
        unknown = mpeg2.model_copy(update={"pix_fmt": None})
        assert check_specs(unknown, codec="xdcam").checks[0].actual == "mpeg2video (unknown)"


class TestCombined:
    def test_one_failure_fails_all(self) -> None:
        result = check_specs(INFO, duration=30.0, res=Resolution(640, 480))
        assert not result.passed
        by_name = {c.name: c.passed for c in result.checks}
        assert by_name == {"duration": True, "resolution": False}

    def test_no_specs_passes_vacuously(self) -> None:
        result = check_specs(INFO)
        assert result.passed
        assert result.checks == []


BROADCAST = INFO.model_copy(
    update={
        "pix_fmt": "yuv422p",
        "audio": AudioInfo(codec="pcm_s16le", sample_rate=48000, channels=2),
        "audio_track_count": 4,
        "timecode": "01:00:00;00",
        "field_order": "tff",
    }
)


class TestAudioAndPictureChecks:
    def test_all_pass(self) -> None:
        result = check_specs(
            BROADCAST,
            channels=2,
            sample_rate=48000,
            audio_tracks=4,
            pix_fmt="yuv422p",
            start_tc="01:00:00;00",
        )
        assert result.passed
        assert [c.name for c in result.checks] == [
            "channels",
            "sample rate",
            "audio tracks",
            "pix_fmt",
            "start timecode",
        ]

    def test_each_mismatch_fails(self) -> None:
        for spec in (
            {"channels": 6},
            {"sample_rate": 44100},
            {"audio_tracks": 1},
            {"pix_fmt": "yuv420p"},
            {"start_tc": "01:00:00:00"},
        ):
            assert not check_specs(BROADCAST, **spec).passed  # type: ignore[arg-type]

    def test_missing_audio_and_timecode_fail(self) -> None:
        result = check_specs(
            INFO, channels=2, sample_rate=48000, audio_tracks=0, start_tc="01:00:00:00"
        )
        assert [(c.actual, c.passed) for c in result.checks] == [
            ("no audio", False),
            ("no audio", False),
            ("0", True),
            ("none", False),
        ]

    def test_unknown_pix_fmt(self) -> None:
        check = check_specs(INFO, pix_fmt="yuv420p").checks[0]
        assert (check.actual, check.passed) == ("unknown", False)


class TestFieldOrderCheck:
    def test_pass_and_fail(self) -> None:
        assert check_specs(BROADCAST, field_order="tff").passed
        failed = check_specs(BROADCAST, field_order="progressive")
        assert (failed.checks[0].name, failed.checks[0].actual) == ("field order", "tff")
        assert not failed.passed

    def test_unknown_field_order_fails(self) -> None:
        check = check_specs(INFO, field_order="progressive").checks[0]
        assert (check.actual, check.passed) == ("unknown", False)

    def test_bad_value_rejected(self) -> None:
        with pytest.raises(InvalidSpecError, match="progressive, tff, bff"):
            check_specs(INFO, field_order="interlaced")


class TestXdcamCodecMatrix:
    @pytest.mark.parametrize("pix_fmt", ["yuv422p", "yuv420p", "yuv422p10le", None])
    @pytest.mark.parametrize("video_codec", ["mpeg2video", "h264", "prores"])
    def test_xdcam_is_mpeg2_422_only(self, video_codec: str, pix_fmt: str | None) -> None:
        info = INFO.model_copy(update={"video_codec": video_codec, "pix_fmt": pix_fmt})
        expected = video_codec == "mpeg2video" and pix_fmt == "yuv422p"
        assert check_specs(info, codec="xdcam").passed is expected

    @pytest.mark.parametrize("pix_fmt", ["yuv422p", "yuv420p"])
    def test_mpeg2_ignores_pix_fmt(self, pix_fmt: str) -> None:
        info = INFO.model_copy(update={"video_codec": "mpeg2video", "pix_fmt": pix_fmt})
        assert check_specs(info, codec="mpeg2").passed


HD709 = INFO.model_copy(
    update={
        "color_range": "tv",
        "color_space": "bt709",
        "color_primaries": "bt709",
        "color_transfer": "bt709",
        "audio": AudioInfo(codec="aac", channels=2),
    }
)


class TestLoudness:
    @pytest.mark.parametrize(
        ("measured", "target", "tolerance", "passed"),
        [(-23.0, -23, 1.0, True), (-22.0, -23, 1.0, True), (-24.0, -23, 1.0, True),
         (-21.9, -23, 1.0, False), (-24.2, -23, 1.0, False), (-23.4, -23, 0.5, True),
         (-23.6, -23, 0.5, False), (-18.0, -18, 0, True), (float("-inf"), -23, 1.0, False)],
    )  # fmt: skip
    def test_tolerance(
        self, measured: float, target: float, tolerance: float, passed: bool
    ) -> None:
        result = check_specs(
            HD709, loudness=target, loudness_tolerance=tolerance, measured_loudness=measured
        )
        assert result.passed is passed
        assert result.checks[0].name == "loudness"

    def test_no_audio_fails(self) -> None:
        result = check_specs(INFO, loudness=-23, measured_loudness=None)
        assert not result.passed
        assert result.checks[0].actual == "no audio"

    def test_text(self) -> None:
        check = check_specs(HD709, loudness=-23, measured_loudness=-23.04).checks[0]
        assert (check.expected, check.actual) == ("-23.0 LUFS (±1.0 LU)", "-23.0 LUFS")

    def test_negative_tolerance(self) -> None:
        with pytest.raises(InvalidSpecError, match="negative"):
            check_specs(HD709, loudness=-23, loudness_tolerance=-1, measured_loudness=-23)


class TestColorChecks:
    @pytest.mark.parametrize(
        ("info", "color", "passed"),
        [(HD709, "bt709", True), (HD709, "smpte170m", False), (INFO, "bt709", False)],
    )
    def test_color(self, info: MediaInfo, color: str, passed: bool) -> None:
        result = check_specs(info, color=color)
        assert result.passed is passed
        assert result.checks[0].expected == f"{color}/{color}/{color}"

    def test_one_part_off_fails(self) -> None:
        info = HD709.model_copy(update={"color_transfer": "unknown"})
        check = check_specs(info, color="bt709").checks[0]
        assert not check.passed and check.actual == "bt709/bt709/unknown"

    @pytest.mark.parametrize(
        ("info", "color_range", "passed", "actual"),
        [(HD709, "tv", True, "tv"), (HD709, "pc", False, "tv"), (INFO, "tv", False, "unknown")],
    )
    def test_range(self, info: MediaInfo, color_range: str, passed: bool, actual: str) -> None:
        check = check_specs(info, color_range=color_range).checks[0]
        assert (check.passed, check.actual) == (passed, actual)

    @pytest.mark.parametrize(("key", "value"), [("color", "bt601"), ("color_range", "full")])
    def test_unknown_choice(self, key: str, value: str) -> None:
        with pytest.raises(InvalidSpecError, match="Unknown"):
            check_specs(HD709, **{key: value})


class FakeRunner:
    def __init__(self, stderr: str) -> None:
        self.stderr = stderr
        self.calls: list[list[str]] = []

    def run(self, args: list[str]) -> object:
        self.calls.append(args)
        return type("R", (), {"stderr": self.stderr})()


LOUDNORM_OUT = """[Parsed_loudnorm_0 @ 0x1]
{
	"input_i" : "-18.05",
	"input_tp" : "-17.90",
	"input_lra" : "0.00"
}
"""


class TestMeasureLoudness:
    def test_reads_loudnorm(self) -> None:
        from vidfix.core.verify import measure_audio

        runner = FakeRunner(LOUDNORM_OUT)
        assert measure_audio("a.wav", runner) == (-18.05, -17.9, ())  # type: ignore[arg-type]
        assert runner.calls[0][-5:] == ["-af", "loudnorm=print_format=json", "-f", "null", "-"]
        assert "0:a:0" in runner.calls[0]

    def test_true_peak_is_highest_track(self) -> None:
        from vidfix.core.verify import measure_audio

        class Tracks(FakeRunner):
            def run(
                self, args: list[str], on_progress: object = None, check: bool = True
            ) -> object:
                self.calls.append(args)
                hot = args[args.index("-map") + 1] == "0:a:2"
                out = LOUDNORM_OUT.replace('"-17.90"', '"0.5"') if hot else LOUDNORM_OUT
                return type("R", (), {"stderr": out})()

        runner = Tracks("")
        assert measure_audio("a.mxf", runner, 4) == (-18.05, 0.5, ())  # type: ignore[arg-type]
        assert [c[c.index("-map") + 1] for c in runner.calls] == [f"0:a:{k}" for k in range(4)]

    def test_unreadable_later_track_is_skipped(self) -> None:
        from vidfix.core.verify import measure_audio

        class Tracks(FakeRunner):
            def run(self, args: list[str]) -> object:
                self.calls.append(args)
                bad = args[args.index("-map") + 1] == "0:a:1"
                return type("R", (), {"stderr": "garbage" if bad else LOUDNORM_OUT})()

        assert measure_audio("a.mxf", Tracks(""), 3) == (-18.05, -17.9, (2,))  # type: ignore[arg-type]

    def test_first_track_unreadable_raises(self) -> None:
        from vidfix.core.verify import measure_audio
        from vidfix.exceptions import ProbeError

        with pytest.raises(ProbeError):
            measure_audio("a.mxf", FakeRunner("nothing"), 3)  # type: ignore[arg-type]

    def test_silence_is_minus_inf(self) -> None:
        from vidfix.core.verify import measure_audio

        runner = FakeRunner(LOUDNORM_OUT.replace('"-18.05"', '"-inf"'))
        assert measure_audio("a.wav", runner)[0] == float("-inf")  # type: ignore[arg-type]

    def test_unreadable(self) -> None:
        from vidfix.core.verify import measure_audio
        from vidfix.exceptions import ProbeError

        with pytest.raises(ProbeError, match="loudness"):
            measure_audio("a.wav", FakeRunner("nothing"))  # type: ignore[arg-type]


class TestVerifyMeasuresOnlyWhenAsked:
    @pytest.mark.parametrize(
        ("info", "loudness", "measured"),
        [(HD709, -18, True), (HD709, None, False), (INFO, -23, False)],
    )
    def test_measure_called(
        self,
        monkeypatch: pytest.MonkeyPatch,
        info: MediaInfo,
        loudness: float | None,
        measured: bool,
    ) -> None:
        import vidfix.core.verify as mod

        calls: list[str] = []
        monkeypatch.setattr(mod, "probe", lambda path, runner=None: info)
        monkeypatch.setattr(
            mod,
            "measure_audio",
            lambda path, runner, tracks=1: calls.append(str(path)) or (-18.0, -18.0, ()),
        )
        result = mod.verify("f.mp4", loudness=loudness, color="bt709", runner=object())  # type: ignore[arg-type]
        assert bool(calls) is measured
        assert any(c.name == "color" for c in result.checks)


class TestSdColorNames:
    @pytest.mark.parametrize(
        ("space", "primaries", "transfer", "passed"),
        [("smpte170m", "smpte170m", "smpte170m", True),
         ("bt470bg", "smpte170m", "bt709", True),
         ("bt470bg", "bt470bg", "smpte170m", True),
         ("bt470bg", None, None, False),
         ("bt709", "bt709", "bt709", False),
         ("smpte170m", "smpte170m", "gamma28", False)],
    )  # fmt: skip
    def test_sd_accepts_bt601_names(
        self, space: str, primaries: str | None, transfer: str | None, passed: bool
    ) -> None:
        info = INFO.model_copy(
            update={"color_space": space, "color_primaries": primaries, "color_transfer": transfer}
        )
        assert check_specs(info, color="smpte170m").passed is passed

    def test_hd_needs_bt709_everywhere(self) -> None:
        info = HD709.model_copy(update={"color_space": "bt470bg"})
        assert not check_specs(info, color="bt709").passed


class TestTruePeak:
    @pytest.mark.parametrize(
        ("measured", "limit", "passed"),
        [(-3.0, -1.0, True), (-1.0, -1.0, True), (-0.9, -1.0, False), (0.5, -2.0, False),
         (float("-inf"), -1.0, True)],
    )  # fmt: skip
    def test_limit(self, measured: float, limit: float, passed: bool) -> None:
        check = check_specs(HD709, true_peak=limit, measured_true_peak=measured).checks[0]
        assert (check.name, check.passed) == ("true peak", passed)
        assert check.expected == f"at most {limit:.1f} dBTP"

    def test_no_audio(self) -> None:
        check = check_specs(INFO, true_peak=-1).checks[0]
        assert (check.passed, check.actual) == (False, "no audio")


class TestSpans:
    @pytest.mark.parametrize(
        ("spans", "actual"),
        [([], "none"),
         ([Span(1.0, 2.0)], "1 found: 1.0-2.0s"),
         ([Span(1, 2), Span(3, 4), Span(5, 6)], "3 found: 1.0-2.0s, 3.0-4.0s, 5.0-6.0s"),
         ([Span(0, 3, track=2), Span(0, 3, track=5)],
          "2 found: track 2: 0.0-3.0s, track 5: 0.0-3.0s"),
         ([Span(i, i + 0.5) for i in range(5)],
          "5 found: 0.0-0.5s, 1.0-1.5s, 2.0-2.5s (+2 more)")],
    )  # fmt: skip
    @pytest.mark.parametrize(
        ("key", "name"), [("black", "black"), ("freeze", "frozen"), ("silence", "silent")]
    )
    def test_rows(self, spans: list[Span], actual: str, key: str, name: str) -> None:
        check = check_specs(HD709, **{key: spans}).checks[0]
        assert (check.name, check.expected, check.actual, check.passed) == (
            name, "none", actual, not spans,
        )  # fmt: skip


class TestLevels:
    @pytest.mark.parametrize(
        ("report", "actual", "passed"),
        [(LevelReport(10, 0, 13, 238, 43, 213, 8), "brightness 13-238, color 43-213", True),
         (LevelReport(10, 3, 0, 255, 16, 240, 8),
          "brightness 0-255, color 16-240 (3 of 10 frames out)", False),
         (LevelReport(10, 0, 63, 938, 177, 847, 10), "brightness 63-938, color 177-847", True)],
    )  # fmt: skip
    def test_row(self, report: LevelReport, actual: str, passed: bool) -> None:
        check = check_specs(HD709, levels=report).checks[0]
        assert (check.actual, check.passed) == (actual, passed)
        lo, hi, clo, chi = legal_range(report.bit_depth)
        assert check.expected == f"brightness {lo}-{hi}, color {clo}-{chi} (luma/chroma, 1% leeway)"


class TestVerifyRunsDetectors:
    @pytest.mark.parametrize(
        ("info", "expect_calls"),
        [(HD709, {"black", "freeze", "silence", "levels"}),
         (INFO, {"black", "freeze", "levels"}),
         (HD709.model_copy(update={"video_codec": "none"}), {"silence"})],
    )  # fmt: skip
    def test_calls_and_whole_file_fallback(
        self, monkeypatch: pytest.MonkeyPatch, info: MediaInfo, expect_calls: set[str]
    ) -> None:
        import vidfix.core.verify as mod

        calls: set[str] = set()

        def fake(name: str, result: object) -> object:
            return lambda path, runner: calls.add(name) or result

        monkeypatch.setattr(mod, "probe", lambda path, runner=None: info)
        monkeypatch.setattr(mod, "detect_black", fake("black", []))
        monkeypatch.setattr(mod, "detect_freeze", fake("freeze", []))
        monkeypatch.setattr(mod, "detect_silence", fake("silence", []))
        monkeypatch.setattr(
            mod, "check_levels", fake("levels", LevelReport(1, 0, 16, 235, 16, 240, 8))
        )
        result = mod.verify(
            "f.mp4", no_black=True, no_freeze=True, no_silence=True, legal=True,
            runner=object(),  # type: ignore[arg-type]
        )  # fmt: skip
        assert calls == expect_calls
        whole = f"1 found: 0.0-{info.duration:.1f}s"
        by_name = {c.name: c.actual for c in result.checks}
        if "silence" not in expect_calls:
            assert by_name["silent"] == whole
        if "black" not in expect_calls:
            assert by_name["black"] == by_name["frozen"] == whole
            assert by_name["levels"] == "no picture" and not result.passed

    @pytest.mark.parametrize(("kwargs", "tracks"), [({"loudness": -23}, 1), ({"true_peak": -1}, 8)])
    def test_every_track_only_for_true_peak(
        self, monkeypatch: pytest.MonkeyPatch, kwargs: dict[str, float], tracks: int
    ) -> None:
        import vidfix.core.verify as mod

        seen: list[int] = []
        info = HD709.model_copy(update={"audio_track_count": 8})
        monkeypatch.setattr(mod, "probe", lambda path, runner=None: info)
        monkeypatch.setattr(
            mod,
            "measure_audio",
            lambda path, runner, tracks=1: seen.append(tracks) or (-23, -2, (7,)),
        )
        result = mod.verify("f.mxf", runner=object(), **kwargs)  # type: ignore[arg-type]
        assert seen == [tracks]
        if "true_peak" in kwargs:
            assert result.checks[0].actual == "-2.0 dBTP (could not read track 7)"

    def test_true_peak_alone_measures(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import vidfix.core.verify as mod

        monkeypatch.setattr(mod, "probe", lambda path, runner=None: HD709)
        monkeypatch.setattr(mod, "measure_audio", lambda path, runner, tracks=1: (-20.0, -0.5, ()))
        result = mod.verify("f.mp4", true_peak=-1, runner=object())  # type: ignore[arg-type]
        assert not result.passed and result.checks[0].actual == "-0.5 dBTP"


@pytest.mark.parametrize(
    "kwargs",
    [{"duration_tolerance": float("nan")}, {"loudness": float("nan")},
     {"true_peak": float("inf")}, {"fps_tolerance": float("inf")}],
)  # fmt: skip
def test_nan_and_inf_refused(kwargs: dict[str, float]) -> None:
    with pytest.raises(InvalidSpecError, match="nan or inf"):
        check_specs(INFO, **kwargs)  # type: ignore[arg-type]
