"""Unit tests for verify tolerance logic (no FFmpeg execution)."""

from __future__ import annotations

from fractions import Fraction

import pytest

from vidfix.core.duration import Resolution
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
