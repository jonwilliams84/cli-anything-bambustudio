"""Slice a project with the REAL Bambu Studio and verify the result.

Flow: stage the 3MF into the workdir (a Windows drive under WSL) -> run
``bambu-studio --slice N --outputdir ... --export-3mf <bare name>`` -> read
``result.json`` -> read the exported 3MF's ``slice_info.config`` -> run the
colour-assignment check -> copy outputs to the caller's directory.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from datetime import datetime, timezone
from typing import Any

from cli_anything.bambustudio.core import config as config_mod
from cli_anything.bambustudio.core import project as project_mod
from cli_anything.bambustudio.core import verify as verify_mod
from cli_anything.bambustudio.core.threemf import Project3MF
from cli_anything.bambustudio.utils import bambustudio_backend as backend


class SliceError(RuntimeError):
    def __init__(self, message: str, report: dict[str, Any] | None = None):
        super().__init__(message)
        self.report = report or {}


def hms(seconds: float | None) -> str | None:
    if seconds is None:
        return None
    s = round(seconds)
    return f"{s // 3600}h{(s % 3600) // 60:02d}m{s % 60:02d}s"


def _safe_stem(path: str) -> str:
    stem = os.path.basename(path)
    for ext in (".gcode.3mf", ".3mf"):
        if stem.lower().endswith(ext):
            stem = stem[: -len(ext)]
            break
    return re.sub(r"[^A-Za-z0-9._-]+", "_", stem) or "project"


def summarise_result(
    result: dict[str, Any], filaments: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    colours = {f["slot"]: f.get("colour") for f in filaments}
    plates = []
    for p in result.get("sliced_plates") or []:
        fil = [
            {
                "id": int(f["id"]),
                "grams": round(float(f.get("total_used_g") or 0), 2),
                "colour": colours.get(int(f["id"])),
                "filament_id": f.get("filament_id"),
            }
            for f in p.get("filaments") or []
        ]
        t = p.get("total_predication")
        plates.append(
            {
                "id": p.get("id"),
                "time_s": round(float(t), 1) if t is not None else None,
                "time": hms(t),
                "weight_g": round(sum(f["grams"] for f in fil), 2),
                "filament_change_times": p.get("filament_change_times"),
                "filaments": fil,
                "warning_message": p.get("warning_message") or "",
                "objects": [o.get("name") for o in p.get("objects") or []],
            }
        )
    return plates


def _lint_cause(lint: list[dict[str, Any]]) -> str | None:
    bad = [f["message"] for f in lint if f["severity"] == "error" and "blocks_slicing" in f]
    return "; ".join(bad) or None


def slice_project(
    project_path: str,
    plate: int = 0,
    out_dir: str | None = None,
    export_3mf: bool = True,
    export_name: str | None = None,
    exe: str | None = None,
    bs_version: str | None = None,
    fix_feature_filaments: bool = False,
    extra_args: list[str] | None = None,
    timeout: int | None = None,
    keep_run: bool = False,
    ignore_lint: bool = False,
) -> dict[str, Any]:
    if plate < 0:
        raise ValueError("--plate must be 0 (all) or a plate number")
    cfg = config_mod.load()
    exe_info = backend.resolve_exe(exe, bs_version, cfg)
    exe_path = exe_info["path"]
    workdir = backend.resolve_workdir(cfg, exe_path)
    datadir = backend.resolve_datadir(cfg, workdir, exe_info.get("version"))
    timeout = int(timeout or cfg.get("timeout") or 1800)

    proj = Project3MF(project_path)
    fix_report = None
    if fix_feature_filaments:
        fix_report = project_mod.fix_feature_filaments(proj)
    pre = project_mod.info(proj)
    blockers = [f["message"] for f in pre["lint"] if f.get("blocks_slicing")]
    if blockers and not ignore_lint:
        raise SliceError(
            "not sliced: Bambu Studio cannot slice this project. " + "; ".join(blockers),
            {
                "ok": False,
                "exe": exe_info,
                "project": os.path.abspath(project_path),
                "error_name": "LINT",
                "lint": pre["lint"],
            },
        )

    stem = _safe_stem(project_path)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    token = f"{stamp}-{stem}"  # unique; on the command line it identifies this run's process
    run_dir = os.path.join(workdir, "runs", token)
    in_dir = os.path.join(run_dir, "in")
    raw_out = os.path.join(run_dir, "out")
    os.makedirs(in_dir)
    os.makedirs(raw_out)
    staged = os.path.join(in_dir, f"{stem}.3mf")
    if proj.modified:
        proj.save(staged)  # the caller's file is never touched
    else:
        shutil.copyfile(project_path, staged)

    name = None
    args = ["--slice", str(plate), "--outputdir", backend.native_path(raw_out, exe_path)]
    if datadir:
        args += ["--datadir", backend.native_path(datadir, exe_path)]
    if export_3mf:
        name = export_name or f"{stem}.gcode.3mf"
        if os.path.basename(name) != name or "\\" in name:
            raise ValueError(
                "--export-name must be a bare file name (Bambu resolves it inside --outputdir)"
            )
        args += ["--export-3mf", name]
    args += list(extra_args or [])
    args.append(backend.native_path(staged, exe_path))

    result_path = os.path.join(raw_out, "result.json")
    report: dict[str, Any] = {
        "ok": False,
        "exe": exe_info,
        "project": os.path.abspath(project_path),
        "plate": plate,
        "argv": [exe_path, *args],
        "exit_code": None,
        "run_dir": run_dir,
        "datadir": datadir,
        "fixed_feature_filaments": fix_report,
        "lint": pre["lint"],
    }
    why = _lint_cause(pre["lint"])
    try:
        proc = backend.run_watched(
            exe_path,
            args,
            token=token,
            script_dir=run_dir,
            timeout=timeout,
            stall_seconds=float(cfg.get("stall_seconds") or 0),
        )
    except backend.RunStopped as exc:
        report["stopped"] = exc.info
        report["error_string"] = str(exc)
        cause = why or exc.info["likely_cause"]
        raise SliceError(f"{exc}" + (f". Likely cause: {cause}" if cause else ""), report) from exc
    report["exit_code"] = proc.returncode
    if not os.path.isfile(result_path):
        report["error_string"] = "Bambu Studio wrote no result.json"
        report["stderr"] = (proc.stderr or "")[-2000:]
        raise SliceError(
            f"Bambu Studio ({exe_info.get('version')}) exited {proc.returncode} without result.json "
            f"in {raw_out}; "
            + (
                f"likely cause: {why}"
                if why
                else "check the exe and that the workdir is writable from Windows"
            ),
            report,
        )
    with open(result_path, encoding="utf-8") as fh:
        result = json.load(fh)
    rc = int(result.get("return_code", proc.returncode) or 0)
    report.update(
        {
            "return_code": rc,
            "error_name": backend.CLI_ERRORS.get(rc, "UNKNOWN"),
            "error_string": result.get("error_string"),
            "likely_cause": why if rc else None,
            "plates": summarise_result(result, pre["filaments"]),
        }
    )

    sliced_3mf = os.path.join(raw_out, name) if name else None
    si_used: dict[int, list[int]] = {}
    if sliced_3mf and os.path.isfile(sliced_3mf):
        si_used = verify_mod.used_from_slice_info(Project3MF(sliced_3mf).slice_info())
    elif sliced_3mf:
        sliced_3mf = None

    report["verification"] = verify_mod.check(
        pre["plates"],
        verify_mod.used_from_result(result),
        global_features=pre["global_feature_filaments"],
        slice_info_used=si_used,
    )

    # deliver outputs
    files = sorted(f for f in os.listdir(raw_out))
    if out_dir:
        dest = os.path.abspath(out_dir)
        os.makedirs(dest, exist_ok=True)
        for f in files:
            shutil.copy2(os.path.join(raw_out, f), os.path.join(dest, f))
        final = dest
        if not keep_run:
            shutil.rmtree(run_dir, ignore_errors=True)
            report["run_dir"] = None
    else:
        final = raw_out
    report["outputs"] = {
        "dir": final,
        "result_json": os.path.join(final, "result.json"),
        "gcode": [os.path.join(final, f) for f in files if f.endswith(".gcode")],
        "sliced_3mf": os.path.join(final, name) if sliced_3mf else None,
    }
    report["ok"] = rc == 0 and report["verification"]["ok"]
    return report
