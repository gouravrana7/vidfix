"""Unit tests for the convert planner (no FFmpeg execution)."""

from __future__ import annotations

from fractions import Fraction

import pytest

from vidfix.core.convert import build_convert_plan
from vidfix.core.duration import Resolution
from vidfix.core.generate import BT709_VF, color_vf
from vidfix.core.probe import AudioInfo, MediaInfo
from vidfix.exceptions import InvalidSpecError


def source(duration: float = 10.0, codec: str = "h264", audio: bool = True) -> MediaInfo:
    return MediaInfo(
        path="in.mp4",
        container="mp4",
        duration=duration,
        width=1920,
        height=1080,
        fps="30",
        video_codec=codec,
        audio=AudioInfo(codec="aac") if audio else None,
    )


class TestStreamCopyFastPath:
    def test_trim_same_codec_copies(self) -> None:
        p = build_convert_plan("in.mp4", "out.mp4", source(), duration=5.0)
        assert p.stream_copy
        assert "-c" in p.args and "copy" in p.args
        assert p.warnings

    def test_precise_forces_reencode(self) -> None:
        p = build_convert_plan("in.mp4", "out.mp4", source(), duration=5.0, precise=True)
        assert not p.stream_copy
        assert "libx264" in p.args

    def test_different_codec_reencodes(self) -> None:
        p = build_convert_plan("in.mp4", "out.mp4", source(codec="hevc"), duration=5.0)
        assert not p.stream_copy

    def test_fps_change_reencodes(self) -> None:
        p = build_convert_plan("in.mp4", "out.mp4", source(), duration=5.0, fps=Fraction(60))
        assert not p.stream_copy

    def test_codec_defaults_to_container(self) -> None:
        p = build_convert_plan("in.mp4", "out.webm", source(), fps=Fraction(60))
        assert "libvpx-vp9" in p.args
        assert "libopus" in p.args


class TestStartTimecode:
    def test_reencode_writes_start_tc(self) -> None:
        p = build_convert_plan(
            "in.mp4", "out.mov", source(), fps=Fraction(25), start_tc="10:00:00:00"
        )
        assert p.args[p.args.index("-timecode") + 1] == "10:00:00:00"
        assert p.args[-1] == "out.mov"

    def test_stream_copy_keeps_start_tc(self) -> None:
        p = build_convert_plan("in.mp4", "out.mp4", source(), duration=5.0, start_tc="01:00:00:00")
        assert p.stream_copy
        assert p.args[p.args.index("-timecode") + 1] == "01:00:00:00"

    def test_checked_against_source_fps(self) -> None:
        with pytest.raises(InvalidSpecError, match="frame"):
            build_convert_plan("in.mp4", "out.mp4", source(), start_tc="01:00:00:30")

    def test_container_without_timecode_rejected(self) -> None:
        with pytest.raises(InvalidSpecError, match="start timecode"):
            build_convert_plan("in.mp4", "out.ts", source(), start_tc="01:00:00:00")


