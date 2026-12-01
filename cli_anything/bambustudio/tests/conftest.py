"""Shared pytest setup: temp dirs under ~ (never /tmp) and an isolated harness config."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


def pytest_configure(config):
    if not config.option.basetemp:
        base = Path(
            os.environ.get(
                "CLI_ANYTHING_BAMBUSTUDIO_TEST_TMP",
                Path.home() / ".cache" / "cli-anything-bambustudio" / "pytest",
            )
        )
        base.mkdir(parents=True, exist_ok=True)
        config.option.basetemp = str(base)


@pytest.fixture(autouse=True)
def isolated_config(tmp_path_factory, monkeypatch):
    """Each test gets its own config file so `exe use` / `config set` never touch the user's."""
    cfg = tmp_path_factory.mktemp("cfg") / "config.json"
    monkeypatch.setenv("CLI_ANYTHING_BAMBUSTUDIO_CONFIG", str(cfg))
    monkeypatch.delenv("BAMBUSTUDIO_EXE", raising=False)
    yield cfg


@pytest.fixture
def cat_3mf() -> str:
    return str(FIXTURES / "cat.3mf")
