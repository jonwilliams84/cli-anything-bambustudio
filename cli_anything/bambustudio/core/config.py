"""Harness configuration: which Bambu Studio executable to drive, and where to stage work.

Stored as JSON at ``$CLI_ANYTHING_BAMBUSTUDIO_CONFIG`` or
``~/.config/cli-anything-bambustudio/config.json``. Saved with the
``_locked_save_json`` pattern from the cli-anything session-locking guide so two
concurrent invocations cannot truncate each other's write.

Keys
----
exe       Path to bambu-studio(.exe). Empty = auto-discover (newest found).
workdir   Directory the slicer can read and write. Under WSL with a Windows exe
          this MUST be on a Windows drive (``/mnt/c/...``); the default is
          ``/mnt/c/Users/<WindowsUser>/bambustudio-harness-work``.
datadir   ``isolated`` (default): pass ``--datadir <workdir>/datadir`` so the
          slicer never reads or writes the user's real AppData profile.
          ``appdata``: let Bambu Studio use its normal profile directory.
          Any other value is used as an explicit datadir path.
timeout   Seconds before a slice is killed (default 1800).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

DEFAULTS: dict[str, Any] = {
    "exe": "",
    "workdir": "",
    "datadir": "isolated",
    "timeout": 1800,
}

KNOWN_KEYS = tuple(DEFAULTS)


def config_path() -> Path:
    env = os.environ.get("CLI_ANYTHING_BAMBUSTUDIO_CONFIG", "").strip()
    if env:
        return Path(env).expanduser()
    return Path.home() / ".config" / "cli-anything-bambustudio" / "config.json"


def _locked_save_json(path: str, data: Any, **dump_kwargs: Any) -> None:
    """Write JSON under an exclusive lock, truncating only once the lock is held."""
    try:
        f = open(path, "r+")  # noqa: SIM115 - no truncation on open
    except FileNotFoundError:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        f = open(path, "w")  # noqa: SIM115 - first save
    with f:
        locked = False
        try:
            import fcntl

            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            locked = True
        except (ImportError, OSError):
            pass
        try:
            f.seek(0)
            f.truncate()
            json.dump(data, f, **dump_kwargs)
            f.flush()
        finally:
            if locked:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def load() -> dict[str, Any]:
    cfg = dict(DEFAULTS)
    p = config_path()
    if p.exists():
        try:
            with open(p, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                cfg.update({k: v for k, v in data.items() if k in DEFAULTS})
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"config file {p} is unreadable: {exc}") from exc
    return cfg


def save(cfg: dict[str, Any]) -> Path:
    p = config_path()
    clean = {k: cfg.get(k, DEFAULTS[k]) for k in DEFAULTS}
    _locked_save_json(str(p), clean, indent=2)
    return p


def set_value(key: str, value: str) -> dict[str, Any]:
    if key not in DEFAULTS:
        raise KeyError(f"unknown config key {key!r}; known: {', '.join(KNOWN_KEYS)}")
    cfg = load()
    if key == "timeout":
        try:
            cfg[key] = int(value)
        except ValueError as exc:
            raise ValueError(
                f"timeout must be an integer number of seconds, got {value!r}"
            ) from exc
    else:
        cfg[key] = value
    save(cfg)
    return cfg
