"""Unit tests for probe parsers using canned ffprobe/ffmpeg output."""

from __future__ import annotations

from pathlib import Path

import pytest

from vidfix.core.probe import friendly_container, parse_ffmpeg_banner, parse_ffprobe_json
from vidfix.exceptions import ProbeError

FFPROBE_JSON = """
{
    "streams": [
        {
            "codec_type": "video",
            "codec_name": "h264",
            "width": 1280,
            "height": 720,
            "pix_fmt": "yuv420p",
            "avg_frame_rate": "30000/1001",
            "r_frame_rate": "30000/1001"
        },
        {
            "codec_type": "audio",
            "codec_name": "aac",
            "sample_rate": "44100",
            "channels": 2
        }
    ],
    "format": {
        "format_name": "mov,mp4,m4a,3gp,3g2,mj2",
        "duration": "30.030000",
        "bit_rate": "1200000"
    }
}
"""

FFMPEG_BANNER = """\
Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'clip.mp4':
  Metadata:
    major_brand     : isom
  Duration: 00:00:30.03, start: 0.000000, bitrate: 1200 kb/s
  Stream #0:0[0x1](und): Video: h264 (High) (avc1 / 0x31637634), yuv420p(progressive), \
1280x720 [SAR 1:1 DAR 16:9], 1100 kb/s, 29.97 fps, 29.97 tbr, 30k tbn
  Stream #0:1[0x2](und): Audio: aac (LC) (mp4a / 0x6D6134), 44100 Hz, stereo, fltp, 96 kb/s
At least one output file must be specified
"""


class TestParseFfprobeJson:
    def test_full_parse(self) -> None:
        info = parse_ffprobe_json(FFPROBE_JSON, "clip.mp4")
        assert info.width == 1280
        assert info.height == 720
        assert info.fps == "30000/1001"
        assert info.fps_float == pytest.approx(29.97, abs=0.01)
        assert info.duration == pytest.approx(30.03)
        assert info.video_codec == "h264"
        assert info.pix_fmt == "yuv420p"
        assert info.bitrate == 1200000
        assert info.audio is not None
        assert info.audio.codec == "aac"
        assert info.audio.sample_rate == 44100
        assert info.audio.channels == 2
        assert info.audio_track_count == 1

    def test_two_audio_tracks(self) -> None:
        payload = FFPROBE_JSON.replace(
            '"channels": 2\n        }',
            '"channels": 2\n        },\n'
            '        {"codec_type": "audio", "codec_name": "ac3", "channels": 6}',
        )
        info = parse_ffprobe_json(payload, "clip.mkv")
        assert info.audio_track_count == 2
        assert info.audio is not None and info.audio.codec == "aac"  # first track

    def test_no_streams(self) -> None:
        with pytest.raises(ProbeError, match="No media streams"):
            parse_ffprobe_json('{"streams": [], "format": {}}', "audio.mp3")

    def test_audio_only(self) -> None:
        payload = FFPROBE_JSON.replace('"codec_type": "video"', '"codec_type": "data"')
        info = parse_ffprobe_json(payload, "tone.wav")
        assert info.video_codec == "none"
        assert (info.width, info.height, info.fps) == (0, 0, "0")
        assert info.audio is not None and info.audio.channels == 2
        assert info.duration == pytest.approx(30.03)

    def test_invalid_json(self) -> None:
        with pytest.raises(ProbeError, match="invalid JSON"):
            parse_ffprobe_json("not json", "x.mp4")

    def test_avg_frame_rate_zero_falls_back_to_r(self) -> None:
        payload = FFPROBE_JSON.replace('"avg_frame_rate": "30000/1001"', '"avg_frame_rate": "0/0"')
        info = parse_ffprobe_json(payload, "clip.mp4")
        assert info.fps == "30000/1001"


