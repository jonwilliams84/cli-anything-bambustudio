"""Retarget a project to other filaments: swap whole presets, add/remove slots, override values.

Every per-filament list is taken apart into one record per slot, the slots are edited, and
the lists are written back with a complete ``filament_self_index``, so their lengths always
agree (see :mod:`core.filament_layout` for what a wrong length does to the slicer).
"""

from __future__ import annotations

import re
from typing import Any

from cli_anything.bambustudio.core import filament_layout as fl
from cli_anything.bambustudio.core.presets import PresetLibrary
from cli_anything.bambustudio.core.project import HEX_COLOUR
from cli_anything.bambustudio.core.threemf import FEATURE_KEYS, SLICE_INFO, Project3MF, ThreeMFError

# curr_bed_type -> the filament key holding that plate's temperature
BED_KEYS = {
    "Cool Plate": "cool_plate_temp",
    "Engineering Plate": "eng_plate_temp",
    "High Temp Plate": "hot_plate_temp",
    "Textured PEI Plate": "textured_plate_temp",
    "Supertack Plate": "supertack_plate_temp",
    "3D Effect Plate": "effect_plate_temp",
}

# Bambu Studio's built-in values for filament keys that its presets do not set
# (PrintConfig.cpp at v02.09.02.62); without these an old preset's value would survive a swap.
ENGINE_DEFAULTS = {
    "close_optional_fan_first_x_layers": "1",
    "default_filament_colour": "",
    "enable_overhang_bridge_fan": "1",
    "enable_pressure_advance": "0",
    "filament_idle_travel_cooling_enabled": "1",
    "filament_retract_length_toolchange": "nil",
    "filament_retract_restart_extra_toolchange": "nil",
    "first_x_layer_optional_fan_speed": "0",
    "first_x_layer_part_fan_speed": "0",
    "ironing_fan_speed": "-1",
    "min_temperature_when_ec": "-1",
    "optional_cooling_fan_speed": "0",
    "optional_fan_full_speed_layer": "0",
    "overhang_threshold_participating_cooling": "95%",
    "pre_start_fan_time": "0",
    "pressure_advance": "0.02",
}

# Settings that name a filament slot (1-based, 0 = none).
SLOT_REFERENCE_KEYS = (*FEATURE_KEYS, "support_filament", "support_interface_filament")

# Project-owned per-slot values a new slot copies from the first one.
_COPIED_KEYS = (
    "filament_colour_type",
    "filament_map",
    "filament_map_2",
    "filament_volume_map",
    "filament_nozzle_map",
)

_DEFAULT_FLUSH = 280.0


def bed_types(proj: Project3MF, settings: dict[str, Any]) -> list[str]:
    """Bed types in use: the project's, plus any plate's own ``curr_bed_type``."""
    types = [str(settings.get("curr_bed_type") or "Cool Plate")]
    for plate in proj.model_settings()["plates"]:
        t = plate["metadata"].get("curr_bed_type")
        if t and t != "Default Plate" and t not in types:
            types.append(t)
    return types


def _unpack(settings: dict[str, Any], n: int) -> list[dict[str, Any]]:
    """One ``{key: [values]}`` record per slot. Short lists resolve as the slicer reads them."""
    index = fl.self_index(settings)
    if index is not None and not fl.index_is_complete(index, n):
        index = None  # the lists still hold one value per slot; read them that way
    slots = []
    for slot in range(1, n + 1):
        rec: dict[str, list[Any]] = {}
        for key in fl.SLOT_KEYS | fl.VARIANT_KEYS:
            v = settings.get(key)
            if not isinstance(v, list) or not v:
                continue
            if key in fl.VARIANT_KEYS and index is not None and len(v) == len(index):
                rec[key] = [v[i] for i, s in enumerate(index) if s == slot]
            else:
                rec[key] = [v[slot - 1] if slot <= len(v) else v[0]]
        slots.append(rec)
    return slots


def _variants(slots: list[dict[str, Any]]) -> list[int]:
    return [len(s.get("filament_extruder_variant") or [1]) for s in slots]


