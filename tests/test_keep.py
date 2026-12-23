"""Unit tests for what a re-encode keeps, warns about, and how outputs are written."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import pytest

from vidfix.core import attach as attach_mod
from vidfix.core import formats, probe
from vidfix.core.attach import check_subtitle_file, length_warnings, plan_attach
from vidfix.core.capabilities import validate_interlaced
from vidfix.core.convert import build_convert_plan
from vidfix.core.duration import Resolution
from vidfix.core.ffmpeg import audio_codec_args, video_codec_args
from vidfix.core.keep import (
    CLEAR_TIMECODE,
    even_vf,
    fit_vf,
    kept_timecode,
    picture_warnings,
    scan_vf,
    timecode_at,
)
from vidfix.core.probe import AudioInfo, MediaInfo, parse_ffmpeg_banner, parse_ffprobe_json
from vidfix.core.verify import check_specs
from vidfix.exceptions import ConversionError, InvalidSpecError

FPS25 = Fraction(25)
DF30 = Fraction(30000, 1001)


def source(**changes: object) -> MediaInfo:
    base = MediaInfo(
        path="in.mp4", container="mp4", duration=10.0, width=1920, height=1080, fps="25",
        video_codec="h264", pix_fmt="yuv420p", audio=AudioInfo(codec="aac", channels=2),
        audio_track_count=1,
    )  # fmt: skip
    return base.model_copy(update=changes)


def vf(args: list[str]) -> str:
    return args[args.index("-vf") + 1]


class TestScan:
    def test_progressive_source_untouched(self) -> None:
        assert scan_vf(source(field_order="progressive"), False) == []

    @pytest.mark.parametrize("order", ["tff", "bff"])
    def test_progressive_output_is_deinterlaced(self, order: str) -> None:
        assert scan_vf(source(field_order=order), False) == [
            f"bwdif=mode=send_frame:parity={order}:deint=all"
        ]

    def test_bottom_first_becomes_top_first(self) -> None:
        assert scan_vf(source(field_order="bff"), True) == ["setfield=bff,fieldorder=tff"]
        assert scan_vf(source(field_order="tff"), True) == []

    def test_interlaced_resize_keeps_fields_apart(self) -> None:
        plan = build_convert_plan(
            "in.mp4", "o.mp4", source(field_order="tff"), res=Resolution(720, 576)
        )
        assert vf(plan.args).count("interl=1") == 2
        assert "trunc((oh-ih)/8)*4" in vf(plan.args)

    def test_deinterlace_runs_before_resize(self) -> None:
        plan = build_convert_plan(
            "in.mp4", "o.mp4", source(field_order="tff"), res=Resolution(1280, 720)
        )
        chain = vf(plan.args)
        assert chain.index("bwdif") < chain.index("scale=")
        assert "setfield=tff" not in chain and "interl" not in chain

    def test_h264_needs_height_in_fours(self) -> None:
        with pytest.raises(InvalidSpecError, match="divisible by 4"):
            validate_interlaced("h264", "o.mp4", Resolution(720, 486), FPS25)
        validate_interlaced("mpeg2", "o.mpg", Resolution(720, 486), FPS25)


class TestSize:
    def test_stretch_by_field(self) -> None:
        assert fit_vf(Resolution(720, 576), True, True) == "scale=720:576:interl=1,setsar=1"

    @pytest.mark.parametrize(
        ("codec", "pix_fmt", "cropped"),
        [("h264", "yuv420p", True), ("h265", "yuv422p", True), ("h264", "yuv444p", False),
         ("vp9", "yuv420p", False)],
    )  # fmt: skip
    def test_odd_size(self, codec: str, pix_fmt: str, cropped: bool) -> None:
        filters, warnings = even_vf(Resolution(641, 361), codec, pix_fmt)
        assert bool(filters) is bool(warnings) is cropped
        if cropped:
            assert "640x360, not 641x361" in warnings[0]

    def test_even_size_untouched(self) -> None:
        assert even_vf(Resolution(640, 360), "h264", "yuv420p") == ([], [])


class TestTimecode:
    @pytest.mark.parametrize(
        ("timecode", "fps", "rate", "expected"),
        [("01:00:00;00", "30000/1001", FPS25, "01:00:00:00"),
         ("01:00:00;28", "30000/1001", FPS25, "01:00:00:23"),
         ("01:00:00;15", "30000/1001", Fraction(60000, 1001), "01:00:00;30"),
         ("01:00:00:40", "50", FPS25, "01:00:00:20"),
         ("01:00:00:10", "25", DF30, "01:00:00:12"),
         (None, "25", FPS25, None), ("junk", "25", FPS25, None)],
    )  # fmt: skip
    def test_moves_to_the_new_rate(
        self, timecode: str | None, fps: str, rate: Fraction, expected: str | None
    ) -> None:
        assert timecode_at(source(timecode=timecode, fps=fps), rate) == expected

    def test_kept_without_warning(self) -> None:
        args, warnings = kept_timecode(source(timecode="10:00:00:00"), "o.mov", FPS25)
        assert args == ["-timecode", "10:00:00:00"] and warnings == []

    def test_drop_frame_rewritten_with_warning(self) -> None:
        info = source(timecode="01:00:00;00", fps="30000/1001")
        args, warnings = kept_timecode(info, "o.mp4", Fraction(30))
        assert args == ["-timecode", "01:00:00:00"]
        assert "30 fps doesn't have" in warnings[0]

    @pytest.mark.parametrize(("timecode", "output"), [("10:00:00:00", "o.ts"), ("junk", "o.mp4")])
    def test_cleared_with_warning(self, timecode: str, output: str) -> None:
        args, warnings = kept_timecode(source(timecode=timecode), output, FPS25)
        assert args == [*CLEAR_TIMECODE] and "left out" in warnings[0]


class TestPictureWarnings:
    def test_unwritable_codec(self) -> None:
        plan = build_convert_plan("in.mp4", "o.mp4", source(video_codec="av1"), duration=2.0)
        assert any("av1 video can't be written" in w for w in plan.warnings)

    @pytest.mark.parametrize(("codec", "chosen"), [("av1", True), ("gif", False), ("h264", False)])
    def test_quiet_when_expected(self, codec: str, chosen: bool) -> None:
        info = source(video_codec=codec)
        assert picture_warnings(info, "h264", ["-pix_fmt", "yuv420p"], chosen) == []

    @pytest.mark.parametrize(
        ("pix_fmt", "warned"),
        [("yuv422p", True), ("yuv420p10le", True), ("yuvj444p", True), ("yuvj420p", False),
         ("bgra", False), (None, False)],
    )  # fmt: skip
    def test_color_detail(self, pix_fmt: str | None, warned: bool) -> None:
        info = source(pix_fmt=pix_fmt)
        assert bool(picture_warnings(info, "h264", ["-c:v", "x"], True)) is warned

    @pytest.mark.parametrize(
        ("codec", "output", "pix_fmt", "kept"),
        [("h264", "o.mp4", "yuv444p", "yuv444p"), ("h264", "o.mp4", "yuvj444p", "yuv444p"),
         ("hevc", "o.mp4", "yuv444p10le", "yuv444p10le"), ("vp9", "o.webm", "yuv444p", "yuv444p"),
         ("h264", "o.webm", "yuv444p", "yuv420p")],
    )  # fmt: skip
    def test_full_color_kept(self, codec: str, output: str, pix_fmt: str, kept: str) -> None:
        plan = build_convert_plan(
            "in.x", output, source(video_codec=codec, pix_fmt=pix_fmt), fps=Fraction(50)
        )
        assert plan.args[plan.args.index("-pix_fmt") + 1] == kept
        assert any("color detail" in w for w in plan.warnings) is (kept == "yuv420p")


class TestLength:
    def test_extends_from_the_picture_length(self) -> None:
        info = source(duration=4.0, video_duration=2.0)
        plan = build_convert_plan("in.mp4", "o.mp4", info, duration=6.0)
        assert "stop_duration=4.0" in vf(plan.args)

    def test_length_between_picture_and_sound_is_not_copied(self) -> None:
        info = source(duration=4.0, video_duration=2.0)
        plan = build_convert_plan("in.mp4", "o.mp4", info, duration=3.0)
        assert not plan.stream_copy and "stop_duration=1.0" in vf(plan.args)

    def test_smooth_holds_the_last_frames(self) -> None:
        plan = build_convert_plan("in.mp4", "o.mp4", source(), fps=Fraction(50), smooth=True)
        assert "tpad=stop=2" in vf(plan.args) and "trim=end=10.000000" in vf(plan.args)

    def test_smooth_loop_is_not_trimmed(self) -> None:
        plan = build_convert_plan(
            "in.mp4", "o.mp4", source(), fps=Fraction(50), smooth=True, duration=30.0,
            extend_mode="loop",
        )  # fmt: skip
        assert "trim=" not in vf(plan.args)

    def test_verify_sees_a_short_picture(self) -> None:
        info = source(duration=6.0, video_duration=4.0)
        result = check_specs(info, duration=6.0)
        assert not result.passed and "picture 4.000s" in result.checks[0].actual
        assert check_specs(source(video_duration=10.0), duration=10.0).passed


class TestPictureLength:
    @pytest.mark.parametrize(
        ("stream", "expected"),
        [({"duration": "2.5"}, 2.5), ({"tags": {"DURATION": "00:01:02.500000000"}}, 62.5),
         ({}, None)],
    )  # fmt: skip
    def test_stated(self, stream: dict[str, object], expected: float | None) -> None:
        assert probe._stream_duration(stream) == expected

    @staticmethod
    def _runner(stderr: str, returncode: int = 0) -> SimpleNamespace:
        return SimpleNamespace(
            run=lambda args, check: SimpleNamespace(stderr=stderr, returncode=returncode)
        )

    def test_counted(self) -> None:
        found = probe.with_video_duration(source(), self._runner("frame=1\rframe=   50 fps"))  # type: ignore[arg-type]
        assert found.video_duration == 2.0

    @pytest.mark.parametrize(("stderr", "code"), [("", 0), ("frame= 0", 0), ("frame= 5", 1)])
    def test_uncountable_stays_unknown(self, stderr: str, code: int) -> None:
        info = source()
        assert probe.with_video_duration(info, self._runner(stderr, code)) is info  # type: ignore[arg-type]

    @pytest.mark.parametrize(
        "changes", [{"video_duration": 1.0}, {"video_codec": "none"}, {"audio": None}]
    )
    def test_not_counted_when_known(self, changes: dict[str, object]) -> None:
        info = source(**changes)
        assert probe.with_video_duration(info, None) is info  # type: ignore[arg-type]


COVER_BANNER = """Input #0, mp3, from 'cov.mp3':
  Duration: 00:00:02.00, start: 0.025057, bitrate: 70 kb/s
  Stream #0:0: Audio: mp3 (mp3float), 44100 Hz, {layout}, fltp, 64 kb/s
  Stream #0:1: Video: mjpeg (Baseline), yuvj420p(pc), 64x64, 90k tbr, 90k tbn (attached pic)