class TestBroadcastConvert:
    def test_interlaced_reencodes(self) -> None:
        p = build_convert_plan(
            "in.mp4", "out.mp4", source(), duration=5.0, interlaced=True, fps=Fraction(25)
        )
        assert not p.stream_copy
        assert p.args[p.args.index("-vf") + 1].endswith(",setfield=tff")
        assert p.args[p.args.index("-flags") + 1] == "+ildct+ilme"

    def test_interlaced_blocks_trim_copy(self) -> None:
        pal = source().model_copy(update={"fps": "25"})
        p = build_convert_plan("in.mp4", "out.mp4", pal, duration=5.0, interlaced=True)
        assert not p.stream_copy
        assert p.args[p.args.index("-vf") + 1] == f"{BT709_VF},setfield=tff"

    def test_interlaced_refused_in_mkv(self) -> None:
        with pytest.raises(InvalidSpecError, match="Interlaced"):
            build_convert_plan("in.mp4", "out.mkv", source(), interlaced=True)

    def test_xdcam_gop_from_source_rate(self) -> None:
        ntsc = source().model_copy(update={"fps": "30000/1001"})
        p = build_convert_plan("in.mp4", "out.mxf", ntsc, codec="xdcam")
        assert p.args[p.args.index("-g") + 1] == "15"
        p = build_convert_plan("in.mp4", "out.mxf", source(), codec="xdcam", fps=Fraction(25))
        assert p.args[p.args.index("-g") + 1] == "12"

    def test_720_interlaced_refused(self) -> None:
        with pytest.raises(InvalidSpecError, match="720"):
            build_convert_plan(
                "in.mp4",
                "out.mp4",
                source(),
                res=Resolution(1280, 720),
                fps=Fraction(25),
                interlaced=True,
            )

    def test_xdcam_uses_source_size(self) -> None:
        p = build_convert_plan("in.mp4", "out.mxf", source(), codec="xdcam", fps=Fraction(25))
        assert "yuv422p" in p.args

    def test_xdcam_checks_target_size(self) -> None:
        with pytest.raises(InvalidSpecError, match="1920x1080 or 1280x720"):
            build_convert_plan(
                "in.mp4", "out.mxf", source(), codec="xdcam", res=Resolution(640, 360)
            )
        p = build_convert_plan(
            "in.mp4",
            "out.mxf",
            source(),
            codec="xdcam",
            res=Resolution(1280, 720),
            fps=Fraction(50),
        )
        assert "mpeg2video" in p.args

    def test_xdcam_checks_frame_rate(self) -> None:
        with pytest.raises(InvalidSpecError, match="not 30"):
            build_convert_plan("in.mp4", "out.mxf", source(), codec="xdcam")
        with pytest.raises(InvalidSpecError, match="not 50"):
            build_convert_plan("in.mp4", "out.mxf", source(), codec="xdcam", fps=Fraction(50))

    def test_xdcam_never_stream_copies(self) -> None:
        mpeg2 = source(codec="mpeg2video").model_copy(update={"fps": "25"})
        p = build_convert_plan("in.mxf", "out.mxf", mpeg2, codec="xdcam", duration=5.0)
        assert not p.stream_copy
        assert "yuv422p" in p.args
        p = build_convert_plan("in.mxf", "out.mxf", mpeg2, codec="mpeg2", duration=5.0)
        assert p.stream_copy


class TestFilters:
    def test_fps_filter_exact_rational(self) -> None:
        p = build_convert_plan("in.mp4", "out.mp4", source(), fps=Fraction(30000, 1001))
        vf = p.args[p.args.index("-vf") + 1]
        assert "fps=fps=30000/1001" in vf

    def test_smooth_uses_minterpolate(self) -> None:
        p = build_convert_plan("in.mp4", "out.mp4", source(), fps=Fraction(60), smooth=True)
        vf = p.args[p.args.index("-vf") + 1]
        assert "minterpolate=fps=60:mi_mode=mci" in vf

    def test_res_pads_by_default(self) -> None:
        p = build_convert_plan("in.mp4", "out.mp4", source(), res=Resolution(1280, 720))
        vf = p.args[p.args.index("-vf") + 1]
        assert "force_original_aspect_ratio=decrease" in vf
        assert "pad=1280:720" in vf

    def test_stretch_skips_pad(self) -> None:
        p = build_convert_plan(
            "in.mp4", "out.mp4", source(), res=Resolution(1280, 720), stretch=True
        )
        vf = p.args[p.args.index("-vf") + 1]
        assert "pad=" not in vf
        assert "scale=1280:720" in vf


