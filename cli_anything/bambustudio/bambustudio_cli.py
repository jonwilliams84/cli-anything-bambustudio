"""cli-anything-bambustudio — drive the real Bambu Studio slicer from the shell.

Reads and edits Bambu project 3MFs directly, slices them with the REAL
bambu-studio executable of your choice, and verifies after every slice that the
filaments the parts are assigned are the filaments the slicer actually used.
Bambu Studio exits "Success." even when it has collapsed a multi-colour project
onto one filament; this harness fails loudly instead.

Exit codes: 0 ok · 1 error · 2 usage · 3 COLOUR COLLAPSE · 4 slicer error
(non-zero result.json return_code) · 5 lint errors / probe found a regression.
"""

from __future__ import annotations

import json
import os
import shlex
import sys
from typing import Any

import click

from cli_anything.bambustudio import __version__
from cli_anything.bambustudio.core import config as config_mod
from cli_anything.bambustudio.core import doctor as doctor_mod
from cli_anything.bambustudio.core import fixture as fixture_mod
from cli_anything.bambustudio.core import inspect as inspect_mod
from cli_anything.bambustudio.core import preview as preview_mod
from cli_anything.bambustudio.core import project as project_mod
from cli_anything.bambustudio.core import slicer
from cli_anything.bambustudio.core import verify as verify_mod
from cli_anything.bambustudio.core.session import Session
from cli_anything.bambustudio.core.threemf import Project3MF, ThreeMFError
from cli_anything.bambustudio.utils import bambustudio_backend as backend

CONTEXT_SETTINGS = {"help_option_names": ["-h", "--help"]}

EXIT_ERROR, EXIT_COLLAPSE, EXIT_SLICER, EXIT_LINT = 1, 3, 4, 5


class HarnessExit(click.ClickException):
    """A failure that already printed its own output; carries the exit code."""

    def __init__(self, message: str, code: int = EXIT_ERROR):
        super().__init__(message)
        self.exit_code = code


# ── helpers ───────────────────────────────────────────────────────────────


def _is_json(ctx: click.Context) -> bool:
    return bool(ctx.find_root().obj.get("as_json"))


def _emit(ctx: click.Context, payload: Any, human: str | None = None) -> None:
    if _is_json(ctx) or human is None:
        click.echo(json.dumps(payload, indent=2, default=str))
    else:
        click.echo(human)


def _fail(ctx: click.Context, message: str, code: int = EXIT_ERROR, payload: dict | None = None):
    if _is_json(ctx):
        click.echo(
            json.dumps({"ok": False, "error": message, **(payload or {})}, indent=2, default=str)
        )
        raise HarnessExit(message, code)
    raise HarnessExit(message, code)


def _root(ctx: click.Context) -> dict[str, Any]:
    return ctx.find_root().obj


def _project_path(ctx: click.Context, path: str | None) -> str:
    p = path or _root(ctx)["session"].project
    if not p:
        _fail(ctx, "no project given (pass a .3mf path, or `open` one in the REPL)", 2)
    if not os.path.isfile(p):
        _fail(ctx, f"no such file: {p}", 2)
    return p


def _mutate(ctx: click.Context, path: str, out: str | None, fn) -> dict[str, Any]:
    """Load, apply ``fn(proj)``, save to ``out`` (or in place). Snapshots for REPL undo."""
    sess: Session = _root(ctx)["session"]
    if out is None and _root(ctx).get("in_repl"):
        sess.snapshot(path)
    try:
        proj = Project3MF(path)
        res = fn(proj)
        saved = proj.save(out) if (proj.modified or out) else None
    except (ThreeMFError, ValueError, KeyError) as exc:
        _fail(ctx, str(exc).strip("'\""))
    res = dict(res or {})
    res["saved"] = saved
    return res


def _guard(fn):
    """Turn backend RuntimeErrors into clean failures."""
    import functools

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        ctx = click.get_current_context()
        try:
            return fn(*args, **kwargs)
        except HarnessExit:
            raise
        except (RuntimeError, ThreeMFError, ValueError, KeyError, FileNotFoundError) as exc:
            _fail(ctx, str(exc).strip("'\""))

    return wrapper


