"""Shared pytest setup: temp dirs under ~ (never /tmp) and an isolated harness config."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest

from cli_anything.bambustudio.utils import bambustudio_backend as backend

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
    monkeypatch.delenv("BAMBU_ACCESS_CODE", raising=False)
    # No test may reach a real Home Assistant (and through it a real printer): the user's
    # saved connection is overridden with a closed port, and tests set a fake server's URL.
    monkeypatch.setenv("HASS_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("HASS_TOKEN", "fake-token")
    yield cfg


@pytest.fixture
def cat_3mf() -> str:
    return str(FIXTURES / "cat.3mf")


@pytest.fixture(autouse=True)
def one_slice_at_a_time(request, monkeypatch):
    """Integration tests wait, before each slice, until nobody else on this PC is slicing."""
    if not request.node.get_closest_marker("integration"):
        return

    def wait():
        deadline = time.monotonic() + 600
        while slices_running():
            assert time.monotonic() < deadline, "another bambu-studio slice never finished"
            time.sleep(3)

    real = backend.run_watched

    def waiting(*args, **kwargs):
        wait()
        return real(*args, **kwargs)

    wait()
    monkeypatch.setattr(backend, "run_watched", waiting)


def slices_running(run_name: str = "--slice") -> list[str]:
    ps = backend._powershell()
    if not ps:
        return []
    out = subprocess.run(
        [ps, "-NoProfile", "-NonInteractive", "-Command",
         "Get-CimInstance Win32_Process -Filter \"Name='bambu-studio.exe'\" | "
         "ForEach-Object { $_.CommandLine }"],
        capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL, check=False,
    )  # fmt: skip
    return [x for x in out.stdout.splitlines() if "--slice" in x and run_name in x]
