"""End to end: the real CLI binary, real files, no mocks.

The rest of the suite covers this code two other ways -- `test_cli.py` drives
the commands with the FFmpeg layer mocked, and `test_integration.py` calls the
Python functions against real FFmpeg. Neither runs the thing a user runs. If
argument wiring, exit codes or file output broke, both would still pass.

These are the slowest tests in the repo on purpose. Every clip is one second
at 160x120.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from vidfix import probe

pytestmark = pytest.mark.e2e

TIMEOUT = 300


def cli(*args: str) -> subprocess.CompletedProcess[str]:
    """Run the CLI the way a user does, through the module entry point.

    stdin is DEVNULL because with no arguments the CLI opens an interactive
    wizard and a test must never wait on a prompt. It is DEVNULL rather than
    `input=""`, which on Windows returned a CompletedProcess whose stdout was
    None. The encoding is explicit so a Windows runner does not decode the
    output with its local code page.
    """
    return subprocess.run(
        [sys.executable, "-m", "vidfix", *args],
        capture_output=True,
        stdin=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=TIMEOUT,
    )


def said(done: subprocess.CompletedProcess[str]) -> str:
    """Both streams as one string. Rich sends errors to either one."""
    return (done.stdout or "") + (done.stderr or "")


ANSI = re.compile(r"\x1b\[[0-9;]*m")


def plain(text: str) -> str:
    """Rich wraps and colours its errors, so match on the text, not the bytes."""
    return ANSI.sub("", text).replace("\n", " ")


def spoke(done: subprocess.CompletedProcess[str]) -> str:
    """Both streams, de-coloured and unwrapped."""
    return plain(said(done))


def ok(*args: str) -> subprocess.CompletedProcess[str]:
    done = cli(*args)
    assert done.returncode == 0, f"vidfix {' '.join(args)} failed:\n{said(done)}"
    return done


@pytest.fixture(scope="module")
def clip(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One generated clip, made through the CLI, reused by the read-only tests."""
    out = tmp_path_factory.mktemp("e2e") / "base.mp4"
    ok("generate", "-o", str(out), "--fps", "30", "--duration", "1", "--res", "160x120")
    return out


class TestGenerate:
    def test_it_writes_a_file_that_matches_the_spec(self, clip: Path) -> None:
        assert clip.exists() and clip.stat().st_size > 0
        info = probe(clip)
        assert (info.width, info.height) == (160, 120)
        assert info.fps_float == pytest.approx(30, abs=0.01)
        assert info.duration == pytest.approx(1.0, abs=0.15)

    def test_a_missing_output_flag_is_a_clean_error(self, tmp_path: Path) -> None:
        done = cli("generate", "--fps", "30")
        assert done.returncode != 0
        assert "Traceback" not in said(done)
        assert "Usage" in spoke(done)

    def test_an_impossible_spec_is_refused_without_writing_a_file(self, tmp_path: Path) -> None:
        out = tmp_path / "bad.mp4"
        done = cli("generate", "-o", str(out), "--fps", "0", "--duration", "1")
        assert done.returncode != 0
        assert "Traceback" not in said(done)
        assert not out.exists(), "a refused spec must not leave a partial file behind"


class TestVerifyExitCode:
    """Verify is documented as a CI gate: exit 0 on pass, 1 on fail, 2 on bad usage.

    Nothing else in the suite runs that contract against a real file, and a
    gate with the wrong exit code fails silently in every pipeline using it.
    """

    def test_it_exits_zero_when_the_file_matches(self, clip: Path) -> None:
        done = cli("verify", str(clip), "--fps", "30", "--res", "160x120")
        assert done.returncode == 0, said(done)

    def test_it_exits_one_when_the_file_does_not_match(self, clip: Path) -> None:
        done = cli("verify", str(clip), "--fps", "60")
        assert done.returncode == 1, f"expected a failed gate, got {done.returncode}"

    def test_a_wrong_resolution_fails_the_gate(self, clip: Path) -> None:
        assert cli("verify", str(clip), "--res", "1920x1080").returncode == 1

    def test_a_wrong_codec_fails_the_gate(self, clip: Path) -> None:
        assert cli("verify", str(clip), "--codec", "vp9").returncode == 1

    def test_the_json_output_is_machine_readable(self, clip: Path) -> None:
        done = cli("verify", str(clip), "--fps", "30", "--json")
        assert done.returncode == 0, said(done)
        payload = json.loads(done.stdout or "")
        assert payload["passed"] is True

    def test_the_json_output_still_parses_when_the_gate_fails(self, clip: Path) -> None:
        done = cli("verify", str(clip), "--fps", "60", "--json")
        assert done.returncode == 1
        assert json.loads(done.stdout or "")["passed"] is False

    def test_a_missing_file_is_bad_usage_not_a_failed_check(self, tmp_path: Path) -> None:
        done = cli("verify", str(tmp_path / "nope.mp4"), "--fps", "30")
        assert done.returncode == 2, said(done)

    def test_nothing_to_check_is_bad_usage(self, clip: Path) -> None:
        assert cli("verify", str(clip)).returncode == 2


