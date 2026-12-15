"""Unit tests for per-container capability validation (no FFmpeg)."""

from __future__ import annotations

from fractions import Fraction

import pytest

from vidfix.core.capabilities import (
    allowed_codecs,
    allowed_fps,
    max_audio_streams,
    max_channels,
    validate_audio_stream_count,
    validate_channels,
    validate_codec,
    validate_fps,
    validate_interlaced,
    validate_xdcam,
)
from vidfix.core.duration import Resolution
from vidfix.exceptions import InvalidSpecError


class TestValidateCodec:
    @pytest.mark.parametrize(
        ("codec", "output"),
        [
            ("h264", "out.webm"),
            ("h264", "out.mxf"),
            ("prores", "out.mp4"),
            ("h265", "out.wmv"),
            ("vp9", "out.mov"),
            ("theora", "out.3gp"),
        ],
    )
    def test_rejects_incompatible(self, codec: str, output: str) -> None:
        with pytest.raises(InvalidSpecError, match="can't hold"):
            validate_codec(codec, output)

    @pytest.mark.parametrize(
        ("codec", "output"),
        [
            ("vp9", "out.webm"),
            ("theora", "out.ogv"),
            ("prores", "out.mov"),
            ("h264", "out.mp4"),
            ("prores", "out.mxf"),
            ("mpeg2", "out.mxf"),
        ],
    )
    def test_allows_compatible(self, codec: str, output: str) -> None:
        validate_codec(codec, output)

    def test_unknown_container_unrestricted(self) -> None:
        validate_codec("h264", "out.exotic")
        assert allowed_codecs("out.exotic") is None


class TestValidateFps:
    @pytest.mark.parametrize("fps", [Fraction(15), Fraction(12), Fraction(20)])
    def test_mxf_rejects_non_broadcast(self, fps: Fraction) -> None:
        with pytest.raises(InvalidSpecError, match="broadcast frame rate"):
            validate_fps(fps, "out.mxf")

    @pytest.mark.parametrize("fps", [Fraction(30), Fraction(25), Fraction(30000, 1001)])
    def test_mxf_allows_broadcast(self, fps: Fraction) -> None:
        validate_fps(fps, "out.mxf")

    def test_other_containers_allow_any_rate(self) -> None:
        validate_fps(Fraction(15), "out.mp4")
        assert allowed_fps("out.mp4") is None


class TestValidateChannels:
    @pytest.mark.parametrize(("output", "channels"), [("out.mp3", 6), ("out.mpg", 6)])
    def test_rejects_over_cap(self, output: str, channels: int) -> None:
        with pytest.raises(InvalidSpecError, match="at most"):
            validate_channels(channels, output)

    @pytest.mark.parametrize(
        ("output", "channels"), [("out.mp3", 2), ("out.mpg", 2), ("out.mp4", 8)]
    )
    def test_allows_within_cap(self, output: str, channels: int) -> None:
        validate_channels(channels, output)

    def test_caps(self) -> None:
        assert max_channels("out.mp3") == 2
        assert max_channels("out.mpg") == 2
        assert max_channels("out.aac") == 6
        assert max_channels("out.mp4") is None


class TestValidateAudioStreamCount:
    def test_flv_rejects_second_track(self) -> None:
        with pytest.raises(InvalidSpecError, match="audio track"):
            validate_audio_stream_count(2, "out.flv")

    @pytest.mark.parametrize("output", ["out.mp4", "out.mkv", "out.mov", "out.mxf"])
    def test_multi_track_containers_allow_two(self, output: str) -> None:
        validate_audio_stream_count(2, output)

    def test_flv_allows_one(self) -> None:
        validate_audio_stream_count(1, "out.flv")

    def test_caps(self) -> None:
        assert max_audio_streams("out.flv") == 1
        assert max_audio_streams("out.mp4") is None


@pytest.mark.parametrize("codec", ["h264", "h265"])
@pytest.mark.parametrize("box", ["x.mpg", "x.mpeg"])
def test_program_stream_is_mpeg2_only(codec: str, box: str) -> None:
    from vidfix.core.capabilities import validate_codec

    with pytest.raises(InvalidSpecError, match="use one of: mpeg2"):
        validate_codec(codec, box)


class TestXdcam:
    def test_mxf_only(self) -> None:
        validate_codec("xdcam", "out.mxf")
        with pytest.raises(InvalidSpecError, match="can't hold xdcam"):
            validate_codec("xdcam", "out.mov")

    @pytest.mark.parametrize("res", [Resolution(1920, 1080), Resolution(1280, 720)])
    def test_hd_sizes_pass(self, res: Resolution) -> None:
        validate_xdcam(res)

    @pytest.mark.parametrize("res", [Resolution(3840, 2160), Resolution(160, 120)])
    def test_other_sizes_rejected(self, res: Resolution) -> None:
        with pytest.raises(InvalidSpecError, match="1920x1080 or 1280x720"):
            validate_xdcam(res)

    @pytest.mark.parametrize(
        ("res", "fps"),
        [
            (Resolution(1920, 1080), Fraction(25)),
            (Resolution(1920, 1080), Fraction(30000, 1001)),
            (Resolution(1920, 1080), Fraction(24000, 1001)),
            (Resolution(1280, 720), Fraction(50)),
            (Resolution(1280, 720), Fraction(60000, 1001)),
        ],
    )
    def test_broadcast_rates_pass(self, res: Resolution, fps: Fraction) -> None:
        validate_xdcam(res, fps)

    @pytest.mark.parametrize(
        ("res", "fps", "shown"),
        [
            (Resolution(1920, 1080), Fraction(50), "not 50"),
            (Resolution(1920, 1080), Fraction(60), "not 60"),
            (Resolution(1920, 1080), Fraction(30), "not 30"),
            (Resolution(1280, 720), Fraction(60), "50, 59.94 fps"),
            (Resolution(1280, 720), Fraction(25), "not 25"),
        ],
    )
    def test_other_rates_rejected(self, res: Resolution, fps: Fraction, shown: str) -> None:
        with pytest.raises(InvalidSpecError, match=shown):
            validate_xdcam(res, fps)


