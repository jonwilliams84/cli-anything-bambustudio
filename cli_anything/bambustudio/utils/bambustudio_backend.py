"""Backend: find and invoke the REAL Bambu Studio executable.

Nothing here slices in Python. Every slice is ``bambu-studio(.exe) --slice ...``.

Platform notes (all verified against 02.07.01.62 and 02.09.02.62 on WSL2):

* The Windows build is a GUI-subsystem exe. ``--help`` prints nothing to a
  captured pipe, and its log goes nowhere useful, so ``result.json`` in
  ``--outputdir`` is the only reliable channel back.
* Under WSL the exe needs WINDOWS paths for inputs, ``--outputdir`` and
  ``--datadir`` and its working files must live on a Windows drive.
* ``--export-3mf`` must be a BARE file name. It is resolved inside
  ``--outputdir``; a full path makes it fail with error -13 ("Failed exporting
  3mf files") even though the slice itself succeeded.
* ``--datadir <dir>`` keeps the run away from the user's real AppData profile.
  It only exists from 02.08.01; older builds reject it, so it is not passed.
* The pid WSL gives a launched ``.exe`` is that of the interop shim, not the Windows
  process, and killing the shim leaves the ``.exe`` running. A run is therefore found (and
  stopped) by its own Windows pid, looked up from the unique run directory on its command line.
* The Windows build reports some fatal errors only in a modal window, after which a
  headless run waits forever; ``run_watched`` looks for one.
* The version is read from the PE ``VS_FIXEDFILEINFO`` of the exe itself.
"""

from __future__ import annotations

import contextlib
import glob
import json
import os
import platform
import re
import shutil
import signal
import struct
import subprocess  # nosec B404 - only runs argv lists, never a shell
import threading
import time
from pathlib import Path
from typing import Any

EXE_NAMES = ("bambu-studio.exe", "bambu-studio", "BambuStudio")

# libslic3r/Utils.hpp CLI_* return codes (written into result.json "return_code").
CLI_ERRORS: dict[int, str] = {
    0: "CLI_SUCCESS",
    -1: "CLI_ENVIRONMENT_ERROR",
    -2: "CLI_INVALID_PARAMS",
    -3: "CLI_FILE_NOTFOUND",
    -4: "CLI_FILELIST_INVALID_ORDER",
    -5: "CLI_CONFIG_FILE_ERROR",
    -6: "CLI_DATA_FILE_ERROR",
    -7: "CLI_INVALID_PRINTER_TECH",
    -8: "CLI_UNSUPPORTED_OPERATION",
    -9: "CLI_COPY_OBJECTS_ERROR",
    -10: "CLI_SCALE_TO_FIT_ERROR",
    -11: "CLI_EXPORT_STL_ERROR",
    -12: "CLI_EXPORT_OBJ_ERROR",
    -13: "CLI_EXPORT_3MF_ERROR",
    -14: "CLI_OUT_OF_MEMORY",
    -15: "CLI_3MF_NOT_SUPPORT_MACHINE_CHANGE",
    -16: "CLI_3MF_NEW_MACHINE_NOT_SUPPORTED",
    -17: "CLI_PROCESS_NOT_COMPATIBLE",
    -18: "CLI_INVALID_VALUES_IN_3MF",
    -19: "CLI_POSTPROCESS_NOT_SUPPORTED",
    -20: "CLI_PRINTABLE_SIZE_REDUCED",
    -21: "CLI_OBJECT_ARRANGE_FAILED",
    -22: "CLI_OBJECT_ORIENT_FAILED",
    -23: "CLI_MODIFIED_PARAMS_TO_PRINTER",
    -24: "CLI_FILE_VERSION_NOT_SUPPORTED",
    -25: "CLI_3MF_FEATURE_NOT_SUPPORTED",
    -50: "CLI_NO_SUITABLE_OBJECTS",
    -51: "CLI_VALIDATE_ERROR",
    -52: "CLI_OBJECTS_PARTLY_INSIDE",
    -58: "CLI_SLICING_TIME_EXCEEDS_LIMIT",
    -59: "CLI_TRIANGLE_COUNT_EXCEEDS_LIMIT",
    -60: "CLI_NO_SUITABLE_OBJECTS_AFTER_SKIP",
    -61: "CLI_FILAMENT_NOT_MATCH_BED_TYPE",
    -62: "CLI_FILAMENTS_DIFFERENT_TEMP",
    -63: "CLI_OBJECT_COLLISION_IN_SEQ_PRINT",
    -64: "CLI_OBJECT_COLLISION_IN_LAYER_PRINT",
    -65: "CLI_SPIRAL_MODE_INVALID_PARAMS",
    -66: "CLI_FILAMENT_CAN_NOT_MAP",
    -67: "CLI_ONLY_ONE_TPU_SUPPORTED",
    -68: "CLI_FILAMENTS_NOT_SUPPORTED_BY_EXTRUDER",
    -100: "CLI_SLICING_ERROR",
    -101: "CLI_GCODE_PATH_CONFLICTS",
    -102: "CLI_GCODE_PATH_IN_UNPRINTABLE_AREA",
    -103: "CLI_FILAMENT_UNPRINTABLE_ON_FIRST_LAYER",
    -104: "CLI_GCODE_PATH_OUTSIDE",
    -105: "CLI_GCODE_IN_WRAPPING_DETECT_AREA",
}

