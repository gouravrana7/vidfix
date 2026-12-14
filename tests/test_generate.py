"""Unit tests for generate command builders (no FFmpeg execution)."""

from __future__ import annotations

from fractions import Fraction

import pytest

from vidfix.core.duration import Resolution
from vidfix.core.generate import (
    build_generate_args,
    check_start_tc,
    timecode_filter,
    video_source,
)
from vidfix.exceptions import InvalidSpecError

FPS30 = Fraction(30)
DF30 = Fraction(30000, 1001)
RES = Resolution(1280, 720)


class TestVideoSource:
    def test_smpte(self) -> None:
        src = video_source("smpte", FPS30, 5.0, RES)
        assert src == "smptebars=size=1280x720:rate=30:duration=5.0"

    def test_drop_frame_rate_is_rational(self) -> None:
        src = video_source("testsrc", DF30, 1.0, RES)
        assert "rate=30000/1001" in src
        assert src.startswith("testsrc2=")

    def test_solid_color(self) -> None:
        src = video_source("solid:red", FPS30, 2.0, RES)
        assert src.startswith("color=color=red:")

    def test_solid_hex(self) -> None:
        assert "color=color=#ff0000" in video_source("solid:#ff0000", FPS30, 2.0, RES)

    @pytest.mark.parametrize("pattern", ["nope", "solid:", "solid:re;d"])
    def test_invalid(self, pattern: str) -> None:
        with pytest.raises(InvalidSpecError):
            video_source(pattern, FPS30, 1.0, RES)


class TestTimecodeFilter:
    def test_with_font(self) -> None:
        f = timecode_filter(FPS30, "/fonts/mono.ttf")
        assert "fontfile='/fonts/mono.ttf':" in f
        assert "%{" not in f

    def test_without_font(self) -> None:
        assert "fontfile" not in timecode_filter(FPS30, None)

    def test_windows_path_escaped(self) -> None:
        f = timecode_filter(FPS30, "C:\\Windows\\Fonts\\consola.ttf")
        assert "fontfile='C\\:/Windows/Fonts/consola.ttf':" in f

    def test_drop_frame_uses_semicolon(self) -> None:
        f = timecode_filter(DF30, None, drop_frame=True)
        assert "timecode='00\\:00\\:00\\;00'" in f
        assert "rate=30000/1001" in f

    def test_non_drop_uses_colon(self) -> None:
        f = timecode_filter(DF30, None, drop_frame=False)
        assert "timecode='00\\:00\\:00\\:00'" in f

    @pytest.mark.parametrize(
        ("fps", "sep"),
        [
            (Fraction(30000, 1001), "\\;"),
            (Fraction(60000, 1001), "\\;"),
            (Fraction(25), "\\:"),
            (Fraction(30), "\\:"),
            (Fraction(24000, 1001), "\\:"),
        ],
    )
    def test_auto_detect(self, fps: Fraction, sep: str) -> None:
        assert f"timecode='00\\:00\\:00{sep}00'" in timecode_filter(fps, None)

    def test_drop_frame_invalid_for_pal(self) -> None:
        with pytest.raises(InvalidSpecError, match=r"[Dd]rop-frame"):
            timecode_filter(Fraction(25), None, drop_frame=True)


class TestStartTimecode:
    @pytest.mark.parametrize(
        ("tc", "fps", "drop"),
        [
            ("01:00:00:00", FPS30, False),
            ("01:00:00;00", DF30, True),
            ("10:59:59:24", Fraction(25), False),
            ("00:10:00;00", DF30, True),
            ("00:01:00;02", DF30, True),
            ("00:01:00;04", Fraction(60000, 1001), True),
            ("23:59:59:29", DF30, False),
        ],
    )
    def test_valid(self, tc: str, fps: Fraction, drop: bool) -> None:
        assert check_start_tc(tc, fps, "out.mov") is drop

    @pytest.mark.parametrize(
        ("tc", "fps", "message"),
        [
            ("1:00:00:00", FPS30, "HH:MM:SS:FF"),
            ("01:00:00.00", FPS30, "HH:MM:SS:FF"),
            ("24:00:00:00", FPS30, "hours"),
            ("01:60:00:00", FPS30, "minutes"),
            ("01:00:60:00", FPS30, "seconds"),
            ("01:00:00:25", Fraction(25), "frame"),
            ("01:00:00;00", Fraction(25), "29.97"),
            ("00:01:00;01", DF30, "skips"),
            ("00:01:00;03", Fraction(60000, 1001), "skips"),
        ],
    )
    def test_invalid(self, tc: str, fps: Fraction, message: str) -> None:
        with pytest.raises(InvalidSpecError, match=message):
            check_start_tc(tc, fps, "out.mov")

    def test_conflicting_drop_frame_rejected(self) -> None:
        with pytest.raises(InvalidSpecError, match="drop-frame"):
            check_start_tc("01:00:00:00", DF30, "out.mov", drop_frame=True)
        with pytest.raises(InvalidSpecError, match="drop-frame"):
            check_start_tc("01:00:00;00", DF30, "out.mov", drop_frame=False)

    @pytest.mark.parametrize("output", ["out.ts", "out.mpg", "out.m4v", "out.wav", "out.png"])
    def test_container_without_timecode_rejected(self, output: str) -> None:
        with pytest.raises(InvalidSpecError, match="start timecode") as error:
            check_start_tc("01:00:00:00", FPS30, output)
        assert str(error.value).startswith(f"{output[3:]} files can't")

    def test_burn_in_starts_at_start_tc(self) -> None:
        f = timecode_filter(DF30, None, drop_frame=True, start="01:02:03;04")
        assert "timecode='01\\:02\\:03\\;04'" in f

    def test_generate_writes_start_tc_and_burn_in(self) -> None:
        args = build_generate_args("out.mov", DF30, 5.0, RES, timecode=True, start_tc="01:00:00;00")
        assert args[args.index("-timecode") + 1] == "01:00:00;00"
        vf = args[args.index("-vf") + 1]
        assert "timecode='01\\:00\\:00\\;00'" in vf

    def test_generate_start_tc_without_burn_in(self) -> None:
        args = build_generate_args("out.mxf", Fraction(25), 5.0, RES, start_tc="10:00:00:00")
        assert args[args.index("-timecode") + 1] == "10:00:00:00"
        assert "-vf" not in args

    def test_generate_start_tc_refused_for_audio_only(self) -> None:
        with pytest.raises(InvalidSpecError, match="start timecode"):
            build_generate_args("out.wav", FPS30, 5.0, RES, start_tc="01:00:00:00")


