"""Preview bundles (preview-bundle/v1) built from Bambu Studio's OWN plate renders.

Truthfulness: every image in a bundle is a ``Metadata/plate_N*.png`` that the
real Bambu Studio rendered into a sliced export. Nothing is drawn in Python. If
the input is an unsliced project, ``capture`` slices it first with the real
backend and takes the thumbnails from that export.
"""

from __future__ import annotations

import os
import shutil
from typing import Any

from cli_anything.bambustudio import __version__
from cli_anything.bambustudio.core import inspect as inspect_mod
from cli_anything.bambustudio.core import slicer
from cli_anything.bambustudio.core.threemf import Project3MF
from cli_anything.bambustudio.utils import preview_bundle as pb

SOFTWARE = "bambustudio"

RECIPES = {
    "plates": {
        "description": "Per-plate isometric render + top view + per-plate time/weight/filaments "
        "and the colour-assignment verdict, all from a Bambu Studio sliced export.",
        "kinds": ("plate", "top"),
    },
    "quick": {
        "description": "Per-plate isometric render only.",
        "kinds": ("plate",),
    },
}


def recipes() -> list[dict[str, Any]]:
    return [
        {
            "recipe": k,
            **{kk: vv for kk, vv in v.items() if kk != "kinds"},
            "artifacts": list(v["kinds"]),
        }
        for k, v in RECIPES.items()
    ]


def capture(
    project_path: str,
    recipe: str = "plates",
    root_dir: str | None = None,
    force: bool = False,
    exe: str | None = None,
    bs_version: str | None = None,
) -> dict[str, Any]:
    if recipe not in RECIPES:
        raise ValueError(f"unknown recipe {recipe!r}; known: {', '.join(RECIPES)}")
    source_fp = pb.fingerprint_file(project_path)
    prep = pb.prepare_bundle(
        SOFTWARE,
        recipe,
        "capture",
        source_fp,
        options={"exe": exe, "bs_version": bs_version},
        harness_version=__version__,
        project_path=project_path,
        root_dir=root_dir,
        force=force,
    )
    if prep["cached"]:
        m = prep["manifest"]
        m["cached"] = True
        return m

    warnings: list[str] = []
    sliced_path = project_path
    slice_report = None
    proj = Project3MF(project_path)
    if proj.slice_info() is None or not proj.has("Metadata/plate_1.png"):
        # Slice in the workdir and keep only the renders; the run dir (G-code etc.) is removed below.
        slice_report = slicer.slice_project(
            project_path, plate=0, out_dir=None, exe=exe, bs_version=bs_version
        )
        sliced_path = slice_report["outputs"]["sliced_3mf"]
        if not sliced_path:
            raise RuntimeError(f"slice produced no 3MF export: {slice_report.get('error_string')}")
        if not slice_report["verification"]["ok"]:
            warnings.append(slice_report["verification"]["message"])

    art_dir = prep["artifacts_dir"]
    thumbs = inspect_mod.extract_thumbnails(sliced_path, art_dir, kinds=RECIPES[recipe]["kinds"])
    insp = inspect_mod.inspect_3mf(sliced_path)
    artifacts = []
    for t in thumbs:
        role = "hero" if (t["kind"] == "plate" and t["plate"] == thumbs[0]["plate"]) else "gallery"
        artifacts.append(
            pb.artifact_record(
                prep["bundle_dir"],
                t["path"],
                f"plate{t['plate']}-{t['kind']}",
                role,
                "image",
                f"Plate {t['plate']} ({t['kind']})",
                plate=t["plate"],
            )
        )
    if slice_report and slice_report.get("run_dir"):
        shutil.rmtree(slice_report["run_dir"], ignore_errors=True)
        sliced_path = None
    verification = (slice_report or {}).get("verification") or insp.get("verification")
    summary = {
        "headline": verification["message"] if verification else "preview from sliced export",
        "project": os.path.abspath(project_path),
        "sliced_export": os.path.abspath(sliced_path) if sliced_path else None,
        "sliced_by": insp.get("sliced_by"),
        "plates": insp["plates"],
        "verification": verification,
    }
    status = "ok" if not warnings else "partial"
    manifest = pb.finalize_bundle(
        prep["bundle_dir"],
        prep["bundle_id"],
        "capture",
        SOFTWARE,
        recipe,
        source={"project_path": os.path.abspath(project_path), "fingerprint": source_fp},
        artifacts=artifacts,
        summary=summary,
        cache_key=prep["cache_key"],
        generator={
            "harness": "cli-anything-bambustudio",
            "version": __version__,
            "backend": insp.get("sliced_by"),
        },
        status=status,
        warnings=warnings or None,
        context={
            "truthfulness": "images are Bambu Studio's own plate renders from a sliced export"
        },
    )
    manifest["cached"] = False
    return manifest


def latest(
    project_path: str | None = None, recipe: str | None = None, root_dir: str | None = None
) -> dict[str, Any]:
    m = pb.find_latest_manifest(
        SOFTWARE, recipe=recipe, project_path=project_path, root_dir=root_dir
    )
    if not m:
        raise ValueError("no preview bundle found; run `preview capture` first")
    return m
