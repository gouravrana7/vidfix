"""Wizard questions for countdown leaders, mono tracks and the QC verify checks."""

from __future__ import annotations

from pathlib import Path

import pytest
from rich.console import Console

from vidfix import interactive


class Script:
    """Feed canned answers to rich prompts in order ("" takes the default)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, answers: list[str | bool]) -> None:
        self.answers = list(answers)

        def next_answer(*args: object, default: object = None, **kwargs: object) -> object:
            value = self.answers.pop(0)
            if isinstance(value, bool):
                value = "yes" if value else "no"
            return default if value == "" and default not in (None, "") else value

        monkeypatch.setattr(interactive.Prompt, "ask", staticmethod(next_answer))


class Spy:
    """Record what each choose() menu offered, then answer like the real one."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.menus: dict[str, list[str]] = {}
        real = interactive.choose

        def spy(label: str, choices: list[str], **kwargs: object) -> str:
            self.menus[label] = list(choices)
            return real(label, choices, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(interactive, "choose", spy)


COUNTDOWN = "Countdown at the start? (leader with pips)"
MONO = "Separate mono tracks? (MXF uses 8)"


class TestCountdownAndTracks:
    def test_countdown_when_no_slate(self, monkeypatch: pytest.MonkeyPatch) -> None:
        spy = Spy(monkeypatch)
        Script(monkeypatch, [True, False, "10"])
        flags = interactive.ask_broadcast("o.ts", None, "24", {}, slate=True, duration=30.0)
        assert flags == ["--countdown", "10"]
        assert spy.menus[COUNTDOWN] == ["skip", "10", "5", "3"]

    def test_bad_countdown_reprompts(self, monkeypatch: pytest.MonkeyPatch) -> None:
        Script(monkeypatch, [True, False, "ten", "5", "30", "4"])
        assert interactive.ask_broadcast("o.ts", None, "24", {}, slate=True) == [
            "--countdown", "4",
        ]  # fmt: skip

    def test_short_clip_offers_only_what_fits(self, monkeypatch: pytest.MonkeyPatch) -> None:
        spy = Spy(monkeypatch)
        Script(monkeypatch, [True, False, ""])
        assert interactive.ask_broadcast("o.ts", None, "24", {}, slate=True) == []
        assert spy.menus[COUNTDOWN] == ["skip", "3"]
        Script(monkeypatch, [True, False, ""])
        interactive.ask_broadcast("o.ts", None, "24", {}, slate=True, duration=3.0)
        assert spy.menus[COUNTDOWN] == ["skip"]

    def test_slate_skips_countdown(self, monkeypatch: pytest.MonkeyPatch) -> None:
        spy = Spy(monkeypatch)
        Script(monkeypatch, [True, True])
        assert interactive.ask_broadcast("o.ts", None, "24", {}, slate=True) == ["--slate"]
        assert COUNTDOWN not in spy.menus

    @pytest.mark.parametrize(
        ("output", "audio", "asked"),
        [("o.mxf", True, True), ("o.mov", True, True), ("o.mkv", True, True),
         ("o.mp4", True, False), ("o.mxf", False, False)],
    )  # fmt: skip
    def test_mono_tracks_offered(
        self, monkeypatch: pytest.MonkeyPatch, output: str, audio: bool, asked: bool
    ) -> None:
        spy = Spy(monkeypatch)
        Script(monkeypatch, [True, "", "", "", "", ""])
        interactive.ask_broadcast(output, None, "24", {}, audio=audio)
        assert (MONO in spy.menus) is asked

    def test_bad_mono_tracks_reprompt(self, monkeypatch: pytest.MonkeyPatch) -> None:
        Script(monkeypatch, [True, "", "eight", "0", "8"])
        assert interactive.ask_broadcast("o.mkv", None, "24", {}, audio=True) == [
            "--mono-tracks", "8",
        ]  # fmt: skip

    def test_generate_flow_mono_tracks_replace_layout(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        Script(
            monkeypatch,
            ["", "o.mkv", "", "none", "24", "", "720p", "", "", "5.1", "", True, "", False,
             "3", "8", "", ""],
        )  # fmt: skip
        argv = interactive.generate_flow()
        assert argv[argv.index("--countdown") + 1] == "3"
        assert argv[argv.index("--mono-tracks") + 1] == "8"
        assert "--audio-layout" not in argv

    def test_generate_flow_keeps_layout_without_tracks(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        Script(
            monkeypatch,
            ["", "o.mkv", "", "none", "24", "", "720p", "", "", "5.1", "", True, "", False,
             "", "", "", ""],
        )  # fmt: skip
        argv = interactive.generate_flow()
        assert argv[argv.index("--audio-layout") + 1] == "5.1"


class TestQcChecksWizard:
    @pytest.mark.parametrize(
        ("answers", "flags"),
        [([True, "", "", "", "-1", "all", True],
          ["--true-peak", "-1", "--no-black", "--no-freeze", "--no-silence", "--legal"]),
         ([True, "", "", "", "", "frozen", False], ["--no-freeze"]),
         ([True, "", "", "", "-2", "black", False], ["--true-peak", "-2", "--no-black"]),
         ([True, "", "", "", "", "silent", True], ["--no-silence", "--legal"]),
         ([True, "", "", "", "loud", "-0.5", "", False], ["--true-peak", "-0.5"])],
    )  # fmt: skip
    def test_checks(
        self, monkeypatch: pytest.MonkeyPatch, answers: list[str | bool], flags: list[str]
    ) -> None:
        Script(monkeypatch, answers)
        assert interactive.ask_broadcast_checks() == flags

    def test_legal_question_names_range(self, monkeypatch: pytest.MonkeyPatch) -> None:
        spy = Spy(monkeypatch)
        Script(monkeypatch, [True, "", "", "", "", "", ""])
        interactive.ask_broadcast_checks()
        assert "Picture levels broadcast-legal? (16-235)" in spy.menus
        assert spy.menus["Fail on dead stretches?"] == [
            "no", "all", "black", "frozen", "silent",
        ]  # fmt: skip

    def test_verify_flow_with_only_a_switch(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        source = tmp_path / "in.mxf"
        source.write_bytes(b"x")
        Script(monkeypatch, [str(source), "", "", "", True, "", "", "", "", "", True])
        assert interactive.verify_flow() == ["verify", str(source), "--legal"]

    def test_verify_flow_nothing_reprompts(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        source = tmp_path / "in.mxf"
        source.write_bytes(b"x")
        Script(monkeypatch, [str(source), "", "", "", False, "", "", "", True, "", "", "", "",
                             "all", False])  # fmt: skip
        assert interactive.verify_flow()[2:] == ["--no-black", "--no-freeze", "--no-silence"]


def test_summary_plain_names() -> None:
    console = Console(record=True, width=100)
    console.print(
        interactive.summary(
            ["verify", "f.mxf", "--true-peak", "-1", "--no-black", "--no-freeze",
             "--no-silence", "--legal"]
        )
    )  # fmt: skip
    console.print(
        interactive.summary(
            ["generate", "--countdown", "10", "--mono-tracks", "8", "--slate", "-o", "o.mxf"]
        )
    )
    text = console.export_text()
    for name in ("highest true peak (dBTP)", "fail on black", "fail on frozen picture",
                 "fail on silence", "broadcast-legal levels", "countdown (s)",
                 "separate mono tracks", "slate"):  # fmt: skip
        assert name in text
    assert "no-black" not in text
