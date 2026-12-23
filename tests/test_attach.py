"""Unit tests for the attach/mux argument builder (no FFmpeg)."""

from __future__ import annotations

from pathlib import Path

import pytest

from vidfix.core.attach import build_attach_args, check_subtitle_file, subtitle_codec
from vidfix.core.capabilities import can_copy_video
from vidfix.core.probe import AudioInfo, MediaInfo
from vidfix.exceptions import InvalidSpecError


class TestBuildAttachArgs:
    @pytest.mark.parametrize(("channels", "kbps"), [(None, "128k"), (8, "1024k")])
    def test_aac_bitrate_follows_channels(self, channels: int | None, kbps: str) -> None:
        args = build_attach_args("v.mp4", "out.mp4", audios=["a.wav"], channels=channels)
        assert args[args.index("-b:a") + 1] == kbps

    def test_audio_only(self) -> None:
        args = build_attach_args("v.mp4", "out.mp4", audios=["a.m4a"], video_codec="h264")
        assert args[:2] == ["-i", "v.mp4"]
        assert "a.m4a" in args
        assert "0:V:0" in args and "1:a:0" in args
        assert args[args.index("-c:v") + 1] == "copy"
        assert "-shortest" in args
        assert args[-1] == "out.mp4"

    def test_two_audios_map_in_order(self) -> None:
        args = build_attach_args("v.mp4", "out.mp4", audios=["en.wav", "hi.mp3"])
        assert args.index("en.wav") < args.index("hi.mp3")
        assert "1:a:0" in args and "2:a:0" in args
        assert args.index("1:a:0") < args.index("2:a:0")

    def test_three_audios(self) -> None:
        args = build_attach_args("v.mkv", "out.mkv", audios=["a.wav", "b.wav", "c.wav"])
        assert "1:a:0" in args and "2:a:0" in args and "3:a:0" in args

    def test_two_audios_then_subs_index(self) -> None:
        args = build_attach_args("v.mp4", "out.mkv", audios=["a.wav", "b.wav"], subs="s.srt")
        assert "1:a:0" in args and "2:a:0" in args
        assert "3:s:0" in args  # subs is the input after the two audios

    def test_empty_audio_list_is_nothing(self) -> None:
        with pytest.raises(InvalidSpecError, match="Nothing to attach"):
            build_attach_args("v.mp4", "out.mp4", audios=[])

    def test_two_audios_into_single_track_container(self) -> None:
        with pytest.raises(InvalidSpecError, match="audio track"):
            build_attach_args("v.mp4", "out.flv", audios=["a.wav", "b.wav"])

    def test_gif_output_rejected(self) -> None:
        with pytest.raises(InvalidSpecError, match="GIF"):
            build_attach_args("v.mp4", "out.gif", audios=["a.wav"])

    def test_no_extension_output_rejected(self) -> None:
        with pytest.raises(InvalidSpecError, match="no extension"):
            build_attach_args("v.mp4", "mxf", audios=["a.wav"])

    def test_soft_subs_mp4(self) -> None:
        args = build_attach_args("v.mp4", "out.mp4", subs="s.srt", video_codec="h264")
        assert "s.srt" in args
        assert args[args.index("-c:s") + 1] == "mov_text"
        assert args[args.index("-c:v") + 1] == "copy"

    def test_soft_subs_mkv(self) -> None:
        args = build_attach_args("v.mp4", "out.mkv", subs="s.srt")
        assert args[args.index("-c:s") + 1] == "srt"

    def test_burn_reencodes_video(self) -> None:
        args = build_attach_args("v.mp4", "out.mp4", subs="s.srt", burn=True)
        assert any("subtitles=" in a for a in args)
        assert "libx264" in args  # re-encoded, not copied
        assert "-c:s" not in args  # subs go through the filter, not a stream

    def test_audio_and_soft_subs(self) -> None:
        args = build_attach_args("v.mp4", "out.mkv", audios=["a.m4a"], subs="s.srt")
        assert "1:a:0" in args and "2:s:0" in args

    def test_audio_and_burn_subs(self) -> None:
        args = build_attach_args("v.mp4", "out.mp4", audios=["a.m4a"], subs="s.srt", burn=True)
        assert "1:a:0" in args
        assert any("subtitles=" in a for a in args)
        assert "-shortest" in args

    def test_nothing_to_attach(self) -> None:
        with pytest.raises(InvalidSpecError, match="Nothing to attach"):
            build_attach_args("v.mp4", "out.mp4")

    def test_soft_subs_unsupported_container(self) -> None:
        with pytest.raises(InvalidSpecError, match="soft subtitle"):
            build_attach_args("v.mp4", "out.avi", subs="s.srt")

    def test_burn_into_any_container(self) -> None:
        args = build_attach_args("v.mp4", "out.avi", subs="s.srt", burn=True)
        assert any("subtitles=" in a for a in args)