def _plate_opt(value: str) -> int:
    if value in ("all", "0"):
        return 0
    try:
        n = int(value)
    except ValueError as exc:
        raise click.BadParameter("must be 'all' or a plate number") from exc
    if n < 1:
        raise click.BadParameter("plate numbers start at 1")
    return n


# ── root ──────────────────────────────────────────────────────────────────


@click.group(context_settings=CONTEXT_SETTINGS, invoke_without_command=True)
@click.option("--json", "as_json", is_flag=True, help="Machine-readable JSON output.")
@click.option("--exe", "exe", default=None, help="Bambu Studio executable to use for this call.")
@click.option(
    "--bs-version",
    "bs_version",
    default=None,
    help="Pick a discovered install by version, e.g. 02.07.",
)
@click.option(
    "--project", "project", default=None, help="Default project 3MF (REPL / omitted FILE)."
)
@click.version_option(__version__, prog_name="cli-anything-bambustudio")
@click.pass_context
def cli(
    ctx: click.Context, as_json: bool, exe: str | None, bs_version: str | None, project: str | None
):
    """Bambu Studio harness: inspect/edit project 3MFs, slice with the real slicer, verify colours."""
    obj = ctx.ensure_object(dict)
    obj.setdefault("session", Session())
    obj["as_json"] = as_json or obj.get("as_json", False)
    obj["exe"] = exe or obj.get("exe")
    obj["bs_version"] = bs_version or obj.get("bs_version")
    if project:
        obj["session"].open(project)
    if ctx.invoked_subcommand is None:
        ctx.invoke(repl)


# ── project ───────────────────────────────────────────────────────────────


@cli.group()
def project():
    """Read and edit a project 3MF (plates, objects, parts, filaments, settings)."""


@project.command("info")
@click.argument("file", required=False)
@click.pass_context
@_guard
def project_info(ctx, file):
    """Plates, objects, parts with their filament, filaments, printer, prime tower, lint."""
    path = _project_path(ctx, file)
    data = project_mod.info(Project3MF(path))
    if _is_json(ctx):
        return _emit(ctx, data)
    lines = [
        f"{os.path.basename(path)}  ({data['application']})",
        f"printer: {data['printer']['printer_settings_id']}   process: {data['process']['print_settings_id']}",
        f"prime tower: {'on' if data['prime_tower']['enabled'] else 'off'}   global feature filaments: "
        + ", ".join(f"{k}={v}" for k, v in data["global_feature_filaments"].items()),
        "filaments:",
    ]
    for f in data["filaments"]:
        lines.append(f"  {f['slot']}: {f['colour']} {f['type']}  {f['preset']}")
    for p in data["plates"]:
        lines.append(
            f"plate {p['id']} {p['name']!r}: objects {p['objects']} -> filaments {p['assigned_filaments']}"
        )
    for o in data["objects"]:
        lines.append(f"object {o['id']} {o['name']!r} (filament {o['filament']})")
        for part in o["parts"]:
            lines.append(
                f"    part {part['id']} {part['name']!r} [{part['subtype']}] -> filament {part['filament']}"
            )
    for f in data["lint"]:
        lines.append(
            f"[{f['severity'].upper()}] {f['code']}: {f['message']}"
            + (f"\n    fix: {f['fix']}" if f["fix"] else "")
        )
    _emit(ctx, data, "\n".join(lines))


@project.command("lint")
@click.argument("file", required=False)
@click.pass_context
@_guard
def project_lint(ctx, file):
    """Problems that would make a slice diverge from the assigned colours (exit 5 on errors)."""
    path = _project_path(ctx, file)
    findings = project_mod.info(Project3MF(path))["lint"]
    errors = [f for f in findings if f["severity"] == "error"]
    human = (
        "\n".join(f"[{f['severity'].upper()}] {f['code']}: {f['message']}" for f in findings)
        or "no findings"
    )
    _emit(ctx, {"ok": not errors, "findings": findings}, human)
    if errors:
        raise HarnessExit(f"{len(errors)} lint error(s)", EXIT_LINT)


@project.command("filaments")
@click.argument("file", required=False)
@click.pass_context
@_guard
def project_filaments(ctx, file):
    """Filament slots: colour, type, preset."""
    data = project_mod.filament_table(Project3MF(_project_path(ctx, file)).project_settings())
    _emit(
        ctx, data, "\n".join(f"{f['slot']}: {f['colour']} {f['type']}  {f['preset']}" for f in data)
    )