"""


class TestCoverArt:
    @pytest.mark.parametrize(
        ("layout", "channels"), [("mono", 1), ("2 channels", 2), ("5.1", 6), ("odd", None)]
    )
    def test_banner(self, layout: str, channels: int | None) -> None:
        info = parse_ffmpeg_banner(COVER_BANNER.format(layout=layout), "cov.mp3")
        assert info.video_codec == "none"
        assert info.audio is not None and info.audio.channels == channels

    def test_ffprobe(self) -> None:
        payload = """{"format": {"format_name": "mp3", "duration": "2"}, "streams": [
          {"codec_type": "video", "codec_name": "mjpeg", "disposition": {"attached_pic": 1},
           "avg_frame_rate": "0/0", "r_frame_rate": "90000/1", "width": 64, "height": 64},
          {"codec_type": "audio", "codec_name": "mp3"}]}"""
        assert parse_ffprobe_json(payload, "cov.mp3").video_codec == "none"


class TestAttach:
    def test_audio_is_cut_to_the_video(self) -> None:
        args = plan_attach(
            "v.mp4", "o.mp4", audios=["a.wav"], video_codec="h264",
            source=source(video_duration=5.0),
        ).args  # fmt: skip
        assert args[2:6] == ["-t", "5.0", "-i", "a.wav"] and "-shortest" not in args

    def test_source_subtitles_kept_with_new_ones(self) -> None:
        plan = plan_attach(
            "v.mp4", "o.mkv", subs="s.srt", video_codec="h264",
            source=source(subtitle_codecs=["mov_text"]),
        )  # fmt: skip
        maps = [plan.args[i + 1] for i, arg in enumerate(plan.args) if arg == "-map"]
        assert maps == ["0:V:0", "0:a:0", "0:s:0", "1:s:0"]
        assert plan.args.count("-c:s") == 1

    def test_burn_reorders_fields_and_warns(self) -> None:
        kept = plan_attach("v.mp4", "o.mp4", subs="s.srt", burn=True,
                           source=source(field_order="bff"))  # fmt: skip
        assert vf(kept.args).startswith("setfield=bff,fieldorder=tff")
        lost = plan_attach("v.mp4", "o.mkv", subs="s.srt", burn=True,
                           source=source(field_order="tff"))  # fmt: skip
        assert vf(lost.args).startswith("bwdif") and "progressive" in lost.warnings[0]

    def test_length_warnings(self) -> None:
        found = length_warnings(5.0, {"a.wav": 1.0, "b.wav": 5.05, "c.wav": 9.0})
        assert len(found) == 2
        assert "no sound" in found[0] and "is cut to" in found[1]

    def test_subtitle_encoding(self, tmp_path: Path) -> None:
        text = "1\n00:00:00,500 --> 00:00:02,000\ncafé\n"
        good, wide, bad = (tmp_path / f"{n}.srt" for n in ("good", "wide", "bad"))
        good.write_text(text, encoding="utf-8")
        wide.write_text(text, encoding="utf-16")
        bad.write_bytes(text.encode("latin-1"))
        check_subtitle_file(good)
        check_subtitle_file(wide)
        with pytest.raises(InvalidSpecError, match="UTF-8"):
            check_subtitle_file(bad)

    def test_warnings_reach_the_caller(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(probe, "probe", lambda path, runner=None: source(
            path=str(path), duration=1.0 if str(path).endswith(".wav") else 10.0,
            video_duration=10.0))  # fmt: skip
        monkeypatch.setattr(formats, "write_output", lambda *_a: None)
        for name in ("v.mp4", "a.wav"):
            (tmp_path / name).touch()
        seen: list[str] = []
        out = tmp_path / "o.mp4"
        attach_mod.attach(tmp_path / "v.mp4", out, audio=tmp_path / "a.wav", on_warning=seen.append)
        assert len(seen) == 1 and "no sound" in seen[0]
        assert attach_mod.attach(tmp_path / "v.mp4", out, audio=tmp_path / "a.wav") == out


class TestOutputFile:
    @staticmethod
    def _writer(fail: bool = False) -> SimpleNamespace:
        def run(args: list[str], on_progress: object = None) -> None:
            Path(args[-1]).write_text("new")
            if fail:
                raise ConversionError("boom")

        return SimpleNamespace(run=run)

    def test_replaced_only_on_success(self, tmp_path: Path) -> None:
        out = tmp_path / "o.mp4"
        out.write_text("old")
        with pytest.raises(ConversionError, match="boom"):
            formats.write_output(self._writer(fail=True), ["-i", "x", str(out)])  # type: ignore[arg-type]
        assert out.read_text() == "old" and list(tmp_path.iterdir()) == [out]
        formats.write_output(self._writer(), ["-i", "x", str(out)])  # type: ignore[arg-type]
        assert out.read_text() == "new" and list(tmp_path.iterdir()) == [out]

    def test_unwritable_target(self, tmp_path: Path) -> None:
        out = tmp_path / "o.mp4"
        (out / "inside").mkdir(parents=True)
        with pytest.raises(ConversionError, match="Can't write"):
            formats.write_output(self._writer(), [str(out)])  # type: ignore[arg-type]
        assert list(tmp_path.iterdir()) == [out]

    def test_existing_output_refused(self, tmp_path: Path) -> None:
        out = tmp_path / "o.mp4"
        formats.check_overwrite(False, out, inputs=())
        out.touch()
        with pytest.raises(InvalidSpecError, match="--overwrite"):
            formats.check_overwrite(False, out, inputs=())
        formats.check_overwrite(True, out, inputs=())
        formats.check_overwrite(False, out, inputs=(out,))


def test_avi_audio_and_frames() -> None:
    assert audio_codec_args("o.avi") == ["-c:a", "pcm_s16le"]
    assert video_codec_args("h264", "o.avi")[-2:] == ["-bf", "0"]
    assert "-bf" not in video_codec_args("mpeg2", "o.avi")
