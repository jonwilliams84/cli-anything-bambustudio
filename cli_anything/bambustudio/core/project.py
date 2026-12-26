"""Project-level operations on a Bambu Studio 3MF: introspection, lint, mutations.

Filament resolution mirrors what Bambu Studio's 3MF importer does
(``src/libslic3r/Format/bbs_3mf.cpp``, the post-load loop around
``max_filament_id``):

* an object ``extruder`` of 0 or above the filament count becomes 1;
* an object with a single volume drops the volume's own ``extruder`` (the
  object's value wins);
* a part ``extruder`` of 0 is "inherit from object"; above the filament count
  it becomes 1.
"""

from __future__ import annotations

import re
from typing import Any

from cli_anything.bambustudio.core.filament_layout import lint_lengths
from cli_anything.bambustudio.core.threemf import FEATURE_KEYS, Project3MF, ThreeMFError

HEX_COLOUR = re.compile(r"^#[0-9A-Fa-f]{6}([0-9A-Fa-f]{2})?$")

# Settings that carry one value per filament slot and must grow/shrink together.
_FILAMENT_IDENTITY_KEYS = ("filament_colour", "filament_type", "filament_settings_id")


def filament_count(settings: dict[str, Any]) -> int:
    for key in ("filament_settings_id", "filament_colour", "filament_type"):
        v = settings.get(key)
        if isinstance(v, list) and v:
            return len(v)
    return 1


def filament_table(settings: dict[str, Any]) -> list[dict[str, Any]]:
    n = filament_count(settings)

    def at(key: str, i: int):
        v = settings.get(key)
        if isinstance(v, list) and i < len(v):
            return v[i]
        return None

    return [
        {
            "slot": i + 1,
            "colour": at("filament_colour", i),
            "type": at("filament_type", i),
            "preset": at("filament_settings_id", i),
            "vendor": at("filament_vendor", i),
        }
        for i in range(n)
    ]


def global_feature_filaments(settings: dict[str, Any]) -> dict[str, int]:
    out = {}
    n = filament_count(settings)
    for k in FEATURE_KEYS:
        try:
            v = int(str(settings.get(k, "0")).strip() or 0)
        except ValueError:
            v = 0
        out[k] = v if 0 < v <= n else 0
    return out


def _feature_overrides(md: dict[str, str]) -> dict[str, int]:
    out = {}
    for k in FEATURE_KEYS:
        if k in md:
            try:
                out[k] = int(md[k])
            except ValueError:
                continue
    return out


def resolve_assignment(proj: Project3MF) -> dict[str, Any]:
    """Objects/parts with their effective filament, and per-plate assigned filament sets."""
    settings = proj.project_settings()
    ms = proj.model_settings()
    n = filament_count(settings)
    try:
        painted = proj.painted_objects()
        comps = proj.components()
    except ThreeMFError:
        painted, comps = set(), {}

    objects = []
    by_id: dict[int, dict[str, Any]] = {}
    for obj in ms["objects"]:
        obj_ex = obj["extruder"] or 0
        if obj_ex <= 0 or obj_ex > n:
            obj_ex = 1
        single_volume = len(obj["parts"]) == 1
        comp_by_id = {c["objectid"]: c for c in comps.get(obj["id"], [])}
        parts = []
        for part in obj["parts"]:
            raw = part["extruder"]
            if single_volume or raw is None or raw == 0:
                eff = obj_ex
            elif raw > n:
                eff = 1
            else:
                eff = raw
            c = comp_by_id.get(part["id"])
            is_painted = bool(c and (c["path"], c["objectid"]) in painted)
            parts.append(
                {
                    "id": part["id"],
                    "name": part["name"],
                    "subtype": part["subtype"],
                    "extruder": raw,
                    "filament": eff,
                    "feature_filaments": _feature_overrides(part["metadata"]),
                    "painted": is_painted,
                }
            )
        entry = {
            "id": obj["id"],
            "name": obj["name"],
            "extruder": obj["extruder"],
            "filament": obj_ex,
            "feature_filaments": _feature_overrides(obj["metadata"]),
            "parts": parts,
        }
        objects.append(entry)
        by_id[obj["id"]] = entry

    plates = []
    for plate in ms["plates"]:
        assigned: set[int] = set()
        names = []
        painted_any = False
        for inst in plate["instances"]:
            obj = by_id.get(inst["object_id"])
            if not obj:
                continue
            names.append(obj["name"])
            for v in obj["feature_filaments"].values():
                if 0 < v <= n:
                    assigned.add(v)
            for part in obj["parts"]:
                if part["subtype"] == "normal_part" or (
                    part["subtype"] == "modifier_part" and (part["extruder"] or 0) > 0
                ):
                    assigned.add(part["filament"])
                for v in part["feature_filaments"].values():
                    if 0 < v <= n:
                        assigned.add(v)
                painted_any = painted_any or part["painted"]
        plates.append(
            {
                "id": plate["id"],
                "name": plate["name"],
                "locked": plate["locked"],
                "objects": sorted(set(names)),
                "assigned_filaments": sorted(assigned),
                "has_painted_parts": painted_any,
                "filament_maps": plate["metadata"].get("filament_maps"),
            }
        )
    return {"filament_count": n, "objects": objects, "plates": plates}