class TestTimecode:
    def test_json_without_timecode(self) -> None:
        assert parse_ffprobe_json(FFPROBE_JSON, "clip.mp4").timecode is None

    def test_json_format_tag_any_case(self) -> None:
        payload = FFPROBE_JSON.replace(
            '"bit_rate": "1200000"', '"bit_rate": "1200000", "tags": {"TIMECODE": "01:00:00;00"}'
        )
        assert parse_ffprobe_json(payload, "clip.mkv").timecode == "01:00:00;00"

    def test_json_stream_tag(self) -> None:
        payload = FFPROBE_JSON.replace(
            '"pix_fmt": "yuv420p",', '"pix_fmt": "yuv420p", "tags": {"timecode": "10:00:00:00"},'
        )
        assert parse_ffprobe_json(payload, "clip.mov").timecode == "10:00:00:00"

    def test_banner(self) -> None:
        banner = FFMPEG_BANNER.replace(
            "    major_brand     : isom\n",
            "    major_brand     : isom\n    timecode        : 01:00:00;00\n",
        )
        assert parse_ffmpeg_banner(banner, "clip.mp4").timecode == "01:00:00;00"
        assert parse_ffmpeg_banner(FFMPEG_BANNER, "clip.mp4").timecode is None


SWAPPED_BANNER = """\
Input #0, matroska,webm, from 'i.mkv':
  Duration: 00:00:02.00, start: 0.000000, bitrate: N/A
  Stream #0:0: Video: h264 (High), yuv420p(tv, bt470bg/unknown/unknown, top coded first \
(swapped)), 1920x1080 [SAR 1:1 DAR 16:9], 29.97 fps, 29.97 tbr, 1k tbn
"""


class TestFieldOrder:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("progressive", "progressive"),
            ("tt", "tff"),
            ("tb", "tff"),
            ("bb", "bff"),
            ("bt", "bff"),
            ("unknown", None),
        ],
    )
    def test_json(self, raw: str, expected: str | None) -> None:
        payload = FFPROBE_JSON.replace(
            '"pix_fmt": "yuv420p",', f'"pix_fmt": "yuv420p", "field_order": "{raw}",'
        )
        assert parse_ffprobe_json(payload, "clip.mp4").field_order == expected

    def test_json_missing(self) -> None:
        assert parse_ffprobe_json(FFPROBE_JSON, "clip.mp4").field_order is None

    @pytest.mark.parametrize("codec", ["theora", "vp8", "vp9", "av1"])
    def test_progressive_only_codecs(self, codec: str) -> None:
        payload = FFPROBE_JSON.replace('"codec_name": "h264"', f'"codec_name": "{codec}"', 1)
        assert parse_ffprobe_json(payload, "clip.ogv").field_order == "progressive"
        banner = FFMPEG_BANNER.replace("Video: h264", f"Video: {codec}").replace(
            "yuv420p(progressive)", "yuv420p"
        )
        assert parse_ffmpeg_banner(banner, "clip.ogv").field_order == "progressive"

    @pytest.mark.parametrize(
        ("qualifier", "expected"),
        [
            ("progressive", "progressive"),
            ("tv, bt709, top first", "tff"),
            ("tv, bt709, bottom first", "bff"),
            ("tv, bt709, bottom coded first (swapped)", "bff"),
            ("tv, bt709", None),
        ],
    )
    def test_banner(self, qualifier: str, expected: str | None) -> None:
        banner = FFMPEG_BANNER.replace("yuv420p(progressive)", f"yuv420p({qualifier})")
        assert parse_ffmpeg_banner(banner, "clip.mp4").field_order == expected

    def test_banner_nested_parentheses_keep_the_video(self) -> None:
        info = parse_ffmpeg_banner(SWAPPED_BANNER, "i.mkv")
        assert (info.video_codec, info.pix_fmt, info.resolution) == ("h264", "yuv420p", "1920x1080")
        assert info.fps == "30000/1001"
        assert info.field_order == "tff"


