"""Stopping a slicer run that cannot finish, with a stand-in executable."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time

import pytest

from cli_anything.bambustudio.core import slicer
from cli_anything.bambustudio.tests.test_core import make_3mf
from cli_anything.bambustudio.utils import bambustudio_backend as backend

TOKEN = "20260101T000000Z-run"


def script(path, body):
    path.write_text(f"#!{sys.executable}\n{body}")
    path.chmod(0o755)
    return str(path)


class TestWatcher:
    def make(self, monkeypatch):
        monkeypatch.setattr(backend, "_powershell", lambda: None)
        return backend._Watcher(TOKEN, "x.exe", "", 60)

    def test_dialog_needs_two_ticks(self, monkeypatch):
        w = self.make(monkeypatch)
        w.feed({"event": "found", "pid": 7})
        w.feed({"event": "tick", "cpu": 1, "title": "Oops", "text": "body"})
        assert w.pid == 7 and w.problem(90) is None
        w.feed({"event": "tick", "cpu": 1, "title": "Oops"})
        assert w.problem(90) == "dialog" and w.dialog["text"] == "body"
        w.feed({"event": "tick", "cpu": 1, "title": ""})
        assert w.problem(90) is None

    def test_stall(self, monkeypatch):
        w = self.make(monkeypatch)
        assert w.problem(0.01) is None  # never seen: nothing to judge
        w.feed({"event": "tick", "cpu": 1.0, "title": ""})
        w.cpu_changed -= 100
        assert w.problem(90) == "stall" and w.problem(0) is None
        w.feed({"event": "tick", "cpu": 1.5, "title": ""})
        assert w.problem(90) is None


class TestRunWatched:
    def test_normal_run(self, tmp_path):
        exe = script(tmp_path / "bs", "import sys; print('out'); sys.exit(3)")
        p = backend.run_watched(exe, [TOKEN], TOKEN, str(tmp_path))
        assert p.returncode == 3 and p.stdout == "out\n"

    def test_timeout_stops_the_process(self, tmp_path):
        exe = script(tmp_path / "bs", f"import os,time; open({str(tmp_path / 'pid')!r},'w')"
                     ".write(str(os.getpid())); time.sleep(60)")  # fmt: skip
        with pytest.raises(backend.RunStopped, match="did not finish within 1s") as e:
            backend.run_watched(exe, [TOKEN], TOKEN, str(tmp_path), timeout=1)
        assert e.value.info["kind"] == "timeout"
        with pytest.raises(ProcessLookupError):
            os.kill(int((tmp_path / "pid").read_text()), 0)

    def test_windows_dialog(self, tmp_path, monkeypatch):
        """The Windows side is replaced: a watcher that reports the window, a recorded stop."""
        exe = script(tmp_path / "bambu-studio.exe", "import time; time.sleep(60)")
        stopped = []

        class Fake(backend._Watcher):
            def __init__(self, *args):
                monkeypatch.setattr(backend, "_powershell", lambda: None)
                super().__init__(*args)
                for _ in range(2):
                    self.feed({"event": "tick", "cpu": 1, "title": "Bambu Studio - Out of Memory"})

        monkeypatch.setattr(backend, "_Watcher", Fake)
        monkeypatch.setattr(backend, "needs_windows_paths", lambda exe: True)
        monkeypatch.setattr(
            backend, "stop_windows_run", lambda t, n: stopped.append((t, n)) or [4242]
        )
        with pytest.raises(backend.RunStopped, match="Out of Memory") as e:
            backend.run_watched(exe, [TOKEN], TOKEN, str(tmp_path))
        assert stopped == [(TOKEN, "bambu-studio.exe")]
        assert e.value.info["stopped_pids"] == [4242]
        assert "inherits_group" in e.value.info["likely_cause"]

    def test_stop_script_only_matches_this_run(self, monkeypatch):
        seen = {}

        def fake_run(argv, **kw):
            seen["script"] = argv[-1]
            return subprocess.CompletedProcess(argv, 0, "123\r\n", "")

        monkeypatch.setattr(backend, "_powershell", lambda: "powershell.exe")
        monkeypatch.setattr(backend.subprocess, "run", fake_run)
        assert backend.stop_windows_run(TOKEN) == [123]
        assert f"Contains('{TOKEN}')" in seen["script"]
        assert (
            "Contains('--slice')" in seen["script"] and "Name='bambu-studio.exe'" in seen["script"]
        )
        for bad in ("", "x", "a'; rm", "*" * 10):
            with pytest.raises(ValueError):
                backend.stop_windows_run(bad)

    def test_killed_harness_stops_its_run(self, tmp_path):
        pid = tmp_path / "pid"
        exe = script(
            tmp_path / "bs",
            f"import os,time; open({str(pid)!r},'w').write(str(os.getpid())); time.sleep(60)",
        )
        code = (
            "from cli_anything.bambustudio.utils import bambustudio_backend as b;"
            f"b.run_watched({exe!r}, [{TOKEN!r}], {TOKEN!r}, {str(tmp_path)!r})"
        )
        p = subprocess.Popen([sys.executable, "-c", code])
        for _ in range(100):
            if pid.exists() and pid.read_text():
                break
            time.sleep(0.1)
        p.send_signal(signal.SIGTERM)
        assert p.wait(timeout=10) == 128 + signal.SIGTERM
        with pytest.raises(ProcessLookupError):
            os.kill(int(pid.read_text()), 0)


def test_slice_reports_a_stopped_run(tmp_path, monkeypatch):
    exe = script(tmp_path / "bambu-studio", "import time; time.sleep(60)")
    monkeypatch.setenv("BAMBUSTUDIO_WORKDIR", str(tmp_path / "w"))
    with pytest.raises(slicer.SliceError, match="did not finish within 1s") as e:
        slicer.slice_project(make_3mf(tmp_path / "p.3mf"), exe=exe, timeout=1)
    assert e.value.report["stopped"]["kind"] == "timeout"
