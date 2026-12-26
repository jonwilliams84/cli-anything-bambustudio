"""Filament presets from the profiles Bambu Studio installs next to its executable.

``resources/profiles/<Vendor>.json`` lists every preset and its file. A preset is resolved
the way ``PresetBundle::load_vendor_configs_from_json`` does it: the ``inherits`` parent
first, then each ``include`` template, then the preset's own keys.
"""

from __future__ import annotations

import difflib
import json
import os
from typing import Any

# Keys that describe the preset itself and are not print settings.
META_KEYS = frozenset(
    "type name inherits from setting_id filament_id instantiation include description version "
    "compatible_printers compatible_printers_condition compatible_prints "
    "compatible_prints_condition renamed_from filament_notes".split()
)

# Bambu Studio applies only the include values that differ from its built-in defaults.
# "nil" is the default of every nullable key; this is the other default a template repeats.
_INCLUDE_DEFAULTS = {"slow_down_min_speed": "10"}


def profiles_dir(exe: str) -> str:
    d = os.path.join(os.path.dirname(os.path.realpath(exe)), "resources", "profiles")
    if not os.path.isdir(d):
        raise RuntimeError(f"no profiles next to {exe} (looked in {d}); pass --profiles-dir")
    return d


class PresetLibrary:
    def __init__(self, root: str):
        self.root = root
        self._index: dict[str, tuple[str, str]] = {}
        self._raw: dict[str, dict[str, Any]] = {}
        try:
            vendors = sorted(f[:-5] for f in os.listdir(root) if f.endswith(".json"))
        except OSError as exc:
            raise RuntimeError(f"cannot read profiles dir {root}: {exc}") from exc
        vendors.sort(key=lambda v: v != "BBL")  # Bambu's own presets win a name clash
        for vendor in vendors:
            data = self._load(os.path.join(root, vendor + ".json"))
            if not isinstance(data, dict):
                continue
            for item in data.get("filament_list") or []:
                path = os.path.join(root, vendor, *item["sub_path"].split("/"))
                self._index.setdefault(item["name"], (vendor, path))

    @staticmethod
    def _load(path: str) -> Any:
        try:
            with open(path, encoding="utf-8-sig") as fh:
                return json.load(fh)
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"cannot read profile {path}: {exc}") from exc

    def names(self, query: str = "") -> list[dict[str, str]]:
        words = query.lower().split()
        return [
            {"name": n, "vendor": v}
            for n, (v, _p) in sorted(self._index.items())
            if not n.startswith("fdm_")
            and not n.endswith("@base")
            and all(w in n.lower() for w in words)
        ]

    def raw(self, name: str) -> dict[str, Any]:
        if name not in self._index:
            near = difflib.get_close_matches(
                name, [n["name"] for n in self.names()], n=4, cutoff=0.6
            )
            raise ValueError(
                f"no filament preset {name!r} in {self.root}"
                + (f"; close names: {', '.join(near)}" if near else "")
            )
        if name not in self._raw:
            self._raw[name] = self._load(self._index[name][1])
        return self._raw[name]

    def resolve(self, name: str, _seen: tuple[str, ...] = ()) -> dict[str, Any]:
        """Flattened preset: ``{name, filament_id, compatible_printers, chain, settings}``."""
        if name in _seen:
            raise RuntimeError(f"cyclic preset inheritance: {' -> '.join((*_seen, name))}")
        seen = (*_seen, name)
        raw = self.raw(name)
        settings: dict[str, list[str]] = {}
        filament_id, chain, printers = "", [name], []
        if raw.get("inherits"):
            parent = self.resolve(raw["inherits"], seen)
            settings.update(parent["settings"])
            filament_id, printers = parent["filament_id"], parent["compatible_printers"]
            chain += parent["chain"]
        for inc in raw.get("include") or []:
            for k, v in self.resolve(inc, seen)["settings"].items():
                if set(v) <= {"nil", _INCLUDE_DEFAULTS.get(k, "nil")}:
                    continue
                settings[k] = v
        settings.update(
            {
                k: [str(x) for x in v]
                for k, v in raw.items()
                if isinstance(v, list) and k not in META_KEYS
            }
        )
        return {
            "name": name,
            "filament_id": raw.get("filament_id") or filament_id,
            "compatible_printers": raw.get("compatible_printers") or printers,
            "chain": chain,
            "settings": settings,
        }