class TestExtend:
    def test_freeze_adds_tpad_and_apad(self) -> None:
        p = build_convert_plan("in.mp4", "out.mp4", source(duration=10.0), duration=15.0)
        vf = p.args[p.args.index("-vf") + 1]
        assert "tpad=stop_mode=clone:stop_duration=5.0" in vf
        assert "apad" in p.args[p.args.index("-af") + 1]

    def test_loop_uses_stream_loop(self) -> None:
        p = build_convert_plan(
            "in.mp4", "out.mp4", source(duration=10.0), duration=25.0, extend_mode="loop"
        )
        assert p.args[p.args.index("-stream_loop") + 1] == "-1"
        assert p.args[p.args.index("-t") + 1] == "25.0"

    def test_loop_keeps_source_frame_rate(self) -> None:
        p = build_convert_plan(
            "in.mp4", "out.mp4", source(duration=10.0), duration=25.0, extend_mode="loop"
        )
        assert p.args[p.args.index("-vf") + 1] == f"fps=fps=30,{BT709_VF}"

    def test_loop_unknown_source_rate_adds_no_filter(self) -> None:
        src = source(duration=10.0).model_copy(update={"fps": "0"})
        p = build_convert_plan("in.mp4", "out.mp4", src, duration=25.0, extend_mode="loop")
        assert p.args[p.args.index("-vf") + 1] == BT709_VF

    def test_loop_with_fps_sets_rate_once(self) -> None:
        p = build_convert_plan(
            "in.mp4",
            "out.mp4",
            source(duration=10.0),
            fps=Fraction(60),
            duration=25.0,
            extend_mode="loop",
        )
        assert p.args[p.args.index("-vf") + 1] == f"fps=fps=60,{BT709_VF}"

    def test_bad_extend_mode(self) -> None:
        with pytest.raises(InvalidSpecError):
            build_convert_plan("in.mp4", "out.mp4", source(), extend_mode="stretch")


class TestAudio:
    def test_no_audio_flag(self) -> None:
        p = build_convert_plan("in.mp4", "out.mp4", source(), fps=Fraction(60), no_audio=True)
        assert "-an" in p.args

    def test_audio_tone_maps_sine(self) -> None:
        p = build_convert_plan("in.mp4", "out.mp4", source(), audio_tone=True)
        assert any(a.startswith("aevalsrc=0.125893*sin(2*PI*1000*t):c=mono") for a in p.args)
        assert "0:v" in p.args and "1:a" in p.args

    def test_audio_silence_maps_anullsrc_and_shortest(self) -> None:
        p = build_convert_plan("in.mp4", "out.mp4", source(), audio_silence=True)
        assert any(a == "anullsrc=r=48000:cl=mono" for a in p.args)
        assert "0:v" in p.args and "1:a" in p.args
        assert "-shortest" in p.args
        assert not p.stream_copy

    def test_audio_silence_bounded_by_duration(self) -> None:
        p = build_convert_plan("in.mp4", "out.mp4", source(), duration=3.0, audio_silence=True)
        assert "-shortest" not in p.args
        assert p.args[p.args.index("-t") + 1] == "3.0"

    def test_source_without_audio_gets_no_audio_args(self) -> None:
        p = build_convert_plan("in.mp4", "out.mp4", source(audio=False), fps=Fraction(60))
        assert "-c:a" not in p.args
        assert "-an" not in p.args

    def test_bad_codec(self) -> None:
        with pytest.raises(InvalidSpecError):
            build_convert_plan("in.mp4", "out.mp4", source(), codec="divx")

    def test_layout_channel_count(self) -> None:
        p = build_convert_plan("in.mp4", "out.mp4", source(), layout="5.1")
        assert p.args[p.args.index("-ac") + 1] == "6"

    def test_layout_forces_reencode(self) -> None:
        p = build_convert_plan("in.mp4", "out.mp4", source(), duration=5.0, layout="stereo")
        assert not p.stream_copy

    def test_layout_pan_combines_with_apad(self) -> None:
        p = build_convert_plan(
            "in.mp4", "out.mp4", source(duration=10.0), duration=15.0, layout="left"
        )
        assert p.args[p.args.index("-af") + 1] == "pan=stereo|FL=c0,apad"

    def test_layout_conflicts_with_no_audio(self) -> None:
        with pytest.raises(InvalidSpecError):
            build_convert_plan("in.mp4", "out.mp4", source(), layout="5.1", no_audio=True)

    def test_layout_needs_audio_track(self) -> None:
        with pytest.raises(InvalidSpecError):
            build_convert_plan("in.mp4", "out.mp4", source(audio=False), layout="5.1")

    def test_layout_with_audio_tone_on_silent_source(self) -> None:
        p = build_convert_plan(
            "in.mp4", "out.mp4", source(audio=False), audio_tone=True, layout="5.1"
        )
        assert p.args[p.args.index("-ac") + 1] == "6"


