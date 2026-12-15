"""Unit tests for the convert planner (no FFmpeg execution)."""

from __future__ import annotations

from fractions import Fraction

import pytest

from vidfix.core.convert import build_convert_plan, convert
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
        p = build_convert_plan(
            "in.mp4", "out.mp4", source(codec="hevc"), codec="h264", duration=5.0
        )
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
        assert not p.stream_copy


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
        assert "0:v:0" in p.args and "1:a" in p.args

    def test_audio_silence_maps_anullsrc_and_shortest(self) -> None:
        p = build_convert_plan("in.mp4", "out.mp4", source(), audio_silence=True)
        assert any(a == "anullsrc=r=48000:cl=mono" for a in p.args)
        assert "0:v:0" in p.args and "1:a" in p.args
        assert p.args[p.args.index("-t") + 1] == "10.0"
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
        assert not p.stream_copy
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
        [(6, None, False, "768k"), (2, None, False, "128k"), (None, None, False, "128k"),
         (6, "stereo", False, "128k"), (6, None, True, "768k"), (2, "5.1", True, "768k")],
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


class TestKeepSource:
    def test_all_audio_tracks_mapped(self) -> None:
        info = source().model_copy(update={"audio_track_count": 3})
        p = build_convert_plan("in.mp4", "o.mkv", info, fps=Fraction(25))
        assert [p.args[i + 1] for i, a in enumerate(p.args) if a == "-map"][:4] == [
            "0:v:0",
            "0:a:0",
            "0:a:1",
            "0:a:2",
        ]

    def test_box_with_fewer_tracks_warns(self) -> None:
        info = source().model_copy(update={"audio_track_count": 8})
        p = build_convert_plan("in.mp4", "o.flv", info)
        assert "0:a:1" not in p.args
        assert any("kept the first 1 of 8" in w for w in p.warnings)

    def test_source_codec_and_pix_fmt_kept(self) -> None:
        info = source(codec="prores").model_copy(update={"pix_fmt": "yuv422p10le"})
        p = build_convert_plan("in.mov", "o.mov", info, fps=Fraction(25))
        assert "prores_ks" in p.args
        assert p.args[p.args.index("-pix_fmt") + 1] == "yuv422p10le"

    def test_interlaced_source_stays_interlaced(self) -> None:
        info = source().model_copy(update={"fps": "25", "field_order": "tff"})
        p = build_convert_plan("in.mp4", "o.mp4", info, duration=12.0)
        assert any("setfield=tff" in a for a in p.args)
        assert not p.warnings

    def test_interlaced_source_progressive_when_output_cannot(self) -> None:
        info = source().model_copy(update={"fps": "25", "field_order": "tff"})
        p = build_convert_plan("in.mp4", "o.mp4", info, res=Resolution(1280, 720))
        assert not any("setfield" in a for a in p.args)
        assert any("written progressive" in w for w in p.warnings)

    def test_tone_follows_source_tracks_and_channels(self) -> None:
        info = source().model_copy(
            update={"audio": AudioInfo(codec="aac", channels=2), "audio_track_count": 2}
        )
        p = build_convert_plan("in.mp4", "o.mp4", info, audio_silence=True)
        assert p.args.count("anullsrc=r=48000:cl=stereo") == 2
        assert "2:a" in p.args


class TestNothingToChange:
    def test_same_type_no_option_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import vidfix.core.convert as mod

        monkeypatch.setattr(mod, "probe", lambda *_a, **_k: source())
        with pytest.raises(InvalidSpecError, match="Nothing to change"):
            convert("in.mp4", "out.mp4", runner=object())  # type: ignore[arg-type]