INSTALL_HELP = (
    "Bambu Studio was not found. Install it from https://bambulab.com/en/download/studio\n"
    "(or unpack a portable release from https://github.com/bambulab/BambuStudio/releases),\n"
    "then point the harness at it:\n"
    "  cli-anything-bambustudio exe use '/mnt/c/Program Files/Bambu Studio/bambu-studio.exe'\n"
    "or pass --exe PATH, or set BAMBUSTUDIO_EXE."
)


# ── platform helpers ─────────────────────────────────────────────────────


def is_wsl() -> bool:
    return "microsoft" in platform.release().lower() or bool(os.environ.get("WSL_DISTRO_NAME"))


def is_windows_exe(exe: str) -> bool:
    return exe.lower().endswith(".exe")


def needs_windows_paths(exe: str) -> bool:
    """A Windows exe launched from WSL must be given C:\\-style paths."""
    return is_wsl() and is_windows_exe(exe)


_MNT_RE = re.compile(r"^/mnt/([a-zA-Z])(/.*)?$")


def to_windows_path(path: str) -> str:
    """Convert a WSL path to a Windows path. /mnt/c/x -> C:\\x; others via wslpath."""
    p = os.path.abspath(path)
    m = _MNT_RE.match(p)
    if m:
        rest = (m.group(2) or "/").replace("/", "\\")
        return f"{m.group(1).upper()}:{rest}"
    wslpath = shutil.which("wslpath")
    if wslpath:
        out = subprocess.run(  # nosec B603 - argv list, no shell; wslpath from PATH  # noqa: S603
            [wslpath, "-w", p], capture_output=True, text=True, check=False
        )
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    raise RuntimeError(f"cannot convert {p} to a Windows path (no wslpath)")


def native_path(path: str, exe: str) -> str:
    return to_windows_path(path) if needs_windows_paths(exe) else os.path.abspath(path)


def on_windows_drive(path: str) -> bool:
    return bool(_MNT_RE.match(os.path.abspath(path)))


# ── version detection ───────────────────────────────────────────────────


def pe_file_version(path: str) -> str | None:
    """Return the PE FileVersion as Bambu's dotted form, e.g. '02.09.02.62'."""
    try:
        with open(path, "rb") as fh:
            data = fh.read(8 * 1024 * 1024)
    except OSError:
        return None
    i = data.find(struct.pack("<I", 0xFEEF04BD))
    if i < 0:
        return None
    ms, ls = struct.unpack_from("<II", data, i + 8)
    parts = (ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF)
    if parts == (0, 0, 0, 0):
        return None
    return ".".join(f"{p:02d}" for p in parts)


def version_tuple(v: str | None) -> tuple[int, ...]:
    if not v:
        return ()
    try:
        return tuple(int(x) for x in re.findall(r"\d+", v))
    except ValueError:
        return ()


def normalise_version(v: str) -> str:
    """'2.9.2' / '02.09.02.62' / 'v2.09' -> '02.09.02.62'-style prefix for matching."""
    nums = re.findall(r"\d+", v)
    return ".".join(f"{int(n):02d}" for n in nums)


