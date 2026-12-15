"""Integration tests: run the real FFmpeg binary on tiny 1-second clips."""

from __future__ import annotations

import tempfile
from fractions import Fraction
from functools import lru_cache
from pathlib import Path

import pytest

from vidfix import generate, probe
from vidfix.core.capabilities import CONTAINER_ALLOWED_CODECS
from vidfix.core.ffmpeg import CODEC_PROBE_NAMES

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def tiny_clip(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("media") / "tiny.mp4"
    generate(out, fps="30", duration="1", res="160x120", pattern="testsrc")
    return out


class TestGenerateProbe:
    def test_roundtrip_specs(self, tiny_clip: Path) -> None:
        info = probe(tiny_clip)
        assert info.width == 160
        assert info.height == 120
        assert info.fps_float == pytest.approx(30, abs=0.01)
        assert info.duration == pytest.approx(1.0, abs=0.1)
        assert info.video_codec == "h264"
        assert info.audio is not None

    def test_generate_no_audio(self, tmp_path: Path) -> None:
        out = tmp_path / "mute.mp4"
        generate(out, fps="30", duration="1", res="160x120", audio="none")
        assert probe(out).audio is None

    def test_generate_drop_frame(self, tmp_path: Path) -> None:
        out = tmp_path / "df.mp4"
        generate(out, fps="29.97", duration="1", res="160x120", audio="none")
        assert probe(out).fps == "30000/1001"

    def test_convert_fps_and_res(self, tiny_clip: Path, tmp_path: Path) -> None:
        from vidfix import convert

        out = tmp_path / "conv.mp4"
        plan = convert(tiny_clip, out, fps="15", res="120x120")
        assert not plan.stream_copy
        info = probe(out)
        assert info.fps_float == pytest.approx(15, abs=0.01)
        assert (info.width, info.height) == (120, 120)

    def test_convert_stream_copy_trim(self, tiny_clip: Path, tmp_path: Path) -> None:
        from vidfix import convert

        out = tmp_path / "trim.mp4"
        plan = convert(tiny_clip, out, duration="0.5")
        assert plan.stream_copy
        assert probe(out).duration <= 1.0

    def test_convert_extend_freeze(self, tiny_clip: Path, tmp_path: Path) -> None:
        from vidfix import convert

        out = tmp_path / "ext.mp4"
        convert(tiny_clip, out, duration="2")
        assert probe(out).duration == pytest.approx(2.0, abs=0.15)

    def test_convert_extend_loop_keeps_drop_frame_rate(self, tmp_path: Path) -> None:
        from vidfix import convert, verify

        src = tmp_path / "df.mov"
        generate(src, fps="29.97", duration="2", res="160x120", pattern="testsrc")
        out = tmp_path / "looped.mov"
        convert(src, out, duration="7", extend_mode="loop")
        assert verify(out, fps="29.97", duration="7").passed
        assert probe(out).fps_fraction == Fraction(30000, 1001)

    def test_generate_timecode(self, tmp_path: Path) -> None:
        from vidfix.core.generate import drawtext_available

        if not drawtext_available():
            pytest.skip("no drawtext-capable FFmpeg on this machine")
        out = tmp_path / "tc.mp4"
        generate(out, fps="30", duration="1", res="160x120", timecode=True, audio="none")
        assert probe(out).duration == pytest.approx(1.0, abs=0.1)

    @pytest.mark.parametrize(
        ("fps", "drop_frame"),
        [("29.97", True), ("29.97", False), ("25", False), ("23.976", None)],
    )
    def test_generate_timecode_df_ndf(
        self, tmp_path: Path, fps: str, drop_frame: bool | None
    ) -> None:
        from vidfix.core.generate import drawtext_available

        if not drawtext_available():
            pytest.skip("no drawtext-capable FFmpeg on this machine")
        out = tmp_path / "tc.mp4"
        generate(
            out, fps=fps, duration="1", res="160x120",
            timecode=True, drop_frame=drop_frame, audio="none",
        )  # fmt: skip
        assert probe(out).duration == pytest.approx(1.0, abs=0.1)


class TestCaption:
    def test_caption_existing_video(self, tiny_clip: Path, tmp_path: Path) -> None:
        from vidfix import caption
        from vidfix.core.generate import drawtext_available

        if not drawtext_available():
            pytest.skip("no drawtext-capable FFmpeg on this machine")
        out = tmp_path / "cap.mp4"
        caption(tiny_clip, out, "hello: it's 100% 'fine' %{pts}", start=0.2, end=0.8)
        info = probe(out)
        assert (info.width, info.height) == (160, 120)
        assert info.duration == pytest.approx(1.0, abs=0.1)

    @pytest.mark.parametrize("ext", ["webm", "mkv", "mxf", "mov"])
    def test_caption_into_any_container(self, tiny_clip: Path, tmp_path: Path, ext: str) -> None:
        """The audio must be re-encoded for the box: webm needs opus, mxf 48 kHz pcm."""
        from vidfix import caption
        from vidfix.core.generate import drawtext_available

        if not drawtext_available():
            pytest.skip("no drawtext-capable FFmpeg on this machine")
        out = tmp_path / f"cap.{ext}"
        caption(tiny_clip, out, "boxed")
        assert probe(out).audio is not None

    def test_generate_with_text(self, tmp_path: Path) -> None:
        from vidfix.core.generate import drawtext_available

        if not drawtext_available():
            pytest.skip("no drawtext-capable FFmpeg on this machine")
        out = tmp_path / "txt.mp4"
        generate(out, fps="30", duration="1", res="160x120", audio="none", text="TEST CLIP")
        assert probe(out).duration == pytest.approx(1.0, abs=0.1)


class TestFormats:
    def test_video_to_thumbnail_to_webp(self, tiny_clip: Path, tmp_path: Path) -> None:
        from vidfix import to_format

        thumb = to_format(tiny_clip, tmp_path / "thumb.png")
        assert thumb.stat().st_size > 0
        webp = to_format(thumb, tmp_path / "thumb.webp")
        assert webp.stat().st_size > 0

    def test_video_to_gif(self, tiny_clip: Path, tmp_path: Path) -> None:
        from vidfix import to_format

        gif = to_format(tiny_clip, tmp_path / "out.gif")
        assert gif.stat().st_size > 0


class TestProgressStreaming:
    def test_progress_events_reach_callback(self, tmp_path: Path) -> None:
        from vidfix.core.ffmpeg import ProgressEvent

        events: list[ProgressEvent] = []
        generate(
            tmp_path / "p.mp4",
            fps="30",
            duration="1",
            res="160x120",
            audio="none",
            on_progress=events.append,
        )
        assert events
        assert events[-1].done

    def test_version_reports_ffmpeg(self) -> None:
        from vidfix.core.ffmpeg import FFmpegRunner

        assert "ffmpeg" in FFmpegRunner().version()


class TestMatrix:
    def test_two_variants(self, tiny_clip: Path, tmp_path: Path) -> None:
        from vidfix.core.matrix import run_matrix

        results = run_matrix(tiny_clip, tmp_path, ["15", "20"], ["120x120"], jobs=2)
        assert all(r.ok for r in results)
        fps_seen = sorted(probe(r.job.output).fps for r in results)
        assert fps_seen == ["15", "20"]


class TestCliPipeline:
    def test_generate_probe_verify(self, tmp_path: Path) -> None:
        """Full real-FFmpeg pipeline through the actual CLI: generate → probe → verify."""
        from typer.testing import CliRunner

        from vidfix.cli import app
        from vidfix.core.generate import drawtext_available

        if not drawtext_available():
            pytest.skip("no drawtext-capable FFmpeg on this machine")
        runner = CliRunner()
        clip = tmp_path / "pal.mp4"

        generated = runner.invoke(
            app,
            ["generate", "-o", str(clip), "--preset", "pal25", "--duration", "1",
             "--res", "160x120", "--timecode", "--audio", "none"],
        )  # fmt: skip
        assert generated.exit_code == 0
        assert "wrote" in generated.output
        assert clip.stat().st_size > 0

        probed = runner.invoke(app, ["probe", str(clip), "--json"])
        assert probed.exit_code == 0
        assert '"fps": "25"' in probed.output

        verified = runner.invoke(app, ["verify", str(clip), "--fps", "25", "--duration", "1"])
        assert verified.exit_code == 0
        assert "PASS" in verified.output


class TestVerifyCli:
    def test_exit_codes(self, tiny_clip: Path) -> None:
        from typer.testing import CliRunner

        from vidfix.cli import app

        runner = CliRunner()
        passing = runner.invoke(
            app, ["verify", str(tiny_clip), "--fps", "30", "--res", "160x120", "--codec", "h264"]
        )
        assert passing.exit_code == 0

        failing = runner.invoke(app, ["verify", str(tiny_clip), "--fps", "60"])
        assert failing.exit_code == 1

    def test_nothing_to_verify_errors(self, tiny_clip: Path) -> None:
        from typer.testing import CliRunner

        from vidfix.cli import app

        result = CliRunner().invoke(app, ["verify", str(tiny_clip)])
        assert result.exit_code == 2


VIDEO_CONTAINERS = ["mp4", "mov", "mkv", "avi", "webm", "mxf", "mpg", "ogv", "flv", "wmv", "3gp"]
EXPECTED_VIDEO_CODEC = {
    "mp4": "h264", "mov": "h264", "mkv": "h264", "avi": "h264",
    "flv": "h264", "wmv": "h264", "3gp": "h264",
    "webm": "vp9", "mxf": "mpeg2video", "mpg": "mpeg2video", "ogv": "theora",
}  # fmt: skip

PICTURE_FORMATS = ["png", "jpg", "jpeg", "webp", "bmp", "tiff"]
EXPECTED_IMAGE_CODEC = {
    "png": "png", "jpg": "mjpeg", "jpeg": "mjpeg", "webp": "webp", "bmp": "bmp", "tiff": "tiff",
}  # fmt: skip


def _run_cli(args: list[str]) -> None:
    """Invoke the real ``vidfix`` CLI command (real FFmpeg); assert it succeeds."""
    from typer.testing import CliRunner

    from vidfix.cli import app

    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, f"{' '.join(args)} failed:\n{result.output}"


@pytest.fixture(scope="module")
def video_sources(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """One tiny real clip per container, generated once for the convert matrix."""
    root = tmp_path_factory.mktemp("vsrc")
    clips: dict[str, Path] = {}
    for ext in VIDEO_CONTAINERS:
        out = root / f"src.{ext}"
        _run_cli(["generate", "-o", str(out), "--duration", "0.5", "--res", "160x120"])
        clips[ext] = out
    return clips


@pytest.fixture(scope="module")
def picture_sources(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """One real still per picture format, generated once for the format matrix."""
    root = tmp_path_factory.mktemp("psrc")
    pics: dict[str, Path] = {}
    for ext in PICTURE_FORMATS:
        out = root / f"src.{ext}"
        _run_cli(["generate", "-o", str(out), "--res", "160x120"])
        pics[ext] = out
    return pics


class TestGenerateEveryFileType:
    """`vidfix generate` writes every container and picture format, with a valid codec."""

    @pytest.mark.parametrize("ext", VIDEO_CONTAINERS)
    def test_generate_video_container(self, tmp_path: Path, ext: str) -> None:
        out = tmp_path / f"gen.{ext}"
        _run_cli(["generate", "-o", str(out), "--duration", "0.5", "--res", "160x120"])
        info = probe(out)
        assert (info.width, info.height) == (160, 120)
        assert info.video_codec == EXPECTED_VIDEO_CODEC[ext]
        assert info.audio is not None

    @pytest.mark.parametrize("ext", PICTURE_FORMATS)
    def test_generate_picture(self, tmp_path: Path, ext: str) -> None:
        out = tmp_path / f"pic.{ext}"
        _run_cli(["generate", "-o", str(out), "--res", "160x120"])
        info = probe(out)
        assert (info.width, info.height) == (160, 120)
        assert info.video_codec == EXPECTED_IMAGE_CODEC[ext]
        assert info.duration == 0.0


class TestConvertEveryCombination:
    """`vidfix convert` from every container to every container: the full matrix.

    The source's codec is kept when the target container holds it; otherwise the
    target gets a codec that plays in it. Same type with nothing to change is refused.
    """

    @pytest.mark.parametrize("dst", VIDEO_CONTAINERS)
    @pytest.mark.parametrize("src", VIDEO_CONTAINERS)
    def test_convert_container_matrix(
        self, video_sources: dict[str, Path], tmp_path: Path, src: str, dst: str
    ) -> None:
        out = tmp_path / f"{src}_to.{dst}"
        if src == dst:
            from typer.testing import CliRunner

            from vidfix.cli import app

            result = CliRunner().invoke(app, ["convert", str(video_sources[src]), "-o", str(out)])
            assert result.exit_code == 1
            assert not out.exists()
            return
        _run_cli(["convert", str(video_sources[src]), "-o", str(out)])
        info = probe(out)
        source_codec = EXPECTED_VIDEO_CODEC[src]
        kept = {v: k for k, v in CODEC_PROBE_NAMES.items() if k != "xdcam"}[source_codec]
        allowed = CONTAINER_ALLOWED_CODECS.get(f".{dst}")
        keeps = allowed is None or kept in allowed
        assert info.video_codec == (source_codec if keeps else EXPECTED_VIDEO_CODEC[dst])
        assert (info.width, info.height) == (160, 120)


class TestFormatEveryPictureCombination:
    """`vidfix format` from every picture format to every picture format."""

    @pytest.mark.parametrize("dst", PICTURE_FORMATS)
    @pytest.mark.parametrize("src", PICTURE_FORMATS)
    def test_format_picture_matrix(
        self, picture_sources: dict[str, Path], tmp_path: Path, src: str, dst: str
    ) -> None:
        out = tmp_path / f"{src}_to.{dst}"
        _run_cli(["format", str(picture_sources[src]), "-o", str(out)])
        info = probe(out)
        assert (info.width, info.height) == (160, 120)
        assert info.video_codec == EXPECTED_IMAGE_CODEC[dst]


ALL_CODECS = ["h264", "h265", "prores", "vp9", "mpeg2", "theora"]
LAYOUTS = ["mono", "stereo", "5.1", "7.1", "left", "right"]


def _expected_channels(layout: str) -> int:
    from vidfix.core.generate import AUDIO_LAYOUTS

    return AUDIO_LAYOUTS.get(layout, 2)


class TestGenerateContainerCodecMatrix:
    """Every container x every codec: a compatible pair yields a real decodable
    stream; an incompatible one fails cleanly (friendly error) — never exit 0
    with a broken file, never a raw FFmpeg dump."""

    @pytest.mark.parametrize("codec", ALL_CODECS)
    @pytest.mark.parametrize("ext", VIDEO_CONTAINERS)
    def test_codec_in_container(self, tmp_path: Path, ext: str, codec: str) -> None:
        from vidfix.core.capabilities import allowed_codecs
        from vidfix.core.ffmpeg import CODEC_PROBE_NAMES
        from vidfix.exceptions import InvalidSpecError

        out = tmp_path / f"{codec}.{ext}"
        allowed = allowed_codecs(str(out))
        if allowed is not None and codec not in allowed:
            with pytest.raises(InvalidSpecError, match="can't hold"):
                generate(out, duration="0.5", res="160x120", codec=codec, audio="none")
            return
        size = "1280x720" if codec == "xdcam" else "160x120"
        generate(out, duration="0.5", res=size, codec=codec, audio="none")
        assert probe(out).video_codec == CODEC_PROBE_NAMES[codec]


class TestGenerateContainerLayoutMatrix:
    """Every container x every audio layout: layouts that fit produce the right
    channel count; layouts past the container's cap fail cleanly."""

    @pytest.mark.parametrize("layout", LAYOUTS)
    @pytest.mark.parametrize("ext", VIDEO_CONTAINERS)
    def test_layout_in_container(self, tmp_path: Path, ext: str, layout: str) -> None:
        from vidfix.core.capabilities import max_channels
        from vidfix.exceptions import InvalidSpecError

        out = tmp_path / f"{layout}.{ext}"
        want = _expected_channels(layout)
        cap = max_channels(str(out))
        if cap is not None and want > cap:
            with pytest.raises(InvalidSpecError, match="at most"):
                generate(out, duration="0.5", res="160x120", layout=layout)
            return
        generate(out, duration="0.5", res="160x120", layout=layout)
        info = probe(out)
        assert info.audio is not None
        assert info.audio.channels == want


class TestAudioOnlyLayoutCaps:
    """Audio-only outputs honour their codec's channel ceiling."""

    @pytest.mark.parametrize("layout", LAYOUTS)
    @pytest.mark.parametrize("ext", ["wav", "mp3", "m4a", "flac", "aac", "ogg", "opus"])
    def test_audio_only_layout(self, tmp_path: Path, ext: str, layout: str) -> None:
        from vidfix.core.capabilities import max_channels
        from vidfix.exceptions import InvalidSpecError

        out = tmp_path / f"tone.{ext}"
        want = _expected_channels(layout)
        cap = max_channels(str(out))
        if cap is not None and want > cap:
            with pytest.raises(InvalidSpecError, match="at most"):
                generate(out, duration="0.5", layout=layout)
            return
        generate(out, duration="0.5", layout=layout)
        info = probe(out)
        assert info.audio is not None
        assert info.audio.channels == want


class TestCaptionAcrossCommands:
    """Captions and timecode work in generate AND convert, at any grid position."""

    def _need_drawtext(self) -> None:
        from vidfix.core.generate import drawtext_available

        if not drawtext_available():
            pytest.skip("no drawtext-capable FFmpeg on this machine")

    @pytest.mark.parametrize("position", ["top-left", "center", "bottom-right"])
    def test_generate_caption_position(self, tmp_path: Path, position: str) -> None:
        self._need_drawtext()
        out = tmp_path / "cap.mp4"
        _run_cli(
            ["generate", "-o", str(out), "--duration", "0.6", "--res", "160x120",
             "--audio", "none", "--text", "HI", "--position", position, "--color", "yellow"],
        )  # fmt: skip
        assert probe(out).duration == pytest.approx(0.6, abs=0.2)

    def test_convert_caption(self, tiny_clip: Path, tmp_path: Path) -> None:
        self._need_drawtext()
        out = tmp_path / "c.mp4"
        _run_cli(
            ["convert", str(tiny_clip), "-o", str(out), "--text", "SUB",
             "--position", "top", "--start", "0.1", "--end", "0.5"],
        )  # fmt: skip
        assert probe(out).duration == pytest.approx(1.0, abs=0.2)

    def test_convert_timecode_uses_source_fps(self, tiny_clip: Path, tmp_path: Path) -> None:
        self._need_drawtext()
        out = tmp_path / "tc.mp4"
        _run_cli(["convert", str(tiny_clip), "-o", str(out), "--timecode"])
        assert probe(out).duration == pytest.approx(1.0, abs=0.2)

    def test_convert_caption_and_timecode_with_fps(self, tiny_clip: Path, tmp_path: Path) -> None:
        self._need_drawtext()
        out = tmp_path / "both.mp4"
        _run_cli(
            ["convert", str(tiny_clip), "-o", str(out), "--text", "T",
             "--position", "top-right", "--timecode", "--fps", "25"],
        )  # fmt: skip
        assert probe(out).fps == "25"


class TestConvertAudioTypes:
    """`convert --audio` mirrors generate's audio types on an existing clip."""

    def test_keep_source_audio(self, tiny_clip: Path, tmp_path: Path) -> None:
        out = tmp_path / "keep.mp4"
        _run_cli(["convert", str(tiny_clip), "-o", str(out), "--audio", "keep", "--fps", "20"])
        assert probe(out).audio is not None

    def test_replace_with_tone(self, tiny_clip: Path, tmp_path: Path) -> None:
        out = tmp_path / "tone.mp4"
        _run_cli(["convert", str(tiny_clip), "-o", str(out), "--audio", "tone"])
        assert probe(out).audio is not None

    def test_replace_with_silence(self, tiny_clip: Path, tmp_path: Path) -> None:
        out = tmp_path / "sil.mp4"
        _run_cli(["convert", str(tiny_clip), "-o", str(out), "--audio", "silence"])
        info = probe(out)
        assert info.audio is not None
        assert info.duration == pytest.approx(1.0, abs=0.2)

    def test_drop_audio(self, tiny_clip: Path, tmp_path: Path) -> None:
        out = tmp_path / "none.mp4"
        _run_cli(["convert", str(tiny_clip), "-o", str(out), "--audio", "none"])
        assert probe(out).audio is None

    def test_legacy_no_audio_alias(self, tiny_clip: Path, tmp_path: Path) -> None:
        out = tmp_path / "legacy.mp4"
        _run_cli(["convert", str(tiny_clip), "-o", str(out), "--no-audio"])
        assert probe(out).audio is None


EXTRACT_VIDEO = ["mp4", "mkv", "webm", "mov", "avi", "mxf", "mpg", "ogv", "flv", "3gp"]
AUDIO_OUT = ["wav", "mp3", "m4a", "flac"]
H264_BOXES = sorted(
    ext.lstrip(".")
    for ext, codecs in CONTAINER_ALLOWED_CODECS.items()
    if "h264" in codecs and ext != ".m4v"
)


@lru_cache(maxsize=1)
def _reads_mpegts() -> bool:
    """Some FFmpeg builds segfault opening any .ts file; writing them works fine."""
    from vidfix.exceptions import ProbeError

    with tempfile.TemporaryDirectory() as tmp:
        clip = Path(tmp) / "readable.ts"
        generate(clip, duration="1", res="160x120", audio="none")
        try:
            probe(clip)
        except ProbeError:
            return False
        return _decodes(clip)


def _skip_unreadable(ext: str) -> None:
    if ext == "ts" and not _reads_mpegts():
        pytest.skip("this FFmpeg build crashes reading .ts files")


def _has_subtitle(path: Path) -> bool:
    from vidfix.core.ffmpeg import FFmpegRunner

    return "Subtitle" in FFmpegRunner().run(["-i", str(path)], check=False).stderr


def _decodes(path: Path) -> bool:
    """True when every stream in the file decodes without error (no silent corruption)."""
    from vidfix.core.ffmpeg import FFmpegRunner

    result = FFmpegRunner().run(["-v", "error", "-i", str(path), "-f", "null", "-"], check=False)
    return result.returncode == 0 and not result.stderr.strip()


SOFT_SUB_BOXES = ["mp4", "mov", "mkv"]


@pytest.fixture(scope="module")
def extract_sources(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    root = tmp_path_factory.mktemp("extract")
    out: dict[str, Path] = {}
    for ext in EXTRACT_VIDEO:
        p = root / f"s.{ext}"
        generate(p, duration="0.6", res="160x120")
        out[ext] = p
    return out


class TestExtractAudioMatrix:
    """`format` extracts audio from every video container into every audio format."""

    @pytest.mark.parametrize("aext", AUDIO_OUT)
    @pytest.mark.parametrize("vext", EXTRACT_VIDEO)
    def test_extract(
        self, extract_sources: dict[str, Path], tmp_path: Path, vext: str, aext: str
    ) -> None:
        from vidfix import to_format

        out = tmp_path / f"{vext}.{aext}"
        to_format(extract_sources[vext], out)
        assert probe(out).audio is not None

    def test_no_audio_source_friendly(self, tmp_path: Path) -> None:
        from vidfix import to_format
        from vidfix.exceptions import InvalidSpecError

        mute = tmp_path / "mute.mp4"
        generate(mute, duration="0.5", res="160x120", audio="none")
        with pytest.raises(InvalidSpecError, match="no audio track"):
            to_format(mute, tmp_path / "out.mp3")

    @pytest.mark.parametrize("target", AUDIO_OUT)
    def test_audio_to_audio(self, tmp_path: Path, target: str) -> None:
        from vidfix import to_format

        src = tmp_path / "song.wav"
        generate(src, duration="1")
        out = to_format(src, tmp_path / f"out.{target}")
        assert probe(out).audio is not None


class TestAttach:
    """Mux external audio / subtitles onto a video, across combinations."""

    def _srt(self, tmp_path: Path) -> Path:
        srt = tmp_path / "s.srt"
        srt.write_text("1\n00:00:00,000 --> 00:00:00,800\nHello\n", encoding="utf-8")
        return srt

    @pytest.mark.parametrize("ext", H264_BOXES)
    def test_attach_audio_matrix(self, tmp_path: Path, ext: str) -> None:
        from vidfix import attach

        _skip_unreadable(ext)
        base = tmp_path / "base.mp4"
        generate(base, duration="1", res="160x120", audio="none")
        aud = tmp_path / "a.m4a"
        generate(aud, duration="1")
        out = tmp_path / f"o.{ext}"
        attach(base, out, audio=aud)
        info = probe(out)
        assert info.audio is not None
        assert info.video_codec != "none"
        assert _decodes(out)

    def test_attach_reencodes_for_incompatible_container(self, tmp_path: Path) -> None:
        from vidfix import attach

        base = tmp_path / "base.mp4"  # h264
        generate(base, duration="1", res="160x120")
        aud = tmp_path / "a.m4a"
        generate(aud, duration="1")
        out = attach(base, tmp_path / "o.webm", audio=aud)
        assert probe(out).video_codec == "vp9"
        assert _decodes(out)

    @pytest.mark.parametrize("ext", ["mp4", "mov", "mkv"])
    def test_soft_subs(self, tmp_path: Path, ext: str) -> None:
        from vidfix import attach

        base = tmp_path / "base.mp4"
        generate(base, duration="1", res="160x120")
        out = tmp_path / f"o.{ext}"
        attach(base, out, subs=self._srt(tmp_path))
        assert _has_subtitle(out)

    def test_soft_subs_unsupported_container(self, tmp_path: Path) -> None:
        from vidfix import attach
        from vidfix.exceptions import InvalidSpecError

        base = tmp_path / "base.mp4"
        generate(base, duration="1", res="160x120")
        with pytest.raises(InvalidSpecError, match="soft subtitle"):
            attach(base, tmp_path / "o.avi", subs=self._srt(tmp_path))

    def test_burn_subs(self, tmp_path: Path) -> None:
        from vidfix import attach
        from vidfix.core.generate import drawtext_available

        if not drawtext_available():
            pytest.skip("no drawtext/subtitles-capable FFmpeg on this machine")
        base = tmp_path / "base.mp4"
        generate(base, duration="1", res="160x120")
        out = tmp_path / "burn.mp4"
        attach(base, out, subs=self._srt(tmp_path), burn=True)
        assert probe(out).duration == pytest.approx(1.0, abs=0.2)

    def test_audio_and_soft_subs(self, tmp_path: Path) -> None:
        from vidfix import attach

        base = tmp_path / "base.mp4"
        generate(base, duration="1", res="160x120", audio="none")
        aud = tmp_path / "a.m4a"
        generate(aud, duration="1")
        out = tmp_path / "both.mkv"
        attach(base, out, audio=aud, subs=self._srt(tmp_path))
        assert probe(out).audio is not None
        assert _has_subtitle(out)

    def test_cli_attach_and_extract(self, tmp_path: Path) -> None:
        base = tmp_path / "base.mp4"
        generate(base, duration="1", res="160x120")
        aud = tmp_path / "a.m4a"
        generate(aud, duration="1")
        out = tmp_path / "o.mp4"
        _run_cli(["attach", str(base), "--audio", str(aud), "-o", str(out)])
        assert probe(out).audio is not None
        song = tmp_path / "song.mp3"
        _run_cli(["format", str(base), "-o", str(song)])
        assert probe(song).audio is not None

    def _two_audios(self, tmp_path: Path) -> tuple[Path, Path]:
        a1, a2 = tmp_path / "en.wav", tmp_path / "hi.mp3"
        generate(a1, duration="1", audio="tone")
        generate(a2, duration="1", audio="silence")
        return a1, a2

    def _base(self, tmp_path: Path, audio: str = "none") -> Path:
        base = tmp_path / "base.mp4"
        generate(base, duration="1", res="160x120", audio=audio)
        return base

    @pytest.mark.parametrize("ext", H264_BOXES)
    def test_two_audio_across_every_container(self, tmp_path: Path, ext: str) -> None:
        """Every h264 box: two-audio attach either errors friendly or keeps both tracks."""
        from vidfix import attach
        from vidfix.exceptions import InvalidSpecError

        _skip_unreadable(ext)
        a1, a2 = self._two_audios(tmp_path)
        out = tmp_path / f"multi.{ext}"
        try:
            attach(self._base(tmp_path), out, audio=[a1, a2])
        except InvalidSpecError as exc:
            assert "audio track" in str(exc)
            return
        assert probe(out).audio_track_count >= 2
        assert _decodes(out)

    @pytest.mark.parametrize("ext", ["mp4", "mkv", "mov"])
    def test_three_audio_tracks(self, tmp_path: Path, ext: str) -> None:
        from vidfix import attach

        a1, a2 = self._two_audios(tmp_path)
        a3 = tmp_path / "fr.wav"
        generate(a3, duration="1", audio="tone")
        out = tmp_path / f"three.{ext}"
        attach(self._base(tmp_path), out, audio=[a1, a2, a3])
        assert probe(out).audio_track_count >= 3
        assert _decodes(out)

    def test_two_audios_onto_generated_clip_with_audio(self, tmp_path: Path) -> None:
        from vidfix import attach

        a1, a2 = self._two_audios(tmp_path)
        out = tmp_path / "multi.mkv"
        attach(self._base(tmp_path, audio="tone"), out, audio=[a1, a2])  # source track replaced
        assert probe(out).audio_track_count == 2

    @pytest.mark.parametrize("ext", SOFT_SUB_BOXES)
    def test_two_audios_and_soft_subs(self, tmp_path: Path, ext: str) -> None:
        from vidfix import attach

        a1, a2 = self._two_audios(tmp_path)
        out = tmp_path / f"both.{ext}"
        attach(self._base(tmp_path), out, audio=[a1, a2], subs=self._srt(tmp_path))
        assert probe(out).audio_track_count >= 2
        assert _has_subtitle(out)

    def test_two_audios_and_burn_subs(self, tmp_path: Path) -> None:
        from vidfix import attach
        from vidfix.core.generate import drawtext_available

        if not drawtext_available():
            pytest.skip("no drawtext/subtitles-capable FFmpeg on this machine")
        a1, a2 = self._two_audios(tmp_path)
        out = tmp_path / "burn.mkv"
        attach(self._base(tmp_path), out, audio=[a1, a2], subs=self._srt(tmp_path), burn=True)
        assert probe(out).audio_track_count >= 2

    def test_missing_attach_files_friendly(self, tmp_path: Path) -> None:
        from vidfix import attach
        from vidfix.exceptions import InvalidSpecError

        base = self._base(tmp_path)
        with pytest.raises(InvalidSpecError, match="File not found"):
            attach(base, tmp_path / "o.mp4", audio=tmp_path / "nope.wav")
        with pytest.raises(InvalidSpecError, match="File not found"):
            attach(base, tmp_path / "o.mkv", subs=tmp_path / "nope.srt")

    def test_cli_two_audios(self, tmp_path: Path) -> None:
        a1, a2 = self._two_audios(tmp_path)
        out = tmp_path / "cli.mkv"
        _run_cli(
            ["attach", str(self._base(tmp_path)),
             "--audio", str(a1), "--audio", str(a2), "-o", str(out)]
        )  # fmt: skip
        assert probe(out).audio_track_count >= 2


class TestMxfFrameRate:
    """MXF is broadcast-only: non-standard rates fail cleanly, standard ones work."""

    @pytest.mark.parametrize("fps", ["15", "12", "20"])
    def test_non_broadcast_rejected(self, tmp_path: Path, fps: str) -> None:
        from vidfix.exceptions import InvalidSpecError

        with pytest.raises(InvalidSpecError, match="broadcast frame rate"):
            generate(tmp_path / "bad.mxf", fps=fps, duration="0.5", res="160x120", audio="none")

    @pytest.mark.parametrize("fps", ["25", "30", "50"])
    def test_broadcast_accepted(self, tmp_path: Path, fps: str) -> None:
        out = tmp_path / "ok.mxf"
        generate(out, fps=fps, duration="0.5", res="160x120", audio="none")
        assert probe(out).video_codec == "mpeg2video"


class TestAudioAndPictureGeneration:
    def test_audio_only_wav(self, tmp_path: Path) -> None:
        out = tmp_path / "tone.wav"
        generate(out, duration="1")
        info = probe(out)
        assert info.video_codec == "none"
        assert info.duration == pytest.approx(1.0, abs=0.1)
        assert info.audio is not None

    def test_audio_layout_5_1(self, tmp_path: Path) -> None:
        out = tmp_path / "surround.mp4"
        generate(out, duration="1", res="160x120", layout="5.1")
        info = probe(out)
        assert info.audio is not None
        assert info.audio.channels == 6

    def test_audio_layout_left_is_stereo_pair(self, tmp_path: Path) -> None:
        out = tmp_path / "left.wav"
        generate(out, duration="1", layout="left")
        info = probe(out)
        assert info.audio is not None
        assert info.audio.channels == 2

    def test_picture_png(self, tmp_path: Path) -> None:
        out = tmp_path / "card.png"
        generate(out, res="160x120")
        info = probe(out)
        assert (info.width, info.height) == (160, 120)
        assert info.duration == 0.0

    def test_convert_audio_layout_mono(self, tiny_clip: Path, tmp_path: Path) -> None:
        from vidfix import convert

        out = tmp_path / "mono.mp4"
        convert(tiny_clip, out, layout="mono")
        info = probe(out)
        assert info.audio is not None
        assert info.audio.channels == 1


def _mean_volume_db(path: Path) -> float:
    """Average loudness of a file's audio track, straight from FFmpeg."""
    import subprocess

    from vidfix.core.ffmpeg import FFmpegRunner

    result = subprocess.run(
        [FFmpegRunner().ffmpeg_path, "-i", str(path), "-af", "volumedetect", "-f", "null", "-"],
        capture_output=True,
        text=True,
    )
    line = next(line for line in result.stderr.splitlines() if "mean_volume" in line)
    return float(line.split("mean_volume:")[1].split("dB")[0])


class TestSilentAudio:
    """`--audio silence` must write a real track that carries no sound."""

    def test_generate_silence_is_inaudible(self, tmp_path: Path) -> None:
        out = tmp_path / "mute.mp4"
        generate(out, duration="1", res="160x120", audio="silence")
        info = probe(out)
        assert info.audio is not None
        assert _mean_volume_db(out) < -80

    def test_generate_silence_matches_tone_channels(self, tmp_path: Path) -> None:
        tone, silence = tmp_path / "tone.mp4", tmp_path / "silence.mp4"
        generate(tone, duration="1", res="160x120", audio="tone")
        generate(silence, duration="1", res="160x120", audio="silence")
        assert probe(tone).audio.channels == probe(silence).audio.channels  # type: ignore[union-attr]

    def test_convert_silence_is_inaudible(self, tiny_clip: Path, tmp_path: Path) -> None:
        from vidfix import convert

        out = tmp_path / "mute_convert.mp4"
        convert(tiny_clip, out, audio="silence")
        assert probe(out).audio is not None
        assert _mean_volume_db(out) < -80

    @pytest.mark.parametrize("layout", ["mono", "stereo", "5.1"])
    def test_silence_honours_layout(self, tmp_path: Path, layout: str) -> None:
        out = tmp_path / f"mute_{layout}.mp4"
        generate(out, duration="1", res="160x120", audio="silence", layout=layout)
        info = probe(out)
        assert info.audio is not None
        assert info.audio.channels == {"mono": 1, "stereo": 2, "5.1": 6}[layout]
        assert _mean_volume_db(out) < -80


class TestCliOptionSweep:
    """Options that only the CLI exposes, exercised end to end with real FFmpeg."""

    @pytest.mark.parametrize(
        "pattern", ["smpte", "color-bars", "testsrc", "gradient", "solid:red", "solid:#00ff00"]
    )
    def test_generate_pattern(self, tmp_path: Path, pattern: str) -> None:
        out = tmp_path / "pat.mp4"
        _run_cli(["generate", "-o", str(out), "--duration", "0.5", "--res", "160x120",
                  "--pattern", pattern, "--audio", "none"])  # fmt: skip
        assert probe(out).video_codec == "h264"

    @pytest.mark.parametrize(
        ("preset", "fps"),
        [
            ("df30", 29.97),
            ("df60", 59.94),
            ("pal25", 25.0),
            ("pal50", 50.0),
            ("ndf25", 25.0),
            ("ndf30", 29.97),
            ("ndf60", 59.94),
            ("film24", 24.0),
            ("film23976", 23.976),
        ],
    )
    def test_generate_preset_rate(self, tmp_path: Path, preset: str, fps: float) -> None:
        out = tmp_path / f"{preset}.mp4"
        _run_cli(["generate", "-o", str(out), "--duration", "0.5", "--res", "160x120",
                  "--preset", preset, "--audio", "none"])  # fmt: skip
        assert probe(out).fps_float == pytest.approx(fps, abs=0.01)

    def test_variants_codec_and_jobs(self, tiny_clip: Path, tmp_path: Path) -> None:
        outdir = tmp_path / "variants"
        _run_cli(["variants", str(tiny_clip), "-o", str(outdir), "--fps", "25,30",
                  "--res", "160x120", "--codec", "h265", "--jobs", "2"])  # fmt: skip
        made = sorted(outdir.glob("*.mp4"))
        assert len(made) == 2
        assert all(probe(path).video_codec == "hevc" for path in made)

    def test_verify_json_and_tolerances(self, tiny_clip: Path) -> None:
        import json

        from typer.testing import CliRunner

        from vidfix.cli import app

        runner = CliRunner()
        loose = runner.invoke(
            app, ["verify", str(tiny_clip), "--duration", "1.2", "--duration-tolerance", "0.5"]
        )
        assert loose.exit_code == 0
        strict = runner.invoke(
            app, ["verify", str(tiny_clip), "--duration", "1.2", "--duration-tolerance", "0.05"]
        )
        assert strict.exit_code == 1
        as_json = runner.invoke(app, ["verify", str(tiny_clip), "--fps", "30", "--json"])
        assert json.loads(as_json.output)["passed"] is True

    def test_info_json_and_track_count(self, tiny_clip: Path, tmp_path: Path) -> None:
        import json

        from typer.testing import CliRunner

        from vidfix import attach
        from vidfix.cli import app

        runner = CliRunner()
        payload = json.loads(runner.invoke(app, ["info", str(tiny_clip), "--json"]).output)
        assert payload["video_codec"] == "h264"
        assert payload["audio"]["channels"] == 1

        extra = tmp_path / "extra.m4a"
        generate(extra, duration="1")
        dual = tmp_path / "dual.mkv"
        attach(tiny_clip, dual, audio=[extra, extra])
        table = runner.invoke(app, ["info", str(dual)])
        assert "2 tracks" in table.output

    def test_format_missing_input_is_friendly(self, tmp_path: Path) -> None:
        from typer.testing import CliRunner

        from vidfix.cli import app

        result = CliRunner().invoke(app, ["format", str(tmp_path / "ghost.mp4"), "-o",
                                          str(tmp_path / "out.png")])  # fmt: skip
        assert result.exit_code == 1
        assert "File not found" in result.output


class TestWizardEndToEnd:
    """The bare-`vidfix` wizard, driven by real answers on stdin, with real FFmpeg."""

    def _wizard(self, answers: list[str], cwd: Path):
        import os

        from typer.testing import CliRunner

        from vidfix.cli import app

        here = os.getcwd()
        os.chdir(cwd)
        try:
            return CliRunner().invoke(app, [], input="\n".join(answers) + "\n")
        finally:
            os.chdir(here)

    def test_generate_flow_writes_the_file(self, tmp_path: Path) -> None:
        result = self._wizard(
            ["generate", "video", "wiz.mkv", "smpte", "none", "25", "1", "160x120",
             "", "silence", "mono", "", "n", "n", "run"],
            tmp_path,
        )  # fmt: skip
        assert result.exit_code == 0, result.output
        assert "equivalent command:" in result.output
        info = probe(tmp_path / "wiz.mkv")
        assert info.fps == "25"
        assert info.audio is not None and info.audio.channels == 1

    def test_bad_answer_reprompts_then_succeeds(self, tmp_path: Path) -> None:
        result = self._wizard(
            ["generate", "video", "retry.mp4", "smpte", "none", "quick", "25", "1", "160x120",
             "", "none", "", "n", "n", "run"],
            tmp_path,
        )  # fmt: skip
        assert result.exit_code == 0, result.output
        assert "Cannot parse" in result.output
        assert probe(tmp_path / "retry.mp4").fps == "25"

    def test_broadcast_extras_write_xdcam_1080i(self, tmp_path: Path) -> None:
        result = self._wizard(
            ["generate", "video", "wiz.mxf", "smpte", "none", "25", "1", "1080p",
             "xdcam", "tone", "stereo", "", "y", "y", "10:00:00:00", "n", "", "", "", "n", "run"],
            tmp_path,
        )  # fmt: skip
        assert result.exit_code == 0, result.output
        assert "interlaced" in result.output and "start timecode" in result.output
        info = probe(tmp_path / "wiz.mxf")
        assert (info.pix_fmt, info.field_order, info.timecode) == ("yuv422p", "tff", "10:00:00:00")

    def test_numbers_work_as_answers(self, tmp_path: Path) -> None:
        result = self._wizard(
            ["1", "2", "num.ogg", "1", "2", "1s", "", "1"],
            tmp_path,
        )  # fmt: skip
        assert result.exit_code == 0, result.output
        assert "Ready to generate" in result.output
        info = probe(tmp_path / "num.ogg")
        assert info.audio is not None and info.audio.channels == 2

    def test_cancel_writes_nothing(self, tmp_path: Path) -> None:
        result = self._wizard(
            ["generate", "audio-only", "no.wav", "", "", "", "", "cancel"], tmp_path
        )
        assert result.exit_code == 0, result.output
        assert "nothing was written" in result.output
        assert not (tmp_path / "no.wav").exists()


TIMECODE_BOXES = ["mp4", "mov", "mxf", "mkv", "webm", "avi", "flv", "wmv", "ogv"]


def _banner_probe(path: Path) -> str | None:
    """Start timecode as the ffmpeg-banner fallback reads it (no ffprobe)."""
    from vidfix.core.ffmpeg import FFmpegRunner

    return probe(path, runner=FFmpegRunner(ffprobe_path="")).timecode


class TestBroadcastAudioAndTimecode:
    @pytest.mark.parametrize("ext", ["mp4", "mov", "mkv", "webm", "wav", "mp3"])
    def test_generated_tone_is_48k(self, tmp_path: Path, ext: str) -> None:
        from vidfix import verify

        out = tmp_path / f"tone.{ext}"
        generate(out, fps="25", duration="1", res="160x120")
        assert verify(out, sample_rate=48000, channels=1, audio_tracks=1).passed
        assert _decodes(out)

    def test_converted_silence_is_48k(self, tiny_clip: Path, tmp_path: Path) -> None:
        from vidfix import convert

        out = tmp_path / "quiet.mov"
        convert(tiny_clip, out, audio="silence")
        assert probe(out).audio is not None
        assert probe(out).audio.sample_rate == 48000  # type: ignore[union-attr]

    @pytest.mark.parametrize("ext", TIMECODE_BOXES)
    def test_generate_stores_start_tc(self, tmp_path: Path, ext: str) -> None:
        from vidfix import verify

        out = tmp_path / f"tc.{ext}"
        generate(out, fps="29.97", duration="1", res="160x120", start_tc="01:00:00;00")
        assert verify(out, start_tc="01:00:00;00").passed
        assert _banner_probe(out) == "01:00:00;00"
        assert _decodes(out)

    def test_non_drop_start_tc_in_mxf(self, tmp_path: Path) -> None:
        from vidfix import verify

        out = tmp_path / "pal.mxf"
        generate(out, fps="25", duration="1", res="1280x720", start_tc="10:00:00:00")
        result = verify(out, start_tc="10:00:00:00", sample_rate=48000, pix_fmt="yuv420p")
        assert result.passed
        assert _decodes(out)

    def test_convert_keeps_start_tc_on_copy_and_reencode(
        self, tiny_clip: Path, tmp_path: Path
    ) -> None:
        from vidfix import convert

        copied = tmp_path / "copy.mp4"
        assert convert(tiny_clip, copied, duration="0.5", start_tc="02:00:00:00").stream_copy
        assert probe(copied).timecode == "02:00:00:00"
        encoded = tmp_path / "enc.mov"
        convert(tiny_clip, encoded, fps="25", start_tc="03:00:00:24")
        assert probe(encoded).timecode == "03:00:00:24"
        assert _decodes(encoded)

    def test_plain_file_has_no_start_tc(self, tiny_clip: Path) -> None:
        from vidfix import verify

        assert probe(tiny_clip).timecode is None
        assert not verify(tiny_clip, start_tc="00:00:00:00").passed

    def test_burn_in_starts_from_start_tc(self, tmp_path: Path) -> None:
        from vidfix.core.generate import drawtext_available

        if not drawtext_available():
            pytest.skip("no FFmpeg with drawtext on this machine")
        out = tmp_path / "burn.mov"
        generate(
            out, fps="29.97", duration="1", res="320x240", timecode=True, start_tc="01:00:00;00"
        )
        assert probe(out).timecode == "01:00:00;00"
        assert _decodes(out)

    def test_cli_round_trip(self, tmp_path: Path) -> None:
        from typer.testing import CliRunner

        from vidfix import cli

        out = tmp_path / "cli.mxf"
        cli_runner = CliRunner()
        made = cli_runner.invoke(
            cli.app,
            [
                *("generate", "-o", str(out), "--fps", "25", "--duration", "1", "--res", "720p"),
                *("--start-tc", "10:00:00:00"),
            ],
        )
        assert made.exit_code == 0, made.output
        checked = cli_runner.invoke(
            cli.app,
            [
                *("verify", str(out), "--start-tc", "10:00:00:00", "--sample-rate", "48000"),
                *("--channels", "1", "--audio-tracks", "1"),
            ],
        )
        assert checked.exit_code == 0, checked.output
        shown = cli_runner.invoke(cli.app, ["info", str(out)])
        assert "10:00:00:00" in shown.output


INTERLACED_PAIRS = [
    ("h264", "mp4"),
    ("h264", "mov"),
    ("h264", "avi"),
    ("mpeg2", "mxf"),
    ("mpeg2", "mpg"),
    ("xdcam", "mxf"),
]


class TestBroadcastInterlacedAndXdcam:
    @pytest.mark.parametrize(("codec", "ext"), INTERLACED_PAIRS)
    def test_interlaced_reads_back_top_field_first(
        self, tmp_path: Path, codec: str, ext: str
    ) -> None:
        from vidfix import verify

        out = tmp_path / f"i.{ext}"
        generate(out, fps="25", duration="0.5", res="1080p", codec=codec, interlaced=True)
        assert verify(out, field_order="tff").passed
        assert _decodes(out)

    def test_interlaced_ts_writes(self, tmp_path: Path) -> None:
        out = tmp_path / "i.ts"
        generate(out, fps="25", duration="0.5", res="320x240", interlaced=True)
        assert out.stat().st_size > 0

    def test_progressive_by_default(self, tiny_clip: Path) -> None:
        from vidfix import verify

        assert verify(tiny_clip, field_order="progressive").passed

    def test_xdcam_1080i5994_profile(self, tmp_path: Path) -> None:
        from vidfix import verify

        out = tmp_path / "xdcam.mxf"
        generate(
            out,
            fps="29.97",
            duration="1",
            res="1080p",
            codec="xdcam",
            interlaced=True,
            layout="stereo",
            start_tc="01:00:00;00",
        )
        result = verify(
            out,
            codec="xdcam",
            res="1920x1080",
            pix_fmt="yuv422p",
            field_order="tff",
            sample_rate=48000,
            channels=2,
            start_tc="01:00:00;00",
        )
        assert result.passed, result.checks
        info = probe(out)
        assert info.audio is not None and info.audio.codec == "pcm_s24le"
        assert info.bitrate is not None and info.bitrate > 40_000_000
        assert _decodes(out)

    def test_xdcam_reads_without_ffprobe(self, tmp_path: Path) -> None:
        from vidfix.core.ffmpeg import FFmpegRunner

        out = tmp_path / "x.mxf"
        generate(out, fps="25", duration="0.5", res="1080p", codec="xdcam", interlaced=True)
        info = probe(out, runner=FFmpegRunner(ffprobe_path=""))
        assert (info.video_codec, info.pix_fmt, info.field_order) == (
            "mpeg2video",
            "yuv422p",
            "tff",
        )

    def test_convert_to_xdcam_1080i(self, tmp_path: Path) -> None:
        from vidfix import convert, verify

        source = tmp_path / "src.mp4"
        generate(source, fps="25", duration="1", res="640x360", pattern="testsrc")
        out = tmp_path / "out.mxf"
        plan = convert(
            source, out, res="1080p", codec="xdcam", interlaced=True, start_tc="10:00:00:00"
        )
        assert not plan.stream_copy
        assert verify(
            out, res="1080p", pix_fmt="yuv422p", field_order="tff", start_tc="10:00:00:00"
        ).passed
        assert _decodes(out)

    def test_presets_end_to_end(self, tmp_path: Path) -> None:
        from typer.testing import CliRunner

        from vidfix import cli

        out = tmp_path / "p.mxf"
        cli_runner = CliRunner()
        made = cli_runner.invoke(
            cli.app, ["generate", "-o", str(out), "--preset", "xdcam-1080i50", "--duration", "1"]
        )
        assert made.exit_code == 0, made.output
        checked = cli_runner.invoke(
            cli.app,
            ["verify", str(out), "--codec", "xdcam", "--field-order", "tff", "--fps", "25"],
        )
        assert checked.exit_code == 0, checked.output
        shown = cli_runner.invoke(cli.app, ["info", str(out)])
        assert "interlaced (top field first)" in shown.output

    def test_swapped_field_order_file_still_probes(self, tmp_path: Path) -> None:
        """Files that report 'top coded first (swapped)' keep their video stream."""
        from vidfix.core.ffmpeg import FFmpegRunner

        out = tmp_path / "swapped.mkv"
        runner = FFmpegRunner()
        runner.run(
            ["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=0.5",
             "-vf", "setfield=tff", "-c:v", "libx264", "-flags", "+ildct+ilme", str(out)]
        )  # fmt: skip
        info = probe(out, runner=FFmpegRunner(ffprobe_path=""))
        assert (info.video_codec, info.resolution, info.field_order) == ("h264", "320x240", "tff")


XDCAM_COMBOS = [
    ("1080p", rate, interlaced)
    for rate in ("23.976", "25", "29.97")
    for interlaced in (False, True)
    if not (interlaced and rate == "23.976")
] + [("720p", rate, False) for rate in ("50", "59.94")]


def _probe_runners() -> list[str]:
    import shutil

    return ["banner", *(["ffprobe"] if shutil.which("ffprobe") else [])]


def _runner(kind: str) -> object:
    from vidfix.core.ffmpeg import FFmpegRunner

    return FFmpegRunner(ffprobe_path="") if kind == "banner" else FFmpegRunner()


class TestReviewFixesRealFfmpeg:
    @pytest.mark.parametrize(("res", "fps", "interlaced"), XDCAM_COMBOS)
    def test_every_xdcam_format_writes_and_verifies(
        self, tmp_path: Path, res: str, fps: str, interlaced: bool
    ) -> None:
        from vidfix import verify

        out = tmp_path / "x.mxf"
        generate(out, fps=fps, duration="0.5", res=res, codec="xdcam", interlaced=interlaced)
        for kind in _probe_runners():
            result = verify(
                out,
                codec="xdcam",
                fps=fps,
                field_order="tff" if interlaced else "progressive",
                runner=_runner(kind),  # type: ignore[arg-type]
            )
            assert result.passed, (kind, result.checks)
        assert _decodes(out)

    @pytest.mark.parametrize(
        ("res", "fps"),
        [("1080p", "50"), ("1080p", "59.94"), ("1080p", "30"), ("720p", "60"), ("480p", "25")],
    )
    def test_xdcam_refuses_non_xdcam_format_before_writing(
        self, tmp_path: Path, res: str, fps: str
    ) -> None:
        from vidfix.exceptions import InvalidSpecError

        out = tmp_path / "x.mxf"
        with pytest.raises(InvalidSpecError, match="XDCAM HD422"):
            generate(out, fps=fps, duration="0.5", res=res, codec="xdcam")
        assert not out.exists()

    def test_plain_mpeg2_is_not_xdcam(self, tmp_path: Path) -> None:
        from vidfix import verify

        out = tmp_path / "m.mxf"
        generate(out, fps="25", duration="0.5", res="1080p", codec="mpeg2")
        for kind in _probe_runners():
            runner = _runner(kind)
            assert not verify(out, codec="xdcam", runner=runner).passed  # type: ignore[arg-type]
            assert verify(out, codec="mpeg2", runner=runner).passed  # type: ignore[arg-type]

    def test_convert_trim_to_xdcam_reencodes(self, tmp_path: Path) -> None:
        from vidfix import convert, verify

        source = tmp_path / "m.mxf"
        generate(source, fps="25", duration="2", res="1080p", codec="mpeg2")
        out = tmp_path / "x.mxf"
        plan = convert(source, out, codec="xdcam", duration="1")
        assert not plan.stream_copy
        assert verify(out, codec="xdcam", duration=1.0, pix_fmt="yuv422p").passed
        assert _decodes(out)

    @pytest.mark.parametrize("ext", ["ogv", "webm", "mp4", "mov", "mkv", "mxf", "avi"])
    def test_progressive_files_verify_progressive(self, tmp_path: Path, ext: str) -> None:
        from vidfix import verify

        out = tmp_path / f"p.{ext}"
        generate(out, fps="25", duration="0.5", res="320x240")
        for kind in _probe_runners():
            result = verify(out, field_order="progressive", runner=_runner(kind))  # type: ignore[arg-type]
            assert result.passed, (ext, kind, result.checks)

    @pytest.mark.parametrize(
        ("flag", "ext", "field_order"),
        [
            ("--progressive", "mkv", "progressive"),
            ("--progressive", "mp4", "progressive"),
            ("--interlaced", "mp4", "tff"),
            (None, "mp4", "tff"),
        ],
    )
    def test_preset_interlace_override(
        self, tmp_path: Path, flag: str | None, ext: str, field_order: str
    ) -> None:
        from vidfix import verify

        out = tmp_path / f"b.{ext}"
        _run_cli(
            ["generate", "--preset", "broadcast-1080i", "--duration", "0.5",
             *([flag] if flag else []), "-o", str(out)]
        )  # fmt: skip
        assert verify(out, field_order=field_order, res="1920x1080").passed
        assert _decodes(out)


class TestSecondReviewRealFfmpeg:
    def test_23976_source_converts_to_xdcam_without_ffprobe(self, tmp_path: Path) -> None:
        from vidfix import convert, verify
        from vidfix.core.ffmpeg import FFmpegRunner

        source = tmp_path / "s.mxf"
        generate(source, fps="23.976", duration="1", res="1080p", codec="mpeg2")
        banner_only = FFmpegRunner(ffprobe_path="")
        assert probe(source, runner=banner_only).fps == "24000/1001"
        out = tmp_path / "x.mxf"
        convert(source, out, codec="xdcam", runner=banner_only)
        result = verify(out, codec="xdcam", fps="23.976", runner=banner_only)
        assert result.passed, result.checks
        assert _decodes(out)

    @pytest.mark.parametrize("fps", ["23.976", "24", "30", "50", "59.94", "60"])
    @pytest.mark.parametrize(
        ("codec", "ext"), [("h264", "mp4"), ("mpeg2", "mpg"), ("xdcam", "mxf")]
    )
    def test_interlaced_refused_at_other_rates(
        self, tmp_path: Path, codec: str, ext: str, fps: str
    ) -> None:
        from vidfix.exceptions import InvalidSpecError

        out = tmp_path / f"i.{ext}"
        with pytest.raises(InvalidSpecError, match="runs at"):
            generate(out, fps=fps, duration="0.5", res="1080p", codec=codec, interlaced=True)
        assert not out.exists()

    @pytest.mark.parametrize("fps", ["25", "29.97"])
    @pytest.mark.parametrize(
        ("codec", "ext"), [("h264", "mp4"), ("mpeg2", "mpg"), ("xdcam", "mxf")]
    )
    def test_interlaced_writes_at_25_and_2997(
        self, tmp_path: Path, codec: str, ext: str, fps: str
    ) -> None:
        from vidfix import verify

        out = tmp_path / f"i.{ext}"
        generate(out, fps=fps, duration="0.5", res="1080p", codec=codec, interlaced=True)
        assert verify(out, field_order="tff", fps=fps).passed
        assert _decodes(out)


LOUDNESS_OFFSET = {"mono": -3.05, "stereo": -0.05, "5.1": 4.65}


class TestLineUpToneRealFfmpeg:
    @pytest.mark.parametrize("level", [-18.0, -20.0, -12.0])
    @pytest.mark.parametrize("layout", ["mono", "stereo", "5.1"])
    @pytest.mark.parametrize("ext", ["wav", "mp4", "mxf", "mkv", "webm"])
    def test_level_reads_back_as_loudness(
        self, tmp_path: Path, ext: str, layout: str, level: float
    ) -> None:
        from vidfix import verify

        out = tmp_path / f"tone.{ext}"
        generate(out, fps="25", duration="1.5", res="160x120", layout=layout, tone_level=level)
        want = level + LOUDNESS_OFFSET[layout]
        result = verify(out, loudness=want, loudness_tolerance=0.5)
        assert result.passed, result.checks
        assert _decodes(out)

    @pytest.mark.parametrize("layout", ["stereo", "5.1", "7.1"])
    def test_every_channel_at_the_level(self, tmp_path: Path, layout: str) -> None:
        from vidfix.core.ffmpeg import FFmpegRunner

        out = tmp_path / "tone.wav"
        generate(out, duration="1", layout=layout, tone_level=-20)
        stats = FFmpegRunner().run(["-i", str(out), "-af", "astats", "-f", "null", "-"]).stderr
        peaks = [
            float(line.rsplit(" ", 1)[1]) for line in stats.splitlines() if "Peak level dB" in line
        ]
        channel_peaks = peaks[:-1]
        assert len(channel_peaks) == {"stereo": 2, "5.1": 6, "7.1": 8}[layout]
        assert all(abs(peak + 20) < 0.05 for peak in channel_peaks)

    def test_convert_tone_level(self, tmp_path: Path, tiny_clip: Path) -> None:
        from vidfix import convert, verify

        out = tmp_path / "toned.mp4"
        convert(tiny_clip, out, audio="tone", layout="stereo", tone_level=-20)
        assert verify(out, loudness=-20.05, loudness_tolerance=0.5).passed
        assert _decodes(out)

    def test_wrong_loudness_fails_and_silent_file_fails(self, tmp_path: Path) -> None:
        from vidfix import verify

        loud = tmp_path / "loud.wav"
        generate(loud, duration="1.5", layout="stereo")
        assert not verify(loud, loudness=-23).passed
        mute = tmp_path / "mute.mp4"
        generate(mute, duration="1", res="160x120", audio="none")
        check = verify(mute, loudness=-23).checks[0]
        assert (check.passed, check.actual) == (False, "no audio")
        quiet = tmp_path / "quiet.wav"
        generate(quiet, duration="1.5", audio="silence")
        assert verify(quiet, loudness=-23).checks[0].actual == "-inf LUFS"


def _luma(path: Path, at: float) -> float:
    from vidfix.core.ffmpeg import FFmpegRunner

    stderr = FFmpegRunner().run(
        ["-i", str(path), "-ss", str(at), "-frames:v", "1", "-vf",
         "signalstats,metadata=print:key=lavfi.signalstats.YAVG", "-f", "null", "-"]
    ).stderr  # fmt: skip
    return float(stderr.rsplit("lavfi.signalstats.YAVG=", 1)[1].split()[0])


class TestSlateRealFfmpeg:
    @pytest.mark.parametrize("ext", ["mp4", "mov", "mkv", "mxf", "webm", "ts"])
    def test_slate_card_then_bars(self, tmp_path: Path, ext: str) -> None:
        from vidfix.core.generate import drawtext_available

        if not drawtext_available():
            pytest.skip("no drawtext-capable FFmpeg on this machine")
        out = tmp_path / f"slate.{ext}"
        start_tc = None if ext == "ts" else "10:00:00:00"
        generate(out, fps="25", duration="3", res="640x360", slate=True, start_tc=start_tc)
        assert probe(out).duration == pytest.approx(3.0, abs=0.15)
        assert _luma(out, 0.5) < 40 < _luma(out, 2.5)
        assert _decodes(out)

    def test_short_clip_is_all_slate(self, tmp_path: Path) -> None:
        from vidfix.core.generate import drawtext_available

        if not drawtext_available():
            pytest.skip("no drawtext-capable FFmpeg on this machine")
        out = tmp_path / "short.mp4"
        generate(out, fps="25", duration="1", res="640x360", slate=True)
        assert _luma(out, 0.8) < 40

    @pytest.mark.parametrize("ext", ["wav", "png"])
    def test_slate_refused_without_video(self, tmp_path: Path, ext: str) -> None:
        from vidfix.exceptions import InvalidSpecError

        with pytest.raises(InvalidSpecError, match="slate"):
            generate(tmp_path / f"x.{ext}", slate=True)


COLOR_COMBOS = [
    ("mp4", "h264"), ("mp4", "h265"), ("mp4", "vp9"), ("mov", "prores"), ("mov", "h264"),
    ("mkv", "h264"), ("mkv", "vp9"), ("webm", "vp9"), ("mxf", "mpeg2"), ("mxf", "xdcam"),
    ("ts", "h264"), ("mpg", "mpeg2"), ("avi", "h264"), ("flv", "h264"), ("m4v", "h264"),
    ("3gp", "h264"), ("wmv", "h264"),
]  # fmt: skip


class TestHdColorRealFfmpeg:
    @pytest.mark.parametrize("kind", _probe_runners())
    @pytest.mark.parametrize(("ext", "codec"), COLOR_COMBOS)
    def test_hd_reads_back_bt709(self, tmp_path: Path, ext: str, codec: str, kind: str) -> None:
        from vidfix import verify

        out = tmp_path / f"hd.{ext}"
        generate(out, fps="25", duration="0.5", res="1080p", codec=codec)
        result = verify(out, color="bt709", color_range="tv", runner=_runner(kind))  # type: ignore[arg-type]
        assert result.passed, result.checks
        assert _decodes(out)

    def test_ogv_cannot_carry_tags(self, tmp_path: Path) -> None:
        from vidfix import verify

        out = tmp_path / "hd.ogv"
        generate(out, fps="25", duration="0.5", res="1080p")
        assert not verify(out, color="bt709").passed

    @pytest.mark.parametrize("res", ["640x360", "720x576"])
    def test_sd_tagged_sd_standard(self, tmp_path: Path, res: str) -> None:
        out = tmp_path / "sd.mp4"
        generate(out, fps="25", duration="0.5", res=res)
        assert probe(out).color == "smpte170m/smpte170m/smpte170m"

    def test_interlaced_hd_keeps_both(self, tmp_path: Path) -> None:
        from vidfix import verify

        out = tmp_path / "i.mxf"
        generate(out, fps="25", duration="0.5", res="1080p", codec="xdcam", interlaced=True)
        assert verify(out, color="bt709", field_order="tff").passed


class TestConvertColorRealFfmpeg:
    @pytest.mark.parametrize(
        ("res", "std"), [("1080p", "bt709"), ("720p", "bt709"), ("640x360", "smpte170m")]
    )
    @pytest.mark.parametrize("ext", ["mp4", "mov", "mkv", "webm", "mxf"])
    def test_convert_tags_output_standard(
        self, tmp_path: Path, tiny_clip: Path, ext: str, res: str, std: str
    ) -> None:
        from vidfix import convert, verify

        out = tmp_path / f"c.{ext}"
        fps = "25" if ext == "mxf" else None
        convert(tiny_clip, out, res=res, fps=fps)
        assert verify(out, color=std, color_range="tv").passed
        assert _decodes(out)

    def test_hd_to_sd_drops_hd_tag(self, tmp_path: Path) -> None:
        from vidfix import convert, verify

        hd = tmp_path / "hd.mp4"
        generate(hd, fps="25", duration="0.5", res="1080p")
        sd = tmp_path / "sd.mp4"
        convert(hd, sd, res="640x360")
        assert verify(sd, color="smpte170m").passed

    @pytest.mark.parametrize("res", ["720x480", "720x576"])
    def test_sd_generate_passes_smpte170m(self, tmp_path: Path, res: str) -> None:
        from vidfix import verify

        out = tmp_path / "sd.mp4"
        generate(out, fps="25", duration="0.5", res=res)
        assert verify(out, color="smpte170m", color_range="tv").passed


class TestDeliveryChecksRealFfmpeg:
    @pytest.mark.parametrize(("level", "limit", "passed"), [(-18, -1, True), (-0.5, -1, False)])
    def test_true_peak(self, tmp_path: Path, level: float, limit: float, passed: bool) -> None:
        from vidfix import verify

        out = tmp_path / "tp.wav"
        generate(out, duration="1.5", layout="stereo", tone_level=level)
        assert verify(out, true_peak=limit).passed is passed

    @pytest.mark.parametrize("pattern", ["smpte", "gradient"])
    @pytest.mark.parametrize("ext", ["mp4", "mxf", "mov", "mpg"])
    def test_vidfix_output_is_legal_and_clean(self, tmp_path: Path, pattern: str, ext: str) -> None:
        from vidfix import verify

        out = tmp_path / f"bars.{ext}"
        generate(out, fps="25", duration="2.5", res="1080p", pattern=pattern)
        result = verify(out, legal=True, no_black=True, no_silence=True)
        assert result.passed, result.checks

    def test_xdcam_and_prores_are_legal(self, tmp_path: Path) -> None:
        from vidfix import verify

        xd = tmp_path / "x.mxf"
        generate(xd, fps="25", duration="1", res="1080p", codec="xdcam", interlaced=True)
        pr = tmp_path / "p.mov"
        generate(pr, fps="25", duration="1", res="1080p", codec="prores")
        assert verify(xd, legal=True).passed and verify(pr, legal=True).passed

    def test_black_and_silence_found(self, tmp_path: Path) -> None:
        from vidfix import verify

        out = tmp_path / "black.mp4"
        generate(out, fps="25", duration="2", res="320x240", pattern="solid:black", audio="silence")
        by_name = {c.name: c for c in verify(out, no_black=True, no_silence=True).checks}
        assert not by_name["black"].passed and not by_name["silent"].passed
        assert by_name["black"].actual.startswith("1 found: 0.0-")

    def test_still_picture_is_frozen(self, tmp_path: Path) -> None:
        from vidfix import verify

        out = tmp_path / "still.mp4"
        generate(out, fps="25", duration="3", res="320x240", pattern="solid:gray")
        assert not verify(out, no_freeze=True).passed
        assert verify(tmp_path.joinpath("still.mp4"), no_black=True).passed

    def test_full_range_white_is_not_legal(self, tmp_path: Path) -> None:
        from vidfix import verify
        from vidfix.core.ffmpeg import FFmpegRunner

        out = tmp_path / "white.mp4"
        FFmpegRunner().run(
            ["-f", "lavfi", "-i", "color=white:s=320x240:d=1", "-vf",
             "scale=out_range=pc,format=yuvj420p", str(out)]
        )  # fmt: skip
        check = verify(out, legal=True).checks[0]
        assert not check.passed and "brightness" in check.actual

    def test_audio_only_counts_as_all_black(self, tmp_path: Path) -> None:
        from vidfix import verify

        out = tmp_path / "a.wav"
        generate(out, duration="1")
        assert not verify(out, no_black=True).passed


@pytest.fixture(scope="module")
def xdcam_8track(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """An 8 s interlaced XDCAM HD422 .mxf with 8 mono tracks."""
    out = tmp_path_factory.mktemp("keep") / "x.mxf"
    generate(
        out, fps="25", duration="8", res="1920x1080", codec="xdcam", interlaced=True,
        mono_tracks=8,
    )  # fmt: skip
    return out


class TestKeepsWhatWasNotAsked:
    @pytest.mark.parametrize("command", [["--duration", "3s"], ["--duration", "10s"]])
    def test_convert_keeps_xdcam_tracks_and_fields(
        self, xdcam_8track: Path, tmp_path: Path, command: list[str]
    ) -> None:
        out = tmp_path / "o.mxf"
        _run_cli(["convert", str(xdcam_8track), *command, "-o", str(out)])
        info = probe(out)
        assert (info.video_codec, info.pix_fmt) == ("mpeg2video", "yuv422p")
        assert info.field_order == "tff"
        assert info.audio_track_count == 8
        assert _decodes(out)

    def test_format_and_caption_keep_tracks(self, xdcam_8track: Path, tmp_path: Path) -> None:
        mov = tmp_path / "o.mov"
        _run_cli(["format", str(xdcam_8track), "-o", str(mov)])
        assert probe(mov).audio_track_count == 8
        assert probe(mov).pix_fmt == "yuv422p"
        from vidfix.core.generate import drawtext_available

        if drawtext_available():
            cap = tmp_path / "c.mxf"
            _run_cli(["caption", str(xdcam_8track), "--text", "hi", "-o", str(cap)])
            assert probe(cap).audio_track_count == 8
            assert _decodes(cap)

    def test_prores_trim_stays_prores(self, tmp_path: Path) -> None:
        src = tmp_path / "p.mov"
        generate(src, fps="25", duration="4", res="320x240", codec="prores")
        out = tmp_path / "o.mov"
        _run_cli(["convert", str(src), "--duration", "2s", "-o", str(out)])
        assert probe(out).video_codec == "prores"

    def test_subtitles_carry_over(self, tiny_clip: Path, tmp_path: Path) -> None:
        srt = tmp_path / "s.srt"
        srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n")
        subbed = tmp_path / "s.mp4"
        _run_cli(["attach", str(tiny_clip), "--subs", str(srt), "-o", str(subbed)])
        out = tmp_path / "o.mkv"
        _run_cli(["convert", str(subbed), "--fps", "25", "-o", str(out)])
        from vidfix.core.ffmpeg import FFmpegRunner

        stderr = FFmpegRunner().run(["-i", str(out)], check=False).stderr
        assert "Subtitle" in stderr

    def test_attach_subs_keeps_all_tracks(self, xdcam_8track: Path, tmp_path: Path) -> None:
        srt = tmp_path / "s.srt"
        srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n")
        out = tmp_path / "o.mkv"
        _run_cli(["attach", str(xdcam_8track), "--subs", str(srt), "-o", str(out)])
        info = probe(out)
        assert info.audio_track_count == 8
        assert (info.video_codec, info.pix_fmt) == ("mpeg2video", "yuv422p")
        assert _decodes(out)

    def test_prores_4444_stays_4444(self, tmp_path: Path) -> None:
        src = tmp_path / "p.mov"
        generate(src, fps="25", duration="2", res="320x240", codec="prores")
        hq = tmp_path / "hq.mov"
        from vidfix.core.ffmpeg import FFmpegRunner

        FFmpegRunner().run(
            ["-i", str(src), "-c:v", "prores_ks", "-profile:v", "4", "-pix_fmt", "yuv444p10le",
             "-c:a", "copy", str(hq)]
        )  # fmt: skip
        out = tmp_path / "o.mov"
        _run_cli(["convert", str(hq), "--fps", "30", "-o", str(out)])
        assert str(probe(out).pix_fmt).startswith("yuv444")


class TestCornerCasesRealFfmpeg:
    def test_unknown_solid_color_refused(self, tmp_path: Path) -> None:
        from vidfix.exceptions import InvalidSpecError

        with pytest.raises(InvalidSpecError, match="Unknown color"):
            generate(tmp_path / "o.mp4", pattern="solid:nope", duration="1")
        assert not (tmp_path / "o.mp4").exists()

    def test_empty_generate_text_refused(self, tmp_path: Path) -> None:
        from vidfix.core.generate import drawtext_available
        from vidfix.exceptions import InvalidSpecError

        if not drawtext_available():
            pytest.skip("no drawtext in this FFmpeg build")
        with pytest.raises(InvalidSpecError, match="Caption text is empty"):
            generate(tmp_path / "o.mp4", text="  ", duration="1")

    def test_attach_empty_srt_refused(self, tiny_clip: Path, tmp_path: Path) -> None:
        from typer.testing import CliRunner

        from vidfix.cli import app

        srt = tmp_path / "e.srt"
        srt.write_text("")
        result = CliRunner().invoke(
            app, ["attach", str(tiny_clip), "--subs", str(srt), "-o", str(tmp_path / "o.mkv")]
        )
        assert result.exit_code == 1
        assert "has no subtitles" in " ".join(result.output.split())
