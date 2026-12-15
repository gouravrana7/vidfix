"""CLI options for countdown leaders, mono tracks and the QC verify checks (core mocked)."""

from __future__ import annotations

from typing import Any

import pytest
from typer.testing import CliRunner

from vidfix import cli
from vidfix.core.verify import PropertyCheck, VerifyResult
from vidfix.exceptions import InvalidSpecError

runner = CliRunner()


class Recorder:
    """Stand-in for a core function; records the keyword arguments."""

    def __init__(self, result: Any = None) -> None:
        self.kwargs: dict[str, Any] = {}
        self.result = result

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.kwargs = kwargs
        return self.result


def combined_output(result: Any) -> str:
    try:
        return str(result.output) + str(result.stderr)
    except ValueError:
        return str(result.output)


OK = VerifyResult(
    path="f.mxf",
    passed=True,
    checks=[PropertyCheck(name="legal", expected="yes", actual="yes", passed=True)],
)


class TestGenerateQc:
    @pytest.mark.parametrize(
        ("args", "countdown", "tracks"),
        [([], None, None), (["--countdown", "10"], 10, None), (["--mono-tracks", "8"], None, 8),
         (["--countdown", "3", "--mono-tracks", "16"], 3, 16)],
    )  # fmt: skip
    def test_options_reach_core(
        self,
        monkeypatch: pytest.MonkeyPatch,
        args: list[str],
        countdown: int | None,
        tracks: int | None,
    ) -> None:
        rec = Recorder()
        monkeypatch.setattr(cli.generate_mod, "generate", rec)
        assert runner.invoke(cli.app, ["generate", "-o", "o.mxf", *args]).exit_code == 0
        assert (rec.kwargs["countdown"], rec.kwargs["mono_tracks"]) == (countdown, tracks)

    @pytest.mark.parametrize(
        "args",
        [["--countdown", "2"], ["--countdown", "31"], ["--mono-tracks", "0"],
         ["--mono-tracks", "17"]],
    )  # fmt: skip
    def test_out_of_range_rejected(self, args: list[str]) -> None:
        assert runner.invoke(cli.app, ["generate", "-o", "o.mxf", *args]).exit_code == 2


class TestVerifyQc:
    @pytest.mark.parametrize(
        ("args", "key", "value"),
        [(["--true-peak", "-1"], "true_peak", -1.0), (["--no-black"], "no_black", True),
         (["--no-freeze"], "no_freeze", True), (["--no-silence"], "no_silence", True),
         (["--legal"], "legal", True)],
    )  # fmt: skip
    def test_check_alone_reaches_core(
        self, monkeypatch: pytest.MonkeyPatch, args: list[str], key: str, value: object
    ) -> None:
        rec = Recorder(OK)
        monkeypatch.setattr(cli.verify_mod, "verify", rec)
        assert runner.invoke(cli.app, ["verify", "f.mxf", *args]).exit_code == 0
        assert rec.kwargs[key] == value

    def test_defaults_off(self, monkeypatch: pytest.MonkeyPatch) -> None:
        rec = Recorder(OK)
        monkeypatch.setattr(cli.verify_mod, "verify", rec)
        assert runner.invoke(cli.app, ["verify", "f.mxf", "--fps", "25"]).exit_code == 0
        assert rec.kwargs["true_peak"] is None
        assert not any(rec.kwargs[k] for k in ("no_black", "no_freeze", "no_silence", "legal"))

    def test_nothing_to_verify_names_qc_checks(self) -> None:
        out = combined_output(runner.invoke(cli.app, ["verify", "f.mxf"]))
        flat = "".join(out.split())
        assert "--true-peak/--no-black/--no-freeze/--no-silence/--legal" in flat

    def test_core_error_is_friendly(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def no_picture(*_: object, **__: object) -> None:
            raise InvalidSpecError("No picture to check levels in.")

        monkeypatch.setattr(cli.verify_mod, "verify", no_picture)
        result = runner.invoke(cli.app, ["verify", "f.wav", "--legal"])
        assert result.exit_code == 2
        assert "No picture to check levels in." in combined_output(result)

    def test_help_names_ranges(self) -> None:
        out = runner.invoke(cli.app, ["verify", "--help"], env={"COLUMNS": "200"}).output
        assert "16-235" in out and "-1" in out