def _pack(settings: dict[str, Any], slots: list[dict[str, Any]], keys: set[str]) -> None:
    widths = _variants(slots)
    for key in sorted(keys):
        out: list[Any] = []
        for rec, width in zip(slots, widths, strict=True):
            vals = rec[key]
            if key not in fl.VARIANT_KEYS:
                out.append(vals[0])
            elif len(vals) == width:
                out += vals
            else:
                out += [vals[0]] * width
        settings[key] = out
    settings["filament_self_index"] = [
        str(i) for i, w in enumerate(widths, start=1) for _ in range(w)
    ]


def _preset_record(
    preset: dict[str, Any], variant: str, all_variants: bool
) -> dict[str, list[str]]:
    """The preset's values for one slot, reduced to ``variant`` unless every variant is kept."""
    src = preset["settings"]
    names = src.get("filament_extruder_variant") or [fl.STANDARD_VARIANT]
    pick = names.index(variant) if variant in names else 0
    rec: dict[str, list[str]] = {}
    for key, vals in {**{k: [v] for k, v in ENGINE_DEFAULTS.items()}, **src}.items():
        if key in fl.VARIANT_KEYS:
            full = vals if len(vals) == len(names) else [vals[0]] * len(names)
            rec[key] = list(full) if all_variants else [full[pick]]
        elif key in fl.PRESET_SLOT_KEYS and vals:
            rec[key] = [vals[0]]
    rec["filament_extruder_variant"] = list(names) if all_variants else [names[pick]]
    rec["filament_settings_id"] = [preset["name"]]
    rec["filament_ids"] = [preset["filament_id"]]
    return rec


def _resize_matrix(
    old: Any, old_n: int, keep: list[int | None], nozzles: int, volume: float
) -> list[str]:
    """Purge matrix for the new slots; ``keep[i]`` is the old 0-based slot, None for a new one."""
    n = len(keep)
    valid = isinstance(old, list) and len(old) == old_n * old_n * nozzles
    out = []
    for h in range(nozzles):
        for a in range(n):
            for b in range(n):
                src, dst = keep[a], keep[b]
                if a == b:
                    out.append("0")
                elif valid and src is not None and dst is not None:
                    out.append(str(old[h * old_n * old_n + src * old_n + dst]))
                else:
                    out.append(f"{volume:g}")
    return out


def _rewrite_slot_references(
    proj: Project3MF, settings: dict[str, Any], mapping: dict[int, int], removed: set[int]
) -> list[str]:
    """Renumber every object/part/setting that names a slot; refuse to orphan one."""
    root = proj.model_settings_root()
    orphans, edits, changed = [], [], []

    def visit(value: str | None, where: str, apply) -> None:
        try:
            old = int(str(value).strip())
        except (TypeError, ValueError):
            return
        if old in removed and old not in mapping:
            orphans.append(f"{where} uses slot {old}")
        elif old in mapping and mapping[old] != old:
            edits.append((apply, str(mapping[old])))
            changed.append(f"{where}: {old} -> {mapping[old]}")

    if root is not None:
        for obj in root.findall("object"):
            for el in (obj, *obj.findall("part")):
                label = f"{el.tag} {el.get('id')}"
                for md in el.findall("metadata"):
                    if md.get("key") in ("extruder", *SLOT_REFERENCE_KEYS):
                        visit(md.get("value"), label, lambda v, md=md: md.set("value", v))
    for key in SLOT_REFERENCE_KEYS:
        visit(settings.get(key), key, lambda v, key=key: settings.__setitem__(key, v))
    if orphans:
        raise ValueError(
            "cannot remove a slot that is still in use: "
            + "; ".join(orphans)
            + ". Move it first with --reassign OLD=NEW"
        )
    for apply, value in edits:
        apply(value)
    if root is not None and edits:
        proj.set_model_settings_root(root)
    return changed


def _resize_plate_maps(proj: Project3MF, keep: list[int | None]) -> None:
    """Per-plate ``filament_maps`` / ``filament_volume_maps`` hold one number per slot too."""
    root = proj.model_settings_root()
    if root is None:
        return
    touched = False
    for plate in root.findall("plate"):
        for md in plate.findall("metadata"):
            default = {"filament_maps": "1", "filament_volume_maps": "0"}.get(md.get("key") or "")
            if default is None:
                continue
            old = (md.get("value") or "").split()
            new = [old[k] if k is not None and k < len(old) else default for k in keep]
            if new != old:
                md.set("value", " ".join(new))
                touched = True
    if touched:
        proj.set_model_settings_root(root)