HD = Resolution(1920, 1080)


class TestBroadcastGenerate:
    def test_interlaced_marks_fields_and_encodes_them(self) -> None:
        args = build_generate_args("out.mp4", DF30, 5.0, HD, interlaced=True)
        assert args[args.index("-vf") + 1] == "setfield=tff"
        assert args[args.index("-flags") + 1] == "+ildct+ilme"

    def test_interlaced_after_burn_in(self) -> None:
        args = build_generate_args("out.ts", DF30, 5.0, HD, interlaced=True, timecode=True)
        assert args[args.index("-vf") + 1].endswith(",setfield=tff")

    def test_xdcam_1080i(self) -> None:
        args = build_generate_args("out.mxf", Fraction(25), 5.0, HD, codec="xdcam", interlaced=True)
        assert "yuv422p" in args
        assert args[args.index("-flags") + 1] == "+cgop+ildct+ilme"
        assert "pcm_s24le" in args

    def test_xdcam_gop_at_29_97(self) -> None:
        args = build_generate_args("out.mxf", DF30, 5.0, HD, codec="xdcam")
        assert args[args.index("-g") + 1] == "15"

    def test_720_interlaced_refused(self) -> None:
        with pytest.raises(InvalidSpecError, match="720"):
            build_generate_args("out.mp4", Fraction(25), 5.0, RES, interlaced=True)

    def test_xdcam_wrong_size(self) -> None:
        with pytest.raises(InvalidSpecError, match="1920x1080 or 1280x720"):
            build_generate_args("out.mxf", Fraction(25), 5.0, Resolution(640, 360), codec="xdcam")

    def test_interlaced_refused_where_unsupported(self) -> None:
        with pytest.raises(InvalidSpecError, match="Interlaced"):
            build_generate_args("out.mkv", FPS30, 5.0, HD, interlaced=True)

    @pytest.mark.parametrize("output", ["out.wav", "out.png"])
    def test_interlaced_needs_video(self, output: str) -> None:
        with pytest.raises(InvalidSpecError, match="moving video"):
            build_generate_args(output, FPS30, 5.0, HD, interlaced=True)