class TestParseFfmpegBanner:
    def test_full_parse(self) -> None:
        info = parse_ffmpeg_banner(FFMPEG_BANNER, "clip.mp4")
        assert info.width == 1280
        assert info.height == 720
        assert info.fps == "30000/1001"
        assert info.duration == pytest.approx(30.03)
        assert info.video_codec == "h264"
        assert info.pix_fmt == "yuv420p"
        assert info.bitrate == 1200000
        assert info.container == "mp4"
        assert info.demuxer == "mov,mp4,m4a,3gp,3g2,mj2"
        assert info.major_brand == "isom"
        assert info.audio is not None
        assert info.audio.codec == "aac"
        assert info.audio.channels == 2

    def test_no_audio(self) -> None:
        banner = "\n".join(line for line in FFMPEG_BANNER.splitlines() if "Audio" not in line)
        info = parse_ffmpeg_banner(banner, "clip.mp4")
        assert info.audio is None
        assert info.audio_track_count == 0

    def test_audio_track_count(self) -> None:
        info = parse_ffmpeg_banner(FFMPEG_BANNER, "clip.mp4")
        assert info.audio_track_count == 1
        two = FFMPEG_BANNER.replace(
            "At least one output",
            "  Stream #0:2[0x3](und): Audio: ac3, 44100 Hz, 5.1, fltp, 384 kb/s\n"
            "At least one output",
        )
        assert parse_ffmpeg_banner(two, "clip.mkv").audio_track_count == 2

    def test_audio_only(self) -> None:
        banner = "\n".join(line for line in FFMPEG_BANNER.splitlines() if "Video" not in line)
        info = parse_ffmpeg_banner(banner, "tone.wav")
        assert info.video_codec == "none"
        assert info.audio is not None and info.audio.codec == "aac"

    def test_pix_fmt_qualifier_with_comma(self) -> None:
        banner = FFMPEG_BANNER.replace("yuv420p(progressive)", "yuv420p(tv, progressive)")
        info = parse_ffmpeg_banner(banner, "clip.mp4")
        assert info.pix_fmt == "yuv420p"
        assert info.width == 1280

    def test_still_image_has_no_duration(self) -> None:
        banner = (
            "Input #0, png_pipe, from 'card.png':\n"
            "  Duration: N/A, bitrate: N/A\n"
            "  Stream #0:0: Video: png, rgb24(pc), 320x240 [SAR 1:1 DAR 4:3], 25 fps, 25 tbr\n"
            "At least one output file must be specified\n"
        )
        info = parse_ffmpeg_banner(banner, "card.png")
        assert info.duration == 0.0
        assert (info.width, info.height) == (320, 240)
        assert info.video_codec == "png"

    def test_garbage_input(self) -> None:
        with pytest.raises(ProbeError, match="not a recognizable media file"):
            parse_ffmpeg_banner("clip.txt: Invalid data found", "clip.txt")


def _ffprobe_json(format_name: str, major_brand: str | None = None) -> str:
    """Minimal ffprobe payload with one video stream and the given format block."""
    tags = f', "tags": {{"major_brand": "{major_brand}"}}' if major_brand else ""
    return (
        '{"streams": [{"codec_type": "video", "codec_name": "h264", "width": 160,'
        ' "height": 120, "avg_frame_rate": "30/1"}],'
        f' "format": {{"format_name": "{format_name}", "duration": "1.0"{tags}}}}}'
    )


