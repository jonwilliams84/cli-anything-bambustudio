"""E2E tests against the REAL Bambu Studio.

Required on the WSL host: Bambu Studio 02.09.x installed and the 02.07.01.62
portable build discoverable (``/mnt/c/Users/*/bambu*/bambu-studio.exe``, or set
``BAMBUSTUDIO_SEARCH_DIRS``). There is no graceful degradation: a missing exe
FAILS these tests. CI deselects them with ``-m "not integration"``.
"""

from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import sys
import time
import zipfile

import pytest

from cli_anything.bambustudio.core import doctor as doctor_mod
from cli_anything.bambustudio.core import fixture as fixture_mod
from cli_anything.bambustudio.core import gcode as gcode_mod
from cli_anything.bambustudio.core import inspect as inspect_mod
from cli_anything.bambustudio.core import presets as presets_mod
from cli_anything.bambustudio.core import preview as preview_mod
from cli_anything.bambustudio.core import project as project_mod
from cli_anything.bambustudio.core import slicer
from cli_anything.bambustudio.core.retarget import retarget
from cli_anything.bambustudio.core.threemf import Project3MF
from cli_anything.bambustudio.tests.conftest import slices_running
from cli_anything.bambustudio.utils import bambustudio_backend as backend

pytestmark = pytest.mark.integration

PNG = b"\x89PNG\r\n\x1a\n"


def _exe(version: str) -> str:
    return backend.resolve_exe(None, version, {})["path"]


@pytest.fixture(scope="module")
def exe207() -> str:
    return _exe("02.07")


@pytest.fixture(scope="module")
def exe209() -> str:
    return _exe("02.09")