@project.command("plates")
@click.argument("file", required=False)
@click.pass_context
@_guard
def project_plates(ctx, file):
    """Plates with their objects and assigned filaments."""
    data = project_mod.resolve_assignment(Project3MF(_project_path(ctx, file)))["plates"]
    _emit(
        ctx,
        data,
        "\n".join(
            f"plate {p['id']} {p['name']!r}: {p['objects']} -> filaments {p['assigned_filaments']}"
            for p in data
        ),
    )


@project.command("set-filament")
@click.argument("file")
@click.argument("slot", type=int)
@click.option("--colour", "--color", "colour", default=None, help="#RRGGBB")
@click.option("--type", "ftype", default=None, help="Filament type, e.g. PLA, PETG.")
@click.option(
    "--preset", default=None, help="filament_settings_id, e.g. 'Bambu PLA Basic @BBL X1C'."
)
@click.option("-o", "--output", default=None, help="Write to this file instead of in place.")
@click.pass_context
@_guard
def project_set_filament(ctx, file, slot, colour, ftype, preset, output):
    """Change a filament slot's colour / type / preset."""
    path = _project_path(ctx, file)
    res = _mutate(
        ctx, path, output, lambda p: project_mod.set_filament(p, slot, colour, ftype, preset)
    )
    _emit(
        ctx,
        res,
        f"filament {slot}: "
        + ", ".join(f"{k} {v['old']} -> {v['new']}" for k, v in res["changes"].items()),
    )


@project.command("set-extruder")
@click.argument("file")
@click.argument("object_id", type=int)
@click.argument("filament", type=int)
@click.option(
    "--part", "part_id", type=int, default=None, help="Part id (default: the object itself)."
)
@click.option("-o", "--output", default=None)
@click.pass_context
@_guard
def project_set_extruder(ctx, file, object_id, filament, part_id, output):
    """Assign an object (or one --part of it) to a filament slot (0 = inherit)."""
    path = _project_path(ctx, file)
    res = _mutate(
        ctx, path, output, lambda p: project_mod.set_extruder(p, object_id, filament, part_id)
    )
    tgt = f"object {object_id}" + (f" part {part_id}" if part_id is not None else "")
    _emit(ctx, res, f"{tgt}: extruder {res['old']} -> {res['new']}")


@project.command("get-setting")
@click.argument("file")
@click.argument("key")
@click.pass_context
@_guard
def project_get_setting(ctx, file, key):
    """Read one key from project_settings.config."""
    val = project_mod.get_setting(Project3MF(_project_path(ctx, file)), key)
    _emit(ctx, {"key": key, "value": val}, f"{key} = {json.dumps(val)}")


@project.command("set-setting")
@click.argument("file")
@click.argument("key")
@click.argument("value")
@click.option(
    "--index", type=int, default=None, help="Set one element of a per-filament list (0-based)."
)
@click.option("--create", is_flag=True, help="Add the key if the project does not have it.")
@click.option("-o", "--output", default=None)
@click.pass_context
@_guard
def project_set_setting(ctx, file, key, value, index, create, output):
    """Set a project_settings.config key (lists: comma-separated or --index)."""
    path = _project_path(ctx, file)
    res = _mutate(
        ctx, path, output, lambda p: project_mod.set_setting(p, key, value, index, create)
    )
    _emit(ctx, res, f"{key}: {json.dumps(res['old'])} -> {json.dumps(res['new'])}")


@project.command("fix-feature-filaments")
@click.argument("file", required=False)
@click.option("-o", "--output", default=None)
@click.pass_context
@_guard
def project_fix_feature_filaments(ctx, file, output):
    """Zero global wall/sparse/solid filament so part colours survive Bambu Studio 02.09+."""
    path = _project_path(ctx, file)
    res = _mutate(ctx, path, output, project_mod.fix_feature_filaments)
    human = (
        "changed: " + ", ".join(f"{k} {v['old']} -> {v['new']}" for k, v in res["changed"].items())
        if res["changed"]
        else "already clean (no global feature filament set)"
    )
    _emit(ctx, res, human)


