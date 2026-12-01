"""Environment checks and the colour-regression probe.

The probe builds two tiny 2-colour projects (two boxes, parts on filaments 1
and 2) and slices both with the chosen executable:

* **control** – global feature filaments 0. Every working Bambu Studio must use
  filaments {1, 2}. If it does not, the exe cannot slice per-part colours at all.
* **trigger** – global ``wall/sparse/solid_infill_filament = 1``, which is what
  many generated / older project files carry. 02.07/02.08 ignore it and still
  use {1, 2}; 02.09+ apply it over every part and use only {1}.
"""

from __future__ import annotations

import os
import shutil
from typing import Any

from cli_anything.bambustudio.core import config as config_mod
from cli_anything.bambustudio.core import slicer
from cli_anything.bambustudio.core.fixture import build_multicolour_3mf
from cli_anything.bambustudio.utils import bambustudio_backend as backend


def environment(exe: str | None = None, bs_version: str | None = None) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    cfg = config_mod.load()
    checks.append({"check": "config", "ok": True, "detail": str(config_mod.config_path())})
    checks.append({"check": "wsl", "ok": True, "detail": "yes" if backend.is_wsl() else "no"})
    installs = backend.discover_installs()
    checks.append(
        {
            "check": "discovered installs",
            "ok": bool(installs),
            "detail": [f"{i['version']} {i['path']} ({i['source']})" for i in installs]
            or backend.INSTALL_HELP,
        }
    )
    try:
        info = backend.resolve_exe(exe, bs_version, cfg)
        checks.append({"check": "active exe", "ok": True, "detail": info})
    except RuntimeError as exc:
        checks.append({"check": "active exe", "ok": False, "detail": str(exc)})
        return {"ok": False, "checks": checks}
    try:
        wd = backend.resolve_workdir(cfg, info["path"])
        probe = os.path.join(wd, ".write-test")
        with open(probe, "w", encoding="utf-8") as fh:
            fh.write("ok")
        os.unlink(probe)
        checks.append({"check": "workdir writable", "ok": True, "detail": wd})
    except (RuntimeError, OSError) as exc:
        checks.append({"check": "workdir writable", "ok": False, "detail": str(exc)})
    checks.append(
        {
            "check": "isolated datadir",
            "ok": True,
            "detail": "supported (--datadir)"
            if backend.supports_datadir(info.get("version"))
            else f"not supported by {info.get('version')} (< 02.08.01); slices use the default profile dir",
        }
    )
    vt = backend.version_tuple(info.get("version"))
    if vt and vt[:2] >= backend.GLOBAL_FEATURE_OVERRIDE_MIN_VERSION:
        checks.append(
            {
                "check": "global feature filament semantics",
                "ok": True,
                "detail": "02.09+: global wall/sparse/solid filament overrides part extruders; "
                "slice verifies every run and `project lint` warns before slicing",
            }
        )
    return {"ok": all(c["ok"] for c in checks), "checks": checks}


def probe(
    exe: str | None = None, bs_version: str | None = None, keep: bool = False
) -> dict[str, Any]:
    cfg = config_mod.load()
    info = backend.resolve_exe(exe, bs_version, cfg)
    wd = backend.resolve_workdir(cfg, info["path"])
    pdir = os.path.join(wd, "probe", (info.get("version") or "unknown").replace(".", "_"))
    shutil.rmtree(pdir, ignore_errors=True)
    os.makedirs(pdir)
    cases = {}
    for case, gff in (("control", 0), ("trigger", 1)):
        src = build_multicolour_3mf(
            os.path.join(pdir, f"probe_{case}.3mf"), (1, 2), global_feature_filament=gff
        )
        rep = slicer.slice_project(
            src,
            plate=1,
            out_dir=os.path.join(pdir, f"out_{case}"),
            export_3mf=False,
            exe=info["path"],
        )
        plate = (rep.get("plates") or [{}])[0]
        cases[case] = {
            "global_feature_filament": gff,
            "return_code": rep.get("return_code"),
            "error_string": rep.get("error_string"),
            "used_filaments": [f["id"] for f in plate.get("filaments", [])],
            "filament_change_times": plate.get("filament_change_times"),
            "collapsed": rep["verification"]["collapsed"],
        }
    ctrl, trig = cases["control"], cases["trigger"]
    if ctrl["return_code"] != 0:
        verdict, msg = "error", f"control slice failed: {ctrl['error_string']}"
    elif ctrl["collapsed"]:
        verdict, msg = (
            "broken",
            "this exe ignores per-part filaments even with no global feature filament set",
        )
    elif trig["collapsed"]:
        verdict, msg = (
            "global-feature-override",
            "per-part filaments work, but a global wall/sparse/solid filament > 0 collapses every part onto it "
            "(Bambu Studio 02.09+ behaviour). Projects carrying those globals must be fixed with "
            "`project fix-feature-filaments` or sliced with `slice --fix-feature-filaments`.",
        )
    else:
        verdict, msg = (
            "ok",
            "per-part filaments honoured, global feature filaments do not override parts",
        )
    if not keep:
        shutil.rmtree(pdir, ignore_errors=True)
    return {
        "exe": info,
        "verdict": verdict,
        "message": msg,
        "regression": verdict in ("broken", "global-feature-override"),
        "cases": cases,
        "probe_dir": pdir if keep else None,
    }