class TestFriendlyContainer:
    @pytest.mark.parametrize(
        ("demuxer", "brand", "path", "expected"),
        [
            ("mov,mp4,m4a,3gp,3g2,mj2", "isom", "a.mp4", "mp4"),
            ("mov,mp4,m4a,3gp,3g2,mj2", "mp41", "a.mp4", "mp4"),
            ("mov,mp4,m4a,3gp,3g2,mj2", "mp42", "a.mp4", "mp4"),
            ("mov,mp4,m4a,3gp,3g2,mj2", "avc1", "a.mp4", "mp4"),
            ("mov,mp4,m4a,3gp,3g2,mj2", "qt", "a.mov", "mov"),
            ("mov,mp4,m4a,3gp,3g2,mj2", "M4A", "a.m4a", "m4a"),
            ("mov,mp4,m4a,3gp,3g2,mj2", "3gp4", "a.3gp", "3gp"),
            ("mov,mp4,m4a,3gp,3g2,mj2", "3gp6", "a.3gp", "3gp"),
            ("matroska,webm", None, "a.mkv", "mkv"),
            ("matroska,webm", None, "a.webm", "webm"),
            ("mov,mp4,m4a,3gp,3g2,mj2", None, "a.mp4", "mp4"),
            ("avi", None, "a.avi", "avi"),
            ("flv", None, "weird.bin", "flv"),
        ],
    )
    def test_mapping(self, demuxer: str, brand: str | None, path: str, expected: str) -> None:
        assert friendly_container(demuxer, brand, path) == expected

    def test_unknown_brand_falls_back_to_extension(self) -> None:
        assert friendly_container("mov,mp4,m4a,3gp,3g2,mj2", "wxyz", "a.mp4") == "mp4"


class TestContainerFromFfprobeJson:
    def test_mp4_major_brand(self) -> None:
        info = parse_ffprobe_json(_ffprobe_json("mov,mp4,m4a,3gp,3g2,mj2", "isom"), "clip.mp4")
        assert info.container == "mp4"
        assert info.major_brand == "isom"
        assert info.demuxer == "mov,mp4,m4a,3gp,3g2,mj2"

    def test_mov_qt_brand_padded(self) -> None:
        info = parse_ffprobe_json(_ffprobe_json("mov,mp4,m4a,3gp,3g2,mj2", "qt  "), "clip.mov")
        assert info.container == "mov"
        assert info.major_brand == "qt"

    def test_mkv_no_brand(self) -> None:
        info = parse_ffprobe_json(_ffprobe_json("matroska,webm"), "clip.mkv")
        assert info.container == "mkv"
        assert info.major_brand is None

    def test_webm_no_brand(self) -> None:
        info = parse_ffprobe_json(_ffprobe_json("matroska,webm"), "clip.webm")
        assert info.container == "webm"

    @pytest.mark.parametrize(
        ("rate", "expected"),
        [
            ("60000/1001", "59.940 (df60, 60000/1001)"),
            ("30000/1001", "29.970 (df30, 30000/1001)"),
            ("24000/1001", "23.976 (film23976, 24000/1001)"),
            ("25/1", "25.000 (pal25, 25)"),
            ("30/1", "30.000 (30)"),
        ],
    )
    def test_fps_display_labels(self, rate: str, expected: str) -> None:
        payload = _ffprobe_json("mov,mp4,m4a,3gp,3g2,mj2", "isom").replace("30/1", rate)
        info = parse_ffprobe_json(payload, "clip.mp4")
        assert info.fps_display == expected

    def test_json_dump_has_both_fields(self) -> None:
        info = parse_ffprobe_json(_ffprobe_json("mov,mp4,m4a,3gp,3g2,mj2", "isom"), "clip.mp4")
        dumped = info.model_dump()
        assert dumped["container"] == "mp4"
        assert dumped["demuxer"] == "mov,mp4,m4a,3gp,3g2,mj2"


class TestProbeErrors:
    def test_missing_file(self) -> None:
        from vidfix.core.probe import probe

        with pytest.raises(ProbeError):
            probe("/no/such/file.mp4")

    def test_json_bad_frame_rate(self) -> None:
        import json

        payload = json.dumps(
            {
                "format": {"format_name": "mp4", "duration": "1.0"},
                "streams": [
                    {"codec_type": "video", "avg_frame_rate": "abc", "width": 10, "height": 10}
                ],
            }
        )
        with pytest.raises(ProbeError):
            parse_ffprobe_json(payload, "clip.mp4")

    def test_banner_without_fps(self) -> None:
        banner = (
            "Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'clip.mp4':\n"
            "  Duration: 00:00:01.00, start: 0.000000, bitrate: 100 kb/s\n"
            "  Stream #0:0(und): Video: h264, yuv420p(progressive), 160x120\n"
        )
        with pytest.raises(ProbeError):
            parse_ffmpeg_banner(banner, "clip.mp4")