@project.command("rename-plate")
@click.argument("file")
@click.argument("plate", type=int)
@click.argument("name")
@click.option("-o", "--output", default=None)
@click.pass_context
@_guard
def project_rename_plate(ctx, file, plate, name, output):
    """Rename a plate."""
    path = _project_path(ctx, file)
    res = _mutate(ctx, path, output, lambda p: project_mod.rename_plate(p, plate, name))
    _emit(ctx, res, f"plate {plate}: {res['old']!r} -> {res['new']!r}")


@project.command("make-test")
@click.argument("output")
@click.option(
    "--filaments", default="1,2", help="Filament per part, comma-separated (one box per entry)."
)
@click.option(
    "--global-feature",
    type=int,
    default=0,
    help="Global wall/sparse/solid filament (1 reproduces the 02.09 collapse).",
)
@click.pass_context
@_guard
def project_make_test(ctx, output, filaments, global_feature):
    """Write a tiny multi-colour test project (boxes on an X1C plate)."""
    parts = tuple(int(x) for x in filaments.split(","))
    path = fixture_mod.build_multicolour_3mf(output, parts, global_feature_filament=global_feature)
    _emit(
        ctx,
        {"path": os.path.abspath(path), "part_filaments": parts, "global_feature": global_feature},
        f"wrote {path}",
    )


# ── slice / verify ────────────────────────────────────────────────────────


def _slice_human(rep: dict[str, Any]) -> str:
    exe = rep["exe"]
    lines = [
        f"Bambu Studio {exe.get('version')} ({exe['path']})",
        f"result: {rep.get('error_string')} (return_code {rep.get('return_code')})",
    ]
    if rep.get("fixed_feature_filaments") and rep["fixed_feature_filaments"]["changed"]:
        lines.append(
            "applied fix-feature-filaments to the staged copy: "
            + ", ".join(rep["fixed_feature_filaments"]["changed"])
        )
    for p in rep.get("plates") or []:
        fil = ", ".join(f"F{f['id']} {f['colour'] or ''} {f['grams']}g" for f in p["filaments"])
        lines.append(
            f"plate {p['id']}: {p['time']}  {p['weight_g']}g  changes {p['filament_change_times']}  [{fil}]"
        )
        if p["warning_message"]:
            lines.append(f"    warning: {p['warning_message']}")
    v = rep.get("verification") or {}
    lines.append(("OK: " if v.get("ok") else "FAIL: ") + (v.get("message") or ""))
    if v.get("likely_cause"):
        lines.append(f"cause: {v['likely_cause']}")
    if v.get("fix"):
        lines.append(f"fix: {v['fix']}")
    out = rep.get("outputs") or {}
    if out:
        lines.append(f"outputs: {out.get('dir')}")
        if out.get("sliced_3mf"):
            lines.append(f"  sliced 3mf: {out['sliced_3mf']}")
    return "\n".join(lines)


@cli.command("slice")
@click.argument("file", required=False)
@click.option("--plate", default="all", help="'all' or a plate number.")
@click.option(
    "-o", "--output-dir", default=None, help="Copy result.json, G-code and the sliced 3MF here."
)
@click.option(
    "--export-3mf/--no-export-3mf",
    default=True,
    help="Also write a sliced .gcode.3mf (default on).",
)
@click.option("--export-name", default=None, help="Bare file name for the sliced 3MF.")
@click.option(
    "--fix-feature-filaments",
    is_flag=True,
    help="Zero global feature filaments in the STAGED copy before slicing.",
)
@click.option("--allow-collapse", is_flag=True, help="Report a colour collapse but exit 0.")
@click.option("--arg", "extra", multiple=True, help="Extra raw bambu-studio argument (repeatable).")
@click.option("--timeout", type=int, default=None, help="Seconds (default from config, 1800).")
@click.option(
    "--keep-run",
    is_flag=True,
    help="Keep the staging run dir in the workdir after copying outputs.",
)
@click.pass_context
@_guard
def slice_cmd(
    ctx,
    file,
    plate,
    output_dir,
    export_3mf,
    export_name,
    fix_feature_filaments,
    allow_collapse,
    extra,
    timeout,
    keep_run,
):
    """Slice with the real Bambu Studio, then verify the colour assignment (exit 3 on collapse)."""
    path = _project_path(ctx, file)
    root = _root(ctx)
    try:
        rep = slicer.slice_project(
            path,
            plate=_plate_opt(plate),
            out_dir=output_dir,
            export_3mf=export_3mf,
            export_name=export_name,
            exe=root.get("exe"),
            bs_version=root.get("bs_version"),
            fix_feature_filaments=fix_feature_filaments,
            extra_args=list(extra),
            timeout=timeout,
            keep_run=keep_run,
        )
    except slicer.SliceError as exc:
        _fail(ctx, str(exc), EXIT_SLICER, exc.report)
    _emit(ctx, rep, _slice_human(rep))
    if rep.get("return_code"):
        raise HarnessExit(
            f"Bambu Studio failed: {rep.get('error_name')} {rep.get('error_string')}", EXIT_SLICER
        )
    if rep["verification"]["collapsed"]:
        msg = rep["verification"]["message"]
        if allow_collapse:
            click.echo(f"WARNING (allowed): {msg}", err=True)
        else:
            raise HarnessExit(msg, EXIT_COLLAPSE)


