"""What a sliced plate will really do, read from its final G-code.

The settings come from the G-code's own ``CONFIG_BLOCK`` and the temperatures also from the
``M104/M109/M140/M190`` commands, so this shows what the printer gets rather than what the
project file asked for.
"""

from __future__ import annotations

import csv
import os
import re
from typing import Any

from cli_anything.bambustudio.core import filament_layout as fl
from cli_anything.bambustudio.core import slicer
from cli_anything.bambustudio.core.retarget import BED_KEYS
from cli_anything.bambustudio.core.threemf import Project3MF, ThreeMFError

_CONFIG = re.compile(r"^; ([A-Za-z_][A-Za-z0-9_]*) = ?(.*)$")
_HEAT = {
    "nozzle": re.compile(rb"^M10[49]\s[^;\n]*?S(\d+(?:\.\d+)?)", re.M),
    "bed": re.compile(rb"^M1[49]0\s[^;\n]*?S(\d+(?:\.\d+)?)", re.M),
}
_PLATE = re.compile(r"Metadata/plate_(\d+)\.gcode")


def gcode_plates(proj: Project3MF) -> list[int]:
    return sorted(int(m.group(1)) for m in map(_PLATE.fullmatch, proj.names()) if m)


def pick_plate(proj: Project3MF, plate: int | None) -> int:
    have = gcode_plates(proj)
    if not have:
        raise ThreeMFError(f"{os.path.basename(proj.path)} holds no G-code; run `slice` first")
    if plate is None:
        if len(have) > 1:
            raise ValueError(f"file holds plates {have}; choose one with --plate")
        return have[0]
    if plate not in have:
        raise ValueError(f"no G-code for plate {plate}; the file holds {have}")
    return plate


def read_header(data: bytes) -> tuple[dict[str, str], dict[str, str]]:
    """``(header, config)`` text maps from the comment blocks of a Bambu G-code."""
    cut = data.find(b"; CONFIG_BLOCK_END")
    text = data[: cut if cut >= 0 else 512 * 1024].decode("utf-8", errors="replace")
    head_text, _, conf_text = text.partition("; CONFIG_BLOCK_START")
    header = {}
    for line in head_text.splitlines():
        for part in line.lstrip("; ").split(";"):
            k, sep, v = part.partition(":")
            if sep:
                header[k.strip()] = v.strip()
    config = {}
    for line in conf_text.splitlines():
        m = _CONFIG.match(line)
        if m:
            config[m.group(1)] = m.group(2).strip()
    return header, config


def split_list(value: str) -> list[str]:
    """Bambu writes text lists as ``a;"b c"`` and number lists as ``1,2``."""
    if ";" in value or value.startswith('"'):
        return next(csv.reader([value], delimiter=";", escapechar="\\"), [])
    return [v.strip() for v in value.split(",")] if value else []


def _numbers(pattern: re.Pattern[bytes], data: bytes) -> list[float]:
    return sorted({float(x) for x in pattern.findall(data)} - {0.0})


