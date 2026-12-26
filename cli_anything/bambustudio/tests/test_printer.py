"""Printer commands against a fake Home Assistant CLI and a fake FTPS server. No real printer."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

import pytest
from click.testing import CliRunner

from cli_anything.bambustudio import bambustudio_cli as cli_mod
from cli_anything.bambustudio.core import config as config_mod
from cli_anything.bambustudio.core import printer as pr
from cli_anything.bambustudio.tests import fakes
from cli_anything.bambustudio.tests.fakes import CODE, devices, tray
from cli_anything.bambustudio.tests.test_filaments import sliced
from cli_anything.bambustudio.utils import ftps, ha_backend


def st(trays=None, **states):
    return pr.parse_status(devices(trays, **states))


class TestStatus:
    def test_parse(self):
        s = st([tray(1), tray(2, remain=-1), tray(4, empty=True)])
        assert s["idle"] and s["state"] == "finish"
        assert s["bed"]["now"] == 25 and s["bed"]["target"] == 0
        slots = s["ams"][0]["slots"]
        assert [x["tray"] for x in slots] == [0, 1, 3]
        assert slots[0]["remaining_pct"] == 80 and slots[0]["remaining_g"] == 800
        assert slots[1]["remaining_pct"] is None and slots[2]["empty"]

    @pytest.mark.parametrize("states,reason", [
        ({"print_status": "running"}, "busy \\(running\\)"),
        ({"print_status": "pause"}, "busy \\(pause\\)"),
        ({"current_stage": "auto_bed_leveling"}, "busy \\(auto_bed"),
        ({"print_status": "unavailable"}, "unknown"),
        ({"online": "off"}, "offline"),
    ])  # fmt: skip
    def test_not_idle(self, states, reason):
        s = st(**states)
        assert not s["idle"]
        assert pytest.importorskip("re").search(reason, s["not_ready"][0])

    def test_choose_printer(self):
        two = devices() + [{**d, "id": d["id"] + "2", "name": "Two"} for d in devices()[:1]]
        with pytest.raises(RuntimeError, match="several printers"):
            pr.parse_status(two)
        assert pr.parse_status(two, "two")["name"] == "Two"
        with pytest.raises(RuntimeError, match="no printer 'x'"):
            pr.parse_status(two, "x")
        with pytest.raises(RuntimeError, match="no Bambu Lab printer"):
            pr.parse_status([])

    def test_public_hides_address_and_serial(self):
        text = json.dumps(pr.public(st(ip_address="192.0.2.7")))
        assert "192.0.2.7" not in text and fakes.SERIAL not in text

    def test_template_never_asks_for_ids_or_tokens(self):
        for word in ("tag_uid", "tray_uuid", "access_token", "camera"):
            assert word not in ha_backend.STATUS_TEMPLATE


class TestCheck:
    def test_mapping_like_the_service_wants(self, tmp_path):
        trays = [tray(1, "PETG"), tray(2, "PETG"), tray(3, colour="#161616FF"), tray(4)]
        rep = pr.check(sliced(tmp_path), None, st(trays))
        assert rep["ok"], rep["problems"]
        assert rep["ams_mapping"] == "3,-1,2"  # white -> slot 4, unused, black -> slot 3
        assert rep["warnings"] == []

    def codes(self, tmp_path, trays=None, slice_kw=None, **states):
        rep = pr.check(sliced(tmp_path, **(slice_kw or {})), None, st(trays, **states))
        return [p["code"] for p in rep["problems"]], rep

    def test_type_mismatch(self, tmp_path):
        codes, rep = self.codes(tmp_path, [tray(1, "PETG"), tray(2, "PETG")])
        assert codes == ["TYPE_MISMATCH"] * 2 and rep["ams_mapping"] is None and not rep["ok"]

    def test_not_enough(self, tmp_path):
        few = [tray(1, remain=4), tray(2, colour="#161616FF")]
        codes, rep = self.codes(tmp_path, few)
        assert codes == ["NOT_ENOUGH"] and "50.0 g are needed" in rep["problems"][0]["message"]
        assert pr.check(sliced(tmp_path), None, st(few), allow_short=True)["ok"]

    def test_prefers_a_spool_with_enough(self, tmp_path):
        trays = [tray(1, remain=1), tray(2, colour="#EEEEEEFF"), tray(3, colour="#161616FF")]
        codes, rep = self.codes(tmp_path, trays)
        assert codes == [] and rep["ams_mapping"] == "1,-1,2"

    def test_shared_slot_counts_both(self, tmp_path):
        codes, rep = self.codes(tmp_path, [tray(1, remain=5.4, weight="1000")])
        assert codes == ["NOT_ENOUGH"]  # 50 + 5 g from 54 g
        assert rep["ams_mapping"] == "0,-1,0" and any("shares" in w for w in rep["warnings"])

    def test_unknown_amounts_warn(self, tmp_path):
        trays = [tray(1, weight="0"), tray(2, colour="#161616FF", remain=-1, fid="GFX")]
        codes, rep = self.codes(tmp_path, trays)
        text = " ".join(rep["warnings"])
        assert codes == [] and "unknown size" in text and "is unknown" in text
        assert "sliced for another PLA" in text

    def test_wrong_printer_or_nozzle(self, tmp_path):
        assert self.codes(tmp_path, nozzle_size="0.6")[0] == ["NOZZLE_SIZE"]
        d = devices()
        d[0]["model"] = "P1S"
        rep = pr.check(sliced(tmp_path), None, pr.parse_status(d))
        assert [p["code"] for p in rep["problems"]] == ["PRINTER_MODEL"]


class TestAccessCode:
    def test_sources(self, tmp_path, monkeypatch):
        assert ftps.find_access_code({}) is None
        f = tmp_path / "code"
        f.write_text(CODE + "\n")
        f.chmod(0o600)
        cmd = f"{sys.executable} -c 'print(\"from-command\")'"
        cfg = {"printer_access_code_command": cmd}
        assert ftps.find_access_code(cfg).reveal() == "from-command"
        cfg["printer_access_code_file"] = str(f)
        assert ftps.find_access_code(cfg).reveal() == CODE
        monkeypatch.setenv("BAMBU_ACCESS_CODE", "from-env")
        assert ftps.find_access_code(cfg).reveal() == "from-env"
        code = ftps.find_access_code(cfg, str(f))
        assert code.reveal() == CODE and CODE not in f"{code} {code!r}"

    def test_file_must_be_private(self, tmp_path):
        f = tmp_path / "code"
        f.write_text(CODE)
        f.chmod(0o644)
        with pytest.raises(ftps.PrinterFTPError, match="chmod 600") as e:
            ftps.find_access_code({}, str(f))
        assert CODE not in str(e.value)

    @pytest.mark.parametrize("script,match", [
        (f"print('{CODE}'); raise SystemExit(3)", "exit code 3"),
        (f"print('{CODE}'); print('x')", "exactly one line"),
        ("", "exactly one line"),
    ])  # fmt: skip
    def test_command_errors_never_show_output(self, tmp_path, script, match):
        s = tmp_path / "c.py"
        s.write_text(script)
        with pytest.raises(ftps.PrinterFTPError, match=match) as e:
            ftps.find_access_code({"printer_access_code_command": f"{sys.executable} {s}"})
        assert CODE not in str(e.value) and e.value.__cause__ is None

    def test_config_rejects_a_literal_code(self):
        with pytest.raises(ValueError, match="store the access code itself"):
            config_mod.set_value("printer_access_code_command", f"echo {CODE}")
        config_mod.set_value("printer_access_code_command", "read-secret printer")


@pytest.fixture(scope="module")
def certs(tmp_path_factory):
    return fakes.make_certs(tmp_path_factory.mktemp("certs"))


@pytest.fixture
def server(certs):
    s = fakes.FakeFTPS(certs)
    yield s
    s.close()


HA_CLI = """
import json, sys
state, log = {state!r}, {log!r}
args = sys.argv[1:]
open(log, "a").write(json.dumps(args) + "\\n")
devs = json.load(open(state))
if args[1] == "template":
    print(json.dumps({{"rendered": json.dumps(devs)}}))