def exe_version(path: str) -> str | None:
    v = pe_file_version(path)
    if v:
        return v
    # Linux builds / AppImages: try the file name (BambuStudio_..._V02.09.02.62.AppImage)
    m = re.search(r"(\d{1,2})\.(\d{1,2})\.(\d{1,2})\.(\d{1,3})", os.path.basename(path))
    if m:
        return ".".join(f"{int(x):02d}" for x in m.groups())
    return None


# ── discovery ───────────────────────────────────────────────────────────


def _candidate_globs() -> list[tuple[str, str]]:
    pats: list[tuple[str, str]] = []
    if is_wsl() or os.path.isdir("/mnt/c"):
        for drive in sorted(glob.glob("/mnt/[a-z]")):
            pats += [
                (f"{drive}/Program Files/Bambu Studio/bambu-studio.exe", "installed"),
                (f"{drive}/Program Files (x86)/Bambu Studio/bambu-studio.exe", "installed"),
            ]
        pats += [
            ("/mnt/c/Users/*/AppData/Local/Programs/Bambu Studio/bambu-studio.exe", "installed"),
            ("/mnt/c/Users/*/bambu*/bambu-studio.exe", "portable"),
            ("/mnt/c/Users/*/Bambu*/bambu-studio.exe", "portable"),
            ("/mnt/c/Users/*/*/bambu*/bambu-studio.exe", "portable"),
            ("/mnt/c/Users/*/*/Bambu*/bambu-studio.exe", "portable"),
        ]
    pats += [
        ("/opt/bambu-studio/bin/bambu-studio", "installed"),
        ("/opt/BambuStudio/bin/bambu-studio", "installed"),
        (os.path.expanduser("~/Applications/*Bambu*.AppImage"), "portable"),
        (os.path.expanduser("~/.local/bin/bambu-studio"), "installed"),
    ]
    for extra in filter(None, os.environ.get("BAMBUSTUDIO_SEARCH_DIRS", "").split(os.pathsep)):
        pats.append((os.path.join(extra, "bambu-studio.exe"), "search-dir"))
        pats.append((os.path.join(extra, "*", "bambu-studio.exe"), "search-dir"))
        pats.append((os.path.join(extra, "bambu-studio"), "search-dir"))
    return pats


def discover_installs() -> list[dict[str, Any]]:
    """Every Bambu Studio executable we can find, newest version first."""
    seen: set[str] = set()
    found: list[dict[str, Any]] = []

    def add(path: str, source: str) -> None:
        try:
            real = os.path.realpath(path)
        except OSError:
            return
        if real in seen or not os.path.isfile(real):
            return
        seen.add(real)
        found.append({"path": path, "version": exe_version(path), "source": source})

    for pat, source in _candidate_globs():
        for path in sorted(glob.glob(pat)):
            add(path, source)
    for name in EXE_NAMES:
        w = shutil.which(name)
        if w:
            add(w, "PATH")
    found.sort(key=lambda d: version_tuple(d["version"]), reverse=True)
    return found