@cli.command("verify")
@click.argument("file")
@click.argument("sliced")
@click.pass_context
@_guard
def verify_cmd(ctx, file, sliced):
    """Check an existing slice (a .gcode.3mf or result.json) against FILE's part filaments (exit 3 on collapse)."""
    proj = Project3MF(file)
    pinfo = project_mod.info(proj)
    if sliced.lower().endswith(".json"):
        with open(sliced, encoding="utf-8") as fh:
            used = verify_mod.used_from_result(json.load(fh))
        si_used = None
    else:
        si_used = verify_mod.used_from_slice_info(Project3MF(sliced).slice_info())
        if not si_used:
            _fail(ctx, f"{sliced} has no slice_info.config; it is not a sliced export")
        used = si_used
    rep = verify_mod.check(pinfo["plates"], used, pinfo["global_feature_filaments"], si_used)
    human = (
        (("OK: " if rep["ok"] else "FAIL: ") + rep["message"])
        + (f"\ncause: {rep['likely_cause']}" if rep["likely_cause"] else "")
        + (f"\nfix: {rep['fix']}" if rep["fix"] else "")
    )
    _emit(ctx, rep, human)
    if rep["collapsed"]:
        raise HarnessExit(rep["message"], EXIT_COLLAPSE)


# ── inspect ───────────────────────────────────────────────────────────────


@cli.group()
def inspect():
    """Read sliced exports (.gcode.3mf) and result.json without re-slicing."""


@inspect.command("info")
@click.argument("file", required=False)
@click.pass_context
@_guard
def inspect_info(ctx, file):
    """Plates, per-plate time/weight/filaments, thumbnails, G-code presence, verification."""
    data = inspect_mod.inspect_3mf(_project_path(ctx, file))
    lines = [f"{os.path.basename(data['path'])}  sliced={data['sliced']} by {data['sliced_by']}"]
    for p in data["plates"]:
        fil = ", ".join(f"F{f['id']} {f['g']}g" for f in p.get("filaments_used", []))
        lines.append(
            f"plate {p['plate']}: {p.get('time')} {p.get('weight_g')}g gcode={'yes' if p['gcode'] else 'no'} thumbs={p['thumbnails']} [{fil}]"
        )
    if data.get("verification"):
        v = data["verification"]
        lines.append(("OK: " if v["ok"] else "FAIL: ") + v["message"])
    _emit(ctx, data, "\n".join(lines))


@inspect.command("thumbnails")
@click.argument("file", required=False)
@click.option("-o", "--output-dir", required=True)
@click.option("--plate", type=int, default=None)
@click.option(
    "--kind",
    "kinds",
    multiple=True,
    default=("plate",),
    help="plate|small|no_light|top|pick (repeatable)",
)
@click.pass_context
@_guard
def inspect_thumbnails(ctx, file, output_dir, plate, kinds):
    """Extract Bambu Studio's own plate renders from a sliced 3MF."""
    res = inspect_mod.extract_thumbnails(_project_path(ctx, file), output_dir, plate, tuple(kinds))
    _emit(ctx, res, "\n".join(f"plate {r['plate']} {r['kind']}: {r['path']}" for r in res))


