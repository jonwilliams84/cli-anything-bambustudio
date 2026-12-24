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
* The version is read from the PE ``VS_FIXEDFILEINFO`` of the exe itself.
"""

from __future__ import annotations

import glob
import os
import platform
import re
import shutil
import struct
import subprocess  # nosec B404 - only runs argv lists, never a shell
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


def run(exe: str, args: list[str], timeout: int = 1800) -> subprocess.CompletedProcess:
    """Run the real Bambu Studio with an argv list (never a shell)."""
    try:
        return subprocess.run(  # nosec B603 - argv list, no shell  # noqa: S603
            [exe, *args], capture_output=True, text=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"Bambu Studio did not finish within {timeout}s") from exc
    except OSError as exc:
        raise RuntimeError(f"failed to launch {exe}: {exc}") from exc