def summary(path: str, plate: int | None = None) -> dict[str, Any]:
    proj = Project3MF(path)
    n = pick_plate(proj, plate)
    data = proj.read(f"Metadata/plate_{n}.gcode")
    header, conf = read_header(data)
    if not conf:
        raise ThreeMFError(f"plate {n}: the G-code has no CONFIG_BLOCK; not a Bambu Studio slice")
    info = next((p for p in (proj.slice_info() or {}).get("plates", []) if p["index"] == n), None)

    index = fl.slicer_index(
        {
            k: split_list(conf.get(k, ""))
            for k in ("filament_self_index", "filament_extruder_variant")
        }
    )
    bed_type = conf.get("curr_bed_type", "")
    bed_key = BED_KEYS.get(bed_type, "")
    used = {f["id"]: f for f in (info or {}).get("filaments", []) if f["used_g"] > 0}
    if not used:
        used = {int(x): {} for x in split_list(header.get("filament", "")) if x.isdigit()}

    def per_slot(key: str, slot: int) -> str | None:
        if key not in conf:
            return None
        return fl.slot_value(split_list(conf[key]), slot, key, index)

    filaments = [
        {
            "slot": s,
            "type": per_slot("filament_type", s),
            "preset": per_slot("filament_settings_id", s),
            "filament_id": f.get("filament_id") or per_slot("filament_ids", s),
            "colour": f.get("color") or per_slot("filament_colour", s),
            "grams": f.get("used_g"),
            "nozzle": per_slot("nozzle_temperature", s),
            "nozzle_first_layer": per_slot("nozzle_temperature_initial_layer", s),
            "bed": per_slot(bed_key, s),
            "bed_first_layer": per_slot(bed_key + "_initial_layer", s),
        }
        for s, f in sorted(used.items())
    ]
    time_s = info["prediction_s"] if info else None
    return {
        "path": proj.path,
        "plate": n,
        "sliced_by": (proj.slice_info() or {}).get("client_version"),
        "printer_model": conf.get("printer_model"),
        "nozzle_diameter": conf.get("nozzle_diameter"),
        "process": conf.get("print_settings_id"),
        "time_s": time_s,
        "time": slicer.hms(time_s) if time_s else header.get("total estimated time"),
        "weight_g": info["weight_g"] if info else None,
        "layers": header.get("total layer number"),
        "layer_height": conf.get("layer_height"),
        "walls": conf.get("wall_loops"),
        "top_layers": conf.get("top_shell_layers"),
        "bottom_layers": conf.get("bottom_shell_layers"),
        "infill": conf.get("sparse_infill_density"),
        "infill_pattern": conf.get("sparse_infill_pattern"),
        "supports": conf.get("enable_support") == "1",
        "support_type": conf.get("support_type"),
        "support_used": info["support_used"] if info else None,
        "brim": conf.get("brim_type"),
        "prime_tower": conf.get("enable_prime_tower") == "1",
        "print_sequence": conf.get("print_sequence"),
        "bed_type": bed_type,
        # What the start/change G-code really sends, purge and wipe temperatures included.
        "commanded": {k: _numbers(p, data) for k, p in _HEAT.items()},
        "filaments": filaments,
        "slot_count": len(split_list(conf.get("filament_colour", ""))) or None,
        "warnings": (info or {}).get("warnings", []),
        "_config": conf,
    }


EXPECT_KEYS = {
    "walls": "walls",
    "infill": "infill",
    "pattern": "infill_pattern",
    "layer-height": "layer_height",
    "top": "top_layers",
    "bottom": "bottom_layers",
    "supports": "supports",
    "tower": "prime_tower",
    "bed-type": "bed_type",
    "brim": "brim",
}


def _same(want: str, got: Any) -> bool:
    if isinstance(got, bool):
        return want.lower() in (("1", "on", "yes", "true") if got else ("0", "off", "no", "false"))
    a, b = want.strip().rstrip("%").lower(), str(got).strip().rstrip("%").lower()
    try:
        return abs(float(a) - float(b)) < 1e-6
    except ValueError:
        return a == b


def check_expected(s: dict[str, Any], expected: dict[str, str]) -> list[dict[str, Any]]:
    """Compare what was asked with the G-code. ``bed``/``nozzle``/``type`` cover every used slot."""
    out = []
    for key, want in expected.items():
        if key == "bed":
            got = sorted(
                {v for f in s["filaments"] for v in (f["bed"], f["bed_first_layer"])}, key=str
            )
            commanded = s["commanded"]["bed"]
            ok = all(_same(want, v) for v in (*got, *commanded)) and bool(got and commanded)
            value: Any = {"settings": got, "commanded": commanded}
        elif key in ("nozzle", "nozzle-first-layer"):
            got = sorted({f[key.replace("-", "_")] for f in s["filaments"]}, key=str)
            commanded = s["commanded"]["nozzle"]
            ok = bool(got) and all(_same(want, v) for v in got)
            ok = ok and any(_same(want, v) for v in commanded)
            value = {"settings": got, "commanded": commanded}
        elif key == "type":
            value = sorted({str(f["type"]) for f in s["filaments"]})
            ok = bool(value) and all(_same(want, v) for v in value)
        elif key in EXPECT_KEYS:
            value = s[EXPECT_KEYS[key]]
            ok = _same(want, value)
        elif key in s["_config"]:
            value = s["_config"][key]
            ok = _same(want, value)
        else:
            raise ValueError(
                f"--expect {key}: not in the G-code; use bed, nozzle, nozzle-first-layer, type, "
                f"{', '.join(EXPECT_KEYS)} or a setting name"
            )
        out.append({"key": key, "expected": want, "actual": value, "ok": ok})
    return out
