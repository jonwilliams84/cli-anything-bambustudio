"""Inspect sliced exports (``*.gcode.3mf``) and ``result.json`` files without re-slicing."""

from __future__ import annotations

import json
import os
import re
from typing import Any

from cli_anything.bambustudio.core import project as project_mod
from cli_anything.bambustudio.core import slicer
from cli_anything.bambustudio.core import verify as verify_mod
from cli_anything.bambustudio.core.threemf import Project3MF

THUMB_KINDS = {
    "plate": "Metadata/plate_{n}.png",
    "small": "Metadata/plate_{n}_small.png",
    "no_light": "Metadata/plate_no_light_{n}.png",
    "top": "Metadata/top_{n}.png",
    "pick": "Metadata/pick_{n}.png",
}

_PLATE_FILE = re.compile(
    r"^Metadata/(?:plate|top|pick|plate_no_light)_(\d+)(?:_small)?\.(png|gcode)$"
)


def plate_numbers(proj: Project3MF) -> list[int]:
    nums = set()
    for name in proj.names():
        m = _PLATE_FILE.match(name)
        if m:
            nums.add(int(m.group(1)))
    for p in proj.model_settings()["plates"]:
        if p["id"] is not None:
            nums.add(p["id"])
    return sorted(nums)


def inspect_3mf(path: str) -> dict[str, Any]:
    proj = Project3MF(path)
    pinfo = project_mod.info(proj)
    si = proj.slice_info()
    plates = []
    si_by = {p["index"]: p for p in (si or {}).get("plates", [])}
    for n in plate_numbers(proj):
        gname = f"Metadata/plate_{n}.gcode"
        entry: dict[str, Any] = {
            "plate": n,
            "gcode": gname if proj.has(gname) else None,
            "gcode_bytes": len(proj.read(gname)) if proj.has(gname) else 0,
            "thumbnails": [k for k, pat in THUMB_KINDS.items() if proj.has(pat.format(n=n))],
        }
        if n in si_by:
            s = si_by[n]
            entry.update(
                {
                    "prediction_s": s["prediction_s"],
                    "time": slicer.hms(s["prediction_s"]),
                    "weight_g": s["weight_g"],
                    "filaments_used": [
                        {"id": f["id"], "g": f["used_g"], "colour": f["color"]}
                        for f in s["filaments"]
                    ],
                    "warnings": s["warnings"],
                }
            )
        plates.append(entry)
    out = {
        "path": proj.path,
        "application": pinfo["application"],
        "sliced": si is not None,
        "sliced_by": (si or {}).get("client_version"),
        "filaments": pinfo["filaments"],
        "global_feature_filaments": pinfo["global_feature_filaments"],
        "plates": plates,
        "project_plates": pinfo["plates"],
        "lint": pinfo["lint"],
    }
    if si is not None:
        used = verify_mod.used_from_slice_info(si)
        out["verification"] = verify_mod.check(
            pinfo["plates"], used, pinfo["global_feature_filaments"]
        )
    return out


def extract_thumbnails(
    path: str, out_dir: str, plate: int | None = None, kinds: tuple[str, ...] = ("plate",)
) -> list[dict[str, Any]]:
    proj = Project3MF(path)
    os.makedirs(out_dir, exist_ok=True)
    stem = slicer._safe_stem(path)
    written = []
    for n in [plate] if plate else plate_numbers(proj):
        for kind in kinds:
            if kind not in THUMB_KINDS:
                raise ValueError(
                    f"unknown thumbnail kind {kind!r}; known: {', '.join(THUMB_KINDS)}"
                )
            name = THUMB_KINDS[kind].format(n=n)
            if not proj.has(name):
                continue
            dest = os.path.join(out_dir, f"{stem}_plate{n}_{kind}.png")
            with open(dest, "wb") as fh:
                fh.write(proj.read(name))
            written.append({"plate": n, "kind": kind, "path": dest, "bytes": os.path.getsize(dest)})
    if not written:
        raise ValueError(
            f"{os.path.basename(path)} has no {'/'.join(kinds)} thumbnails"
            + (f" for plate {plate}" if plate else "")
            + " (only sliced exports carry them: run `slice` first)"
        )
    return written


def extract_gcode(path: str, plate: int, out_path: str) -> dict[str, Any]:
    proj = Project3MF(path)
    name = f"Metadata/plate_{plate}.gcode"
    data = proj.read(name)
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "wb") as fh:
        fh.write(data)
    return {
        "plate": plate,
        "path": os.path.abspath(out_path),
        "bytes": len(data),
        "summary": gcode_summary(data),
    }


def gcode_summary(data: bytes) -> dict[str, Any]:
    """Tool changes and header facts read from Bambu G-code (comments + T commands)."""
    text = data.decode("utf-8", errors="replace")
    tools = re.findall(r"^T(\d+)\s*$", text, re.M)
    real_tools = [int(t) for t in tools if int(t) < 255]
    head = {}
    for key in (
        "total filament weight [g]",
        "total layer number",
        "model printing time",
        "total estimated time",
    ):
        m = re.search(r";\s*" + re.escape(key) + r"\s*:\s*([^;\n]+)", text)
        if m:
            head[key] = m.group(1).strip()
    return {
        "tool_commands": len(real_tools),
        "tools_used": sorted({t + 1 for t in real_tools}),
        "header": head,
    }


def read_result(result_path: str, project_path: str | None = None) -> dict[str, Any]:
    with open(result_path, encoding="utf-8") as fh:
        result = json.load(fh)
    filaments = []
    report: dict[str, Any] = {"result_json": os.path.abspath(result_path)}
    if project_path:
        pinfo = project_mod.info(Project3MF(project_path))
        filaments = pinfo["filaments"]
        report["verification"] = verify_mod.check(
            pinfo["plates"], verify_mod.used_from_result(result), pinfo["global_feature_filaments"]
        )
    report.update(
        {
            "return_code": result.get("return_code"),
            "error_string": result.get("error_string"),
            "plates": slicer.summarise_result(result, filaments),
        }
    )
    return report