class TestKeepHelpers:
    def test_prores_4444_stays_4444(self) -> None:
        from vidfix.core.convert import keep_pix_fmt
        from vidfix.core.ffmpeg import video_codec_args

        info = source(codec="prores").model_copy(update={"pix_fmt": "yuv444p12le"})
        args = keep_pix_fmt(video_codec_args("prores"), "prores", info)
        assert args[args.index("-pix_fmt") + 1] == "yuv444p10le"
        assert args[args.index("-profile:v") + 1] == "4"

    @pytest.mark.parametrize(("codec", "kept"), [("h265", True), ("vp9", True), ("h264", False)])
    def test_ten_bit_kept_only_into_high_depth_codecs(self, codec: str, kept: bool) -> None:
        from vidfix.core.convert import keep_pix_fmt
        from vidfix.core.ffmpeg import video_codec_args

        info = source(codec="prores").model_copy(update={"pix_fmt": "yuv420p10le"})
        args = keep_pix_fmt(video_codec_args(codec), codec, info)
        assert ("yuv420p10le" in args) is kept

    def test_source_timecode_carried_where_it_fits(self) -> None:
        info = source().model_copy(update={"timecode": "10:00:00:00"})
        p = build_convert_plan("in.mp4", "o.mov", info, fps=Fraction(25))
        assert p.args[p.args.index("-timecode") + 1] == "10:00:00:00"
        assert "-timecode" not in build_convert_plan("in.mp4", "o.ts", info, fps=Fraction(25)).args

    def test_pcm_kept_in_mov_not_in_mp4(self) -> None:
        info = source().model_copy(update={"audio": AudioInfo(codec="pcm_s24le", channels=2)})
        mov = build_convert_plan("in.mov", "o.mov", info, fps=Fraction(25)).args
        mp4 = build_convert_plan("in.mov", "o.mp4", info, fps=Fraction(25)).args
        assert mov[mov.index("-c:a") + 1] == "pcm_s24le"
        assert mp4[mp4.index("-c:a") + 1] == "aac"

    def test_wide_color_tags_carried(self) -> None:
        info = source(codec="hevc").model_copy(
            update={"color_space": "bt2020nc", "color_transfer": "smpte2084"}
        )
        args = build_convert_plan("in.mp4", "o.mkv", info, fps=Fraction(25)).args
        assert args[args.index("-color_trc") + 1] == "smpte2084"
        assert "-color_primaries" not in args


class TestFullRange:
    def test_full_range_source_stays_full(self) -> None:
        info = source().model_copy(update={"color_range": "pc"})
        vf = build_convert_plan("in.mp4", "o.mp4", info, fps=Fraction(25)).args
        chain = vf[vf.index("-vf") + 1]
        assert "out_range=pc" in chain and "range=pc" in chain

    def test_limited_range_source_stays_broadcast(self) -> None:
        vf = build_convert_plan("in.mp4", "o.mp4", source(), fps=Fraction(25)).args
        assert "out_range=tv" in vf[vf.index("-vf") + 1]


class TestSubtitleAndToneLimits:
    def test_text_subs_mapped_picture_subs_left_out(self) -> None:
        info = source().model_copy(update={"subtitle_codecs": ["hdmv_pgs_subtitle", "subrip"]})
        p = build_convert_plan("in.mkv", "o.mkv", info, fps=Fraction(25))
        assert "0:s:1" in p.args and "0:s:0" not in p.args
        assert p.args[p.args.index("-c:s") + 1] == "srt"
        assert any("left out 1 subtitle" in w for w in p.warnings)

    def test_box_without_subs_warns(self) -> None:
        info = source().model_copy(update={"subtitle_codecs": ["subrip"]})
        p = build_convert_plan("in.mkv", "o.avi", info, fps=Fraction(25))
        assert "-c:s" not in p.args
        assert any("left out 1 subtitle" in w for w in p.warnings)

    def test_tone_tracks_follow_box_limit(self) -> None:
        info = source().model_copy(update={"audio_track_count": 8})
        p = build_convert_plan("in.mp4", "o.flv", info, audio_tone=True)
        assert "1:a" in p.args and "2:a" not in p.args
        assert any("kept the first 1 of 8" in w for w in p.warnings)


def test_smooth_refuses_single_frame() -> None:
    one = source(duration=0.04).model_copy(update={"fps": "25"})
    with pytest.raises(InvalidSpecError, match="single frame"):
        build_convert_plan("in.mp4", "o.mp4", one, fps=Fraction(50), smooth=True)


@pytest.mark.parametrize(("start", "duration"), [(10.0, None), (12.0, "12s")])
def test_caption_starting_after_the_end_refused(
    monkeypatch: pytest.MonkeyPatch, start: float, duration: str | None
) -> None:
    import vidfix.core.convert as mod

    monkeypatch.setattr(mod, "probe", lambda *_a, **_k: source())
    with pytest.raises(InvalidSpecError, match="video ends at"):
        convert(
            "in.mp4", "o.mkv", text="hi", start=start, duration=duration,
            runner=object(),  # type: ignore[arg-type]
        )  # fmt: skip
