"""Colour-assignment verification: did the slice use the filaments the parts are assigned?

Bambu Studio exits "Success." even when it has silently collapsed a multi-colour
project onto one filament. This module compares, per plate:

* **assigned** – filaments the project's parts/objects are given in
  ``Metadata/model_settings.config`` (resolved exactly as the importer does, see
  :mod:`core.project`), and
* **used** – filaments the slicer actually extruded, from ``result.json``
  (``sliced_plates[].filaments[].id``) and/or the exported 3MF's
  ``Metadata/slice_info.config``.

Any assigned filament that was not used is a collapse and must fail loudly.
Extra used filaments (supports, prime tower, global features) are reported but
are not a failure.
"""

from __future__ import annotations

from typing import Any

from cli_anything.bambustudio.core.threemf import FEATURE_KEYS


def used_from_result(result: dict[str, Any]) -> dict[int, list[int]]:
    out: dict[int, list[int]] = {}
    for p in result.get("sliced_plates") or []:
        pid = p.get("id")
        if pid is None:
            continue
        ids = sorted(
            {
                int(f["id"])
                for f in (p.get("filaments") or [])
                if f.get("id") is not None and float(f.get("total_used_g", 1) or 0) > 0
            }
        )
        out[int(pid)] = ids
    return out


def used_from_slice_info(si: dict[str, Any] | None) -> dict[int, list[int]]:
    out: dict[int, list[int]] = {}
    if not si:
        return out
    for p in si.get("plates") or []:
        if p.get("index") is None:
            continue
        out[int(p["index"])] = sorted(
            {
                f["id"]
                for f in p.get("filaments") or []
                if f.get("id") is not None and f.get("used_g", 0) > 0
            }
        )
    return out


def check(
    assigned_plates: list[dict[str, Any]],
    used_by_plate: dict[int, list[int]],
    global_features: dict[str, int] | None = None,
    slice_info_used: dict[int, list[int]] | None = None,
) -> dict[str, Any]:
    plates = []
    collapsed_plates = []
    for plate in assigned_plates:
        pid = plate["id"]
        assigned = list(plate["assigned_filaments"])
        if pid not in used_by_plate:
            if slice_info_used and pid in slice_info_used:
                used = slice_info_used[pid]
            else:
                plates.append(
                    {"plate": pid, "assigned": assigned, "used": None, "status": "not-sliced"}
                )
                continue
        else:
            used = used_by_plate[pid]
        if not assigned:
            plates.append({"plate": pid, "assigned": [], "used": used, "status": "empty"})
            continue
        missing = sorted(set(assigned) - set(used))
        extra = sorted(set(used) - set(assigned))
        status = "COLLAPSED" if missing else "ok"
        entry = {
            "plate": pid,
            "assigned": assigned,
            "used": used,
            "missing": missing,
            "extra": extra,
            "status": status,
        }
        if slice_info_used and pid in slice_info_used and slice_info_used[pid] != used:
            entry["slice_info_used"] = slice_info_used[pid]
        plates.append(entry)
        if missing:
            collapsed_plates.append(entry)

    report: dict[str, Any] = {
        "ok": not collapsed_plates,
        "collapsed": bool(collapsed_plates),
        "plates": plates,
        "likely_cause": None,
        "fix": None,
    }
    checked = [p for p in plates if p["status"] in ("ok", "COLLAPSED")]
    if collapsed_plates:
        lines = [
            f"plate {p['plate']}: parts are assigned filaments {p['assigned']} but the slice used only {p['used']} (missing {p['missing']})"
            for p in collapsed_plates
        ]
        report["message"] = "COLOUR COLLAPSE: " + "; ".join(lines)
        g = {k: v for k, v in (global_features or {}).items() if k in FEATURE_KEYS and v > 0}
        if g:
            report["likely_cause"] = (
                "project_settings sets global "
                + ", ".join(f"{k}={v}" for k, v in g.items())
                + "; Bambu Studio >= 02.09 lets a global feature filament override every part's "
                "own filament (PrintObject.cpp region_config_from_model_volume). 02.07 ignored it."
            )
            report["fix"] = (
                "cli-anything-bambustudio project fix-feature-filaments <file>  "
                "(or re-run slice with --fix-feature-filaments)"
            )
        else:
            report["likely_cause"] = (
                "unknown: no global feature filament is set. Re-slice with a known-good Bambu Studio "
                "(--bs-version 02.07) and run `doctor --probe` against this exe."
            )
    elif checked:
        report["message"] = f"colour assignment verified on {len(checked)} plate(s)"
    else:
        report["message"] = "nothing to verify (no sliced plate has assigned filaments)"
    return report