class TestNoAudioStreamCopy:
    def test_trim_copy_drops_audio(self) -> None:
        p = build_convert_plan("in.mp4", "out.mp4", source(), duration=5.0, no_audio=True)
        assert p.stream_copy
        assert "-an" in p.args


class TestConvertAudioType:
    def test_rejects_unknown_audio(self) -> None:
        from vidfix.core.convert import convert

        with pytest.raises(InvalidSpecError, match="Unknown audio type"):
            convert("in.mp4", "out.mp4", audio="bogus")


class TestXdcamCopyMatrix:
    @pytest.mark.parametrize("source_ext", ["mxf", "mp4"])
    @pytest.mark.parametrize("source_codec", ["mpeg2video", "h264"])
    @pytest.mark.parametrize("codec", ["xdcam", "mpeg2"])
    def test_only_plain_mpeg2_into_same_container_copies(
        self, codec: str, source_codec: str, source_ext: str
    ) -> None:
        info = source(codec=source_codec).model_copy(update={"fps": "25"})
        p = build_convert_plan(f"in.{source_ext}", "out.mxf", info, codec=codec, duration=5.0)
        expected_copy = codec == "mpeg2" and source_codec == "mpeg2video" and source_ext == "mxf"
        assert p.stream_copy is expected_copy
        if codec == "xdcam":
            assert "yuv422p" in p.args


class TestInterlacedRatesConvert:
    @pytest.mark.parametrize(
        ("source_fps", "target", "ok"),
        [("25", None, True), ("30000/1001", None, True), ("30", None, False),
         ("50", None, False), ("30", Fraction(25), True), ("25", Fraction(50), False)],
    )  # fmt: skip
    def test_rate_from_target_or_source(
        self, source_fps: str, target: Fraction | None, ok: bool
    ) -> None:
        info = source().model_copy(update={"fps": source_fps})
        if ok:
            assert not build_convert_plan(
                "in.mp4", "o.mp4", info, fps=target, interlaced=True
            ).stream_copy
        else:
            with pytest.raises(InvalidSpecError, match="Interlaced video runs at 25"):
                build_convert_plan("in.mp4", "o.mp4", info, fps=target, interlaced=True)

    def test_xdcam_accepts_2398_printed_source(self) -> None:
        from vidfix.core.duration import parse_fps

        info = source(codec="mpeg2video").model_copy(update={"fps": str(parse_fps("23.98"))})
        p = build_convert_plan("in.mxf", "x.mxf", info, codec="xdcam")
        assert p.args[p.args.index("-g") + 1] == "15"