@inspect.command("gcode")
@click.argument("file", required=False)
@click.option("--plate", type=int, required=True)
@click.option("-o", "--output", required=True)
@click.pass_context
@_guard
def inspect_gcode(ctx, file, plate, output):
    """Extract one plate's G-code and summarise its tool changes."""
    res = inspect_mod.extract_gcode(_project_path(ctx, file), plate, output)
    s = res["summary"]
    _emit(
        ctx,
        res,
        f"{res['path']} ({res['bytes']:,} bytes): tools {s['tools_used']}, {s['tool_commands']} tool commands",
    )


@inspect.command("result")
@click.argument("result_json")
@click.option("--project", "proj", default=None, help="Project 3MF to verify the result against.")
@click.pass_context
@_guard
def inspect_result(ctx, result_json, proj):
    """Summarise a result.json (optionally verifying it against the project)."""
    res = inspect_mod.read_result(result_json, proj)
    lines = [f"{res['error_string']} (return_code {res['return_code']})"]
    for p in res["plates"]:
        lines.append(
            f"plate {p['id']}: {p['time']} {p['weight_g']}g changes {p['filament_change_times']} filaments {[f['id'] for f in p['filaments']]}"
        )
    if res.get("verification"):
        lines.append(
            ("OK: " if res["verification"]["ok"] else "FAIL: ") + res["verification"]["message"]
        )
    _emit(ctx, res, "\n".join(lines))
    if res.get("verification", {}).get("collapsed"):
        raise HarnessExit(res["verification"]["message"], EXIT_COLLAPSE)


# ── exe / doctor / config ─────────────────────────────────────────────────


@cli.group()
def exe():
    """Choose which Bambu Studio executable/version the harness drives."""


@exe.command("list")
@click.pass_context
@_guard
def exe_list(ctx):
    """Discovered installs (installed + portable + PATH), newest first."""
    installs = backend.discover_installs()
    try:
        active = backend.resolve_exe(
            _root(ctx).get("exe"), _root(ctx).get("bs_version"), config_mod.load()
        )["path"]
    except RuntimeError:
        active = None
    for i in installs:
        i["active"] = i["path"] == active
    _emit(
        ctx,
        installs,
        "\n".join(
            f"{'*' if i['active'] else ' '} {i['version']}  {i['path']}  ({i['source']})"
            for i in installs
        )
        or backend.INSTALL_HELP,
    )


@exe.command("show")
@click.pass_context
@_guard
def exe_show(ctx):
    """The executable a slice would use right now, and why."""
    info = backend.resolve_exe(
        _root(ctx).get("exe"), _root(ctx).get("bs_version"), config_mod.load()
    )
    _emit(ctx, info, f"{info['version']}  {info['path']}  ({info['source']})")


@exe.command("use")
@click.argument("path_or_version")
@click.pass_context
@_guard
def exe_use(ctx, path_or_version):
    """Persist the executable to use: a path, or a version of a discovered install ('' to auto)."""
    target = path_or_version
    if target and not os.path.isfile(target):
        target = backend.resolve_exe(None, target, {})["path"]
    cfg = config_mod.set_value("exe", target)
    _emit(
        ctx,
        {"exe": cfg["exe"], "version": backend.exe_version(target) if target else None},
        f"exe = {cfg['exe'] or '(auto)'}",
    )


@exe.command("probe")
@click.option("--keep", is_flag=True, help="Keep the probe projects and outputs in the workdir.")
@click.pass_context
@_guard
def exe_probe(ctx, keep):
    """Slice two tiny 2-colour projects to detect the colour-collapse regression (exit 5 if found)."""
    _run_probe(ctx, keep)


def _run_probe(ctx, keep: bool, all_installs: bool = False):
    root = _root(ctx)
    targets = [None]
    if all_installs:
        targets = [i["path"] for i in backend.discover_installs()]
    results = []
    for t in targets:
        results.append(
            doctor_mod.probe(t or root.get("exe"), None if t else root.get("bs_version"), keep=keep)
        )
    payload = results if all_installs else results[0]
    human = "\n".join(
        f"{r['exe'].get('version')} {r['exe']['path']}: {r['verdict'].upper()} - {r['message']}\n"
        f"    control {r['cases']['control']['used_filaments']}  trigger(global=1) {r['cases']['trigger']['used_filaments']}"
        for r in results
    )
    _emit(ctx, payload, human)
    if any(r["regression"] or r["verdict"] == "error" for r in results):
        raise HarnessExit("probe found a colour regression", EXIT_LINT)


