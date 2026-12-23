"""The wizard asks before it replaces a file."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from vidfix import interactive


@pytest.fixture
def answers(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    queue: list[str] = []

    def ask(*_args: object, **kwargs: object) -> str:
        return queue.pop(0) or str(kwargs.get("default") or "")

    monkeypatch.setattr(interactive, "_is_terminal", lambda: False)
    monkeypatch.setattr(interactive.Prompt, "ask", staticmethod(ask))
    return queue


def test_output_that_exists_is_asked_about(answers: list[str]) -> None:
    Path("a.mp4").touch()
    answers += ["a.mp4", "n", "b.mp4"]
    assert interactive.ask_output("a.mp4", interactive.ENCODE_EXTS) == "b.mp4"
    answers += ["a.mp4", "y"]
    assert interactive.ask_output("a.mp4", interactive.ENCODE_EXTS) == "a.mp4"
    assert answers == []


def test_wizard_adds_the_flag(answers: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    Path("a.mp4").touch()
    flows: Iterator[list[str]] = iter(
        [["generate", "-o", "a.mp4"], ["generate", "-o", "new.mp4"], ["info", "a.mp4"]]
    )
    monkeypatch.setitem(interactive.FLOWS, "generate", lambda: next(flows))
    for expected in (True, False, False):
        answers += ["generate", "run"]
        assert ("--overwrite" in interactive.wizard()) is expected


def test_variants_folder(answers: list[str]) -> None:
    Path("in.mp4").touch()
    Path("v").mkdir()
    Path("v/in_25fps_720p.mp4").touch()
    answers += ["in.mp4", "25", "720p", "v", "n", "w"]
    assert interactive.matrix_flow()[-2:] == ["-o", "w"]
    answers += ["in.mp4", "25", "720p", "v", "y"]
    assert interactive.matrix_flow()[-3:] == ["-o", "v", "--overwrite"]


def test_summary_names_the_switch() -> None:
    with interactive.console.capture() as seen:
        interactive.console.print(interactive.summary(["generate", "-o", "a.mp4", "--overwrite"]))
    assert "replace existing file" in seen.get()