def info(proj: Project3MF) -> dict[str, Any]:
    settings = proj.project_settings()
    asg = resolve_assignment(proj)
    res = {
        "path": proj.path,
        "application": proj.application(),
        "sliced": proj.has("Metadata/slice_info.config"),
        "printer": {
            "printer_settings_id": settings.get("printer_settings_id"),
            "printer_model": settings.get("printer_model"),
            "nozzle_diameter": settings.get("nozzle_diameter"),
        },
        "process": {
            "print_settings_id": settings.get("print_settings_id"),
            "layer_height": settings.get("layer_height"),
        },
        "prime_tower": {
            "enabled": str(settings.get("enable_prime_tower", "0")) in ("1", "true"),
            "width": settings.get("prime_tower_width"),
        },
        "filaments": filament_table(settings),
        "global_feature_filaments": global_feature_filaments(settings),
        "objects": asg["objects"],
        "plates": asg["plates"],
    }
    res["lint"] = lint(res) + lint_lengths(settings)
    return res


def lint(info_dict: dict[str, Any]) -> list[dict[str, Any]]:
    """Problems that make a slice diverge from what the parts are assigned."""
    findings = []
    g = {k: v for k, v in info_dict["global_feature_filaments"].items() if v > 0}
    multi = [p for p in info_dict["plates"] if len(p["assigned_filaments"]) > 1]
    if g and multi:
        findings.append(
            {
                "code": "GLOBAL_FEATURE_FILAMENT_OVERRIDE",
                "severity": "error",
                "message": (
                    "project_settings sets "
                    + ", ".join(f"{k}={v}" for k, v in g.items())
                    + ". Bambu Studio >= 02.09 applies a global feature filament to EVERY part "
                    "that has no local override, so plates "
                    + ", ".join(str(p["id"]) for p in multi)
                    + " will collapse onto those filaments (02.07 ignored these globals)."
                ),
                "fix": "cli-anything-bambustudio project fix-feature-filaments <file>",
            }
        )
    n = len(info_dict["filaments"])
    for obj in info_dict["objects"]:
        for part in obj["parts"]:
            if (part["extruder"] or 0) > n:
                findings.append(
                    {
                        "code": "EXTRUDER_OUT_OF_RANGE",
                        "severity": "error",
                        "message": f"object {obj['id']} part {part['id']} ({part['name']}) uses filament "
                        f"{part['extruder']} but the project has only {n}; Bambu Studio resets it to 1",
                        "fix": f"project set-extruder <file> {obj['id']} N --part {part['id']}",
                    }
                )
        if (obj["extruder"] or 0) > n:
            findings.append(
                {
                    "code": "EXTRUDER_OUT_OF_RANGE",
                    "severity": "error",
                    "message": f"object {obj['id']} ({obj['name']}) uses filament {obj['extruder']} "
                    f"but the project has only {n}; Bambu Studio resets it to 1",
                    "fix": f"project set-extruder <file> {obj['id']} N",
                }
            )
        if len(obj["parts"]) == 1 and obj["parts"][0]["extruder"] not in (None, 0, obj["extruder"]):
            findings.append(
                {
                    "code": "SINGLE_PART_EXTRUDER_IGNORED",
                    "severity": "warning",
                    "message": f"object {obj['id']} ({obj['name']}) has one part; its part extruder "
                    f"{obj['parts'][0]['extruder']} is discarded and the object extruder is used",
                    "fix": f"project set-extruder <file> {obj['id']} N",
                }
            )
    for p in info_dict["plates"]:
        if p["has_painted_parts"]:
            findings.append(
                {
                    "code": "PAINTED_PARTS",
                    "severity": "info",
                    "message": f"plate {p['id']} has MMU-painted parts; painted colours are not "
                    "included in the colour-collapse check (only part/object filaments are)",
                    "fix": None,
                }
            )
    return findings


# ── mutations ────────────────────────────────────────────────────────────


def set_filament(
    proj: Project3MF,
    slot: int,
    colour: str | None = None,
    ftype: str | None = None,
    preset: str | None = None,
) -> dict[str, Any]:
    settings = proj.project_settings()
    n = filament_count(settings)
    if slot < 1 or slot > n:
        raise ValueError(f"filament slot {slot} out of range 1..{n}")
    if colour is not None:
        if not HEX_COLOUR.match(colour):
            raise ValueError(f"colour {colour!r} must be #RRGGBB or #RRGGBBAA")
        colour = colour.upper()
    changes = {}
    for key, val in (
        ("filament_colour", colour),
        ("filament_type", ftype),
        ("filament_settings_id", preset),
    ):
        if val is None:
            continue
        arr = settings.get(key)
        if not isinstance(arr, list) or len(arr) < n:
            raise ThreeMFError(f"{key} is missing or shorter than the filament count")
        changes[key] = {"old": arr[slot - 1], "new": val}
        arr[slot - 1] = val
    if not changes:
        raise ValueError("nothing to change: give --colour, --type and/or --preset")
    proj.set_project_settings(settings)
    return {"slot": slot, "changes": changes}