@cli.command("doctor")
@click.option(
    "--probe", "do_probe", is_flag=True, help="Also run the colour-regression probe (slices twice)."
)
@click.option("--all-installs", is_flag=True, help="Probe every discovered install.")
@click.pass_context
@_guard
def doctor_cmd(ctx, do_probe, all_installs):
    """Environment checks: installs, versions, workdir, datadir; optional regression probe."""
    env = doctor_mod.environment(_root(ctx).get("exe"), _root(ctx).get("bs_version"))
    if not do_probe:
        _emit(
            ctx,
            env,
            "\n".join(
                f"{'ok ' if c['ok'] else 'BAD'} {c['check']}: {c['detail']}" for c in env["checks"]
            ),
        )
        if not env["ok"]:
            raise HarnessExit("environment check failed", EXIT_ERROR)
        return
    if not _is_json(ctx):
        click.echo(
            "\n".join(
                f"{'ok ' if c['ok'] else 'BAD'} {c['check']}: {c['detail']}" for c in env["checks"]
            )
        )
    _run_probe(ctx, False, all_installs)


@cli.group("config")
def config_grp():
    """Harness settings (exe, workdir, datadir, timeout)."""


@config_grp.command("show")
@click.pass_context
@_guard
def config_show(ctx):
    """Show the harness config and where it lives."""
    cfg = config_mod.load()
    _emit(
        ctx,
        {"path": str(config_mod.config_path()), **cfg},
        "\n".join([f"# {config_mod.config_path()}"] + [f"{k} = {v!r}" for k, v in cfg.items()]),
    )


@config_grp.command("set")
@click.argument("key")
@click.argument("value")
@click.pass_context
@_guard
def config_set(ctx, key, value):
    """Set exe, workdir, datadir (isolated|appdata|PATH) or timeout."""
    cfg = config_mod.set_value(key, value)
    _emit(ctx, cfg, f"{key} = {cfg[key]!r}")


# ── preview ───────────────────────────────────────────────────────────────


@cli.group()
def preview():
    """Publish preview bundles of Bambu Studio's own plate renders (inspect with `cli-hub previews`)."""


@preview.command("recipes")
@click.pass_context
def preview_recipes(ctx):
    """List preview recipes and what they emit."""
    r = preview_mod.recipes()
    _emit(ctx, r, "\n".join(f"{x['recipe']}: {x['description']}" for x in r))


@preview.command("capture")
@click.argument("file", required=False)
@click.option("--recipe", default="plates")
@click.option(
    "--root-dir", default=None, help="Bundle root (default: <project dir>/.cli-anything/previews)."
)
@click.option("--force", is_flag=True, help="Re-render even if a cached bundle matches.")
@click.pass_context
@_guard
def preview_capture(ctx, file, recipe, root_dir, force):
    """Slice if needed, then bundle the plate renders + per-plate summary."""
    m = preview_mod.capture(
        _project_path(ctx, file),
        recipe,
        root_dir,
        force,
        _root(ctx).get("exe"),
        _root(ctx).get("bs_version"),
    )
    _emit(
        ctx,
        m,
        f"bundle: {m['_bundle_dir']} ({'cached' if m.get('cached') else m['status']})\ninspect: cli-hub previews inspect {m['_bundle_dir']}",
    )


@preview.command("latest")
@click.argument("file", required=False)
@click.option("--recipe", default=None)
@click.option("--root-dir", default=None)
@click.pass_context
@_guard
def preview_latest(ctx, file, recipe, root_dir):
    """Newest existing bundle (never renders)."""
    p = file or _root(ctx)["session"].project
    m = preview_mod.latest(p, recipe, root_dir)
    _emit(ctx, m, f"{m['_bundle_dir']} ({m['recipe']}, {m['created_at']})")


# ── REPL ──────────────────────────────────────────────────────────────────

