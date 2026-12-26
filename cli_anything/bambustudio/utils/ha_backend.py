"""Talk to a Bambu printer through Home Assistant (the ``bambu_lab`` integration).

Every call goes through the ``cli-anything-homeassistant`` command, which owns the server
URL and token, so this harness never sees them. ``read_printers`` only renders a template;
``print_project_file`` is the one call that changes anything.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess  # nosec B404 - only runs argv lists, never a shell
from typing import Any

DEFAULT_CLI = "cli-anything-homeassistant"

# Reads every bambu_lab device. Only named tray attributes are taken: the rest include RFID
# ids and, on cameras, access tokens.
STATUS_TEMPLATE = """
{%- set devs = namespace(ids=[], out=[]) -%}
{%- for e in integration_entities('bambu_lab') -%}
{%- set d = device_id(e) -%}{%- if d and d not in devs.ids -%}{%- set devs.ids = devs.ids + [d] -%}{%- endif -%}
{%- endfor -%}
{%- for d in devs.ids -%}
{%- set ents = namespace(l=[]) -%}
{%- for e in device_entities(d) if e.split('.')[0] in ('sensor', 'binary_sensor') -%}
{%- set a = namespace(m={}) -%}
{%- if '_tray_' in e or 'external_spool' in e -%}
{%- for k in ('type', 'name', 'color', 'color_name', 'filament_id', 'remain', 'remain_enabled', 'remaining_weight_g', 'tray_weight', 'empty', 'active', 'slot') -%}
{%- set a.m = dict(a.m, **{k: state_attr(e, k)}) -%}
{%- endfor -%}{%- endif -%}
{%- set ents.l = ents.l + [{'id': e, 'state': states(e), 'attrs': a.m}] -%}
{%- endfor -%}
{%- set devs.out = devs.out + [{'id': d, 'name': device_attr(d, 'name_by_user') or device_attr(d, 'name'), 'model': device_attr(d, 'model'), 'via': device_attr(d, 'via_device_id'), 'entities': ents.l}] -%}
{%- endfor -%}
{{ devs.out | to_json }}
"""


class HomeAssistantError(RuntimeError):
    pass


def _command(ha_cli: str) -> list[str]:
    argv = shlex.split(ha_cli or DEFAULT_CLI)
    if not argv or not (shutil.which(argv[0]) or os.path.isfile(argv[0])):
        raise HomeAssistantError(
            f"{argv[0] if argv else ha_cli!r} not found. Printer commands go through Home "
            "Assistant: install cli-anything-homeassistant and save its connection, or point "
            "`config set ha_cli` at it"
        )
    return argv


def call(ha_cli: str, args: list[str], timeout: float = 60) -> Any:
    argv = [*_command(ha_cli), "--json", *args]
    try:
        out = subprocess.run(  # nosec B603 - argv list, no shell  # noqa: S603
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise HomeAssistantError(f"Home Assistant did not answer within {timeout:g}s") from exc
    except OSError as exc:
        raise HomeAssistantError(f"cannot run {argv[0]}: {exc}") from exc
    if out.returncode != 0:
        detail = (out.stderr or out.stdout).strip().splitlines()
        raise HomeAssistantError(
            "Home Assistant call failed: " + (detail[-1][:300] if detail else "no message")
        )
    try:
        return json.loads(out.stdout) if out.stdout.strip() else None
    except json.JSONDecodeError as exc:
        raise HomeAssistantError(f"Home Assistant CLI did not return JSON: {exc}") from exc


def read_printers(ha_cli: str = "") -> list[dict[str, Any]]:
    """Every ``bambu_lab`` device with its sensor states. Read-only."""
    res = call(ha_cli, ["template", STATUS_TEMPLATE])
    data = res.get("rendered", res) if isinstance(res, dict) else res
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except json.JSONDecodeError as exc:
            raise HomeAssistantError("unexpected answer to the printer status template") from exc
    if not isinstance(data, list):
        raise HomeAssistantError("unexpected answer to the printer status template")
    return data


def print_project_file(
    ha_cli: str,
    device_id: str,
    filepath: str,
    plate: int,
    ams_mapping: str,
    options: dict[str, bool],
) -> Any:
    """Start a print of a file that is already on the printer. THIS STARTS THE PRINTER."""
    args = ["service", "call", "bambu_lab", "print_project_file"]
    args += ["--raw", f"device_id={device_id}", "--raw", f"filepath={filepath}"]
    args += ["-D", f"plate={plate}", "-D", "use_ams=true", "--raw", f"ams_mapping={ams_mapping}"]
    for key, on in options.items():
        args += ["-D", f"{key}={'true' if on else 'false'}"]
    return call(ha_cli, args)
