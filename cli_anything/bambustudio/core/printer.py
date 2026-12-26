"""Printer side: status, does a sliced file fit what is loaded, upload it, start it.

State comes from Home Assistant (:mod:`utils.ha_backend`). ``upload`` and ``start`` run the
same check first and refuse on any problem; the CLI also asks for ``--confirm``.
"""

from __future__ import annotations

import os
import re
import time
from typing import Any

from cli_anything.bambustudio.core import config as config_mod
from cli_anything.bambustudio.core import gcode as gcode_mod
from cli_anything.bambustudio.utils import bambustudio_backend as backend
from cli_anything.bambustudio.utils import ftps, ha_backend

IDLE_STATES = ("idle", "finish", "failed")
STARTED_STATES = ("prepare", "slicing", "running")
UNKNOWN = (None, "", "unknown", "unavailable", "none")

# Home Assistant's device model -> printer_model in the G-code
MODELS = {
    "X1C": "Bambu Lab X1 Carbon",
    "X1": "Bambu Lab X1",
    "X1E": "Bambu Lab X1E",
    "P1P": "Bambu Lab P1P",
    "P1S": "Bambu Lab P1S",
    "P2S": "Bambu Lab P2S",
    "A1": "Bambu Lab A1",
    "A1MINI": "Bambu Lab A1 mini",
}

START_OPTIONS = {
    "bed_leveling": True,
    "flow_cali": True,
    "vibration_cali": True,
    "layer_inspect": True,
    "timelapse": False,
}

_TRAY = re.compile(r"_ams_(\d+)_tray_(\d+)$")
# RGB distance above which a colour is reported as different (0-441)
COLOUR_FAR = 60.0


class PrinterRefused(RuntimeError):
    def __init__(self, message: str, report: dict[str, Any]):
        super().__init__(message)
        self.report = report