elif args[1:5] == ["service", "call", "bambu_lab", "print_project_file"]:
    if {starts}:
        for e in devs[0]["entities"]:
            if e["id"].endswith("print_status"):
                e["state"] = "prepare"
        json.dump(devs, open(state, "w"))
    print("[]")
else:
    sys.exit("unexpected " + repr(args))
"""


@pytest.fixture
def world(tmp_path, server, certs, monkeypatch):
    """A fake HA command, the fake FTPS server and a private code file, all in the config."""

    class World:
        path = sliced(tmp_path)
        ftp = server
        log = tmp_path / "ha.log"
        code_file = tmp_path / "code"

        def ha(self, devs=None, starts=True):
            state, script = tmp_path / "ha.json", tmp_path / "ha.py"
            state.write_text(json.dumps(devs or devices(host=server.address)))
            script.write_text(HA_CLI.format(state=str(state), log=str(self.log), starts=starts))
            config_mod.set_value("ha_cli", f"{sys.executable} {script}")

        def service_calls(self):
            lines = self.log.read_text().splitlines() if self.log.exists() else []
            return [a for a in map(json.loads, lines) if a[1] == "service"]

        def run(self, *args):
            r = CliRunner().invoke(cli_mod.cli, ["--json", "printer", *args], standalone_mode=False)
            code = getattr(
                r.exception, "exit_code", 0 if r.exception is None else repr(r.exception)
            )
            assert CODE not in r.output and CODE not in str(r.exception)
            return code, json.loads(r.stdout) if r.stdout else None

    w = World()
    w.code_file.write_text(CODE + "\n")
    w.code_file.chmod(0o600)
    w.ha()
    config_mod.set_value("printer_access_code_file", str(w.code_file))
    config_mod.set_value("printer_ca_file", certs["ca"])
    return w


class TestUploadStart:
    def test_status_and_check_only_read(self, world):
        code, s = world.run("status")
        assert code == 0 and s["ams"][0]["slots"][0]["type"] == "PLA"
        code, rep = world.run("check", world.path)
        assert code == 0 and rep["ams_mapping"] == "0,-1,1"
        assert world.service_calls() == [] and world.ftp.commands == []

    @pytest.mark.parametrize("action", ["upload", "start"])
    def test_needs_confirm(self, world, action):
        code, d = world.run(action, world.path)
        assert code == 2 and "needs --confirm" in d["error"]
        assert d["check"]["ams_mapping"] == "0,-1,1"
        assert world.service_calls() == [] and world.ftp.commands == []

    @pytest.mark.parametrize("action", ["upload", "start"])
    @pytest.mark.parametrize("why,code_name", [
        ({"print_status": "running"}, "NOT_IDLE"),
        ({"trays": [tray(1, "PETG")]}, "TYPE_MISMATCH"),
        ({"sd_card_status": "missing"}, "SD_CARD"),
    ])  # fmt: skip
    def test_refuses(self, world, action, why, code_name):
        why = dict(why)
        world.ha(devices(why.pop("trays", None), host=world.ftp.address, **why))
        code, d = world.run(action, world.path, "--confirm")
        assert code == 6 and code_name in [p["code"] for p in d["problems"]]
        assert world.service_calls() == [] and world.ftp.commands == []

    def test_upload(self, world):
        code, d = world.run("upload", world.path, "--confirm")
        assert code == 0, d
        with open(world.path, "rb") as fh:
            assert world.ftp.files == {"s.gcode.3mf": fh.read()}
        assert d["uploaded"]["size_verified"] and d["uploaded"]["tls_verified"]
        assert not d["uploaded"]["replaced"] and world.ftp.reused == [True]
        assert "USER bblp" in world.ftp.commands and "PROT P" in world.ftp.commands
        assert world.service_calls() == []  # an upload never starts anything
        config_mod.set_value("printer_remote_dir", "/cache/")
        world.run("upload", world.path, "--confirm", "--name", "b.3mf")
        assert "cache/b.3mf" in world.ftp.files

    def test_start_after_upload(self, world):
        world.run("upload", world.path, "--confirm")
        code, d = world.run("start", world.path, "--confirm", "--no-flow-cali", "--wait", "5")
        assert code == 0 and d["started"] and d["state"] == "prepare"
        (call,) = world.service_calls()
        for item in ("device_id=dev-p1", "filepath=s.gcode.3mf", "plate=1", "use_ams=true",
                     "ams_mapping=0,-1,1", "flow_cali=false", "bed_leveling=true"):  # fmt: skip
            assert item in call

    def test_start_refuses_another_file(self, world):
        code, d = world.run("start", world.path, "--confirm")
        assert code == 6 and "it is not there" in d["error"]
        world.ftp.files["s.gcode.3mf"] = b"something else"
        code, d = world.run("start", world.path, "--confirm")
        assert code == 6 and "has 14 bytes" in d["error"] and world.service_calls() == []

    def test_start_says_when_nothing_happens(self, world):
        world.ha(starts=False)
        config_mod.set_value("printer_access_code_file", "")
        code, d = world.run("start", world.path, "--confirm", "--wait", "0.1")
        assert code == 6 and d["sent"] and not d["started"]
        assert any("not checked" in w for w in d["warnings"])

    def test_no_code(self, world):
        config_mod.set_value("printer_access_code_file", "")
        code, d = world.run("upload", world.path, "--confirm")
        assert code == 1 and "BAMBU_ACCESS_CODE" in d["error"]

    def test_wrong_code_is_not_shown(self, world, monkeypatch):
        monkeypatch.setenv("BAMBU_ACCESS_CODE", "wrong-code-9")
        code, d = world.run("upload", world.path, "--confirm")
        assert code == 1 and "wrong access code" in d["error"]
        assert "wrong-code-9" not in json.dumps(d)

    def test_untrusted_server_gets_no_code(self, world, tmp_path):
        config_mod.set_value("printer_ca_file", fakes.make_certs(tmp_path / "other")["ca"])
        code, d = world.run("upload", world.path, "--confirm")
        assert code == 1 and "could not be verified" in d["error"]
        assert world.ftp.commands == []
        code, d = world.run("upload", world.path, "--confirm", "--no-verify-tls")
        assert code == 0 and d["uploaded"]["tls_verified"] is False

    def test_other_printers_certificate(self, world):
        world.ha(devices(host=world.ftp.address, serial_number="OTHER"))
        code, d = world.run("upload", world.path, "--confirm")
        assert code == 1 and "different printer" in d["error"] and world.ftp.commands == []

    def test_incomplete_upload(self, world):
        world.ftp.truncate = True
        code, d = world.run("upload", world.path, "--confirm")
        assert code == 1 and "incomplete" in d["error"]

    def test_bad_names(self):
        assert pr.remote_path("/x/a b.3mf", None, "cache") == "cache/a b.3mf"
        for name in ("x.gcode", "a\r\nDELE b.3mf", "../x.3mf"):
            with pytest.raises(ValueError):
                pr.remote_path("p.3mf", name)

    def test_code_is_not_stored(self, world):
        world.run("upload", world.path, "--confirm")
        assert CODE not in config_mod.config_path().read_text()
        assert CODE not in world.log.read_text()


class TestHomeAssistantBackend:
    def test_missing_cli(self):
        with pytest.raises(ha_backend.HomeAssistantError, match="not found"):
            ha_backend.read_printers("no-such-command-here")

    def test_error_and_garbage(self, tmp_path):
        s = tmp_path / "x.py"
        s.write_text("import sys; sys.exit('Error: 401')")
        with pytest.raises(ha_backend.HomeAssistantError, match="401"):
            ha_backend.read_printers(f"{sys.executable} {s}")
        s.write_text('print(\'{"rendered": "nope"}\')')
        with pytest.raises(ha_backend.HomeAssistantError, match="unexpected answer"):
            ha_backend.read_printers(f"{sys.executable} {s}")


@pytest.mark.skipif(
    not shutil.which("cli-anything-homeassistant"), reason="cli-anything-homeassistant missing"
)
class TestRealHomeAssistantCli:
    """The installed HA command and our installed command, both as real processes. Only the
    servers are fake, so argument names and quoting are checked against the real HA CLI."""

    def test_upload_then_start(self, tmp_path, server, certs, monkeypatch):
        ha = fakes.FakeHA(devices(host=server.address))
        monkeypatch.setenv("HASS_URL", ha.url)
        monkeypatch.setenv("BAMBU_ACCESS_CODE", CODE)
        config_mod.set_value("printer_ca_file", certs["ca"])
        path = sliced(tmp_path)

        def run(*args):
            r = subprocess.run(
                [sys.executable, "-m", "cli_anything.bambustudio", "--json", "printer", *args],
                capture_output=True, text=True, timeout=60, check=False,
            )  # fmt: skip
            assert CODE not in r.stdout + r.stderr
            assert r.returncode == 0, r.stderr
            return json.loads(r.stdout)

        try:
            assert run("status")["idle"]
            assert "integration_entities('bambu_lab')" in ha.templates[0]
            assert run("upload", path, "--confirm")["uploaded"]["size_verified"]
            assert ha.calls == []
            assert run("start", path, "--confirm")["started"]
        finally:
            ha.close()
        ((url, body),) = ha.calls
        assert url.endswith("/api/services/bambu_lab/print_project_file")
        assert body == {
            "device_id": "dev-p1", "filepath": "s.gcode.3mf", "plate": 1, "use_ams": True,
            "ams_mapping": "0,-1,1", "bed_leveling": True, "flow_cali": True,
            "vibration_cali": True, "layer_inspect": True, "timelapse": False,
        }  # fmt: skip


def test_tests_cannot_reach_a_real_home_assistant():
    assert os.environ["HASS_URL"].startswith("http://127.0.0.1")
