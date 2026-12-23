"""Real-FFmpeg checks that nothing is lost, mistimed or overwritten without a word."""

from __future__ import annotations

import re
from fractions import Fraction
from pathlib import Path

import pytest
from typer.testing import CliRunner

from vidfix import probe
from vidfix.cli import app
from vidfix.core.ffmpeg import FFmpegRunner
from vidfix.core.generate import drawtext_available
from vidfix.core.probe import with_video_duration
from vidfix.exceptions import ConversionError

pytestmark = pytest.mark.integration

needs_drawtext = pytest.mark.skipif(not drawtext_available(), reason="FFmpeg has no drawtext")

SRT = "1\n00:00:00,200 --> 00:00:00,800\nhello\n"
FIELDS = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-flags", "+ildct+ilme"]


def make(*args: object) -> None:
    FFmpegRunner().run([str(arg) for arg in args])


def lavfi(*sources: str) -> list[str]:
    return [arg for source in sources for arg in ("-f", "lavfi", "-i", source)]


def run(*args: object, code: int = 0) -> str:
    result = CliRunner().invoke(app, [str(arg) for arg in args])
    text = " ".join(result.output.split())
    assert result.exit_code == code, text
    return text


def frames(path: Path) -> int:
    log = FFmpegRunner().run(["-i", str(path), "-map", "0:V:0", "-f", "null", "-"]).stderr
    return int(re.findall(r"frame=\s*(\d+)", log)[-1])


def picture_seconds(path: Path) -> float:
    info = with_video_duration(probe(path), FFmpegRunner())
    return info.duration if info.video_duration is None else info.video_duration


def field_counts(path: Path) -> tuple[int, int, int]:
    """Frames idet reads as (top field first, bottom field first, progressive)."""
    log = FFmpegRunner().run(["-i", str(path), "-vf", "idet", "-f", "null", "-"]).stderr
    found = re.findall(r"Multi frame.*TFF:\s*(\d+) BFF:\s*(\d+) Progressive:\s*(\d+)", log)[-1]
    return int(found[0]), int(found[1]), int(found[2])


def picture_hash(path: Path, tmp_path: Path) -> str:
    out = tmp_path / f"{path.stem}.md5"
    make("-i", path, "-map", "0:V:0", "-f", "md5", out)
    return out.read_text()


def interlaced(path: Path, order: str) -> Path:
    weave = "interleave_top" if order == "tff" else "interleave_bottom"
    extra = ["-x264-params", "bff=1"] if order == "bff" else []
    make(*lavfi("testsrc2=s=640x480:r=50:d=1,boxblur=3"),
         "-vf", f"tinterlace={weave},setfield={order}",
         *FIELDS, *extra, path)  # fmt: skip
    return path