def _num(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _suffix(entities: list[dict[str, Any]], suffix: str) -> Any:
    """State of the entity named ``*_<suffix>``; the shortest name wins (bed vs target bed)."""
    hits = sorted(
        (e for e in entities if e["id"].endswith("_" + suffix)), key=lambda e: len(e["id"])
    )
    state = hits[0]["state"] if hits else None
    return None if state in UNKNOWN else state


def _spool(attrs: dict[str, Any], state: Any) -> dict[str, Any]:
    pct = _num(attrs.get("remain"))
    pct = pct if pct is not None and pct >= 0 and attrs.get("remain_enabled") is not False else None
    size = _num(attrs.get("tray_weight"))
    grams = _num(attrs.get("remaining_weight_g"))
    if grams is None and pct is not None and size:
        grams = round(size * pct / 100, 1)
    empty = bool(attrs.get("empty")) or state in UNKNOWN or not attrs.get("type")
    return {
        "empty": empty,
        "type": None if empty else attrs.get("type"),
        "name": None if empty else attrs.get("name"),
        "filament_id": None if empty else attrs.get("filament_id"),
        "colour": None if empty else attrs.get("color"),
        "colour_name": None if empty else attrs.get("color_name"),
        "remaining_pct": None if empty or pct is None else int(pct),
        "remaining_g": None if empty else grams,
        "active": bool(attrs.get("active")),
    }


def parse_status(devices: list[dict[str, Any]], which: str = "") -> dict[str, Any]:
    """Build the status from :func:`ha_backend.read_printers` output (pure function)."""
    printers = [d for d in devices if any(e["id"].endswith("_print_status") for e in d["entities"])]
    if which:
        printers = [d for d in printers if which.lower() in (str(d["name"]).lower(), d["id"])]
    if not printers:
        raise RuntimeError(
            f"no printer {which!r} in Home Assistant"
            if which
            else "Home Assistant has no Bambu Lab printer (integration bambu_lab)"
        )
    if len(printers) > 1:
        raise RuntimeError(
            "several printers: "
            + ", ".join(str(d["name"]) for d in printers)
            + "; choose one with --printer or `config set printer NAME`"
        )
    dev = printers[0]
    ents = dev["entities"]
    get = lambda s: _suffix(ents, s)  # noqa: E731

    slots, notes, external = [], [], None
    ams: dict[int, dict[str, Any]] = {}
    for sub in devices:
        if sub["via"] != dev["id"]:
            continue
        found = False
        for e in sub["entities"]:
            m = _TRAY.search(e["id"])
            if m:
                found = True
                unit, tray = int(m.group(1)), int(m.group(2))
                unit_info = ams.setdefault(
                    unit,
                    {
                        "ams": unit,
                        "humidity_index": _num(_suffix(sub["entities"], "humidity_index")),
                        "slots": [],
                    },
                )
                slot = {
                    "ams": unit,
                    "slot": tray,
                    "tray": (unit - 1) * 4 + tray - 1,  # number used in ams_mapping
                    **_spool(e["attrs"], e["state"]),
                }
                unit_info["slots"].append(slot)
                slots.append(slot)
            elif e["id"].endswith("external_spool"):
                found = True
                external = _spool(e["attrs"], e["state"])
        if not found and "AMS" in str(sub["model"]).upper():
            notes.append(f"{sub['model']} unit is not understood and is left out of matching")
    for unit_info in ams.values():
        unit_info["slots"].sort(key=lambda s: s["slot"])

    state, stage, online = get("print_status"), get("current_stage"), get("online")
    reasons = []
    if online == "off" or state == "offline":
        reasons.append("the printer is offline")
    elif state is None:
        reasons.append("the printer's state is unknown")
    elif state not in IDLE_STATES:
        reasons.append(f"the printer is busy ({state})")
    elif stage not in (None, "idle"):
        reasons.append(f"the printer is busy ({stage})")
    if get("print_error") == "on":
        notes.append("the printer reports a print error")
    if get("hms_errors") == "on":
        notes.append("the printer reports a health (HMS) message")
    return {
        "name": dev["name"],
        "model": dev["model"],
        "device_id": dev["id"],
        "online": online != "off" and state not in (None, "offline"),
        "state": state,
        "stage": stage,
        "idle": not reasons,
        "not_ready": reasons,
        "progress_pct": _num(get("print_progress")),
        "remaining_min": _num(get("remaining_time")),
        "task": get("task_name"),
        "bed": {
            "now": _num(get("bed_temperature")),
            "target": _num(get("target_bed_temperature")),
            "last_plate_type": get("print_bed_type"),
        },
        "nozzle": {
            "now": _num(get("nozzle_temperature")),
            "target": _num(get("nozzle_target_temperature")),
            "size": _num(get("nozzle_size")),
            "type": get("nozzle_type"),
        },
        "chamber": _num(get("chamber_temperature")),
        "sd_card": get("sd_card_status"),
        "control_blocked": get("hybrid_mqtt_blocks_control") == "on",
        "ams": [ams[k] for k in sorted(ams)],
        "external_spool": external,
        "notes": notes,
        "_slots": slots,
        "_host": get("ip_address"),
        "_serial": get("serial_number"),
    }


def status(which: str | None = None) -> dict[str, Any]:
    cfg = config_mod.load()
    return parse_status(ha_backend.read_printers(cfg["ha_cli"]), which or cfg["printer"])


def public(st: dict[str, Any]) -> dict[str, Any]:
    """Status without the printer's address and serial number."""
    return {k: v for k, v in st.items() if not k.startswith("_")}


# ── does the file fit what is loaded? ────────────────────────────────────


def _rgb(colour: Any) -> tuple[int, int, int] | None:
    m = re.match(r"#?([0-9A-Fa-f]{6})", str(colour or ""))
    return tuple(bytes.fromhex(m.group(1))) if m else None  # type: ignore[return-value]


def colour_distance(a: Any, b: Any) -> float | None:
    x, y = _rgb(a), _rgb(b)
    if not x or not y:
        return None
    return round(sum((p - q) ** 2 for p, q in zip(x, y, strict=True)) ** 0.5, 1)


def match_slots(needs: list[dict[str, Any]], slots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Give each needed filament an AMS slot of the same type.

    Best pairs first: enough left, then the same Bambu filament, then the nearest colour.
    Two filaments share a slot only when the type has no other slot left.
    """

    def usable(need, s):
        return not s["empty"] and str(s["type"]).upper() == str(need["type"]).upper()

    def cost(need, s):
        short = s["remaining_g"] is not None and s["remaining_g"] < (need["grams"] or 0)
        dist = colour_distance(need["colour"], s["colour"])
        return (short, s["filament_id"] != need["filament_id"], 442.0 if dist is None else dist)

    pairs = sorted(
        (
            (*cost(n, s), i, j)
            for i, n in enumerate(needs)
            for j, s in enumerate(slots)
            if usable(n, s)
        )
    )
    chosen: dict[int, int] = {}
    for *_c, i, j in pairs:
        if i not in chosen and j not in chosen.values():
            chosen[i] = j
    for *_c, i, j in pairs:
        chosen.setdefault(i, j)
    return [
        {**need, "slot_match": slots[chosen[i]] if i in chosen else None}
        for i, need in enumerate(needs)
    ]


def check(
    path: str, plate: int | None = None, st: dict[str, Any] | None = None, allow_short: bool = False
) -> dict[str, Any]:
    """Compare a sliced plate with the printer. ``problems`` empty means it can be printed."""
    st = st or status()
    s = gcode_mod.summary(path, plate)
    needs = [
        {k: f[k] for k in ("slot", "type", "filament_id", "colour", "grams")}
        for f in s["filaments"]
    ]
    problems: list[dict[str, str]] = []
    warnings: list[str] = list(st["notes"])

    def problem(code: str, message: str) -> None:
        problems.append({"code": code, "message": message})

    if not needs:
        problem("NO_FILAMENT", "the G-code does not say which filaments it uses")
    want_model = MODELS.get(str(st["model"]).upper().replace(" ", "").replace("-", ""))
    if want_model and s["printer_model"] and s["printer_model"] != want_model:
        problem(
            "PRINTER_MODEL", f"sliced for {s['printer_model']}, but the printer is a {want_model}"
        )
    elif not want_model:
        warnings.append(f"printer model {st['model']!r} is not known here, so it was not compared")
    nozzles = gcode_mod.split_list(s["nozzle_diameter"] or "")
    if len(nozzles) > 1:
        problem("MULTI_NOZZLE", "files for printers with several nozzles are not supported here")
    elif nozzles and st["nozzle"]["size"] and _num(nozzles[0]) != st["nozzle"]["size"]:
        problem(
            "NOZZLE_SIZE",
            f"sliced for a {nozzles[0]} mm nozzle, but {st['nozzle']['size']:g} mm is fitted",
        )

    loaded = ", ".join(f"slot {x['ams']}/{x['slot']} {x['type'] or 'empty'}" for x in st["_slots"])
    matched = match_slots(needs, st["_slots"])
    use: dict[int, float] = {}
    for m in matched:
        slot = m["slot_match"]
        label = f"filament {m['slot']} ({m['type']} {m['colour']})"
        if slot is None:
            problem(
                "TYPE_MISMATCH",
                f"{label}: no AMS slot holds {m['type']}; loaded: {loaded or 'none'}",
            )
            continue
        where = f"AMS {slot['ams']} slot {slot['slot']} ({slot['name']}, {slot['colour_name'] or slot['colour']})"
        if slot["tray"] in use:
            warnings.append(
                f"{label} shares {where} with another filament and prints in its colour"
            )
        use[slot["tray"]] = use.get(slot["tray"], 0) + (m["grams"] or 0)
        m["colour_distance"] = colour_distance(m["colour"], slot["colour"])
        if m["colour_distance"] is None or m["colour_distance"] > COLOUR_FAR:
            warnings.append(f"{label} prints from {where}: the colour differs")
        if slot["filament_id"] and m["filament_id"] and slot["filament_id"] != m["filament_id"]:
            warnings.append(f"{label} was sliced for another {m['type']} than the one in {where}")
        if slot["remaining_g"] is not None:
            if slot["remaining_g"] < use[slot["tray"]]:
                text = f"{where} has about {slot['remaining_g']:g} g left; {use[slot['tray']]:.1f} g are needed"
                if allow_short:
                    warnings.append(text)
                else:
                    problem("NOT_ENOUGH", text)
        elif slot["remaining_pct"] is not None:
            warnings.append(
                f"{where}: {slot['remaining_pct']}% left of a spool of unknown size; "
                f"{use[slot['tray']]:.1f} g are needed"
            )
        else:
            warnings.append(
                f"{where}: how much is left is unknown; {use[slot['tray']]:.1f} g are needed"
            )

    by_slot = {m["slot"]: m["slot_match"]["tray"] for m in matched if m["slot_match"]}
    length = max([s["slot_count"] or 0, *(n["slot"] for n in needs)], default=0)
    mapping = ",".join(str(by_slot.get(i, -1)) for i in range(1, length + 1))
    return {
        "ok": not problems,
        "file": os.path.abspath(path),
        "plate": s["plate"],
        "time": s["time"],
        "weight_g": s["weight_g"],
        "bed": {"type": s["bed_type"], "commanded": s["commanded"]["bed"]},
        "filaments": [
            {
                **{k: v for k, v in m.items() if k != "slot_match"},
                "ams": m["slot_match"]
                and {
                    k: m["slot_match"][k]
                    for k in (
                        "ams",
                        "slot",
                        "tray",
                        "name",
                        "colour",
                        "remaining_pct",
                        "remaining_g",
                    )
                },
            }
            for m in matched
        ],
        "ams_mapping": None if any(m["slot_match"] is None for m in matched) else mapping,
        "problems": problems,
        "warnings": warnings,
        "printer": st["name"],
        "printer_idle": st["idle"],
        "not_ready": st["not_ready"],
    }


# ── upload / start ───────────────────────────────────────────────────────


def remote_path(path: str, name: str | None = None, remote_dir: str = "") -> str:
    name = name or os.path.basename(path)
    if not name.lower().endswith(".3mf"):
        raise ValueError("the file on the printer must be a .3mf")
    if not re.fullmatch(r"[A-Za-z0-9 ._()+-]+", name):
        raise ValueError(f"{name!r} has characters the printer may not accept; give a plain --name")
    folder = remote_dir.strip("/")
    if folder and not re.fullmatch(r"[A-Za-z0-9 ._/-]+", folder):
        raise ValueError(f"bad printer_remote_dir {remote_dir!r}")
    return f"{folder}/{name}" if folder else name


def preflight(
    path: str, plate: int | None, which: str | None, allow_short: bool, starting: bool
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Check the file and that the printer can take it now; raises PrinterRefused if not."""
    st = status(which)
    rep = check(path, plate, st, allow_short)
    problems = list(rep["problems"])
    if not st["idle"]:
        problems.append({"code": "NOT_IDLE", "message": "; ".join(st["not_ready"])})
    if st["sd_card"] not in (None, "normal"):
        problems.append({"code": "SD_CARD", "message": f"the printer's SD card is {st['sd_card']}"})
    if starting and st["control_blocked"]:
        problems.append(
            {
                "code": "CONTROL_BLOCKED",
                "message": "the printer's firmware blocks remote control in its current mode",
            }
        )
    rep = {**rep, "ok": not problems, "problems": problems}
    if problems:
        raise PrinterRefused("refused: " + "; ".join(p["message"] for p in problems), rep)
    return st, rep


def _ftps_target(
    st: dict[str, Any], cfg: dict[str, Any], host: str | None, code_file: str | None, verify: bool
) -> dict[str, Any] | None:
    """Connection details, or None when no access code is configured."""
    code = ftps.find_access_code(cfg, code_file)
    if code is None:
        return None
    address = host or cfg["printer_host"] or st["_host"]
    if not address:
        raise RuntimeError("no printer address; set `config set printer_host ADDRESS` or --host")
    ca = cfg["printer_ca_file"]
    if verify and not ca:
        exe = backend.resolve_exe(None, None, cfg)["path"]
        ca = os.path.join(os.path.dirname(exe), "resources", "cert", "printer.cer")
    name, _, port = str(address).partition(":")
    return {
        "host": name,
        "port": int(port or ftps.PORT),
        "code": code,
        "ctx": ftps.tls_context(os.path.expanduser(ca) if ca else None, verify),
        "serial": st["_serial"],
    }


def upload(
    path: str,
    plate: int | None = None,
    name: str | None = None,
    which: str | None = None,
    host: str | None = None,
    access_code_file: str | None = None,
    verify_tls: bool = True,
    allow_short: bool = False,
) -> dict[str, Any]:
    cfg = config_mod.load()
    remote = remote_path(path, name, cfg["printer_remote_dir"])
    st, rep = preflight(path, plate, which, allow_short, starting=False)
    target = _ftps_target(st, cfg, host, access_code_file, verify_tls)
    if target is None:
        raise RuntimeError(ftps.NO_CODE_HELP)
    sent = ftps.upload(path, remote, **target)
    return {
        "ok": True,
        "uploaded": sent,
        "access_code_from": target["code"].source,
        "check": rep,
    }


def start(
    path: str,
    plate: int | None = None,
    name: str | None = None,
    which: str | None = None,
    host: str | None = None,
    access_code_file: str | None = None,
    verify_tls: bool = True,
    allow_short: bool = False,
    options: dict[str, bool] | None = None,
    wait: float = 60,
    poll: float = 5,
) -> dict[str, Any]:
    """Start a file that ``upload`` put on the printer. ``path`` is the same local file."""
    cfg = config_mod.load()
    remote = remote_path(path, name, cfg["printer_remote_dir"])
    st, rep = preflight(path, plate, which, allow_short, starting=True)
    warnings = []
    target = _ftps_target(st, cfg, host, access_code_file, verify_tls)
    if target is None:
        warnings.append(
            "no access code, so it was not checked that the printer holds this exact file"
        )
    else:
        size = ftps.remote_size(remote, **target)
        local = os.path.getsize(path)
        if size != local:
            found = "it is not there" if size is None else f"it has {size} bytes, not {local}"
            raise PrinterRefused(
                f"refused: {remote} on the printer is not this file ({found}); run `printer upload`",
                {**rep, "ok": False},
            )
    opts = {**START_OPTIONS, **(options or {})}
    ha_backend.print_project_file(
        cfg["ha_cli"], st["device_id"], remote, rep["plate"], rep["ams_mapping"], opts
    )
    state, until = st["state"], time.monotonic() + wait
    while wait > 0:
        state = status(which)["state"]
        if state in STARTED_STATES or time.monotonic() >= until:
            break
        time.sleep(poll)
    started = state in STARTED_STATES
    if not started:
        warnings.append(
            f"the command was sent, but the printer still reports {state!r}; look at the printer"
        )
    return {
        "ok": started or wait <= 0,
        "sent": True,
        "started": started if wait > 0 else None,
        "state": state,
        "remote": remote,
        "plate": rep["plate"],
        "ams_mapping": rep["ams_mapping"],
        "options": opts,
        "warnings": warnings,
        "check": rep,
    }
