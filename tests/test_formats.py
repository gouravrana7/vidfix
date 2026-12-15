"""Unit tests for universal format conversion routing (no FFmpeg execution)."""

from __future__ import annotations

from pathlib import Path

import pytest

from vidfix.core.formats import VIDEO_EXTS, build_format_args, media_kind, validate_output_ext
from vidfix.exceptions import InvalidSpecError, VidfixError


class TestMediaKind:
    @pytest.mark.parametrize("path", ["a.png", "b.JPG", "c.webp", "d.tiff"])
    def test_images(self, path: str) -> None:
        assert media_kind(path) == "image"

    @pytest.mark.parametrize("path", ["a.mp4", "b.MOV", "c.webm", "d.gif"])
    def test_videos(self, path: str) -> None:
        assert media_kind(path) == "video"

    @pytest.mark.parametrize("path", ["a.wav", "b.MP3", "c.m4a", "d.flac"])
    def test_audio(self, path: str) -> None:
        assert media_kind(path) == "audio"

    def test_unsupported(self) -> None:
        with pytest.raises(InvalidSpecError, match="Unsupported format"):
            media_kind("doc.pdf")


class TestValidateOutputExt:
    def test_no_extension(self) -> None:
        with pytest.raises(InvalidSpecError, match="no extension"):
            validate_output_ext("mxf", VIDEO_EXTS)

    def test_wrong_extension(self) -> None:
        with pytest.raises(InvalidSpecError, match=r"extension '\.xyz'"):
            validate_output_ext("out.xyz", VIDEO_EXTS)

    def test_valid_passes(self) -> None:
        validate_output_ext("out.mkv", VIDEO_EXTS)


class TestBuildFormatArgs:
    def test_image_to_image(self) -> None:
        assert build_format_args("in.png", "out.webp") == ["-i", "in.png", "out.webp"]

    def test_image_to_jpg_sets_quality(self) -> None:
        args = build_format_args("in.png", "out.jpg")
        assert args[args.index("-q:v") + 1] == "2"

    def test_video_to_image_grabs_first_frame(self) -> None:
        args = build_format_args("in.mp4", "thumb.png")
        assert args[args.index("-frames:v") + 1] == "1"

    def test_video_to_gif_uses_palette(self) -> None:
        args = build_format_args("in.mp4", "out.gif")
        graph = args[args.index("-filter_complex") + 1]
        assert "palettegen" in graph and "paletteuse" in graph
        assert "-an" in args

    def test_video_to_webm_uses_vp9_opus(self) -> None:
        args = build_format_args("in.mp4", "out.webm")
        assert "libvpx-vp9" in args and "libopus" in args

    def test_video_to_mov_uses_h264(self) -> None:
        assert "libx264" in build_format_args("in.webm", "out.mov")

    def test_image_to_video_rejected(self) -> None:
        with pytest.raises(InvalidSpecError, match="generate"):
            build_format_args("in.png", "out.mp4")

    def test_video_to_audio_extracts(self) -> None:
        args = build_format_args("in.mp4", "out.wav")
        assert "-vn" in args
        assert args[-1] == "out.wav"

    @pytest.mark.parametrize("output", ["out.mp3", "out.m4a", "out.flac"])
    def test_video_to_audio_no_video_codec(self, output: str) -> None:
        args = build_format_args("in.mkv", output)
        assert "-vn" in args and "-c:v" not in args

    def test_image_to_audio_rejected(self) -> None:
        with pytest.raises(InvalidSpecError, match="Can only extract audio"):
            build_format_args("photo.png", "out.mp3")

    @pytest.mark.parametrize(("src", "output"), [("song.wav", "out.mp3"), ("a.m4a", "b.flac")])
    def test_audio_to_audio(self, src: str, output: str) -> None:
        args = build_format_args(src, output)
        assert args == ["-i", src, "-vn", output]

    @pytest.mark.parametrize(("channels", "kbps"), [(None, "128k"), (2, "128k"), (6, "768k")])
    def test_aac_bitrate_follows_channels(self, channels: int | None, kbps: str) -> None:
        args = build_format_args("in.mxf", "out.mp4", channels)
        assert args[args.index("-b:a") + 1] == kbps

    def test_audio_to_wav_is_24_bit(self) -> None:
        assert build_format_args("a.mp4", "b.wav") == [
            "-i",
            "a.mp4",
            "-vn",
            "-c:a",
            "pcm_s24le",
            "b.wav",
        ]

    def test_audio_to_video_rejected(self) -> None:
        with pytest.raises(InvalidSpecError, match="generate"):
            build_format_args("song.mp3", "out.mp4")


class TestOutputExtGuards:
    """Every write command's core entry rejects an extension-less output up front."""

    def test_generate(self) -> None:
        from vidfix.core.generate import generate

        with pytest.raises(InvalidSpecError, match="no extension"):
            generate("mxf")

    def test_convert(self) -> None:
        from vidfix.core.convert import convert

        with pytest.raises(InvalidSpecError, match="no extension"):
            convert("in.mp4", "mxf")

    def test_caption(self) -> None:
        from vidfix.core.caption import caption

        with pytest.raises(InvalidSpecError, match="no extension"):
            caption("in.mp4", "mxf", text="hi")


class TestToFormatInput:
    def test_missing_input_is_friendly(self, tmp_path: Path) -> None:
        from vidfix.core.formats import to_format

        with pytest.raises(VidfixError, match="File not found"):
            to_format(tmp_path / "ghost.mp4", tmp_path / "out.png")