def _sha(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def _plate(rep, pid):
    return next(p for p in rep["plates"] if p["id"] == pid)


def _assert_sliced_3mf(path: str, plates=(1,)):
    assert os.path.isfile(path) and os.path.getsize(path) > 1000
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        assert "Metadata/slice_info.config" in names
        for n in plates:
            assert zf.read(f"Metadata/plate_{n}.png")[:8] == PNG
            assert len(zf.read(f"Metadata/plate_{n}.gcode")) > 1000
    print(f"\n  sliced 3MF: {path} ({os.path.getsize(path):,} bytes)")


class TestDiscovery:
    def test_both_versions_found(self, exe207, exe209):
        assert backend.exe_version(exe207).startswith("02.07")
        assert backend.exe_version(exe209).startswith("02.09")
        versions = {i["version"][:5] for i in backend.discover_installs() if i["version"]}
        assert {"02.07", "02.09"} <= versions


class TestKnownGood207:
    def test_cat_slices_in_four_colours(self, exe207, cat_3mf, tmp_path):
        rep = slicer.slice_project(cat_3mf, out_dir=str(tmp_path / "out"), exe=exe207)
        assert rep["return_code"] == 0 and rep["ok"], rep["verification"]
        p1 = _plate(rep, 1)
        assert [f["id"] for f in p1["filaments"]] == [1, 2, 3, 4]
        assert p1["filament_change_times"] == 9
        assert rep["datadir"] is None  # 02.07 has no --datadir
        _assert_sliced_3mf(rep["outputs"]["sliced_3mf"], plates=(1, 2))
        g = inspect_mod.gcode_summary(open(rep["outputs"]["gcode"][0], "rb").read())
        assert g["tools_used"] == [1, 2, 3, 4]
        print(f"\n  gcode: {rep['outputs']['gcode'][0]} tools={g['tools_used']}")


class TestRegression209:
    def test_cat_collapse_detected(self, exe209, cat_3mf, tmp_path):
        rep = slicer.slice_project(cat_3mf, out_dir=str(tmp_path / "out"), exe=exe209)
        assert rep["return_code"] == 0  # Bambu says "Success." ...
        assert rep["error_string"] == "Success."
        v = rep["verification"]
        assert v["collapsed"] and not rep["ok"]  # ... but the colours collapsed
        p1 = next(p for p in v["plates"] if p["plate"] == 1)
        assert p1["status"] == "COLLAPSED" and p1["missing"] == [2, 3, 4] and p1["used"] == [1]
        assert "wall_filament=1" in v["likely_cause"]
        assert rep["datadir"] and rep["datadir"].endswith("datadir")

    def test_fix_feature_filaments_restores_colours(self, exe209, cat_3mf, tmp_path):
        before = _sha(cat_3mf)
        rep = slicer.slice_project(
            cat_3mf, plate=1, out_dir=str(tmp_path / "out"), exe=exe209, fix_feature_filaments=True
        )
        assert rep["ok"], rep["verification"]
        p1 = _plate(rep, 1)
        assert [f["id"] for f in p1["filaments"]] == [1, 2, 3, 4]
        assert p1["filament_change_times"] == 9
        assert _sha(cat_3mf) == before  # only the staged copy was edited
        _assert_sliced_3mf(rep["outputs"]["sliced_3mf"])


class TestProgrammaticFixture:
    @pytest.mark.parametrize("version,gff,expected", [
        ("02.09", 0, [1, 2]), ("02.09", 1, [1]), ("02.07", 0, [1, 2]), ("02.07", 1, [1, 2]),
    ])  # fmt: skip
    def test_two_colour(self, tmp_path, version, gff, expected):
        src = fixture_mod.build_multicolour_3mf(
            str(tmp_path / "two.3mf"), (1, 2), global_feature_filament=gff
        )
        rep = slicer.slice_project(src, out_dir=str(tmp_path / "o"), exe=_exe(version))
        assert rep["return_code"] == 0
        assert [f["id"] for f in _plate(rep, 1)["filaments"]] == expected
        assert rep["verification"]["collapsed"] == (expected == [1])


class TestProbe:
    def test_probe_207_ok(self, exe207):
        r = doctor_mod.probe(exe207)
        assert r["verdict"] == "ok" and not r["regression"]

    def test_probe_209_regression(self, exe209):
        r = doctor_mod.probe(exe209)
        assert r["verdict"] == "global-feature-override" and r["regression"]
        assert r["cases"]["control"]["used_filaments"] == [1, 2]
        assert r["cases"]["trigger"]["used_filaments"] == [1]


class TestWorkflow:
    def test_recolour_fix_slice_thumbnails_verify(self, exe209, tmp_path):
        src = fixture_mod.build_multicolour_3mf(
            str(tmp_path / "w.3mf"), (1, 2, 3), global_feature_filament=1
        )
        p = Project3MF(src)
        project_mod.set_filament(p, 3, colour="#2050C0")
        project_mod.fix_feature_filaments(p)
        p.save()
        assert not [
            f for f in project_mod.info(Project3MF(src))["lint"] if f["severity"] == "error"
        ]
        rep = slicer.slice_project(src, out_dir=str(tmp_path / "out"), exe=exe209)
        assert rep["ok"]
        sliced = rep["outputs"]["sliced_3mf"]
        si = Project3MF(sliced).slice_info()
        colours = {f["id"]: f["color"] for f in si["plates"][0]["filaments"]}
        assert colours[3].upper().startswith("#2050C0")
        thumbs = inspect_mod.extract_thumbnails(
            sliced, str(tmp_path / "th"), kinds=("plate", "top")
        )
        for t in thumbs:
            assert open(t["path"], "rb").read(8) == PNG
            print(f"\n  thumbnail: {t['path']} ({t['bytes']:,} bytes)")
        assert inspect_mod.inspect_3mf(sliced)["verification"]["ok"]


def _bad_lists(path: str) -> str:
    """inherits_group one entry short: 02.09 answers with an "Out of Memory" window."""
    proj = Project3MF(fixture_mod.build_multicolour_3mf(path, (1, 2)))
    s = proj.project_settings()
    s["inherits_group"] = [""] * (len(s["filament_colour"]) + 1)
    proj.set_project_settings(s)
    proj.save()
    return path


class TestStoppedRuns:
    """The slicer window that used to hang a headless slice until its timeout."""

    def test_window_is_reported_and_only_this_run_stopped(self, exe209, tmp_path):
        src = _bad_lists(str(tmp_path / "bad.3mf"))
        with pytest.raises(slicer.SliceError, match="cannot slice this project.*inherits_group"):
            slicer.slice_project(src, exe=exe209)
        start = time.monotonic()
        with pytest.raises(slicer.SliceError, match="Out of Memory") as e:
            slicer.slice_project(src, exe=exe209, timeout=120, ignore_lint=True)
        took = time.monotonic() - start
        info = e.value.report["stopped"]
        assert info["kind"] == "dialog" and len(info["stopped_pids"]) == 1
        assert "inherits_group" in str(e.value) and took < 60
        assert slices_running(os.path.basename(e.value.report["run_dir"])) == []
        print(f"\n  stopped after {took:.1f}s: {info}")

    def test_killed_command_leaves_no_slicer_behind(self, exe209, tmp_path):
        src = _bad_lists(str(tmp_path / "killme.3mf"))
        p = subprocess.Popen(
            [*_resolve_cli("cli-anything-bambustudio"), "--exe", exe209, "slice", src,
             "--ignore-lint"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip
        try:
            until = time.monotonic() + 30
            while not slices_running("-killme"):
                assert p.poll() is None and time.monotonic() < until
        finally:
            p.send_signal(signal.SIGTERM)
        assert p.wait(timeout=60) != 0
        assert slices_running("-killme") == []


class TestRetargetReal:
    def test_retarget_slice_and_check_gcode(self, exe209, tmp_path):
        """Two PETG-like slots -> three slots of PLA Matte at bed 45, checked in the G-code."""
        src = fixture_mod.build_multicolour_3mf(str(tmp_path / "r.3mf"), (1, 2))
        library = presets_mod.PresetLibrary(presets_mod.profiles_dir(exe209))
        proj = Project3MF(src)
        n = len(proj.project_settings()["filament_colour"])
        rep = retarget(
            proj, library, preset="Bambu PLA Matte @BBL X1C",
            add=[("#112233", "Bambu PETG Basic @BBL X1C")], bed=45, overrides={"wall_loops": "4"},
        )  # fmt: skip
        proj.save()
        assert rep["lint"] == [] and len(rep["slots"]) == n + 1
        out = slicer.slice_project(src, out_dir=str(tmp_path / "out"), exe=exe209)
        assert out["ok"], out["verification"]
        s = gcode_mod.summary(out["outputs"]["sliced_3mf"])
        want = {"bed": "45", "type": "PLA", "walls": "4", "nozzle": "220"}
        checks = gcode_mod.check_expected(s, want)
        assert all(c["ok"] for c in checks), checks
        assert s["slot_count"] == n + 1
        print(f"\n  {s['time']} {s['weight_g']} g commanded {s['commanded']}")

    def test_incomplete_self_index_really_uses_slot_1(self, exe209, tmp_path):
        """The reason for the FILAMENT_INDEX_INCOMPLETE lint: slot 2 prints at slot 1's heat."""
        seen = {}
        for name in ("bad", "no-variants", "good"):
            proj = Project3MF(
                fixture_mod.build_multicolour_3mf(str(tmp_path / f"{name}.3mf"), (1, 2))
            )
            s = proj.project_settings()
            n = len(s["filament_colour"])
            s["filament_self_index"] = ["1"] if name == "bad" else [str(i + 1) for i in range(n)]
            if name != "no-variants":
                s["filament_extruder_variant"] = ["Direct Drive Standard"] * n
            s["nozzle_temperature"] = [str(211 + i) for i in range(n)]
            s["nozzle_temperature_initial_layer"] = list(s["nozzle_temperature"])
            proj.set_project_settings(s)
            proj.save()
            codes = {f["code"] for f in project_mod.info(proj)["lint"]}
            assert ("FILAMENT_INDEX_INCOMPLETE" in codes) is (name != "good")
            out = slicer.slice_project(proj.path, out_dir=str(tmp_path / name), exe=exe209)
            seen[name] = gcode_mod.summary(out["outputs"]["sliced_3mf"])["commanded"]["nozzle"]
        assert 212 not in seen["bad"] and 212 not in seen["no-variants"], seen
        assert {211, 212} <= set(seen["good"]), seen


class TestPreview:
    def test_capture_and_latest(self, exe207, tmp_path):
        src = fixture_mod.build_multicolour_3mf(str(tmp_path / "pv.3mf"), (1, 2))
        root = str(tmp_path / "previews")
        m = preview_mod.capture(src, "plates", root_dir=root, exe=exe207)
        assert m["protocol_version"] == "preview-bundle/v1" and m["status"] == "ok"
        assert m["artifacts"]
        for a in m["artifacts"]:
            with open(os.path.join(m["_bundle_dir"], a["path"]), "rb") as fh:
                assert fh.read(8) == PNG
        summary = json.load(open(m["_summary_path"]))
        assert summary["verification"]["ok"]
        assert preview_mod.latest(src, "plates", root)["_bundle_dir"] == m["_bundle_dir"]
        again = preview_mod.capture(src, "plates", root_dir=root, exe=exe207)
        assert again["cached"]
        print(f"\n  bundle: {m['_bundle_dir']}")


# ── subprocess tests against the installed command ────────────────────────


def _resolve_cli(name):
    """Resolve installed CLI command; falls back to python -m for dev.

    Set env CLI_ANYTHING_FORCE_INSTALLED=1 to require the installed command.
    """
    import shutil

    force = os.environ.get("CLI_ANYTHING_FORCE_INSTALLED", "").strip() == "1"
    path = shutil.which(name)
    if path:
        print(f"[_resolve_cli] Using installed command: {path}")
        return [path]
    if force:
        raise RuntimeError(f"{name} not found in PATH. Install with: pip install -e .")
    module = name.replace("cli-anything-", "cli_anything.") + "." + name.split("-")[-1] + "_cli"
    print(f"[_resolve_cli] Falling back to: {sys.executable} -m {module}")
    return [sys.executable, "-m", module]


class TestCLISubprocess:
    CLI_BASE = _resolve_cli("cli-anything-bambustudio")

    def _run(self, args, check=False):
        return subprocess.run(self.CLI_BASE + args, capture_output=True, text=True, check=check)

    def test_help(self):
        r = self._run(["--help"])
        assert r.returncode == 0 and "slice" in r.stdout

    def test_project_info_json(self, cat_3mf):
        r = self._run(["--json", "project", "info", cat_3mf])
        assert r.returncode == 0
        d = json.loads(r.stdout)
        assert d["plates"][0]["assigned_filaments"] == [1, 2, 3, 4]

    def test_exe_list_json(self):
        r = self._run(["--json", "exe", "list"])
        assert r.returncode == 0
        assert {i["version"][:5] for i in json.loads(r.stdout)} >= {"02.07", "02.09"}

    def test_slice_209_exits_3(self, cat_3mf, tmp_path):
        r = self._run(
            ["--json", "--bs-version", "02.09", "slice", cat_3mf, "-o", str(tmp_path / "o")]
        )
        assert r.returncode == 3, r.stderr
        d = json.loads(r.stdout)
        assert d["verification"]["collapsed"] and "COLOUR COLLAPSE" in r.stderr
        _assert_sliced_3mf(d["outputs"]["sliced_3mf"], plates=(1, 2))

    def test_slice_207_exits_0(self, cat_3mf, tmp_path):
        r = self._run(
            ["--bs-version", "02.07", "slice", cat_3mf, "--plate", "1", "-o", str(tmp_path / "o")]
        )
        assert r.returncode == 0, r.stdout + r.stderr
        assert "OK: colour assignment verified" in r.stdout

    def test_slice_209_with_fix_exits_0(self, cat_3mf, tmp_path):
        r = self._run(
            [
                "--json",
                "--bs-version",
                "02.09",
                "slice",
                cat_3mf,
                "--plate",
                "1",
                "--fix-feature-filaments",
                "-o",
                str(tmp_path / "o"),
            ]
        )
        assert r.returncode == 0, r.stderr
        assert json.loads(r.stdout)["verification"]["ok"]

    def test_doctor_probe_all(self):
        r = self._run(["--json", "doctor", "--probe", "--all-installs"])
        assert r.returncode == 5
        verdicts = {x["exe"]["version"][:5]: x["verdict"] for x in json.loads(r.stdout)}
        assert verdicts["02.07"] == "ok" and verdicts["02.09"] == "global-feature-override"

    def test_full_cli_workflow(self, tmp_path):
        src = str(tmp_path / "cli.3mf")
        assert (
            self._run(
                ["project", "make-test", src, "--filaments", "1,2", "--global-feature", "1"]
            ).returncode
            == 0
        )
        assert self._run(["project", "lint", src]).returncode == 5
        assert self._run(["project", "fix-feature-filaments", src]).returncode == 0
        assert self._run(["project", "lint", src]).returncode == 0
        out = str(tmp_path / "o")
        r = self._run(["--json", "slice", src, "-o", out])
        assert r.returncode == 0, r.stderr
        sliced = json.loads(r.stdout)["outputs"]["sliced_3mf"]
        r = self._run(["--json", "inspect", "thumbnails", sliced, "-o", str(tmp_path / "th")])
        assert r.returncode == 0 and json.loads(r.stdout)[0]["bytes"] > 100
        assert self._run(["verify", src, sliced]).returncode == 0