REPL_HELP = {
    "open <file.3mf>": "Set the current project (FILE may then be omitted)",
    "project info|lint|plates|filaments": "Inspect the current project",
    "project set-filament|set-extruder|set-setting|fix-feature-filaments": "Edit (undoable)",
    "slice [--plate N] [-o DIR]": "Slice with the real Bambu Studio + verify colours",
    "verify <file> <sliced>": "Verify an existing slice",
    "inspect info|thumbnails|gcode|result": "Read sliced exports",
    "exe list|show|use|probe": "Choose / test the Bambu Studio version",
    "doctor [--probe]": "Environment + regression probe",
    "preview recipes|capture|latest": "Preview bundles",
    "undo / redo": "Revert / reapply the last edit",
    "status": "Show session state",
    "help / quit": "This help / leave",
}


# Commands whose first positional is the project FILE (REPL fills it from `open`).
_FILE_COMMANDS = {
    ("project", c)
    for c in (
        "info", "lint", "filaments", "plates", "set-filament", "set-extruder",
        "get-setting", "set-setting", "fix-feature-filaments", "rename-plate",
    )
} | {("slice",), ("inspect", "info"), ("inspect", "thumbnails"), ("inspect", "gcode"), ("preview", "capture")}  # fmt: skip


def _inject_project(words: list[str], project: str | None) -> list[str]:
    """In the REPL, insert the open project after the command path when no .3mf was given."""
    if not project or any(w.lower().endswith(".3mf") for w in words):
        return words
    for n in (2, 1):
        if tuple(words[:n]) in _FILE_COMMANDS:
            return [*words[:n], project, *words[n:]]
    return words


@cli.command("repl")
@click.pass_context
def repl(ctx):
    """Interactive mode (default when no command is given)."""
    from cli_anything.bambustudio.utils.repl_skin import ReplSkin

    root = _root(ctx)
    sess: Session = root["session"]
    skin = ReplSkin("bambustudio", version=__version__)
    skin.print_banner()
    pt = skin.create_prompt_session()
    while True:
        try:
            name = os.path.basename(sess.project) if sess.project else ""
            line = skin.get_input(pt, project_name=name, modified=bool(sess.undo_stack))
        except (EOFError, KeyboardInterrupt):
            break
        line = (line or "").strip()
        if not line:
            continue
        if line in ("quit", "exit", "q"):
            break
        if line in ("help", "?"):
            skin.help(REPL_HELP)
            continue
        try:
            words = shlex.split(line)
        except ValueError as exc:
            skin.error(str(exc))
            continue
        try:
            if words[0] == "open" and len(words) == 2:
                skin.success(f"opened {sess.open(words[1])}")
                continue
            if words[0] == "undo":
                skin.success(f"undone: {sess.undo()}")
                continue
            if words[0] == "redo":
                skin.success(f"redone: {sess.redo()}")
                continue
            if words[0] == "status":
                skin.status("project", sess.project or "(none)")
                skin.status("undo depth", str(len(sess.undo_stack)))
                continue
        except (IndexError, FileNotFoundError) as exc:
            skin.error(str(exc))
            continue
        words = _inject_project(words, sess.project)
        obj = {
            "session": sess,
            "in_repl": True,
            "as_json": root.get("as_json"),
            "exe": root.get("exe"),
            "bs_version": root.get("bs_version"),
        }
        try:
            cli.main(
                args=words, prog_name="cli-anything-bambustudio", standalone_mode=False, obj=obj
            )
        except HarnessExit as exc:
            skin.error(exc.message)
        except click.ClickException as exc:
            skin.error(exc.format_message())
        except click.exceptions.Abort:
            skin.warning("aborted")
        except SystemExit:
            pass
    skin.print_goodbye()


def main(argv: list[str] | None = None) -> None:
    try:
        cli.main(args=argv, prog_name="cli-anything-bambustudio", standalone_mode=False)
    except HarnessExit as exc:
        click.echo(f"Error: {exc.message}", err=True)
        sys.exit(exc.exit_code)
    except click.exceptions.NoArgsIsHelpError as exc:
        click.echo(exc.ctx.get_help() if exc.ctx else str(exc))
        sys.exit(0)
    except click.ClickException as exc:
        exc.show()
        sys.exit(exc.exit_code)
    except click.exceptions.Abort:
        click.echo("Aborted!", err=True)
        sys.exit(1)
    except click.exceptions.Exit as exc:
        sys.exit(exc.exit_code)


if __name__ == "__main__":
    main()