def drop_sliced_data(proj: Project3MF) -> list[str]:
    """Remove G-code and slice results, which describe the filaments before the change."""
    stale = [
        n
        for n in proj.names()
        if re.fullmatch(r"Metadata/plate_\d+\.gcode(\.md5)?", n)
        or n in (SLICE_INFO, "Metadata/filament_sequence.json")
    ]
    for name in stale:
        proj.remove(name)
    return stale


def _check_printer(preset: dict[str, Any], settings: dict[str, Any], allow: bool) -> str | None:
    printer = str(settings.get("printer_settings_id") or "")
    allowed = preset["compatible_printers"]
    if not allowed or printer in allowed:
        return None
    msg = f"preset {preset['name']!r} is not listed for printer {printer!r}"
    if allow or not printer.startswith("Bambu Lab "):  # a user printer preset is in no list
        return msg
    raise ValueError(
        msg + f"; it lists: {', '.join(allowed)}. Use --allow-incompatible to force it"
    )


def retarget(
    proj: Project3MF,
    library: PresetLibrary | None,
    preset: str | None = None,
    slot_presets: dict[int, str] | None = None,
    colours: dict[int, str] | None = None,
    add: list[tuple[str, str | None]] | None = None,
    remove: list[int] | None = None,
    reassign: dict[int, int] | None = None,
    bed: float | None = None,
    nozzle: float | None = None,
    bed_type: str | None = None,
    overrides: dict[str, str] | None = None,
    flush_volume: float | None = None,
    allow_incompatible: bool = False,
) -> dict[str, Any]:
    """Apply the requested changes to ``proj``. Slot numbers are the ones BEFORE the change."""
    slot_presets, colours = dict(slot_presets or {}), dict(colours or {})
    add, reassign, overrides = list(add or []), dict(reassign or {}), dict(overrides or {})
    gone = set(remove or [])
    if not (
        preset or slot_presets or colours or add or gone or overrides or bed_type
        or bed is not None or nozzle is not None
    ):  # fmt: skip
        raise ValueError("nothing to change: give --preset, --slot, --add, --remove, --bed, ...")

    settings = proj.project_settings()
    if not isinstance(settings.get("filament_colour"), list) or not settings["filament_colour"]:
        raise ThreeMFError("project has no filament_colour list; not a Bambu Studio project")
    n = fl.slot_count(settings)
    for what, given in (
        ("--slot", slot_presets), ("--colour", colours), ("--remove", gone),
        ("--reassign", {*reassign, *reassign.values()}),
    ):  # fmt: skip
        bad = sorted(s for s in given if not 1 <= s <= n)
        if bad:
            raise ValueError(f"{what}: slot {bad[0]} out of range 1..{n}")
    if set(reassign) - gone:
        raise ValueError("--reassign only applies to slots given with --remove")
    if set(reassign.values()) & gone:
        raise ValueError("--reassign target is itself being removed")
    if len(gone) >= n + len(add):
        raise ValueError("a project needs at least one filament slot")
    for c in (*colours.values(), *(c for c, _ in add)):
        if not HEX_COLOUR.match(c):
            raise ValueError(f"colour {c!r} must be #RRGGBB or #RRGGBBAA")
    if gone:
        if proj.painted_objects():
            raise ValueError(
                "project has colour-painted parts; painted slot numbers cannot be renumbered, "
                "so slots cannot be removed here (do it in Bambu Studio)"
            )
        if proj.has("Metadata/custom_gcode_per_layer.xml") and b"extruder=" in proj.read(
            "Metadata/custom_gcode_per_layer.xml"
        ):
            raise ValueError(
                "project has per-layer filament changes that name slots; remove slots in Bambu Studio"
            )

    warnings: list[str] = []
    index = fl.self_index(settings)
    all_variants = bool(index and fl.index_is_complete(index, n) and len(index) > n)
    printer_variants = settings.get("printer_extruder_variant") or [fl.STANDARD_VARIANT]
    variant = str(printer_variants[0])
    cache: dict[str, dict[str, Any]] = {}

    def record(name: str) -> dict[str, list[str]]:
        if library is None:
            raise ValueError("no preset library given")
        if name not in cache:
            cache[name] = library.resolve(name)
            if not cache[name]["filament_id"]:
                raise ValueError(f"{name!r} is a base profile, not a usable filament preset")
            note = _check_printer(cache[name], settings, allow_incompatible)
            if note:
                warnings.append(note)
        return _preset_record(cache[name], variant, all_variants)

    # 1. slots
    before = _unpack(settings, n)
    group_diff = settings.get("different_settings_to_system")
    group_inh = settings.get("inherits_group")

    def group(values: Any, i: int) -> str:
        ok = isinstance(values, list) and len(values) == n + 2
        return str(values[i]) if ok else ""

    slots: list[dict[str, Any]] = []
    keep: list[int | None] = []
    diffs: list[set[str]] = []
    inherits: list[str] = []
    replaced: set[int] = set()  # positions in the NEW list holding a full preset
    for i, rec in enumerate(before):
        old_slot = i + 1
        if old_slot in gone:
            continue
        name = slot_presets.get(old_slot, preset)
        new = dict(rec)
        if name:
            new.update(record(name))
            replaced.add(len(slots))
            diffs.append(set())
            inherits.append("")
        else:
            diffs.append(set(filter(None, group(group_diff, old_slot).split(";"))))
            inherits.append(group(group_inh, old_slot))
        if old_slot in colours:
            new["filament_colour"] = [colours[old_slot].upper()]
            new["filament_multi_colour"] = [colours[old_slot].upper()]
        slots.append(new)
        keep.append(i)
    for colour, name in add:
        name = name or preset
        if not name:
            raise ValueError("--add needs a preset: use --add '#RRGGBB=PRESET' or give --preset")
        new = {k: list(before[0][k]) for k in _COPIED_KEYS if k in before[0]}
        new["filament_is_mixed"] = ["0"]
        new.update(record(name))
        new["filament_colour"] = [colour.upper()]
        new["filament_multi_colour"] = [colour.upper()]
        replaced.add(len(slots))
        slots.append(new)
        keep.append(None)
        diffs.append(set())
        inherits.append("")

    for rec in slots:
        rec.setdefault("filament_extruder_variant", [variant])

    # 2. which keys to write: the project's own, plus new ones only when every slot has a value
    present = {k for k in fl.SLOT_KEYS | fl.VARIANT_KEYS if isinstance(settings.get(k), list)}
    wanted = present | {"filament_settings_id", "filament_ids", "filament_extruder_variant"}
    if replaced:
        wanted |= {k for i in replaced for k in slots[i]} - fl.PROJECT_SLOT_KEYS
    keys = {k for k in wanted if all(rec.get(k) for rec in slots)}
    lost = sorted((present & fl.PRESET_SLOT_KEYS | present & fl.VARIANT_KEYS) - keys)
    essential = {"nozzle_temperature", "nozzle_temperature_initial_layer", "filament_type"}
    if replaced and not essential <= keys:
        raise ThreeMFError(
            f"slots that keep their filament have no {', '.join(sorted(essential - keys))}; "
            "use --preset to replace every slot"
        )
    for k in lost:
        settings.pop(k)  # a wrong-length list is worse than the slicer's default
    if lost:
        warnings.append(f"dropped lists with no value for every slot: {', '.join(lost)}")

    # 3. overrides
    if bed_type:
        if bed_type not in BED_KEYS:
            raise ValueError(f"unknown bed type {bed_type!r}; known: {', '.join(BED_KEYS)}")
        settings["curr_bed_type"] = bed_type
        warnings += [
            f"plate {p['id']} keeps its own bed type {p['metadata']['curr_bed_type']!r}"
            for p in proj.model_settings()["plates"]
            if p["metadata"].get("curr_bed_type") not in (None, "", "Default Plate", bed_type)
        ]
    applied: dict[str, str] = {}
    if bed is not None:
        for t in bed_types(proj, settings):
            if t not in BED_KEYS:
                raise ValueError(f"project uses an unknown bed type {t!r}; set one with --bed-type")
            for suffix in ("", "_initial_layer"):
                applied[BED_KEYS[t] + suffix] = f"{bed:g}"
    if nozzle is not None:
        applied["nozzle_temperature"] = applied["nozzle_temperature_initial_layer"] = f"{nozzle:g}"
    applied.update(overrides)
    process_changed = []
    for key, value in applied.items():
        if key in fl.PROJECT_SLOT_KEYS or key == "filament_extruder_variant":
            raise ValueError(f"--set cannot change {key}; use --slot/--colour/--add/--remove")
        if key in fl.SLOT_KEYS | fl.VARIANT_KEYS:
            keys.add(key)
            for rec, d in zip(slots, diffs, strict=True):
                if rec.get(key) and set(map(str, rec[key])) == {value}:
                    continue
                rec[key] = [value]
                d.add(key)
        elif key in settings and not isinstance(settings[key], list):
            if str(settings[key]) != value:
                settings[key] = value
                process_changed.append(key)
        else:
            raise ValueError(
                f"--set {key}: not a filament setting, and not a single-value setting of this project"
            )
    for i, rec in enumerate(slots, start=1):
        for t in rec.get("nozzle_temperature", []):
            low = (rec.get("nozzle_temperature_range_low") or [None])[0]
            high = (rec.get("nozzle_temperature_range_high") or [None])[0]
            try:
                outside = not float(low) <= float(t) <= float(high)
            except (TypeError, ValueError):
                continue
            if outside:
                warnings.append(f"slot {i}: nozzle {t} C is outside the filament's {low}-{high} C")

    # 4. renumber users of the slots
    renumbered: list[str] = []
    if gone:
        position = {old + 1: new for new, old in enumerate(keep, start=1) if old is not None}
        mapping = {**position, **{o: position[t] for o, t in reassign.items()}}
        renumbered = _rewrite_slot_references(proj, settings, mapping, gone)

    # 5. write the lists back
    total = len(slots)
    _pack(settings, slots, keys)
    nozzles = fl.nozzle_count(settings)
    old_matrix = settings.get("flush_volumes_matrix")
    if flush_volume is None:
        nums = [float(x) for x in old_matrix or [] if re.fullmatch(r"[\d.]+", str(x))]
        flush_volume = max(nums, default=0.0) or _DEFAULT_FLUSH
    settings["flush_volumes_matrix"] = _resize_matrix(old_matrix, n, keep, nozzles, flush_volume)
    rebuilt = settings["flush_volumes_matrix"] != old_matrix
    if rebuilt and total > 1 and (add or len(old_matrix or []) != n * n * nozzles):
        warnings.append(
            f"new colour pairs purge {flush_volume:g} mm3 (Bambu Studio's own estimate is only in "
            "its window); set another value with --flush-volume"
        )
    settings["flush_volumes_vector"] = [
        str(v)
        for k in keep
        for v in (
            (settings.get("flush_volumes_vector") or [])[2 * k : 2 * k + 2]
            if k is not None and len(settings.get("flush_volumes_vector") or []) == 2 * n
            else ["140", "140"]
        )
    ]
    first = set(filter(None, group(group_diff, 0).split(";"))) | set(process_changed)
    if bed_type:
        first.add("curr_bed_type")
    settings["different_settings_to_system"] = [
        ";".join(sorted(first)),
        *(";".join(sorted(d)) for d in diffs),
        group(group_diff, n + 1),
    ]
    settings["inherits_group"] = [group(group_inh, 0), *inherits, group(group_inh, n + 1)]
    proj.set_project_settings(settings)
    if keep != list(range(n)):
        _resize_plate_maps(proj, keep)
    dropped = drop_sliced_data(proj)

    new_index = fl.self_index(settings)
    return {
        "slots_before": n,
        "slots": [
            {
                "slot": i,
                "was": None if k is None else k + 1,
                "preset": settings["filament_settings_id"][i - 1],
                "type": settings["filament_type"][i - 1],
                "colour": settings["filament_colour"][i - 1],
                "nozzle": fl.slot_value(
                    settings["nozzle_temperature"], i, "nozzle_temperature", new_index
                ),
                "bed": {
                    t: fl.slot_value(
                        settings.get(BED_KEYS.get(t, "")), i, BED_KEYS.get(t, ""), None
                    )
                    for t in bed_types(proj, settings)
                },
                "overridden": sorted(diffs[i - 1]),
            }
            for i, k in enumerate(keep, start=1)
        ],
        "overrides": applied,
        "renumbered": renumbered,
        "dropped_sliced_data": dropped,
        "warnings": warnings,
        "lint": fl.lint_lengths(settings),
    }