def set_extruder(
    proj: Project3MF, object_id: int, filament: int, part_id: int | None = None
) -> dict[str, Any]:
    settings = proj.project_settings()
    n = filament_count(settings)
    if filament < 0 or filament > n:
        raise ValueError(f"filament {filament} out of range 0..{n} (0 = inherit)")
    root = proj.model_settings_root()
    if root is None:
        raise ThreeMFError("project has no Metadata/model_settings.config")
    obj = next((o for o in root.findall("object") if o.get("id") == str(object_id)), None)
    if obj is None:
        raise ValueError(f"no object with id {object_id}")
    target = obj
    if part_id is not None:
        target = next((p for p in obj.findall("part") if p.get("id") == str(part_id)), None)
        if target is None:
            raise ValueError(f"object {object_id} has no part {part_id}")
    md = next((m for m in target.findall("metadata") if m.get("key") == "extruder"), None)
    old = md.get("value") if md is not None else None
    if md is None:
        import xml.etree.ElementTree as ET  # nosec B405 - building only, never parsing  # noqa: S405

        md = ET.SubElement(target, "metadata", {"key": "extruder", "value": str(filament)})
        # keep metadata before <part>/<mesh_stat> children as Bambu writes it
        target.remove(md)
        first_md = [i for i, c in enumerate(list(target)) if c.tag == "metadata"]
        target.insert((first_md[-1] + 1) if first_md else 0, md)
    else:
        md.set("value", str(filament))
    proj.set_model_settings_root(root)
    return {"object": object_id, "part": part_id, "old": old, "new": str(filament)}


def _coerce_like(existing: Any, value: str, index: int | None) -> Any:
    if isinstance(existing, list):
        if index is not None:
            if index < 0 or index >= len(existing):
                raise ValueError(f"index {index} out of range 0..{len(existing) - 1}")
            new = list(existing)
            new[index] = value
            return new
        vals = [v.strip() for v in value.split(",")] if "," in value else [value]
        if len(vals) == 1 and len(existing) > 1:
            raise ValueError(
                f"setting is a list of {len(existing)}; pass all values comma-separated or use --index"
            )
        return vals
    if index is not None:
        raise ValueError("--index only applies to list settings")
    return value


def get_setting(proj: Project3MF, key: str) -> Any:
    settings = proj.project_settings()
    if key not in settings:
        raise KeyError(f"setting {key!r} not in project_settings.config")
    return settings[key]


def set_setting(
    proj: Project3MF, key: str, value: str, index: int | None = None, create: bool = False
) -> dict[str, Any]:
    settings = proj.project_settings()
    if key not in settings and not create:
        raise KeyError(f"setting {key!r} not in project_settings.config (use --create to add it)")
    old = settings.get(key)
    settings[key] = _coerce_like(old, value, index) if key in settings else value
    proj.set_project_settings(settings)
    return {"key": key, "old": old, "new": settings[key]}


def fix_feature_filaments(proj: Project3MF) -> dict[str, Any]:
    """Zero the global wall/sparse/solid filament so part extruders apply (02.09+)."""
    settings = proj.project_settings()
    changed = {}
    for k in FEATURE_KEYS:
        if k in settings and str(settings[k]).strip() not in ("0", ""):
            changed[k] = {"old": settings[k], "new": "0"}
            settings[k] = "0"
    if changed:
        proj.set_project_settings(settings)
    return {"changed": changed, "modified": bool(changed)}


def rename_plate(proj: Project3MF, plate_id: int, name: str) -> dict[str, Any]:
    root = proj.model_settings_root()
    if root is None:
        raise ThreeMFError("project has no Metadata/model_settings.config")
    for plate in root.findall("plate"):
        mds = {m.get("key"): m for m in plate.findall("metadata")}
        if mds.get("plater_id") is not None and mds["plater_id"].get("value") == str(plate_id):
            md = mds.get("plater_name")
            old = md.get("value") if md is not None else None
            if md is None:
                import xml.etree.ElementTree as ET  # nosec B405 - building only, never parsing  # noqa: S405

                md = ET.Element("metadata", {"key": "plater_name", "value": name})
                plate.insert(1, md)
            else:
                md.set("value", name)
            proj.set_model_settings_root(root)
            return {"plate": plate_id, "old": old, "new": name}
    raise ValueError(f"no plate {plate_id}")