class TestCopyDecision:
    @pytest.mark.parametrize(
        ("src", "out"), [("v.mp4", "o.mkv"), ("v.mkv", "o.mp4"), ("v.mov", "o.ts")]
    )
    def test_clean_pairs_copy(self, src: str, out: str) -> None:
        assert can_copy_video(src, out, "h264")

    @pytest.mark.parametrize("out", ["o.mpg", "o.mpeg", "o.avi"])
    def test_start_code_targets_reencode(self, out: str) -> None:
        assert not can_copy_video("v.mp4", out, "h265")

    @pytest.mark.parametrize("src", ["v.avi", "v.wmv", "v.mpg", "v.mpeg"])
    def test_timestampless_sources_reencode(self, src: str) -> None:
        assert not can_copy_video(src, "o.mp4", "h264")

    def test_codec_the_box_cannot_hold_reencodes(self) -> None:
        assert not can_copy_video("v.webm", "o.mov", "vp9")

    def test_unknown_codec_reencodes(self) -> None:
        assert not can_copy_video("v.mp4", "o.mkv", None)

    def test_builder_copies_when_clean(self) -> None:
        args = build_attach_args("v.mp4", "out.mkv", audios=["a.wav"], video_codec="h264")
        assert args[args.index("-c:v") + 1] == "copy"

    def test_builder_reencodes_for_mpg(self) -> None:
        args = build_attach_args("v.mp4", "out.mpg", audios=["a.wav"], video_codec="h264")
        assert args[args.index("-c:v") + 1] == "mpeg2video"

    def test_builder_reencodes_incompatible_codec(self) -> None:
        args = build_attach_args("v.webm", "out.mov", audios=["a.wav"], video_codec="vp9")
        assert args[args.index("-c:v") + 1] == "libx264"

    def test_kept_source_audio_is_encoded_for_the_box(self) -> None:
        args = build_attach_args("v.mp4", "out.webm", subs="s.vtt", burn=True)
        assert args[args.index("-c:a") + 1] == "libopus"

    def test_subs_must_be_a_subtitle_file(self) -> None:
        with pytest.raises(InvalidSpecError, match="isn't a subtitle file"):
            build_attach_args("v.mp4", "out.mkv", subs="a.wav")


class TestSubtitleCodec:
    @pytest.mark.parametrize(
        ("output", "codec"),
        [
            ("o.mp4", "mov_text"),
            ("o.mov", "mov_text"),
            ("o.m4v", "mov_text"),
            ("o.mkv", "srt"),
            ("o.webm", "webvtt"),
            ("o.avi", "copy"),
        ],
    )
    def test_map(self, output: str, codec: str) -> None:
        assert subtitle_codec(output) == codec


class TestAttachKeepsSource:
    @staticmethod
    def xdcam() -> MediaInfo:
        return MediaInfo(
            path="x.mxf", container="mxf", duration=6.0, width=1920, height=1080, fps="25",
            video_codec="mpeg2video", pix_fmt="yuv422p", field_order="tff",
            timecode="10:00:00:00", audio=AudioInfo(codec="pcm_s24le", channels=1),
            audio_track_count=8,
        )  # fmt: skip

    def test_subs_only_keeps_every_track_codec_fields_and_timecode(self) -> None:
        args = build_attach_args(
            "x.mxf", "o.mkv", subs="s.srt", video_codec="mpeg2", source=self.xdcam()
        )
        assert [args[i + 1] for i, a in enumerate(args) if a == "-map"][1:9] == [
            f"0:a:{k}" for k in range(8)
        ]
        assert args[args.index("-c:v") + 1] == "copy"
        assert args[args.index("-timecode") + 1] == "10:00:00:00"
        assert args[args.index("-c:a") + 1] == "pcm_s24le"

    def test_burn_keeps_codec_422_and_fields(self) -> None:
        args = build_attach_args(
            "x.mxf", "o.ts", subs="s.srt", burn=True, video_codec="mpeg2", source=self.xdcam()
        )
        assert args[args.index("-vf") + 1] == "subtitles='s.srt',setfield=tff"
        assert args[args.index("-pix_fmt") + 1] == "yuv422p"
        assert "+ildct+ilme" in args[args.index("-flags") + 1]

    def test_added_audio_gets_container_codec(self) -> None:
        args = build_attach_args("x.mxf", "o.mkv", audios=["a.wav"], source=self.xdcam())
        assert args[args.index("-c:a") + 1] == "aac"

    def test_without_source_reencode_uses_container_default(self) -> None:
        args = build_attach_args("v.avi", "o.mp4", subs="s.srt", video_codec="h264")
        assert "libx264" in args

    def test_burn_into_mxf_stays_xdcam(self) -> None:
        args = build_attach_args(
            "x.mxf", "o.mxf", subs="s.srt", burn=True, video_codec="mpeg2", source=self.xdcam()
        )
        assert args[args.index("-g") + 1] == "12"
        assert args[args.index("-pix_fmt") + 1] == "yuv422p"


class TestCheckSubtitleFile:
    @pytest.mark.parametrize(
        ("name", "data"),
        [("e.srt", b""), ("g.srt", b"garbage\n"), ("g.vtt", b"WEBVTT\n"),
         ("g.ass", b"[Script Info]\n")],
    )  # fmt: skip
    def test_refused(self, tmp_path: Path, name: str, data: bytes) -> None:
        path = tmp_path / name
        path.write_bytes(data)
        with pytest.raises(InvalidSpecError, match="has no subtitles"):
            check_subtitle_file(path)

    @pytest.mark.parametrize(
        ("name", "data"),
        [("ok.srt", b"1\n00:00:00,000 --> 00:00:01,000\nHi\n"),
         ("u16.srt", "1\n00:00:00,000 --> 00:00:01,000\nHi\n".encode("utf-16")),
         ("ok.ass", b"[Events]\nDialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,Hi\n"),
         ("x.txt", b"")],
    )  # fmt: skip
    def test_accepted(self, tmp_path: Path, name: str, data: bytes) -> None:
        path = tmp_path / name
        path.write_bytes(data)
        check_subtitle_file(path)