@pytest.fixture(scope="module")
def media(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("keep")
    make(*lavfi("testsrc2=s=320x240:r=25:d=2", "sine=d=2"), "-c:v", "libx264",
         "-pix_fmt", "yuv420p", folder / "in.mp4")  # fmt: skip
    for name, seconds in (("short", "0.5"), ("same", "2"), ("long", "4")):
        make(*lavfi(f"sine=d={seconds}"), folder / f"{name}.wav")
    (folder / "s.srt").write_text(SRT)
    make("-i", folder / "in.mp4", "-i", folder / "s.srt", "-map", "0", "-map", "1",
         "-c", "copy", "-c:s", "mov_text", folder / "subs.mp4")  # fmt: skip
    make("-i", folder / "in.mp4", "-map", "0:v", "-map", "0:a", "-map", "0:a", "-c", "copy",
         folder / "two.mp4")  # fmt: skip
    make(*lavfi("testsrc2=s=320x240:r=25:d=1", "sine=d=2"), "-c:v", "libx264",
         "-pix_fmt", "yuv420p", folder / "longaudio.mp4")  # fmt: skip
    interlaced(folder / "tff.mp4", "tff")
    interlaced(folder / "bff.mp4", "bff")
    run("generate", "-o", folder / "df.mp4", "--preset", "df30", "--res", "360p",
        "--start-tc", "01:00:00;00", "--duration", "1s")  # fmt: skip
    return folder


class TestAttachLength:
    @pytest.mark.parametrize(
        ("audio", "word"), [("short", "no sound"), ("same", None), ("long", "is cut to")]
    )
    def test_video_keeps_every_frame(
        self, media: Path, tmp_path: Path, audio: str, word: str | None
    ) -> None:
        out = tmp_path / "o.mp4"
        text = run("attach", media / "in.mp4", "--audio", media / f"{audio}.wav", "-o", out)
        assert frames(out) == 50
        assert probe(out).duration == pytest.approx(2.0, abs=0.06)
        assert (word in text) if word else ("warning" not in text)

    def test_short_subtitles_cut_nothing(self, media: Path, tmp_path: Path) -> None:
        out = tmp_path / "o.mp4"
        run("attach", media / "in.mp4", "--audio", media / "same.wav",
            "--subs", media / "s.srt", "-o", out)  # fmt: skip
        assert frames(out) == 50 and probe(out).duration == pytest.approx(2.0, abs=0.06)


class TestExistingOutput:
    @pytest.mark.parametrize(
        "command",
        [["generate", "--duration", "1s", "--res", "160x120"],
         ["convert", "{in}", "--res", "160x120"],
         ["caption", "{in}", "--text", "x"],
         ["attach", "{in}", "--subs", "{srt}"],
         ["format", "{in}"]],
    )  # fmt: skip
    def test_refused_then_replaced(self, media: Path, tmp_path: Path, command: list[str]) -> None:
        if command[0] == "caption" and not drawtext_available():
            pytest.skip("FFmpeg has no drawtext")
        out = tmp_path / "o.mp4"
        out.write_text("precious")
        names = {"{in}": str(media / "in.mp4"), "{srt}": str(media / "s.srt")}
        argv = [names.get(arg, arg) for arg in command]
        assert "already exists" in run(*argv, "-o", out, code=1)
        assert out.read_text() == "precious"
        run(*argv, "-o", out, "--overwrite")
        assert frames(out) > 0 and list(tmp_path.iterdir()) == [out]

    def test_variants(self, media: Path, tmp_path: Path) -> None:
        taken = tmp_path / "in_25fps_160x120.mp4"
        taken.write_text("precious")
        argv = ["variants", media / "in.mp4", "--fps", "25", "--res", "160x120", "-o", tmp_path]
        assert "already exists" in run(*argv, code=1)
        assert taken.read_text() == "precious"
        run(*argv, "-y")
        assert frames(taken) == 50

    def test_input_is_never_replaced(self, tmp_path: Path) -> None:
        clip = tmp_path / "c.mp4"
        make(*lavfi("testsrc2=s=160x120:d=1"), clip)
        before = clip.read_bytes()
        text = run("convert", clip, "--fps", "10", "-o", clip, "--overwrite", code=1)
        assert "one of the input files" in text and clip.read_bytes() == before

    def test_failed_run_leaves_nothing(self, tmp_path: Path) -> None:
        from vidfix.core.formats import write_output

        out = tmp_path / "o.mp4"
        out.write_text("precious")
        with pytest.raises(ConversionError):
            write_output(FFmpegRunner(), ["-i", str(tmp_path / "missing.mp4"), str(out)])
        assert out.read_text() == "precious" and list(tmp_path.iterdir()) == [out]


class TestFields:
    def test_progressive_output_is_tagged_progressive(self, media: Path, tmp_path: Path) -> None:
        mxf, mov = tmp_path / "x.mxf", tmp_path / "x.mov"
        run("generate", "-o", mxf, "--preset", "xdcam-1080i5994", "--duration", "1s")
        assert "written progressive" in run("convert", mxf, "--res", "720p", "-o", mov)
        run("verify", mov, "--field-order", "progressive")

    def test_deinterlaced(self, media: Path, tmp_path: Path) -> None:
        out = tmp_path / "p.mp4"
        run("convert", media / "tff.mp4", "--progressive", "-o", out)
        assert field_counts(out)[2] >= 20 and probe(out).field_order == "progressive"

    @needs_drawtext
    def test_caption_turns_bottom_first_into_top_first(self, media: Path, tmp_path: Path) -> None:
        out = tmp_path / "c.mp4"
        assert field_counts(media / "bff.mp4")[1] >= 20
        run("caption", media / "bff.mp4", "--text", "x", "-o", out)
        assert probe(out).field_order == "tff" and field_counts(out)[0] >= 20

    @pytest.mark.parametrize("extra", [[], ["--stretch"]])
    @pytest.mark.parametrize("res", ["720x576", "480x360", "1280x480"])
    def test_resize_keeps_fields(
        self, media: Path, tmp_path: Path, res: str, extra: list[str]
    ) -> None:
        out = tmp_path / "r.mp4"
        run("convert", media / "tff.mp4", "--res", res, *extra, "-o", out)
        assert probe(out).field_order == "tff" and field_counts(out)[0] >= 20

    def test_height_h264_cannot_interlace(self, media: Path, tmp_path: Path) -> None:
        out = tmp_path / "r.mp4"
        assert "progressive" in run("convert", media / "tff.mp4", "--res", "720x486", "-o", out)
        assert probe(out).field_order == "progressive"


class TestTimecode:
    @pytest.mark.parametrize("fps", ["25", "30", "60"])
    def test_drop_frame_rewritten(self, media: Path, tmp_path: Path, fps: str) -> None:
        out = tmp_path / "o.mp4"
        assert "drop-frame" in run("convert", media / "df.mp4", "--fps", fps, "-o", out)
        assert probe(out).timecode == "01:00:00:00"

    def test_drop_frame_mxf_to_25(self, tmp_path: Path) -> None:
        source, out = tmp_path / "i.mxf", tmp_path / "o.mxf"
        run("generate", "-o", source, "--preset", "xdcam-1080i5994",
            "--start-tc", "01:00:00;00", "--duration", "1s")  # fmt: skip
        assert "timecode" in run("convert", source, "--fps", "25", "-o", out)
        assert probe(out).timecode == "01:00:00:00" and probe(out).fps == "25"

    def test_box_without_timecode(self, media: Path, tmp_path: Path) -> None:
        assert "left out" in run("convert", media / "df.mp4", "-o", tmp_path / "o.flac.3gp")

    @needs_drawtext
    def test_burn_in_starts_from_the_file(self, media: Path, tmp_path: Path) -> None:
        own, asked = tmp_path / "own.mp4", tmp_path / "asked.mp4"
        run("convert", media / "df.mp4", "--timecode", "-o", own)
        run("convert", media / "df.mp4", "--timecode", "--start-tc", "01:00:00;00", "-o", asked)
        assert probe(own).timecode == "01:00:00;00"
        assert picture_hash(own, tmp_path) == picture_hash(asked, tmp_path)


class TestPicture:
    def test_full_color_h264_kept(self, tmp_path: Path) -> None:
        source, out = tmp_path / "s.mp4", tmp_path / "o.mp4"
        make(*lavfi("testsrc2=s=320x240:d=1"), "-c:v", "libx264", "-pix_fmt", "yuv444p", source)
        run("convert", source, "--res", "160x120", "-o", out)
        assert probe(out).pix_fmt == "yuv444p"

    @pytest.mark.parametrize("fps", ["50", "60"])
    def test_smooth_keeps_the_length(self, media: Path, tmp_path: Path, fps: str) -> None:
        out = tmp_path / "o.mp4"
        run("convert", media / "in.mp4", "--fps", fps, "--smooth", "-o", out)
        assert frames(out) == 2 * int(fps)

    def test_smooth_then_freeze(self, media: Path, tmp_path: Path) -> None:
        out = tmp_path / "o.mp4"
        run("convert", media / "in.mp4", "--fps", "50", "--smooth", "--duration", "3s", "-o", out)
        assert frames(out) == 150

    def test_widescreen_sd_fills_the_frame(self, tmp_path: Path) -> None:
        source, out = tmp_path / "s.mp4", tmp_path / "o.mp4"
        make(*lavfi("color=white:s=720x576:r=25:d=0.4"), "-vf", "setsar=64/45", "-c:v", "libx264",
             "-pix_fmt", "yuv420p", source)  # fmt: skip
        run("convert", source, "--res", "1080p", "-o", out)
        log = FFmpegRunner().run(["-i", str(out), "-vf", "cropdetect=round=2", "-f", "null", "-"])
        assert "crop=1920:1080:0:0" in log.stderr

    def test_same_size_keeps_the_pixel_shape(self, tmp_path: Path) -> None:
        source, out = tmp_path / "s.mp4", tmp_path / "o.mp4"
        make(*lavfi("testsrc2=s=720x576:r=25:d=0.4"), "-vf", "setsar=64/45", "-c:v", "libx264",
             "-pix_fmt", "yuv420p", source)  # fmt: skip
        run("convert", source, "--res", "720x576", "-o", out)
        assert "SAR 64:45" in FFmpegRunner().run(["-i", str(out)], check=False).stderr

    @pytest.mark.parametrize("command", [["format"], ["convert", "--fps", "20"]])
    def test_odd_gif(self, tmp_path: Path, command: list[str]) -> None:
        source, out = tmp_path / "s.gif", tmp_path / "o.mp4"
        make(*lavfi("testsrc=s=255x191:r=10:d=1"), source)
        assert "254x190" in run(command[0], source, *command[1:], "-o", out)
        assert probe(out).resolution == "254x190"

    @pytest.mark.parametrize("codec", ["h264", "h265"])
    def test_odd_video(self, tmp_path: Path, codec: str) -> None:
        source, out = tmp_path / "s.webm", tmp_path / "o.mp4"
        make(*lavfi("testsrc=s=321x181:r=25:d=0.4"), "-pix_fmt", "yuv420p", source)
        assert "even" in run("convert", source, "--codec", codec, "-o", out)
        assert probe(out).resolution == "320x180"

    def test_codec_that_cannot_be_written(self, tmp_path: Path) -> None:
        source, out = tmp_path / "s.avi", tmp_path / "o.avi"
        make(*lavfi("testsrc=s=160x120:r=25:d=1"), "-c:v", "mjpeg", source)
        assert "mjpeg video can't be written" in run(
            "convert", source, "--duration", "0.5s", "-o", out
        )


class TestLongerAudio:
    @pytest.mark.parametrize("mode", ["freeze", "loop"])
    @pytest.mark.parametrize("seconds", [1.6, 3.0, 3.6])
    def test_picture_reaches_the_asked_length(
        self, media: Path, tmp_path: Path, mode: str, seconds: float
    ) -> None:
        out = tmp_path / "o.mp4"
        run("convert", media / "longaudio.mp4", "--duration", seconds, "--extend-mode", mode,
            "-o", out)  # fmt: skip
        assert picture_seconds(out) == pytest.approx(seconds, abs=0.05)
        run("verify", out, "--duration", seconds)

    def test_verify_finds_the_short_picture(self, media: Path) -> None:
        assert "picture 1.0" in run("verify", media / "longaudio.mp4", "--duration", "2", code=1)

    @pytest.mark.parametrize("ext", ["mkv", "mp4"])
    def test_length_counted_without_ffprobe(self, media: Path, tmp_path: Path, ext: str) -> None:
        clip = tmp_path / f"c.{ext}"
        make("-i", media / "longaudio.mp4", "-c", "copy", clip)
        info = probe(clip).model_copy(update={"video_duration": None})
        found = with_video_duration(info, FFmpegRunner()).video_duration
        assert found == pytest.approx(1.0, abs=0.01)


class TestCoverArt:
    @pytest.fixture
    def cover(self, tmp_path: Path) -> Path:
        out = tmp_path / "cov.mp3"
        make(*lavfi("sine=d=1", "color=red:s=64x64:d=0.04"), "-map", "0:a", "-map", "1:v",
             "-c:v", "mjpeg", "-pix_fmt", "yuvj420p",
             "-disposition:v", "attached_pic", out)  # fmt: skip
        return out

    def test_read_as_audio(self, cover: Path) -> None:
        assert "mp3 audio" in run("info", cover)

    def test_attach_and_extract(self, media: Path, tmp_path: Path, cover: Path) -> None:
        run("attach", media / "in.mp4", "--audio", cover, "-o", tmp_path / "o.mp4")
        run("format", cover, "-o", tmp_path / "o.wav")
        assert probe(tmp_path / "o.wav").duration == pytest.approx(1.0, abs=0.06)

    def test_cover_stored_before_the_video(self, media: Path, tmp_path: Path, cover: Path) -> None:
        both, out = tmp_path / "both.mp4", tmp_path / "o.mp4"
        make("-i", cover, "-i", media / "in.mp4", "-map", "0:v", "-map", "1:v", "-map", "1:a",
             "-c", "copy", "-disposition:v:0", "attached_pic", both)  # fmt: skip
        run("convert", both, "--res", "160x120", "-o", out)
        assert frames(out) == 50


class TestTracks:
    def test_subtitle_text_encoding(self, media: Path, tmp_path: Path) -> None:
        bad, out = tmp_path / "bad.srt", tmp_path / "o.mp4"
        bad.write_bytes(SRT.replace("hello", "café").encode("latin-1"))
        out.write_text("precious")
        text = run("attach", media / "in.mp4", "--subs", bad, "-o", out, "-y", code=1)
        assert "UTF-8" in text and "stderr" not in text and out.read_text() == "precious"

    def test_attach_audio_keeps_subtitles(self, media: Path, tmp_path: Path) -> None:
        out = tmp_path / "o.mp4"
        run("attach", media / "subs.mp4", "--audio", media / "same.wav", "-o", out)
        assert len(probe(out).subtitle_codecs) == 1

    @pytest.mark.parametrize("ext", ["mp4", "mkv"])
    def test_attach_subs_keeps_subtitles(self, media: Path, tmp_path: Path, ext: str) -> None:
        out = tmp_path / f"o.{ext}"
        run("attach", media / "subs.mp4", "--subs", media / "s.srt", "-o", out)
        assert len(probe(out).subtitle_codecs) == 2

    def test_dropped_subtitles_are_named(self, media: Path, tmp_path: Path) -> None:
        assert "subtitle" in run("format", media / "subs.mp4", "-o", tmp_path / "o.avi")

    @needs_drawtext
    def test_caption_passes_warnings_on(self, media: Path, tmp_path: Path) -> None:
        out = tmp_path / "o.avi"
        assert "subtitle" in run("caption", media / "subs.mp4", "--text", "x", "-o", out)

    def test_variants_pass_warnings_on(self, media: Path, tmp_path: Path) -> None:
        text = run("variants", media / "tff.mp4", "--fps", "25,50", "--res", "720p", "-o", tmp_path)
        assert text.count("written progressive") == 1

    @pytest.mark.parametrize(("ext", "tracks"), [("wav", 1), ("m4a", 2)])
    def test_audio_tracks(self, media: Path, tmp_path: Path, ext: str, tracks: int) -> None:
        out = tmp_path / f"o.{ext}"
        text = run("format", media / "two.mp4", "-o", out)
        assert probe(out).audio_track_count == tracks
        assert ("audio track(s)" in text) is (tracks == 1)


@pytest.mark.parametrize("codec", ["h264", "h265", "mpeg2"])
@pytest.mark.parametrize("fps", ["25", "29.97"])
def test_avi_length_is_exact(tmp_path: Path, codec: str, fps: str) -> None:
    out = tmp_path / "o.avi"
    run("generate", "-o", out, "--res", "240x180", "--duration", "8s", "--fps", fps,
        "--codec", codec)  # fmt: skip
    info = probe(out)
    assert info.duration == pytest.approx(8.0, abs=float(1 / Fraction(info.fps)))
    run("verify", out, "--duration", "8")


def test_avi_sound_matches_picture(tmp_path: Path) -> None:
    source, out = tmp_path / "s.mkv", tmp_path / "o.avi"
    make(*lavfi("color=black:s=160x120:r=25:d=2,drawbox=c=white:t=fill:enable='gte(t,1)'",
                r"aevalsrc=0.3*sin(6283*t)*gte(t\,1):s=48000:d=2"),
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", source)  # fmt: skip
    run("format", source, "-o", out)
    log = FFmpegRunner().run(
        ["-i", str(out), "-vf", "blackdetect=d=0.1", "-af", "silencedetect=n=-50dB:d=0.1",
         "-f", "null", "-"]
    ).stderr  # fmt: skip
    seen = float(re.findall(r"black_end:([\d.]+)", log)[0])
    heard = float(re.findall(r"silence_end: ([\d.]+)", log)[0])
    assert seen == pytest.approx(heard, abs=0.01)


class TestGeneratedFields:
    @pytest.mark.parametrize(
        ("name", "options", "count"),
        [("o.mp4", ["--res", "1080p", "--fps", "25", "--interlaced"], 25),
         ("o.ts", ["--res", "1080p", "--fps", "29.97", "--interlaced"], 30),
         ("o.mxf", ["--preset", "xdcam-1080i50"], 25),
         ("o.mxf", ["--preset", "xdcam-1080i5994"], 30),
         ("o.mp4", ["--preset", "broadcast-1080i"], 25)],
    )  # fmt: skip
    def test_every_frame_holds_two_moments(
        self, tmp_path: Path, name: str, options: list[str], count: int
    ) -> None:
        out = tmp_path / name
        run("generate", "-o", out, "--pattern", "testsrc", "--duration", "1s", *options)
        assert probe(out).field_order == "tff"
        assert frames(out) == count
        assert field_counts(out)[0] >= count - 2

    def test_fields_match_a_double_rate_video(self, tmp_path: Path) -> None:
        scores = {}
        for name, options in (
            ("double", ["--fps", "50"]),
            ("fields", ["--fps", "25", "--interlaced"]),
            ("whole", ["--fps", "25"]),
        ):
            run("generate", "-o", tmp_path / f"{name}.mp4", "--pattern", "testsrc",
                "--duration", "1s", "--res", "640x480", *options)  # fmt: skip
        for name in ("fields", "whole"):
            graph = (
                "[0:v]setfield=tff,separatefields,setpts=N[a];"
                "[1:v]setfield=tff,separatefields,"
                "select='eq(mod(n,4),0)+eq(mod(n,4),3)',setpts=N[b];[a][b]psnr"
            )
            log = FFmpegRunner().run(
                ["-i", str(tmp_path / f"{name}.mp4"), "-i", str(tmp_path / "double.mp4"),
                 "-lavfi", graph, "-f", "null", "-"]
            ).stderr  # fmt: skip
            scores[name] = float(re.findall(r"average:([\d.]+)", log)[-1])
        assert scores["fields"] > 36 and scores["whole"] < 32

    def test_deinterlacer_has_work_to_do(self, tmp_path: Path) -> None:
        source, out = tmp_path / "i.mp4", tmp_path / "p.mp4"
        run("generate", "-o", source, "--pattern", "testsrc", "--duration", "1s",
            "--res", "1080p", "--fps", "25", "--interlaced")  # fmt: skip
        run("convert", source, "--progressive", "-o", out)
        assert field_counts(source)[0] >= 23 and field_counts(out)[2] >= 23

    def test_progressive_has_no_fields(self, tmp_path: Path) -> None:
        out = tmp_path / "p.mp4"
        run("generate", "-o", out, "--pattern", "testsrc", "--duration", "1s",
            "--res", "1080p", "--fps", "25")  # fmt: skip
        assert field_counts(out)[0] == 0

    @pytest.mark.parametrize("pattern", ["smpte", "color-bars", "solid:red"])
    def test_colors_match_progressive(self, tmp_path: Path, pattern: str) -> None:
        shots = []
        for scan in ("--interlaced", "--progressive"):
            clip, raw = tmp_path / f"c{scan}.mp4", tmp_path / f"c{scan}.gray"
            run("generate", "-o", clip, "--pattern", pattern, "--duration", "1s",
                "--res", "640x480", "--fps", "25", scan)  # fmt: skip
            make("-i", clip, "-frames:v", "1", "-vf", "scale=16:12:flags=area,format=yuv444p",
                 "-f", "rawvideo", raw)  # fmt: skip
            shots.append(raw.read_bytes())
        assert max(abs(a - b) for a, b in zip(*shots, strict=True)) <= 6

    @needs_drawtext
    def test_burn_in_is_steady_within_a_frame(self, tmp_path: Path) -> None:
        out = tmp_path / "t.mp4"
        run("generate", "-o", out, "--duration", "1s", "--res", "640x480", "--fps", "25",
            "--interlaced", "--timecode", "--start-tc", "10:00:00:00")  # fmt: skip
        assert probe(out).timecode == "10:00:00:00" and frames(out) == 25
        assert field_counts(out)[0] == 0