class TestBuildGenerateArgs:
    def test_defaults(self) -> None:
        args = build_generate_args("out.mp4", FPS30, 5.0, RES)
        assert args[:3] == ["-f", "lavfi", "-i"]
        assert "sine=frequency=440:sample_rate=48000:duration=5.0" in args
        assert "libx264" in args
        assert args[-1] == "out.mp4"
        assert args[args.index("-t") + 1] == "5.0"

    def test_no_audio(self) -> None:
        args = build_generate_args("out.mp4", FPS30, 5.0, RES, audio="none")
        assert "-an" in args
        assert not any("sine=" in a for a in args)

    def test_silence(self) -> None:
        args = build_generate_args("out.mp4", FPS30, 5.0, RES, audio="silence")
        assert any("anullsrc" in a for a in args)

    def test_silence_matches_the_tone_channel_count(self) -> None:
        """Silence and tone both default to mono, so swapping modes keeps the shape."""
        args = build_generate_args("out.mp4", FPS30, 5.0, RES, audio="silence")
        assert any(a == "anullsrc=r=48000:cl=mono" for a in args)

    def test_webm_uses_opus(self) -> None:
        args = build_generate_args("out.webm", FPS30, 5.0, RES, codec="vp9")
        assert "libopus" in args
        assert "libvpx-vp9" in args

    def test_codec_defaults_to_container(self) -> None:
        assert "libvpx-vp9" in build_generate_args("out.webm", FPS30, 5.0, RES)
        assert "libtheora" in build_generate_args("out.ogv", FPS30, 5.0, RES)
        assert "mpeg2video" in build_generate_args("out.mxf", FPS30, 5.0, RES)

    def test_timecode_adds_drawtext(self) -> None:
        args = build_generate_args("out.mp4", FPS30, 5.0, RES, timecode=True)
        assert any("drawtext" in a for a in args)

    def test_layout_channel_count(self) -> None:
        args = build_generate_args("out.mp4", FPS30, 5.0, RES, layout="5.1")
        assert args[args.index("-ac") + 1] == "6"

    def test_layout_pan_left(self) -> None:
        args = build_generate_args("out.mp4", FPS30, 5.0, RES, layout="left")
        assert args[args.index("-af") + 1] == "pan=stereo|FL=c0"

    def test_bad_layout(self) -> None:
        with pytest.raises(InvalidSpecError):
            build_generate_args("out.mp4", FPS30, 5.0, RES, layout="quad")

    def test_audio_only_output(self) -> None:
        args = build_generate_args("tone.wav", FPS30, 5.0, RES, layout="right")
        joined = " ".join(args)
        assert "smptebars" not in joined and "-vf" not in args
        assert "sine=frequency=440" in joined
        assert args[args.index("-af") + 1] == "pan=stereo|FR=c0"

    def test_audio_only_rejects_audio_none(self) -> None:
        with pytest.raises(InvalidSpecError):
            build_generate_args("tone.wav", FPS30, 5.0, RES, audio="none")

    def test_audio_only_rejects_timecode(self) -> None:
        with pytest.raises(InvalidSpecError):
            build_generate_args("tone.wav", FPS30, 5.0, RES, timecode=True)

    def test_image_output(self) -> None:
        args = build_generate_args("card.jpg", FPS30, 5.0, RES)
        assert args[args.index("-frames:v") + 1] == "1"
        assert args[args.index("-q:v") + 1] == "2"
        assert "-an" in args and "-c:v" not in args and "-t" not in args
        assert "sine=" not in " ".join(args)

    def test_image_rejects_timecode(self) -> None:
        with pytest.raises(InvalidSpecError):
            build_generate_args("card.png", FPS30, 5.0, RES, timecode=True)

    def test_bad_audio_mode(self) -> None:
        with pytest.raises(InvalidSpecError):
            build_generate_args("out.mp4", FPS30, 5.0, RES, audio="loud")

    def test_bad_codec(self) -> None:
        with pytest.raises(InvalidSpecError):
            build_generate_args("out.mp4", FPS30, 5.0, RES, codec="divx")


class TestDrawtextFallbacks:
    def test_find_font_none_when_no_candidates(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import vidfix.core.generate as gen

        monkeypatch.setattr(gen, "_FONT_CANDIDATES", ())
        assert gen.find_font() is None

    def test_drawtext_runner_falls_back_to_system(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import vidfix.core.generate as gen
        from vidfix.core.ffmpeg import FFmpegRunner

        monkeypatch.setattr(gen, "_has_drawtext", lambda path: path == "/sys/ffmpeg")
        monkeypatch.setattr(gen.shutil, "which", lambda _: "/sys/ffmpeg")
        runner = gen.drawtext_runner(FFmpegRunner(ffmpeg_path="/bundled/ffmpeg"))
        assert runner.ffmpeg_path == "/sys/ffmpeg"

    def test_drawtext_runner_errors_without_any_support(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import vidfix.core.generate as gen
        from vidfix.core.ffmpeg import FFmpegRunner
        from vidfix.exceptions import ConversionError

        monkeypatch.setattr(gen, "_has_drawtext", lambda path: False)
        monkeypatch.setattr(gen.shutil, "which", lambda _: None)
        with pytest.raises(ConversionError):
            gen.drawtext_runner(FFmpegRunner(ffmpeg_path="/bundled/ffmpeg"))

    def test_drawtext_available_false_on_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import vidfix.core.generate as gen
        from vidfix.exceptions import ConversionError

        def boom(runner: object) -> None:
            raise ConversionError("no drawtext")

        monkeypatch.setattr(gen, "drawtext_runner", boom)
        assert gen.drawtext_available() is False


class TestInterlacedRatesGenerate:
    @pytest.mark.parametrize(
        ("fps", "ok"),
        [(Fraction(24000, 1001), False), (Fraction(25), True), (Fraction(30000, 1001), True),
         (Fraction(30), False), (Fraction(50), False), (Fraction(60000, 1001), False)],
    )  # fmt: skip
    @pytest.mark.parametrize(("codec", "output"), [("h264", "o.mp4"), ("xdcam", "o.mxf")])
    def test_interlaced_rates(self, codec: str, output: str, fps: Fraction, ok: bool) -> None:
        res = Resolution(1920, 1080)
        if ok:
            args = build_generate_args(output, fps, 1.0, res, codec=codec, interlaced=True)
            assert "setfield=tff" in args
        else:
            with pytest.raises(InvalidSpecError, match="runs at"):
                build_generate_args(output, fps, 1.0, res, codec=codec, interlaced=True)
