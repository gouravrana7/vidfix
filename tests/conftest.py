"""Shared fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _own_folder(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run every test in an empty folder, so relative output names never meet real files."""
    folder: Path = tmp_path_factory.mktemp("cwd")
    monkeypatch.chdir(folder)