class TestCoercionHelpers:
    def test_first_float_skips_junk(self) -> None:
        from vidfix.core.probe import _first_float

        assert _first_float("abc", None, "2.5") == 2.5
        assert _first_float("abc", None) is None

    def test_first_int_skips_junk(self) -> None:
        from vidfix.core.probe import _first_int

        assert _first_int("abc", None, "7") == 7
        assert _first_int("abc") is None


class TestProbeViaFfprobe:
    def test_ffprobe_json_path(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        import json
        import subprocess

        import vidfix.core.probe as pm
        from vidfix.core.ffmpeg import FFmpegRunner
        from vidfix.core.probe import probe

        media = tmp_path / "clip.mp4"
        media.write_bytes(b"x")
        payload = json.dumps(
            {
                "format": {
                    "format_name": "mov,mp4,m4a,3gp,3g2,mj2",
                    "duration": "1.5",
                    "tags": {"major_brand": "isom"},
                },
                "streams": [
                    {
                        "codec_type": "video",
                        "avg_frame_rate": "30/1",
                        "width": 160,
                        "height": 120,
                        "codec_name": "h264",
                        "pix_fmt": "yuv420p",
                    },
                ],
            }
        )

        def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(cmd, returncode=0, stdout=payload, stderr="")

        monkeypatch.setattr(pm.subprocess, "run", fake_run)
        runner = FFmpegRunner(ffmpeg_path="/fake/ffmpeg", ffprobe_path="/fake/ffprobe")
        info = probe(media, runner=runner)
        assert info.container == "mp4"
        assert info.fps == "30"
        assert (info.width, info.height) == (160, 120)


class TestProbeCrash:
    def test_signal_killed_ffmpeg_says_so(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import subprocess

        import vidfix.core.probe as pm
        from vidfix.core.ffmpeg import FFmpegRunner
        from vidfix.core.probe import probe
        from vidfix.exceptions import ProbeError

        media = tmp_path / "clip.ts"
        media.write_bytes(b"x")

        def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(cmd, returncode=-11, stdout="", stderr="")

        monkeypatch.setattr(pm.subprocess, "run", fake_run)
        runner = FFmpegRunner(ffmpeg_path="/fake/ffmpeg", ffprobe_path=None)
        with pytest.raises(ProbeError, match="crashed while opening it"):
            probe(media, runner=runner)


JSON_FIELD_ORDERS = {
    "progressive": "progressive",
    "tt": "tff",
    "tb": "tff",
    "bb": "bff",
    "bt": "bff",
    "unknown": None,
    None: None,
}
BANNER_FIELD_ORDERS = {
    "tv, progressive": "progressive",
    "tv, top first": "tff",
    "tv, top coded first (swapped)": "tff",
    "tv, bottom first": "bff",
    "tv, bottom coded first (swapped)": "bff",
    "tv": None,
    None: None,
}
PROGRESSIVE_ONLY = {"theora", "vp8", "vp9", "av1"}


class TestFieldOrderMatrix:
    @pytest.mark.parametrize("codec", ["h264", "mpeg2video", "theora", "vp8", "vp9", "av1"])
    @pytest.mark.parametrize("raw", list(JSON_FIELD_ORDERS))
    def test_json(self, raw: str | None, codec: str) -> None:
        payload = FFPROBE_JSON.replace('"codec_name": "h264"', f'"codec_name": "{codec}"', 1)
        if raw is not None:
            payload = payload.replace(
                '"pix_fmt": "yuv420p",', f'"pix_fmt": "yuv420p", "field_order": "{raw}",'
            )
        expected = JSON_FIELD_ORDERS[raw] or ("progressive" if codec in PROGRESSIVE_ONLY else None)
        assert parse_ffprobe_json(payload, "clip").field_order == expected

    @pytest.mark.parametrize("codec", ["h264", "mpeg2video", "theora", "vp8", "vp9", "av1"])
    @pytest.mark.parametrize("qualifier", list(BANNER_FIELD_ORDERS))
    def test_banner(self, qualifier: str | None, codec: str) -> None:
        pix = f"yuv420p({qualifier})" if qualifier else "yuv420p"
        banner = FFMPEG_BANNER.replace("Video: h264", f"Video: {codec}").replace(
            "yuv420p(progressive)", pix
        )
        info = parse_ffmpeg_banner(banner, "clip")
        expected = BANNER_FIELD_ORDERS[qualifier] or (
            "progressive" if codec in PROGRESSIVE_ONLY else None
        )
        assert (info.video_codec, info.field_order) == (codec, expected)


class TestBannerPrintedRate:
    def test_2398_reads_as_exact_23976(self) -> None:
        banner = FFMPEG_BANNER.replace("29.97 fps, 29.97 tbr", "23.98 fps, 23.98 tbr")
        assert parse_ffmpeg_banner(banner, "clip.mxf").fps == "24000/1001"


def _banner_with(qualifier: str) -> str:
    return FFMPEG_BANNER.replace("yuv420p(progressive)", f"yuv420p({qualifier})")


class TestColor:
    @pytest.mark.parametrize(
        ("qualifier", "color", "color_range"),
        [("tv, bt709, progressive", "bt709/bt709/bt709", "tv"),
         ("tv, bt709, top first", "bt709/bt709/bt709", "tv"),
         ("tv, bt470bg/unknown/unknown, progressive", "bt470bg/unknown/unknown", "tv"),
         ("pc, smpte170m, progressive", "smpte170m/smpte170m/smpte170m", "pc"),
         ("tv, bt2020nc/bt2020/smpte2084, progressive", "bt2020nc/bt2020/smpte2084", "tv"),
         ("tv, progressive", "unknown/unknown/unknown", "tv"),
         ("bt709", "bt709/bt709/bt709", None),
         ("progressive", "unknown/unknown/unknown", None),
         ("tv, bt709, top coded first (swapped)", "bt709/bt709/bt709", "tv")],
    )  # fmt: skip
    def test_banner(self, qualifier: str, color: str, color_range: str | None) -> None:
        info = parse_ffmpeg_banner(_banner_with(qualifier), "clip.mp4")
        assert (info.color, info.color_range) == (color, color_range)

    def test_banner_field_order_still_read(self) -> None:
        info = parse_ffmpeg_banner(_banner_with("tv, bt709, top first"), "clip.mp4")
        assert info.field_order == "tff"

    def test_ffprobe_json(self) -> None:
        payload = FFPROBE_JSON.replace(
            '"pix_fmt": "yuv420p",',
            '"pix_fmt": "yuv420p", "color_range": "tv", "color_space": "bt709", '
            '"color_primaries": "bt709", "color_transfer": "bt709",',
        )
        info = parse_ffprobe_json(payload, "clip.mp4")
        assert (info.color, info.color_range) == ("bt709/bt709/bt709", "tv")

    def test_ffprobe_json_untagged(self) -> None:
        info = parse_ffprobe_json(FFPROBE_JSON, "clip.mp4")
        assert (info.color, info.color_range) == ("unknown/unknown/unknown", None)


class TestSubtitleCodecs:
    def test_json(self) -> None:
        payload = FFPROBE_JSON.replace(
            '"streams": [',
            '"streams": [{"index": 9, "codec_type": "subtitle", "codec_name": "subrip"},',
            1,
        )
        assert parse_ffprobe_json(payload, "clip.mkv").subtitle_codecs == ["subrip"]

    def test_banner(self) -> None:
        banner = FFMPEG_BANNER + "  Stream #0:2(eng): Subtitle: hdmv_pgs_subtitle\n"
        info = parse_ffmpeg_banner(banner, "clip.mkv")
        assert info.subtitle_codecs == ["hdmv_pgs_subtitle"]
        assert parse_ffmpeg_banner(FFMPEG_BANNER, "clip.mkv").subtitle_codecs == []