class TestConvertToneLevel:
    @pytest.mark.parametrize(
        ("level", "amplitude"), [(None, "0.125893"), (-20, "0.100000"), (0, "1.000000")]
    )
    def test_level_reaches_tone(self, level: float | None, amplitude: str) -> None:
        p = build_convert_plan("in.mp4", "o.mp4", source(), audio_tone=True, tone_level=level)
        assert any(a.startswith(f"aevalsrc={amplitude}*sin(2*PI*1000*t)") for a in p.args)

    @pytest.mark.parametrize(("layout", "channels"), [("stereo", 2), ("5.1", 6), (None, 1)])
    def test_layout_puts_tone_on_every_channel(self, layout: str | None, channels: int) -> None:
        p = build_convert_plan("in.mp4", "o.mp4", source(), audio_tone=True, layout=layout)
        tone = next(a for a in p.args if a.startswith("aevalsrc="))
        assert tone.split(":", 1)[0].count("sin(") == channels

    def test_level_without_tone_refused(self) -> None:
        with pytest.raises(InvalidSpecError, match="needs --audio tone"):
            build_convert_plan("in.mp4", "o.mp4", source(), tone_level=-20)

    def test_bad_level_refused(self) -> None:
        with pytest.raises(InvalidSpecError, match="out of range"):
            build_convert_plan("in.mp4", "o.mp4", source(), audio_tone=True, tone_level=3)

    @pytest.mark.parametrize(
        ("channels", "layout", "tone", "kbps"),
        [(6, None, False, "384k"), (2, None, False, "128k"), (None, None, False, "128k"),
         (6, "stereo", False, "128k"), (6, None, True, "128k"), (2, "5.1", True, "384k")],
    )  # fmt: skip
    def test_aac_bitrate_follows_channels(
        self, channels: int | None, layout: str | None, tone: bool, kbps: str
    ) -> None:
        info = source().model_copy(update={"audio": AudioInfo(codec="aac", channels=channels)})
        p = build_convert_plan(
            "in.mp4", "o.mp4", info, res=Resolution(640, 360), layout=layout, audio_tone=tone
        )
        assert p.args[p.args.index("-b:a") + 1] == kbps


class TestConvertColor:
    @pytest.mark.parametrize(
        ("res", "src_height", "std"),
        [(None, 1080, "bt709"), (None, 720, "bt709"), (None, 576, "smpte170m"),
         (Resolution(640, 360), 1080, "smpte170m"), (Resolution(1920, 1080), 360, "bt709"),
         (Resolution(1280, 720), 480, "bt709"), (Resolution(720, 576), 720, "smpte170m")],
    )  # fmt: skip
    def test_output_height_picks_standard(
        self, res: Resolution | None, src_height: int, std: str
    ) -> None:
        info = source().model_copy(update={"height": src_height})
        p = build_convert_plan("in.mp4", "o.mp4", info, res=res)
        vf = p.args[p.args.index("-vf") + 1]
        assert f"colorspace={std}:color_primaries={std}:color_trc={std}:range=tv" in vf

    @pytest.mark.parametrize(
        ("space", "primaries", "transfer"),
        [(None, "bt2020", "smpte2084"), (None, "bt2020", "arib-std-b67"),
         (None, "smpte432", "bt709"), ("bt2020nc", None, None)],
    )  # fmt: skip
    def test_wide_color_source_keeps_its_tags(
        self, space: str | None, primaries: str | None, transfer: str | None
    ) -> None:
        info = source().model_copy(
            update={"color_space": space, "color_primaries": primaries, "color_transfer": transfer}
        )
        p = build_convert_plan("in.mp4", "o.mp4", info, fps=Fraction(25))
        vf = p.args[p.args.index("-vf") + 1]
        assert "setparams" not in vf and "out_color_matrix" not in vf

    def test_stream_copy_trim_untouched(self) -> None:
        p = build_convert_plan("in.mp4", "o.mp4", source(), duration=5.0)
        assert p.stream_copy and "-vf" not in p.args

    @pytest.mark.parametrize(
        ("height", "matrix"), [(1080, "bt709"), (720, "bt709"), (719, "bt601"), (480, "bt601")]
    )
    def test_color_vf(self, height: int, matrix: str) -> None:
        assert color_vf(height).startswith(f"scale=out_color_matrix={matrix}:out_range=tv,")