def resolve_exe(
    explicit: str | None = None,
    want_version: str | None = None,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Pick the executable to run.

    Precedence: --exe PATH > --bs-version V (matched against discovered installs)
    > $BAMBUSTUDIO_EXE > config ``exe`` > newest discovered install.
    """
    cfg = cfg or {}
    if explicit:
        if not os.path.isfile(explicit):
            raise RuntimeError(f"--exe {explicit} does not exist")
        return {"path": explicit, "version": exe_version(explicit), "source": "--exe"}
    if want_version:
        want = normalise_version(want_version)
        installs = discover_installs()
        for inst in installs:
            if inst["version"] and inst["version"].startswith(want):
                return {**inst, "source": f"--bs-version {want_version} ({inst['source']})"}
        avail = ", ".join(f"{i['version']} ({i['path']})" for i in installs) or "none"
        raise RuntimeError(f"no Bambu Studio {want_version} found; discovered: {avail}")
    env = os.environ.get("BAMBUSTUDIO_EXE", "").strip()
    if env:
        if not os.path.isfile(env):
            raise RuntimeError(f"BAMBUSTUDIO_EXE={env} does not exist")
        return {"path": env, "version": exe_version(env), "source": "$BAMBUSTUDIO_EXE"}
    if cfg.get("exe"):
        p = cfg["exe"]
        if not os.path.isfile(p):
            raise RuntimeError(
                f"configured exe {p} does not exist; fix with `exe use PATH` or `config set exe ''`"
            )
        return {"path": p, "version": exe_version(p), "source": "config"}
    installs = discover_installs()
    if installs:
        return {**installs[0], "source": f"auto ({installs[0]['source']}, newest)"}
    raise RuntimeError(INSTALL_HELP)


# ── workdir ─────────────────────────────────────────────────────────────


def windows_user_profile() -> str | None:
    """WSL path of %USERPROFILE%, e.g. /mnt/c/Users/jonwi."""
    cmd = shutil.which("cmd.exe") or "/mnt/c/Windows/System32/cmd.exe"
    if os.path.exists(cmd):
        try:
            out = subprocess.run(  # nosec B603 - argv list, no shell; fixed args  # noqa: S603
                [cmd, "/c", "echo %USERPROFILE%"],
                capture_output=True,
                text=True,
                timeout=15,
                cwd="/mnt/c" if os.path.isdir("/mnt/c") else None,
                check=False,
            )
            val = out.stdout.strip().splitlines()[-1].strip() if out.stdout.strip() else ""
            m = re.match(r"^([A-Za-z]):\\(.*)$", val)
            if m:
                return f"/mnt/{m.group(1).lower()}/" + m.group(2).replace("\\", "/")
        except (OSError, subprocess.SubprocessError):
            pass
    users = [
        d
        for d in glob.glob("/mnt/c/Users/*")
        if os.path.basename(d)
        not in {"Public", "Default", "Default User", "All Users", "WsiAccount"}
        and os.path.isdir(d)
    ]
    return users[0] if len(users) == 1 else None


def default_workdir(exe: str | None = None) -> str:
    if exe and needs_windows_paths(exe):
        prof = windows_user_profile()
        if not prof:
            raise RuntimeError(
                "cannot find the Windows user profile; set a workdir on a Windows drive:\n"
                "  cli-anything-bambustudio config set workdir /mnt/c/Users/<you>/bambustudio-harness-work"
            )
        return os.path.join(prof, "bambustudio-harness-work")
    return os.path.join(str(Path.home()), ".cache", "cli-anything-bambustudio", "work")


def resolve_workdir(cfg: dict[str, Any], exe: str) -> str:
    wd = (
        os.environ.get("BAMBUSTUDIO_WORKDIR", "").strip()
        or cfg.get("workdir")
        or default_workdir(exe)
    )
    wd = os.path.abspath(os.path.expanduser(wd))
    if needs_windows_paths(exe) and not on_windows_drive(wd):
        raise RuntimeError(
            f"workdir {wd} is not on a Windows drive; a Windows bambu-studio.exe cannot "
            "write there. Use e.g. /mnt/c/Users/<you>/bambustudio-harness-work"
        )
    os.makedirs(wd, exist_ok=True)
    return wd


# --datadir first appears in 02.08.01 (absent in 02.08.00.50 and 02.07.01.62, where
# it is an unknown option and the CLI exits -2 / 254 before slicing).
DATADIR_MIN_VERSION = (2, 8, 1)

# Global wall/sparse/solid filament overrides part extruders from 02.09
# (PrintObject.cpp region_config_from_model_volume); 02.08.04.61 does not.
GLOBAL_FEATURE_OVERRIDE_MIN_VERSION = (2, 9)


def supports_datadir(version: str | None) -> bool:
    vt = version_tuple(version)
    return not vt or vt[:3] >= DATADIR_MIN_VERSION


def resolve_datadir(cfg: dict[str, Any], workdir: str, version: str | None = None) -> str | None:
    """Isolated --datadir for this run, or None when the exe cannot take one."""
    mode = (cfg.get("datadir") or "isolated").strip()
    if mode == "appdata" or not supports_datadir(version):
        return None
    if mode == "isolated":
        d = os.path.join(workdir, "datadir")
    else:
        d = os.path.abspath(os.path.expanduser(mode))
    os.makedirs(d, exist_ok=True)
    return d


# ── invocation ──────────────────────────────────────────────────────────

POWERSHELL = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
WATCH_SCRIPT = Path(__file__).resolve().parent.parent / "data" / "watch_run.ps1"
_TOKEN_RE = re.compile(r"[A-Za-z0-9._-]{8,}")

DIALOG_CAUSES = {
    "out of memory": "Bambu Studio shows this when it reads past the end of a list in the project "
    "settings (filament_settings_id or inherits_group of the wrong length), rarely for real memory "
    "use; run `project lint` on the file",
}


class RunStopped(RuntimeError):
    """The harness stopped a run that could not finish. ``info`` says why and what was stopped."""

    def __init__(self, message: str, info: dict[str, Any]):
        super().__init__(message)
        self.info = info


def _powershell() -> str | None:
    if os.path.isfile(POWERSHELL):
        return POWERSHELL
    return shutil.which("powershell.exe")


def _windows_cwd() -> str | None:
    return "/mnt/c" if os.path.isdir("/mnt/c") else None


def stop_windows_run(token: str, exe_name: str = "bambu-studio.exe") -> list[int]:
    """Stop the Windows process whose command line carries this run's token; returns its pid.

    Needs both ``--slice`` and the token, so neither a Bambu Studio window nor another
    run's slice can match, even when the user has opened a file from the run directory.
    """
    ps = _powershell()
    if not ps:
        return []
    if not _TOKEN_RE.fullmatch(token) or not re.fullmatch(r"[A-Za-z0-9._-]+", exe_name):
        raise ValueError("bad run token")
    script = (
        f"Get-CimInstance Win32_Process -Filter \"Name='{exe_name}'\" | "
        "Where-Object { $_.CommandLine -and $_.CommandLine.Contains('--slice') "
        f"-and $_.CommandLine.Contains('{token}') }} | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force; $_.ProcessId }"
    )
    try:
        out = subprocess.run(  # nosec B603 - argv list, no shell; token is validated  # noqa: S603
            [ps, "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=30,
            stdin=subprocess.DEVNULL,
            cwd=_windows_cwd(),
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return [int(x) for x in out.stdout.split() if x.isdigit()]


class _Watcher:
    """Follows one Windows run through ``data/watch_run.ps1`` (read-only)."""

    def __init__(self, token: str, exe_name: str, script_dir: str, max_seconds: int):
        self.pid: int | None = None
        self.last: dict[str, Any] = {}
        self.dialog: dict[str, Any] = {}
        self.title_ticks = 0
        self.cpu = -1.0
        self.cpu_changed = time.monotonic()
        self.proc: subprocess.Popen | None = None
        ps = _powershell()
        if not ps:
            return
        script = os.path.join(script_dir, "watch_run.ps1")
        try:
            shutil.copyfile(WATCH_SCRIPT, script)
            self.proc = subprocess.Popen(  # nosec B603 - argv list, no shell  # noqa: S603
                [
                    ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                    "-File", to_windows_path(script), "-Token", token,
                    "-ExeName", exe_name, "-MaxSeconds", str(max_seconds),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=_windows_cwd(),
            )  # fmt: skip
        except (OSError, RuntimeError):
            return
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.proc.stdout:  # type: ignore[union-attr]
            with contextlib.suppress(ValueError, TypeError):
                self.feed(json.loads(line))

    def feed(self, event: dict[str, Any]) -> None:
        if event.get("event") == "found":
            self.pid = event.get("pid")
            self.cpu_changed = time.monotonic()
        if event.get("event") != "tick":
            return
        self.last = event
        cpu = float(event.get("cpu") or 0)
        if cpu - self.cpu > 0.02:
            self.cpu, self.cpu_changed = cpu, time.monotonic()
        title = event.get("title")
        if title:
            self.title_ticks += 1
            self.dialog = {**self.dialog, **{k: v for k, v in event.items() if v}}
        else:
            self.title_ticks, self.dialog = 0, {}

    def problem(self, stall_seconds: float) -> str | None:
        """'dialog' or 'stall' once the run can no longer finish by itself."""
        # A headless slice never shows a window; two ticks rule out a passing one.
        if self.title_ticks >= 2:
            return "dialog"
        if self.last and stall_seconds and time.monotonic() - self.cpu_changed > stall_seconds:
            return "stall"
        return None

    def close(self) -> None:
        """The script ends by itself once its target is gone; do not wait for it."""
        if self.proc and self.proc.poll() is None:
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.proc.wait(timeout=3)
        if self.proc and self.proc.poll() is None:
            self.proc.kill()


@contextlib.contextmanager
def _signals_as_exit():
    """Turn SIGTERM/SIGHUP into SystemExit so a killed harness still stops its own run."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def handler(signum, _frame):
        raise SystemExit(128 + signum)

    old = {s: signal.signal(s, handler) for s in (signal.SIGTERM, signal.SIGHUP)}
    try:
        yield
    finally:
        for s, h in old.items():
            signal.signal(s, h)


def run_watched(
    exe: str,
    args: list[str],
    token: str,
    script_dir: str,
    timeout: float = 1800,
    stall_seconds: float = 90,
    poll: float = 0.2,
) -> subprocess.CompletedProcess:
    """Run Bambu Studio and stop it as soon as it can no longer finish.

    ``token`` must be unique to this run and appear in ``args`` (the run directory name).
    Raises :class:`RunStopped` for a modal window, a stall (no CPU time used for
    ``stall_seconds``; 0 turns this off) or the timeout. Whatever ends this function early,
    only this run's own process is stopped.
    """
    windows = needs_windows_paths(exe)
    exe_name = os.path.basename(exe)
    start = time.monotonic()
    with _signals_as_exit():
        try:
            proc = subprocess.Popen(  # nosec B603 - argv list, no shell  # noqa: S603
                [exe, *args],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                text=True,
                errors="replace",
            )
        except OSError as exc:
            raise RuntimeError(f"failed to launch {exe}: {exc}") from exc
        watcher = None
        stopped = False
        output: list[Any] = ["", ""]
        try:
            pump = threading.Thread(
                target=lambda: output.__setitem__(slice(None), proc.communicate()), daemon=True
            )
            pump.start()
            if windows:
                watcher = _Watcher(token, exe_name, script_dir, int(timeout) + 60)
            kind = None
            while pump.is_alive():
                pump.join(poll)
                if not pump.is_alive():
                    break
                kind = watcher.problem(stall_seconds) if watcher else None
                if not kind and time.monotonic() - start > timeout:
                    kind = "timeout"
                if kind:
                    break
            if kind:
                stopped = True
                raise _stopped(
                    kind, watcher, token, exe_name, windows, start, stall_seconds, timeout
                )
            return subprocess.CompletedProcess([exe, *args], proc.returncode, *output)
        finally:
            if proc.poll() is None:
                if windows and not stopped:
                    stop_windows_run(token, exe_name)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=5 if windows else 0.1)
                if proc.poll() is None:
                    proc.kill()
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        proc.wait(timeout=5)
            if watcher:
                watcher.close()


def _stopped(kind, watcher, token, exe_name, windows, start, stall_seconds, timeout) -> RunStopped:
    stopped = stop_windows_run(token, exe_name) if windows else []
    seen = watcher.dialog if watcher and kind == "dialog" else {}
    title = seen.get("title")
    if kind == "dialog":
        msg = f"Bambu Studio opened a window a headless run cannot answer: {title!r}"
        if seen.get("text"):
            msg += f" ({seen['text']})"
    elif kind == "stall":
        msg = f"Bambu Studio stalled: no CPU time used for {stall_seconds:g}s and no result.json"
    else:
        msg = f"Bambu Studio did not finish within {timeout:g}s"
    cause = next((c for t, c in DIALOG_CAUSES.items() if title and t in title.lower()), None)
    if windows and not stopped:
        msg += (
            "; its Windows process could not be found to stop it, so check Task Manager for a "
            f"{exe_name} started with --slice"
        )
    return RunStopped(
        msg,
        {
            "kind": kind,
            "window_title": title,
            "window_text": seen.get("text"),
            "likely_cause": cause,
            "after_s": round(time.monotonic() - start, 1),
            "stopped_pids": stopped,
        },
    )