class TestInterlaced:
    @pytest.mark.parametrize(
        ("codec", "output"),
        [
            ("h264", "out.mp4"),
            ("h264", "out.mov"),
            ("h264", "out.ts"),
            ("h264", "out.avi"),
            ("mpeg2", "out.mxf"),
            ("mpeg2", "out.mpg"),
            ("mpeg2", "out.mpeg"),
            ("mpeg2", "out.ts"),
            ("xdcam", "out.mxf"),
        ],
    )
    def test_supported(self, codec: str, output: str) -> None:
        validate_interlaced(codec, output)

    @pytest.mark.parametrize(
        ("codec", "output"),
        [
            ("h264", "out.mkv"),
            ("mpeg2", "out.mov"),
            ("prores", "out.mov"),
            ("h265", "out.mp4"),
            ("vp9", "out.webm"),
        ],
    )
    def test_unsupported_names_what_works(self, codec: str, output: str) -> None:
        with pytest.raises(InvalidSpecError, match="h264 in mp4"):
            validate_interlaced(codec, output)

    @pytest.mark.parametrize("codec", ["h264", "xdcam"])
    def test_720_is_progressive_only(self, codec: str) -> None:
        output = "out.mxf" if codec == "xdcam" else "out.mp4"
        with pytest.raises(InvalidSpecError, match="720"):
            validate_interlaced(codec, output, Resolution(1280, 720))
        validate_interlaced(codec, output, Resolution(1920, 1080))


XDCAM_RATES = {
    "23.976": Fraction(24000, 1001),
    "24": Fraction(24),
    "25": Fraction(25),
    "29.97": Fraction(30000, 1001),
    "30": Fraction(30),
    "50": Fraction(50),
    "59.94": Fraction(60000, 1001),
    "60": Fraction(60),
}
XDCAM_VALID = {
    (1080, "23.976"),
    (1080, "25"),
    (1080, "29.97"),
    (720, "50"),
    (720, "59.94"),
}


class TestXdcamEverySizeAndRate:
    @pytest.mark.parametrize("rate", list(XDCAM_RATES))
    @pytest.mark.parametrize(
        "res",
        [
            Resolution(1920, 1080),
            Resolution(1280, 720),
            Resolution(720, 576),
            Resolution(3840, 2160),
        ],
    )
    def test_matrix(self, res: Resolution, rate: str) -> None:
        if res.height not in (1080, 720):
            with pytest.raises(InvalidSpecError, match="1920x1080 or 1280x720"):
                validate_xdcam(res, XDCAM_RATES[rate])
        elif (res.height, rate) in XDCAM_VALID:
            validate_xdcam(res, XDCAM_RATES[rate])
        else:
            with pytest.raises(InvalidSpecError, match=f"not {rate}"):
                validate_xdcam(res, XDCAM_RATES[rate])


INTERLACE_RATES = {
    "23.976": Fraction(24000, 1001),
    "24": Fraction(24),
    "25": Fraction(25),
    "29.97": Fraction(30000, 1001),
    "30": Fraction(30),
    "50": Fraction(50),
    "59.94": Fraction(60000, 1001),
    "60": Fraction(60),
}


class TestInterlacedRateMatrix:
    @pytest.mark.parametrize("rate", list(INTERLACE_RATES))
    @pytest.mark.parametrize(
        ("codec", "output"),
        [("h264", "o.mp4"), ("h264", "o.ts"), ("mpeg2", "o.mpg"), ("xdcam", "o.mxf")],
    )
    def test_only_25_and_2997(self, codec: str, output: str, rate: str) -> None:
        fps = INTERLACE_RATES[rate]
        if rate in ("25", "29.97"):
            validate_interlaced(codec, output, Resolution(1920, 1080), fps)
        else:
            with pytest.raises(InvalidSpecError, match=f"not {rate}; use --fps 25"):
                validate_interlaced(codec, output, Resolution(1920, 1080), fps)

    def test_no_rate_skips_rate_check(self) -> None:
        validate_interlaced("h264", "o.mp4", Resolution(1920, 1080))


class TestInterlaceErrorOrder:
    @pytest.mark.parametrize(
        ("codec", "output", "res", "fps", "message"),
        [("h264", "o.mkv", Resolution(1920, 1080), Fraction(30), "in .mkv is not supported"),
         ("h265", "o.mp4", Resolution(1280, 720), Fraction(50), "h265 in .mp4 is not supported"),
         ("h264", "o.mp4", Resolution(1280, 720), Fraction(30), "720-line"),
         ("h264", "o.mp4", Resolution(1920, 1080), Fraction(30), "not 30")],
    )  # fmt: skip
    def test_container_then_size_then_rate(
        self, codec: str, output: str, res: Resolution, fps: Fraction, message: str
    ) -> None:
        with pytest.raises(InvalidSpecError, match=message):
            validate_interlaced(codec, output, res, fps)


def test_theora_not_allowed_in_mov() -> None:
    from vidfix.core.capabilities import validate_codec

    with pytest.raises(InvalidSpecError):
        validate_codec("theora", "o.mov")
