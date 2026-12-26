"""Stand-ins for the printer side: an implicit-TLS FTP server and a Home Assistant server."""

from __future__ import annotations

import contextlib
import json
import socket
import ssl
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SERIAL = "FAKE0000SERIAL"
CODE = "fake-code-1234"


def make_certs(folder: Path, name: str = SERIAL) -> dict[str, str]:
    """A throwaway CA and a server certificate for ``name``, made with the openssl command."""
    folder.mkdir(parents=True, exist_ok=True)
    ca, cakey = folder / "ca.pem", folder / "ca.key"
    key, csr, crt = folder / "s.key", folder / "s.csr", folder / "s.pem"

    def run(*args):
        subprocess.run(["openssl", *map(str, args)], check=True, capture_output=True)

    run("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", cakey, "-out", ca,
        "-days", "2", "-subj", "/CN=Fake Printer CA")  # fmt: skip
    run("req", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", csr, "-subj", f"/CN={name}")
    run("x509", "-req", "-in", csr, "-CA", ca, "-CAkey", cakey, "-CAcreateserial",
        "-out", crt, "-days", "2")  # fmt: skip
    return {"ca": str(ca), "cert": str(crt), "key": str(key)}


class FakeFTPS:
    """Implicit FTPS with just the commands the harness uses. Requires TLS session reuse."""

    def __init__(self, certs: dict[str, str], code: str = CODE, truncate: bool = False):
        self.files: dict[str, bytes] = {}
        self.commands: list[str] = []
        self.code, self.truncate = code, truncate
        self.reused: list[bool] = []
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(certs["cert"], certs["key"])
        # Reuse across connections by ticket is TLS 1.2 behaviour, as on the printers.
        self.ctx.maximum_version = ssl.TLSVersion.TLSv1_2
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.address = f"127.0.0.1:{self.sock.getsockname()[1]}"
        threading.Thread(target=self._serve, daemon=True).start()

    def close(self):
        self.sock.close()

    def _serve(self):
        while True:
            try:
                raw, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._client, args=(raw,), daemon=True).start()

    def _client(self, raw):
        with contextlib.suppress(OSError, ssl.SSLError), self.ctx.wrap_socket(raw, True) as s:
            f = s.makefile("r", encoding="utf-8", newline="\r\n")

            def say(text):
                s.sendall((text + "\r\n").encode())

            say("220 ready")
            data, ok = None, False
            for line in f:
                cmd, _, arg = line.strip().partition(" ")
                cmd = cmd.upper()
                self.commands.append(cmd if cmd == "PASS" else f"{cmd} {arg}".strip())
                if cmd == "USER":
                    say("331 password?")
                elif cmd == "PASS":
                    ok = arg == self.code
                    say("230 in" if ok else f"530 wrong password {arg}")  # echoes it on purpose
                elif not ok:
                    say("530 log in first")
                elif cmd == "PASV":
                    data = socket.create_server(("127.0.0.1", 0))
                    port = data.getsockname()[1]
                    say(f"227 Passive (127,0,0,1,{port >> 8},{port & 255})")
                elif cmd == "SIZE":
                    say(f"213 {len(self.files[arg])}" if arg in self.files else "550 no such file")
                elif cmd == "STOR":
                    say("150 go")
                    conn, _ = data.accept()
                    body = b""
                    with self.ctx.wrap_socket(conn, True) as d:
                        self.reused.append(d.session_reused)
                        while chunk := d.recv(65536):
                            body += chunk
                    self.files[arg] = body[: len(body) // 2] if self.truncate else body
                    say("226 stored")
                elif cmd == "QUIT":
                    say("221 bye")
                    return
                else:
                    say("200 ok")


def tray(n, ftype="PLA", colour="#FFFFFFFF", remain=80, weight="1000", fid="GFA01", **extra):
    attrs = {
        "type": ftype, "name": f"Bambu {ftype}", "color": colour, "color_name": None,
        "filament_id": fid, "remain": remain, "remain_enabled": True,
        "remaining_weight_g": None, "tray_weight": weight, "empty": False, "active": False,
        "slot": n, **extra,
    }  # fmt: skip
    return {"id": f"sensor.p1_ams_1_tray_{n}", "state": f"Bambu {ftype}", "attrs": attrs}


def devices(trays=None, host="", **states):
    """What the status template returns for one X1C with one AMS."""
    main = {
        "print_status": "finish", "current_stage": "idle", "nozzle_size": "0.4",
        "nozzle_type": "hardened_steel", "bed_temperature": "25", "target_bed_temperature": "0",
        "nozzle_temperature": "28", "nozzle_target_temperature": "0", "print_progress": "100",
        "sd_card_status": "normal", "task_name": "old.gcode.3mf", "ip_address": host,
        "serial_number": SERIAL, **{k: v for k, v in states.items() if k not in _BINARY},
    }  # fmt: skip
    binary = {"online": "on", "print_error": "off", "hms_errors": "off", **{
        k: v for k, v in states.items() if k in _BINARY
    }}  # fmt: skip
    ents = [{"id": f"sensor.p1_{k}", "state": v, "attrs": {}} for k, v in main.items()]
    ents += [{"id": f"binary_sensor.p1_{k}", "state": v, "attrs": {}} for k, v in binary.items()]
    trays = trays if trays is not None else [tray(1), tray(2, colour="#161616FF")]
    return [
        {"id": "dev-p1", "name": "Printer One", "model": "X1C", "via": None, "entities": ents},
        {
            "id": "dev-ams", "name": "P1 AMS 1", "model": "AMS", "via": "dev-p1",
            "entities": [{"id": "sensor.p1_ams_1_humidity_index", "state": "4", "attrs": {}}, *trays],
        },
    ]  # fmt: skip


_BINARY = ("online", "print_error", "hms_errors", "hybrid_mqtt_blocks_control")


class FakeHA:
    """Home Assistant's REST API as far as the printer commands need it.

    It answers the status template with canned data (it does not run Jinja) and switches the
    printer to ``running`` when print_project_file is called.
    """

    def __init__(self, devs, starts: bool = True):
        self.devices, self.calls, self.templates = devs, [], []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _reply(self, body, kind="application/json"):
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self._reply(b"[]")

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
                if self.path == "/api/template":
                    outer.templates.append(body["template"])
                    return self._reply(json.dumps(outer.devices).encode(), "text/plain")
                outer.calls.append((self.path, body))
                if starts:
                    for e in outer.devices[0]["entities"]:
                        if e["id"].endswith("print_status"):
                            e["state"] = "running"
                self._reply(b"[]")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


GCODE = """; HEADER_BLOCK_START
; BambuStudio 02.09.02.62
; model printing time: 1h 0m 0s; total estimated time: 1h 5m 0s
; total layer number: 100
; filament: 1,3
; HEADER_BLOCK_END

; CONFIG_BLOCK_START
; bottom_shell_layers = 3
; brim_type = no_brim
; curr_bed_type = Textured PEI Plate
; enable_prime_tower = 1
; enable_support = 0
; filament_colour = #FFFFFF;#FF0000;#161616
; filament_extruder_variant = "Direct Drive Standard";"Direct Drive Standard";"Direct Drive Standard"
; filament_ids = GFA01;GFA01;GFA01
; filament_self_index = 1,2,3
; filament_settings_id = "Bambu PLA Matte @BBL X1C";"x";"Bambu PLA Matte @BBL X1C"
; filament_type = PLA;PLA;PLA
; layer_height = 0.2
; nozzle_diameter = 0.4
; nozzle_temperature = 220,220,215
; nozzle_temperature_initial_layer = 220,220,220
; print_sequence = by layer
; print_settings_id = 0.20mm Standard @BBL X1C
; printer_model = Bambu Lab X1 Carbon
; sparse_infill_density = 15%
; sparse_infill_pattern = gyroid
; support_type = tree(auto)
; textured_plate_temp = 45,55,45
; textured_plate_temp_initial_layer = 45,55,45
; top_shell_layers = 4
; wall_loops = 3
; CONFIG_BLOCK_END
M140 S45 ;bed
M190 S45
M104 S220
M109 S215
M140 S0
"""


def slice_info(filaments=((1, "PLA", "#FFFFFF", 50.0), (3, "PLA", "#161616", 5.0)), plates=(1,)):
    fil = "".join(
        f'<filament id="{i}" tray_info_idx="GFA01" type="{t}" color="{c}" used_m="1" used_g="{g}"/>'
        for i, t, c, g in filaments
    )
    return (
        '<?xml version="1.0"?><config><header>'
        '<header_item key="X-BBL-Client-Version" value="02.09.02.62"/></header>'
        + "".join(
            f'<plate><metadata key="index" value="{p}"/><metadata key="prediction" value="3900"/>'
            f'<metadata key="weight" value="55"/>{fil}</plate>'
            for p in plates
        )
        + "</config>"
    )