class TestConvert:
    def test_it_changes_fps_and_resolution_on_disk(self, clip: Path, tmp_path: Path) -> None:
        out = tmp_path / "converted.mp4"
        ok("convert", str(clip), "-o", str(out), "--fps", "15", "--res", "120x120")
        info = probe(out)
        assert (info.width, info.height) == (120, 120)
        assert info.fps_float == pytest.approx(15, abs=0.01)

    def test_the_result_passes_its_own_verify(self, clip: Path, tmp_path: Path) -> None:
        """The two commands have to agree about the same file."""
        out = tmp_path / "chained.mp4"
        ok("convert", str(clip), "-o", str(out), "--fps", "15", "--res", "120x120")
        done = cli("verify", str(out), "--fps", "15", "--res", "120x120")
        assert done.returncode == 0, said(done)

    def test_a_missing_input_fails_before_touching_the_output(self, tmp_path: Path) -> None:
        out = tmp_path / "never.mp4"
        done = cli("convert", str(tmp_path / "ghost.mp4"), "-o", str(out), "--fps", "15")
        assert done.returncode != 0
        assert "Traceback" not in said(done)
        assert not out.exists()


class TestFormat:
    def test_the_extension_picks_the_container(self, clip: Path, tmp_path: Path) -> None:
        out = tmp_path / "repacked.mkv"
        ok("format", str(clip), "-o", str(out))
        assert out.exists()
        assert "matroska" in probe(out).container or probe(out).container == "mkv"


class TestCaption:
    def test_it_burns_text_and_keeps_the_timing(self, clip: Path, tmp_path: Path) -> None:
        out = tmp_path / "captioned.mp4"
        done = cli("caption", str(clip), "-o", str(out), "--text", "hello")
        if done.returncode != 0 and "drawtext" in plain(done.stdout + done.stderr):
            pytest.skip("the bundled FFmpeg on this platform has no drawtext filter")
        assert done.returncode == 0, said(done) + done.stderr
        before, after = probe(clip), probe(out)
        assert after.duration == pytest.approx(before.duration, abs=0.2)
        assert (after.width, after.height) == (before.width, before.height)


class TestVariants:
    def test_it_writes_one_file_per_combination(self, clip: Path, tmp_path: Path) -> None:
        outdir = tmp_path / "variants"
        ok("variants", str(clip), "-o", str(outdir), "--fps", "15,30", "--res", "120x120")
        written = sorted(outdir.glob("*.mp4"))
        assert len(written) == 2, [p.name for p in written]
        for path in written:
            assert probe(path).width == 120


class TestInfo:
    def test_the_json_output_round_trips(self, clip: Path) -> None:
        done = ok("info", str(clip), "--json")
        payload = json.loads(done.stdout or "")
        assert payload["width"] == 160
        assert payload["container"]

    def test_the_table_output_names_the_file(self, clip: Path) -> None:
        assert clip.name in spoke(ok("info", str(clip)))


class TestTheWholeJourney:
    def test_generate_convert_verify_through_the_cli_only(self, tmp_path: Path) -> None:
        """What a user actually does, with nothing imported but the probe."""
        source = tmp_path / "source.mp4"
        final = tmp_path / "final.mkv"

        ok("generate", "-o", str(source), "--fps", "30", "--duration", "1", "--res", "160x120")
        ok("convert", str(source), "-o", str(final), "--fps", "15", "--res", "80x80")
        gate = cli("verify", str(final), "--fps", "15", "--res", "80x80", "--duration", "1")
        assert gate.returncode == 0, gate.stdout

        info = probe(final)
        assert (info.width, info.height) == (80, 80)
        assert info.fps_float == pytest.approx(15, abs=0.01)


@pytest.fixture(scope="module")
def master(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """An 8-track interlaced XDCAM master with a start timecode, made through the CLI."""
    out = tmp_path_factory.mktemp("bc") / "master.mxf"
    ok(
        "generate", "-o", str(out), "--preset", "xdcam-1080i50", "--mono-tracks", "8",
        "--duration", "4s", "--start-tc", "10:00:00:00",
    )  # fmt: skip
    return out


class TestBroadcastJourneyKeepsWhatWasNotAsked:
    """A broadcast master through convert, attach and format: only the asked thing changes.

    An 8-track interlaced XDCAM file used to come out with one audio track, 4:2:0
    and progressive after a plain trim, caption or container change.
    """

    def test_trim_keeps_tracks_fields_and_timecode(self, master: Path, tmp_path: Path) -> None:
        out = tmp_path / "trim.mxf"
        ok("convert", str(master), "--duration", "2s", "-o", str(out))
        gate = cli(
            "verify", str(out), "--audio-tracks", "8", "--pix-fmt", "yuv422p",
            "--field-order", "tff", "--start-tc", "10:00:00:00", "--duration", "2",
        )  # fmt: skip
        assert gate.returncode == 0, said(gate)

    def test_attach_subtitles_keeps_every_track(self, master: Path, tmp_path: Path) -> None:
        srt = tmp_path / "s.srt"
        srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n", encoding="utf-8")
        out = tmp_path / "subbed.mkv"
        ok("attach", str(master), "--subs", str(srt), "-o", str(out))
        assert cli("verify", str(out), "--audio-tracks", "8").returncode == 0

    def test_format_change_keeps_422(self, master: Path, tmp_path: Path) -> None:
        out = tmp_path / "master.mov"
        ok("format", str(master), "-o", str(out))
        gate = cli("verify", str(out), "--audio-tracks", "8", "--pix-fmt", "yuv422p")
        assert gate.returncode == 0, said(gate)

    def test_same_type_with_nothing_to_change_is_refused(
        self, master: Path, tmp_path: Path
    ) -> None:
        out = tmp_path / "same.mxf"
        done = cli("convert", str(master), "-o", str(out))
        assert done.returncode == 1
        assert "Nothing to change" in spoke(done)
        assert not out.exists()
