"""User text with square brackets prints as typed, not read as a style tag."""

from __future__ import annotations

from pathlib import Path

import pytest
from rich.console import Console

from vidfix import cli, interactive
from vidfix.core.ffmpeg import ProgressEvent
from vidfix.core.matrix import MatrixJob, MatrixResult
from vidfix.core.verify import PropertyCheck, VerifyResult
from vidfix.exceptions import InvalidSpecError

NAME = "clip[x][red]a[/red].mp4"


@pytest.fixture()
def out(monkeypatch: pytest.MonkeyPatch) -> Console:
    console = Console(record=True, width=200)
    monkeypatch.setattr(cli, "console", console)
    monkeypatch.setattr(cli, "err_console", console)
    monkeypatch.setattr(interactive, "console", console)
    return console


def test_error_keeps_brackets(out: Console) -> None:
    with pytest.raises(cli.typer.Exit):
        cli._fail(InvalidSpecError(f"File not found: {NAME}"))
    assert f"error: File not found: {NAME}" in out.export_text()


def test_wrote_keeps_brackets(out: Console, tmp_path: Path) -> None:
    cli._wrote(tmp_path / NAME)
    text = out.export_text()
    assert f"wrote {tmp_path / NAME}" in text
    assert f"location: {(tmp_path / NAME).resolve()}" in text


def test_verify_table_keeps_brackets(out: Console) -> None:
    check = PropertyCheck(name="fps", expected="[x]", actual="[red]y", passed=False)
    result = VerifyResult(path=NAME, passed=False, checks=[check])
    out.print(cli._verify_table(NAME, result))
    text = out.export_text()
    assert NAME in text
    assert "[x]" in text and "[red]y" in text


def test_progress_label_keeps_brackets(out: Console) -> None:
    with cli._ProgressBar(f"generate {NAME}", 1.0) as tick:
        tick(ProgressEvent(seconds=1.0, done=True))
    assert NAME in out.export_text()


def test_matrix_table_keeps_brackets(out: Console, monkeypatch: pytest.MonkeyPatch) -> None:
    job = MatrixJob(fps="25", res="720p", output=Path("o[x].mp4"))
    failed = [MatrixResult(job=job, ok=False, error="[b]")]
    monkeypatch.setattr(cli.matrix_mod, "run_matrix", lambda *a, **k: failed)
    with pytest.raises(cli.typer.Exit):
        cli.matrix(Path("[in].mp4"), Path("[o]"), fps="25", res="720p", codec="h264", jobs=1)
    text = out.export_text()
    assert "o[x].mp4" in text and "FAIL [b]" in text and "[in].mp4 → [o]" in text


def test_preset_tables_keep_brackets(out: Console, monkeypatch: pytest.MonkeyPatch) -> None:
    presets = {"p": {"description": "[desc]", "fps": "[25]"}}
    monkeypatch.setattr(cli.presets_mod, "load_presets", lambda: presets)
    monkeypatch.setattr(cli.presets_mod, "get_preset", lambda _: presets["p"])
    cli.preset_list()
    cli.preset_show("p")
    text = out.export_text()
    assert "[desc]" in text and "fps=[25]" in text


def test_wizard_summary_keeps_brackets(out: Console) -> None:
    out.print(interactive.summary(["caption", NAME, "--text", "[bold]hi", "-o", "o.mp4"]))
    text = out.export_text()
    assert NAME in text and "[bold]hi" in text


def test_numbered_menu_and_problem_keep_brackets(
    out: Console, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = iter(["bad", "1"])
    monkeypatch.setattr(interactive, "_is_terminal", lambda: False)
    monkeypatch.setattr(interactive.Prompt, "ask", lambda *a, **k: next(answers))

    def check(raw: str) -> str:
        raise InvalidSpecError(f"not [x] {raw}")

    assert interactive.choose("Pick", [NAME], other=check) == NAME
    text = out.export_text()
    assert NAME in text and "not [x] bad" in text
