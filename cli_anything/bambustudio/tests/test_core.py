"""Unit tests: synthetic 3MFs/XML/JSON, no Bambu Studio required."""

from __future__ import annotations

import hashlib
import json
import os
import struct
import zipfile

import pytest
from click.testing import CliRunner

from cli_anything.bambustudio import bambustudio_cli as cli_mod
from cli_anything.bambustudio.core import config as config_mod
from cli_anything.bambustudio.core import fixture as fixture_mod
from cli_anything.bambustudio.core import inspect as inspect_mod
from cli_anything.bambustudio.core import preview as preview_mod
from cli_anything.bambustudio.core import project as project_mod
from cli_anything.bambustudio.core import slicer
from cli_anything.bambustudio.core import verify as verify_mod
from cli_anything.bambustudio.core.session import Session
from cli_anything.bambustudio.core.threemf import (
    MODEL_SETTINGS,
    PROJECT_SETTINGS,
    Project3MF,
    ThreeMFError,
    parse_application,
    parse_model_settings,
    parse_slice_info,
)
from cli_anything.bambustudio.utils import bambustudio_backend as backend
from defusedxml import ElementTree as SafeET

# ── helpers ───────────────────────────────────────────────────────────────

MODEL_SETTINGS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<config>
  <object id="10">
    <metadata key="name" value="frame"/>
    <metadata key="extruder" value="1"/>
    <metadata face_count="99"/>
    <part id="1" subtype="normal_part">
      <metadata key="name" value="body"/>
      <metadata key="extruder" value="1"/>
    </part>
    <part id="2" subtype="normal_part">
      <metadata key="name" value="inlay"/>
      <metadata key="extruder" value="3"/>
    </part>
    <part id="3" subtype="normal_part">
      <metadata key="name" value="inherit"/>
      <metadata key="extruder" value="0"/>
    </part>
    <part id="4" subtype="modifier_part">
      <metadata key="name" value="mod-noext"/>
    </part>
    <part id="5" subtype="negative_part">
      <metadata key="name" value="hole"/>
      <metadata key="extruder" value="2"/>
    </part>
  </object>
  <object id="20">
    <metadata key="name" value="single"/>
    <metadata key="extruder" value="2"/>
    <part id="6" subtype="normal_part">
      <metadata key="name" value="only"/>
      <metadata key="extruder" value="4"/>
    </part>
  </object>
  <object id="30">
    <metadata key="name" value="toohigh"/>
    <metadata key="extruder" value="9"/>
    <part id="7" subtype="normal_part"><metadata key="extruder" value="0"/></part>
    <part id="8" subtype="normal_part"><metadata key="extruder" value="7"/></part>
  </object>
  <plate>
    <metadata key="plater_id" value="1"/>
    <metadata key="plater_name" value="first"/>
    <metadata key="locked" value="false"/>
    <model_instance><metadata key="object_id" value="10"/><metadata key="instance_id" value="0"/></model_instance>
  </plate>
  <plate>
    <metadata key="plater_id" value="2"/>
    <metadata key="plater_name" value=""/>
    <metadata key="locked" value="true"/>
    <model_instance><metadata key="object_id" value="20"/><metadata key="instance_id" value="0"/></model_instance>
    <model_instance><metadata key="object_id" value="30"/><metadata key="instance_id" value="0"/></model_instance>
  </plate>
</config>
"""

MODEL_XML = """<?xml version="1.0" encoding="UTF-8"?>
<model xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
 xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" unit="millimeter">
 <metadata name="Application">BambuStudio-01.10.01.50</metadata>
 <resources>
  <object id="10" type="model"><components>
   <component p:path="/3D/Objects/object_1.model" objectid="1"/>
   <component p:path="/3D/Objects/object_1.model" objectid="2"/>
  </components></object>
 </resources>
 <build><item objectid="10"/></build>
</model>
"""

SUB_MODEL_PAINTED = """<?xml version="1.0" encoding="UTF-8"?>
<model xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">
 <resources>
  <object id="1"><mesh><vertices/><triangles><triangle v1="0" v2="1" v3="2"/></triangles></mesh></object>
  <object id="2"><mesh><vertices/><triangles><triangle v1="0" v2="1" v3="2" paint_color="4"/></triangles></mesh></object>
 </resources>
</model>
"""

SLICE_INFO_XML = """<?xml version="1.0" encoding="UTF-8"?>
<config>
  <header><header_item key="X-BBL-Client-Version" value="02.09.02.62"/></header>
  <plate>
    <metadata key="index" value="1"/>
    <metadata key="prediction" value="3600"/>
    <metadata key="weight" value="12.50"/>
    <metadata key="support_used" value="false"/>
    <metadata key="filament_maps" value="1 1 1 1"/>
    <object identify_id="100" name="frame" skipped="false"/>
    <filament id="1" type="PLA" color="#E58F3A" used_m="1.0" used_g="10.0"/>
    <filament id="3" type="PLA" color="#FFFFFF" used_m="0.5" used_g="2.5"/>
    <warning msg="bed_temperature_too_high_than_filament" level="3" error_code="1000C001"/>
  </plate>
</config>
"""


def _settings(n=4, gff="0"):
    return {
        "filament_settings_id": [f"PLA {i}" for i in range(n)],
        "filament_colour": ["#000000"] * n,
        "filament_type": ["PLA"] * n,
        "printer_settings_id": "Bambu Lab X1 Carbon 0.4 nozzle",
        "print_settings_id": "0.20mm Standard @BBL X1C",
        "enable_prime_tower": "0",
        "wall_filament": gff,
        "sparse_infill_filament": gff,
        "solid_infill_filament": gff,
        "nozzle_diameter": ["0.4"],
        "layer_height": "0.2",
    }


def make_3mf(path, settings=None, model_settings=MODEL_SETTINGS_XML, extra=None, model=MODEL_XML):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("3D/3dmodel.model", model)
        zf.writestr("3D/Objects/object_1.model", SUB_MODEL_PAINTED)
        if model_settings is not None:
            zf.writestr(MODEL_SETTINGS, model_settings)
        zf.writestr(PROJECT_SETTINGS, json.dumps(settings or _settings(), indent=4))
        for k, v in (extra or {}).items():
            zf.writestr(k, v)
    return str(path)


@pytest.fixture
def proj_path(tmp_path):
    return make_3mf(tmp_path / "p.3mf")


# ── threemf ───────────────────────────────────────────────────────────────


class TestThreeMF:
    def test_rejects_non_zip(self, tmp_path):
        p = tmp_path / "x.3mf"
        p.write_text("nope")
        with pytest.raises(ThreeMFError, match="not a 3MF"):
            Project3MF(str(p))

    def test_rejects_missing_model(self, tmp_path):
        p = tmp_path / "x.3mf"
        with zipfile.ZipFile(p, "w") as zf:
            zf.writestr("a.txt", "x")
        with pytest.raises(ThreeMFError, match="3dmodel.model"):
            Project3MF(str(p))

    def test_missing_file(self, tmp_path):
        with pytest.raises(ThreeMFError, match="no such file"):
            Project3MF(str(tmp_path / "missing.3mf"))

    def test_parse_model_settings(self):
        ms = parse_model_settings(SafeET.fromstring(MODEL_SETTINGS_XML.encode()))
        assert [o["id"] for o in ms["objects"]] == [10, 20, 30]
        frame = ms["objects"][0]
        assert frame["metadata"]["face_count"] == "99"
        assert [p["extruder"] for p in frame["parts"]] == [1, 3, 0, None, 2]
        assert frame["parts"][3]["subtype"] == "modifier_part"
        assert ms["plates"][0] == {
            "id": 1,
            "name": "first",
            "locked": False,
            "metadata": ms["plates"][0]["metadata"],
            "instances": [{"object_id": 10, "instance_id": 0, "identify_id": None}],
        }
        assert ms["plates"][1]["locked"] is True

    def test_parse_slice_info(self):
        si = parse_slice_info(SLICE_INFO_XML.encode())
        assert si["client_version"] == "02.09.02.62"
        p = si["plates"][0]
        assert p["index"] == 1 and p["prediction_s"] == 3600 and p["weight_g"] == 12.5
        assert [f["id"] for f in p["filaments"]] == [1, 3]
        assert p["warnings"][0]["error_code"] == "1000C001"
        assert p["objects"] == ["frame"]

    def test_parse_application(self):
        assert parse_application(MODEL_XML.encode()) == "BambuStudio-01.10.01.50"

    def test_roundtrip_preserves_untouched_entries(self, proj_path, tmp_path):
        before = {
            n: zipfile.ZipFile(proj_path).read(n) for n in zipfile.ZipFile(proj_path).namelist()
        }
        p = Project3MF(proj_path)
        s = p.project_settings()
        s["layer_height"] = "0.28"
        p.set_project_settings(s)
        out = p.save(str(tmp_path / "out.3mf"))
        after = zipfile.ZipFile(out)
        assert after.namelist() == list(before)
        for n in before:
            if n != PROJECT_SETTINGS:
                assert after.read(n) == before[n]
        assert json.loads(after.read(PROJECT_SETTINGS))["layer_height"] == "0.28"
        assert not p.modified

    def test_painted_and_components(self, proj_path):
        p = Project3MF(proj_path)
        assert p.painted_objects() == {("/3D/Objects/object_1.model", 2)}
        assert p.components()[10] == [
            {"path": "/3D/Objects/object_1.model", "objectid": 1},
            {"path": "/3D/Objects/object_1.model", "objectid": 2},
        ]

    def test_snapshot_is_valid_zip(self, proj_path, tmp_path):
        data = Project3MF(proj_path).snapshot()
        q = tmp_path / "snap.3mf"
        q.write_bytes(data)
        assert Project3MF(str(q)).application() == "BambuStudio-01.10.01.50"

    def test_no_model_settings(self, tmp_path):
        p = Project3MF(make_3mf(tmp_path / "n.3mf", model_settings=None))
        assert p.model_settings() == {"objects": [], "plates": []}
        assert p.slice_info() is None

    def test_entity_declaration_rejected(self, tmp_path):
        # A DOCTYPE entity declaration (XXE / billion laughs) must be rejected
        # as a clean ThreeMFError by every XML entry point, never expanded.
        evil = '<?xml version="1.0"?><!DOCTYPE model [<!ENTITY xxe "boom">]>'
        evil += MODEL_XML.replace("BambuStudio-01.10.01.50", "&xxe;")
        with pytest.raises(ThreeMFError, match="not valid XML"):
            Project3MF(make_3mf(tmp_path / "evil.3mf", model=evil)).application()
        evil_settings = '<?xml version="1.0"?><!DOCTYPE config [<!ENTITY xxe "boom">]>'
        evil_settings += MODEL_SETTINGS_XML
        with pytest.raises(ThreeMFError, match="not valid XML"):
            Project3MF(
                make_3mf(tmp_path / "evil2.3mf", model_settings=evil_settings)
            ).model_settings()
        with pytest.raises(ThreeMFError, match="not valid XML"):
            parse_slice_info(
                b'<?xml version="1.0"?><!DOCTYPE config [<!ENTITY x "1">]>'
                b'<config><plate><metadata key="index" value="&x;"/></plate></config>'
            )


# ── project ───────────────────────────────────────────────────────────────


class TestProject:
    def test_filament_count_and_table(self):
        s = _settings(3)
        assert project_mod.filament_count(s) == 3
        assert project_mod.filament_count({}) == 1
        t = project_mod.filament_table(s)
        assert t[2] == {
            "slot": 3,
            "colour": "#000000",
            "type": "PLA",
            "preset": "PLA 2",
            "vendor": None,
        }

    def test_resolution_mirrors_importer(self, proj_path):
        asg = project_mod.resolve_assignment(Project3MF(proj_path))
        frame, single, high = asg["objects"]
        assert [p["filament"] for p in frame["parts"]] == [1, 3, 1, 1, 2]
        # single-volume object: the part's own extruder is discarded
        assert single["parts"][0]["filament"] == 2
        # object extruder above filament count -> 1; part above count -> 1
        assert high["filament"] == 1
        assert [p["filament"] for p in high["parts"]] == [1, 1]
        assert frame["parts"][1]["painted"] is True and frame["parts"][0]["painted"] is False

    def test_plate_assignment_excludes_negative_and_plain_modifiers(self, proj_path):
        plates = project_mod.resolve_assignment(Project3MF(proj_path))["plates"]
        assert plates[0]["assigned_filaments"] == [1, 3]
        assert plates[0]["has_painted_parts"] is True
        assert plates[1]["assigned_filaments"] == [1, 2]
        assert plates[1]["objects"] == ["single", "toohigh"]

    def test_feature_filament_overrides_counted(self, tmp_path):
        xml = MODEL_SETTINGS_XML.replace(
            '<metadata key="name" value="body"/>',
            '<metadata key="name" value="body"/>\n      <metadata key="wall_filament" value="4"/>',
        )
        p = Project3MF(make_3mf(tmp_path / "f.3mf", model_settings=xml))
        plates = project_mod.resolve_assignment(p)["plates"]
        assert plates[0]["assigned_filaments"] == [1, 3, 4]

    def test_info_and_global_lint(self, tmp_path):
        p = Project3MF(make_3mf(tmp_path / "g.3mf", settings=_settings(gff="1")))
        info = project_mod.info(p)
        assert info["global_feature_filaments"] == {
            "wall_filament": 1,
            "sparse_infill_filament": 1,
            "solid_infill_filament": 1,
        }
        codes = [f["code"] for f in info["lint"]]
        assert "GLOBAL_FEATURE_FILAMENT_OVERRIDE" in codes
        assert "EXTRUDER_OUT_OF_RANGE" in codes
        assert "SINGLE_PART_EXTRUDER_IGNORED" in codes
        assert "PAINTED_PARTS" in codes
        assert info["application"] == "BambuStudio-01.10.01.50"
        assert info["printer"]["printer_settings_id"].startswith("Bambu Lab X1")

    def test_no_global_lint_when_zero(self, proj_path):
        codes = [f["code"] for f in project_mod.info(Project3MF(proj_path))["lint"]]
        assert "GLOBAL_FEATURE_FILAMENT_OVERRIDE" not in codes

    def test_global_out_of_range_ignored(self):
        s = _settings(2, gff="5")
        assert project_mod.global_feature_filaments(s) == {
            k: 0 for k in s if k.endswith("_filament")
        }

    def test_set_filament(self, proj_path):
        p = Project3MF(proj_path)
        res = project_mod.set_filament(p, 2, colour="#00ff00", ftype="PETG", preset="Generic PETG")
        assert res["changes"]["filament_colour"] == {"old": "#000000", "new": "#00FF00"}
        p.save()
        s = Project3MF(proj_path).project_settings()
        assert s["filament_colour"][1] == "#00FF00" and s["filament_type"][1] == "PETG"
        assert s["filament_settings_id"][1] == "Generic PETG"

    @pytest.mark.parametrize(
        "kwargs,match",
        [
            ({"slot": 9, "colour": "#000000"}, "out of range"),
            ({"slot": 1, "colour": "green"}, "#RRGGBB"),
            ({"slot": 1}, "nothing to change"),
        ],
    )
    def test_set_filament_errors(self, proj_path, kwargs, match):
        slot = kwargs.pop("slot")
        with pytest.raises(ValueError, match=match):
            project_mod.set_filament(Project3MF(proj_path), slot, **kwargs)

    def test_set_extruder_part_and_object(self, proj_path):
        p = Project3MF(proj_path)
        r = project_mod.set_extruder(p, 10, 4, part_id=2)
        assert r == {"object": 10, "part": 2, "old": "3", "new": "4"}
        r2 = project_mod.set_extruder(p, 10, 2, part_id=4)  # modifier had no extruder key
        assert r2["old"] is None
        r3 = project_mod.set_extruder(p, 20, 3)
        assert r3["old"] == "2"
        p.save()
        objs = {
            o["id"]: o for o in project_mod.resolve_assignment(Project3MF(proj_path))["objects"]
        }
        assert objs[10]["parts"][1]["filament"] == 4
        assert objs[10]["parts"][3]["extruder"] == 2
        assert objs[20]["filament"] == 3

    @pytest.mark.parametrize(
        "args,match",
        [((99, 1, None), "no object"), ((10, 1, 99), "no part"), ((10, 9, None), "out of range")],
    )
    def test_set_extruder_errors(self, proj_path, args, match):
        with pytest.raises(ValueError, match=match):
            project_mod.set_extruder(Project3MF(proj_path), args[0], args[1], part_id=args[2])

    def test_set_setting_scalar_list_index(self, proj_path):
        p = Project3MF(proj_path)
        assert project_mod.set_setting(p, "layer_height", "0.12")["new"] == "0.12"
        assert project_mod.set_setting(p, "filament_type", "PLA,PETG,ABS,TPU")["new"] == [
            "PLA",
            "PETG",
            "ABS",
            "TPU",
        ]
        assert project_mod.set_setting(p, "filament_type", "ASA", index=0)["new"][0] == "ASA"
        assert project_mod.set_setting(p, "brand_new", "x", create=True)["new"] == "x"
        p.save()
        assert project_mod.get_setting(Project3MF(proj_path), "brand_new") == "x"

    @pytest.mark.parametrize(
        "key,value,index,match",
        [
            ("nope", "1", None, "not in project_settings"),
            ("filament_type", "PLA", None, "comma-separated"),
            ("filament_type", "PLA", 9, "out of range"),
            ("layer_height", "0.1", 0, "only applies to list"),
        ],
    )
    def test_set_setting_errors(self, proj_path, key, value, index, match):
        with pytest.raises((KeyError, ValueError), match=match):
            project_mod.set_setting(Project3MF(proj_path), key, value, index)

    def test_get_setting_missing(self, proj_path):
        with pytest.raises(KeyError):
            project_mod.get_setting(Project3MF(proj_path), "missing_key")

    def test_fix_feature_filaments_idempotent(self, tmp_path):
        path = make_3mf(tmp_path / "g.3mf", settings=_settings(gff="1"))
        p = Project3MF(path)
        r = project_mod.fix_feature_filaments(p)
        assert set(r["changed"]) == {
            "wall_filament",
            "sparse_infill_filament",
            "solid_infill_filament",
        }
        p.save()
        again = project_mod.fix_feature_filaments(Project3MF(path))
        assert again == {"changed": {}, "modified": False}
        assert (
            project_mod.global_feature_filaments(Project3MF(path).project_settings())[
                "wall_filament"
            ]
            == 0
        )

    def test_rename_plate(self, proj_path):
        p = Project3MF(proj_path)
        assert project_mod.rename_plate(p, 2, "cassette") == {
            "plate": 2,
            "old": "",
            "new": "cassette",
        }
        p.save()
        assert Project3MF(proj_path).model_settings()["plates"][1]["name"] == "cassette"
        with pytest.raises(ValueError, match="no plate"):
            project_mod.rename_plate(Project3MF(proj_path), 7, "x")


# ── verify ────────────────────────────────────────────────────────────────


class TestVerify:
    PLATES = [
        {"id": 1, "assigned_filaments": [1, 2, 3, 4]},
        {"id": 2, "assigned_filaments": [1]},
        {"id": 3, "assigned_filaments": []},
        {"id": 4, "assigned_filaments": [2]},
    ]

    def test_used_from_result_drops_zero_grams(self):
        r = {
            "sliced_plates": [
                {"id": 1, "filaments": [{"id": 1, "total_used_g": 5}, {"id": 2, "total_used_g": 0}]}
            ]
        }
        assert verify_mod.used_from_result(r) == {1: [1]}
        assert verify_mod.used_from_result({}) == {}

    def test_used_from_slice_info(self):
        si = parse_slice_info(SLICE_INFO_XML.encode())
        assert verify_mod.used_from_slice_info(si) == {1: [1, 3]}
        assert verify_mod.used_from_slice_info(None) == {}

    def test_ok(self):
        rep = verify_mod.check(self.PLATES, {1: [1, 2, 3, 4], 2: [1, 2], 3: [1], 4: [2]})
        assert rep["ok"] and not rep["collapsed"]
        st = {p["plate"]: p["status"] for p in rep["plates"]}
        assert st == {1: "ok", 2: "ok", 3: "empty", 4: "ok"}
        assert rep["plates"][1]["extra"] == [2]

    def test_collapse_with_global_cause(self):
        rep = verify_mod.check(
            self.PLATES, {1: [1], 2: [1]}, {"wall_filament": 1, "sparse_infill_filament": 0}
        )
        assert rep["collapsed"] and not rep["ok"]
        p1 = rep["plates"][0]
        assert p1["status"] == "COLLAPSED" and p1["missing"] == [2, 3, 4]
        assert "wall_filament=1" in rep["likely_cause"]
        assert "fix-feature-filaments" in rep["fix"]
        assert "COLOUR COLLAPSE" in rep["message"]
        assert {p["plate"]: p["status"] for p in rep["plates"]}[4] == "not-sliced"

    def test_collapse_unknown_cause(self):
        rep = verify_mod.check(self.PLATES[:1], {1: [1, 2]}, {"wall_filament": 0})
        assert rep["collapsed"] and rep["likely_cause"].startswith("unknown")
        assert rep["fix"] is None

    def test_slice_info_fallback_and_mismatch(self):
        rep = verify_mod.check(
            self.PLATES[:2], {1: [1, 2, 3, 4]}, slice_info_used={1: [1, 2, 3], 2: [1]}
        )
        assert rep["plates"][0]["slice_info_used"] == [1, 2, 3]
        assert rep["plates"][1]["status"] == "ok"

    def test_nothing_to_verify(self):
        rep = verify_mod.check(self.PLATES[2:3], {3: []})
        assert rep["ok"] and "nothing to verify" in rep["message"]


# ── backend ───────────────────────────────────────────────────────────────


def _fake_pe(path, ver=(2, 9, 2, 62)):
    blob = b"MZ" + b"\0" * 64 + struct.pack("<I", 0xFEEF04BD) + struct.pack("<I", 0x10000)
    blob += struct.pack("<II", (ver[0] << 16) | ver[1], (ver[2] << 16) | ver[3]) + b"\0" * 32
    path.write_bytes(blob)
    return str(path)


class TestBackend:
    def test_to_windows_path(self):
        assert backend.to_windows_path("/mnt/c/Users/x/a b.3mf") == "C:\\Users\\x\\a b.3mf"
        assert backend.to_windows_path("/mnt/d") == "D:\\"

    def test_on_windows_drive(self):
        assert backend.on_windows_drive("/mnt/c/Users")
        assert not backend.on_windows_drive("/home/jon")

    def test_pe_version(self, tmp_path):
        assert backend.pe_file_version(_fake_pe(tmp_path / "b.exe")) == "02.09.02.62"
        (tmp_path / "n.exe").write_bytes(b"MZ nothing")
        assert backend.pe_file_version(str(tmp_path / "n.exe")) is None
        assert backend.pe_file_version(str(tmp_path / "missing.exe")) is None

    def test_version_from_filename(self, tmp_path):
        p = tmp_path / "Bambu_Studio_linux_V02.08.04.61.AppImage"
        p.write_bytes(b"\x7fELF")
        assert backend.exe_version(str(p)) == "02.08.04.61"

    def test_version_helpers(self):
        assert backend.normalise_version("2.7") == "02.07"
        assert backend.normalise_version("v02.09.02.62") == "02.09.02.62"
        assert backend.version_tuple("02.09.02.62") == (2, 9, 2, 62)
        assert backend.version_tuple(None) == ()

    def test_supports_datadir(self):
        assert not backend.supports_datadir("02.07.01.62")
        assert not backend.supports_datadir("02.08.00.50")
        assert backend.supports_datadir("02.08.01.55")
        assert backend.supports_datadir("02.09.02.62")
        assert backend.supports_datadir(None)

    def test_resolve_explicit_and_env(self, tmp_path, monkeypatch):
        exe = _fake_pe(tmp_path / "bambu-studio.exe")
        r = backend.resolve_exe(exe)
        assert r["source"] == "--exe" and r["version"] == "02.09.02.62"
        monkeypatch.setenv("BAMBUSTUDIO_EXE", exe)
        assert backend.resolve_exe()["source"] == "$BAMBUSTUDIO_EXE"
        with pytest.raises(RuntimeError, match="does not exist"):
            backend.resolve_exe(str(tmp_path / "nope.exe"))

    def test_resolve_config(self, tmp_path, monkeypatch):
        exe = _fake_pe(tmp_path / "bambu-studio.exe", (2, 7, 1, 62))
        r = backend.resolve_exe(None, None, {"exe": exe})
        assert r["source"] == "config" and r["version"] == "02.07.01.62"
        with pytest.raises(RuntimeError, match="configured exe"):
            backend.resolve_exe(None, None, {"exe": str(tmp_path / "gone.exe")})

    def test_resolve_by_version(self, tmp_path, monkeypatch):
        (tmp_path / "a").mkdir()
        (tmp_path / "b").mkdir()
        a = _fake_pe(tmp_path / "a" / "bambu-studio.exe", (2, 7, 1, 62))
        b = _fake_pe(tmp_path / "b" / "bambu-studio.exe", (2, 9, 2, 62))
        fake = [
            {"path": b, "version": "02.09.02.62", "source": "installed"},
            {"path": a, "version": "02.07.01.62", "source": "portable"},
        ]
        monkeypatch.setattr(backend, "discover_installs", lambda: fake)
        assert backend.resolve_exe(None, "2.07")["path"] == a
        assert backend.resolve_exe()["path"] == b  # newest when nothing configured
        with pytest.raises(RuntimeError, match="no Bambu Studio 1.0"):
            backend.resolve_exe(None, "1.0")
        monkeypatch.setattr(backend, "discover_installs", list)
        with pytest.raises(RuntimeError, match="not found"):
            backend.resolve_exe()

    def test_search_dirs(self, tmp_path, monkeypatch):
        d = tmp_path / "portable"
        d.mkdir()
        _fake_pe(d / "bambu-studio.exe", (2, 8, 4, 61))
        monkeypatch.setenv("BAMBUSTUDIO_SEARCH_DIRS", str(tmp_path))
        found = [i for i in backend.discover_installs() if i["source"] == "search-dir"]
        assert found and found[0]["version"] == "02.08.04.61"

    def test_error_table_and_paths(self):
        assert backend.CLI_ERRORS[-13] == "CLI_EXPORT_3MF_ERROR"
        assert backend.is_windows_exe("x/bambu-studio.exe") and not backend.is_windows_exe(
            "bambu-studio"
        )

    def test_resolve_workdir_refuses_linux_path_for_windows_exe(self, monkeypatch, tmp_path):
        monkeypatch.setattr(backend, "is_wsl", lambda: True)
        with pytest.raises(RuntimeError, match="not on a Windows drive"):
            backend.resolve_workdir({"workdir": str(tmp_path)}, "/mnt/c/x/bambu-studio.exe")
        assert backend.resolve_workdir(
            {"workdir": str(tmp_path / "w")}, "/usr/bin/bambu-studio"
        ) == str(tmp_path / "w")

    def test_resolve_datadir(self, tmp_path):
        assert backend.resolve_datadir({"datadir": "appdata"}, str(tmp_path)) is None
        assert backend.resolve_datadir({}, str(tmp_path), "02.07.01.62") is None
        assert backend.resolve_datadir({}, str(tmp_path), "02.09.02.62") == str(
            tmp_path / "datadir"
        )


# ── config / fixture / inspect / session / slicer helpers ─────────────────


class TestConfig:
    def test_defaults_and_set(self, isolated_config):
        assert config_mod.load() == config_mod.DEFAULTS
        config_mod.set_value("timeout", "60")
        config_mod.set_value("workdir", "/mnt/c/w")
        cfg = config_mod.load()
        assert cfg["timeout"] == 60 and cfg["workdir"] == "/mnt/c/w"
        assert json.loads(isolated_config.read_text())["timeout"] == 60

    def test_bad_values(self):
        with pytest.raises(KeyError):
            config_mod.set_value("colour", "x")
        with pytest.raises(ValueError, match="integer"):
            config_mod.set_value("timeout", "soon")

    def test_corrupt_config(self, isolated_config):
        isolated_config.write_text("{nope")
        with pytest.raises(RuntimeError, match="unreadable"):
            config_mod.load()


class TestFixture:
    def test_builds_valid_project(self, tmp_path):
        path = fixture_mod.build_multicolour_3mf(
            str(tmp_path / "t.3mf"), (1, 2, 3), global_feature_filament=1
        )
        p = Project3MF(path)
        info = project_mod.info(p)
        assert info["plates"][0]["assigned_filaments"] == [1, 2, 3]
        assert info["application"] == fixture_mod.APP_STAMP
        assert info["global_feature_filaments"]["wall_filament"] == 1
        assert len(p.components()[4]) == 3
        assert "GLOBAL_FEATURE_FILAMENT_OVERRIDE" in [f["code"] for f in info["lint"]]

    def test_box_mesh_is_closed(self):
        mesh = fixture_mod.box_mesh(0, 0, 0, 1, 1, 1)
        assert mesh.count("<vertex ") == 8 and mesh.count("<triangle ") == 12


def _sliced_3mf(tmp_path, used_ids=(1,)):
    fil = "".join(
        f'<filament id="{i}" type="PLA" color="#000000" used_m="1" used_g="5"/>' for i in used_ids
    )
    si = f"""<?xml version="1.0"?><config><header><header_item key="X-BBL-Client-Version" value="02.09.02.62"/></header>
    <plate><metadata key="index" value="1"/><metadata key="prediction" value="61"/><metadata key="weight" value="5"/>{fil}</plate></config>"""
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 20
    return make_3mf(
        tmp_path / "s.gcode.3mf",
        settings=_settings(gff="1"),
        extra={
            "Metadata/slice_info.config": si,
            "Metadata/plate_1.png": png,
            "Metadata/top_1.png": png,
            "Metadata/plate_1.gcode": "; total filament weight [g] : 5\nT0\nT1\nT255\nT1000\nT0\n",
        },
    )


class TestInspect:
    def test_gcode_summary(self):
        g = b"; model printing time: 1h 2m 3s; total estimated time: 1h 5m 0s\n; total layer number: 9\nT0\nT2\nT255\nT1000\nT1100\nT0\n"
        s = inspect_mod.gcode_summary(g)
        assert s["tool_commands"] == 3 and s["tools_used"] == [1, 3]
        assert s["header"]["model printing time"] == "1h 2m 3s"
        assert s["header"]["total estimated time"] == "1h 5m 0s"

    def test_inspect_sliced(self, tmp_path):
        path = _sliced_3mf(tmp_path, used_ids=(1,))
        data = inspect_mod.inspect_3mf(path)
        assert data["sliced"] and data["sliced_by"] == "02.09.02.62"
        p1 = next(p for p in data["plates"] if p["plate"] == 1)
        assert p1["gcode"] and set(p1["thumbnails"]) == {"plate", "top"}
        assert p1["time"] == "0h01m01s"
        assert data["verification"]["collapsed"]  # plate 1 assigned [1,3], used [1]

    def test_extract_thumbnails_and_gcode(self, tmp_path):
        path = _sliced_3mf(tmp_path)
        res = inspect_mod.extract_thumbnails(path, str(tmp_path / "th"), kinds=("plate", "top"))
        assert len(res) == 2 and open(res[0]["path"], "rb").read(4) == b"\x89PNG"
        g = inspect_mod.extract_gcode(path, 1, str(tmp_path / "p1.gcode"))
        assert g["summary"]["tools_used"] == [1, 2]
        with pytest.raises(ValueError, match="unknown thumbnail kind"):
            inspect_mod.extract_thumbnails(path, str(tmp_path / "th"), kinds=("bogus",))

    def test_thumbnails_missing(self, proj_path, tmp_path):
        with pytest.raises(ValueError, match="run `slice` first"):
            inspect_mod.extract_thumbnails(proj_path, str(tmp_path / "th"))

    def test_read_result(self, tmp_path, proj_path):
        r = tmp_path / "result.json"
        r.write_text(
            json.dumps(
                {
                    "return_code": 0,
                    "error_string": "Success.",
                    "sliced_plates": [
                        {
                            "id": 1,
                            "total_predication": 3725,
                            "filament_change_times": 2,
                            "filaments": [
                                {"id": 1, "total_used_g": 3},
                                {"id": 3, "total_used_g": 1},
                            ],
                        }
                    ],
                }
            )
        )
        rep = inspect_mod.read_result(str(r), proj_path)
        assert rep["plates"][0]["time"] == "1h02m05s" and rep["plates"][0]["weight_g"] == 4
        assert rep["verification"]["plates"][0]["status"] == "ok"


class TestSession:
    def test_undo_redo(self, proj_path):
        s = Session()
        s.open(proj_path)
        h0 = hashlib.sha256(open(proj_path, "rb").read()).hexdigest()
        s.snapshot()
        p = Project3MF(proj_path)
        project_mod.set_filament(p, 1, colour="#123456")
        p.save()
        h1 = hashlib.sha256(open(proj_path, "rb").read()).hexdigest()
        assert h1 != h0
        s.undo()
        assert hashlib.sha256(open(proj_path, "rb").read()).hexdigest() == h0
        s.redo()
        assert hashlib.sha256(open(proj_path, "rb").read()).hexdigest() == h1
        with pytest.raises(IndexError, match="nothing to redo"):
            s.redo()

    def test_open_missing(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            Session().open(str(tmp_path / "missing.3mf"))


class TestSlicerHelpers:
    def test_hms_and_stem(self):
        assert slicer.hms(8828.8) == "2h27m09s" and slicer.hms(None) is None
        assert slicer._safe_stem("/x/My Cat.gcode.3mf") == "My_Cat"
        assert slicer._safe_stem("cat.3mf") == "cat"

    def test_summarise_result(self):
        res = {
            "sliced_plates": [
                {
                    "id": 1,
                    "total_predication": 60,
                    "filament_change_times": 1,
                    "warning_message": "w",
                    "filaments": [{"id": 2, "total_used_g": 1.234}],
                    "objects": [{"name": "a"}],
                }
            ]
        }
        out = slicer.summarise_result(res, [{"slot": 2, "colour": "#FFFFFF"}])
        assert out[0]["filaments"][0] == {
            "id": 2,
            "grams": 1.23,
            "colour": "#FFFFFF",
            "filament_id": None,
        }
        assert out[0]["objects"] == ["a"] and out[0]["warning_message"] == "w"

    def test_bad_plate(self, proj_path):
        with pytest.raises(ValueError):
            slicer.slice_project(proj_path, plate=-1)


# ── CLI in-process ────────────────────────────────────────────────────────


def _run(args):
    return CliRunner().invoke(cli_mod.cli, args)


class TestCLIInProcess:
    def test_project_info_json(self, proj_path):
        r = _run(["--json", "project", "info", proj_path])
        assert r.exit_code == 0, r.output
        assert json.loads(r.stdout)["plates"][0]["assigned_filaments"] == [1, 3]

    def test_lint_exit_code(self, tmp_path):
        path = make_3mf(tmp_path / "g.3mf", settings=_settings(gff="1"))
        r = _run(["--json", "project", "lint", path])
        assert r.exit_code == cli_mod.EXIT_LINT
        assert json.loads(r.stdout)["ok"] is False

    def test_set_filament_and_fix(self, tmp_path):
        path = make_3mf(tmp_path / "g.3mf", settings=_settings(gff="1"))
        out = str(tmp_path / "out.3mf")
        r = _run(["--json", "project", "set-filament", path, "2", "--colour", "#abcdef", "-o", out])
        assert r.exit_code == 0, r.output
        assert Project3MF(out).project_settings()["filament_colour"][1] == "#ABCDEF"
        assert Project3MF(path).project_settings()["filament_colour"][1] == "#000000"
        r = _run(["project", "fix-feature-filaments", out])
        assert "wall_filament 1 -> 0" in r.output
        r = _run(["project", "set-filament", path, "2", "--colour", "red"])
        assert r.exit_code == 1 and "#RRGGBB" in r.output

    def test_make_test_and_plates(self, tmp_path):
        out = str(tmp_path / "t.3mf")
        r = _run(
            ["--json", "project", "make-test", out, "--filaments", "1,3", "--global-feature", "1"]
        )
        assert r.exit_code == 0 and os.path.isfile(out)
        r = _run(["--json", "project", "plates", out])
        assert json.loads(r.stdout)[0]["assigned_filaments"] == [1, 3]

    def test_verify_collapse_exit_3(self, tmp_path, proj_path):
        sliced = _sliced_3mf(tmp_path, used_ids=(1,))
        r = _run(["--json", "verify", proj_path, sliced])
        assert r.exit_code == cli_mod.EXIT_COLLAPSE
        assert json.loads(r.stdout)["collapsed"] is True
        ok = _sliced_3mf(tmp_path, used_ids=(1, 3))
        assert _run(["verify", proj_path, ok]).exit_code == 0

    def test_config_and_recipes(self):
        r = _run(["--json", "config", "show"])
        assert r.exit_code == 0 and json.loads(r.stdout)["datadir"] == "isolated"
        r = _run(["--json", "preview", "recipes"])
        assert {x["recipe"] for x in json.loads(r.stdout)} == set(preview_mod.RECIPES)

    def test_missing_file_is_usage_error(self, tmp_path):
        r = _run(["project", "info", str(tmp_path / "nope.3mf")])
        assert r.exit_code == 2

    def test_entity_declaration_is_clean_cli_error(self, tmp_path):
        evil = '<?xml version="1.0"?><!DOCTYPE model [<!ENTITY xxe "boom">]>'
        evil += MODEL_XML.replace("BambuStudio-01.10.01.50", "&xxe;")
        r = _run(["project", "info", make_3mf(tmp_path / "evil.3mf", model=evil)])
        assert r.exit_code == 1
        assert "not valid XML" in r.output
        assert "Traceback" not in r.output

    def test_repl_injects_open_project(self):
        inj = cli_mod._inject_project
        assert inj(["project", "set-filament", "2", "--colour", "#000000"], "/p.3mf") == [
            "project", "set-filament", "/p.3mf", "2", "--colour", "#000000",
        ]  # fmt: skip
        assert inj(["slice", "--plate", "1"], "/p.3mf") == ["slice", "/p.3mf", "--plate", "1"]
        assert inj(["project", "info", "x.3mf"], "/p.3mf") == ["project", "info", "x.3mf"]
        assert inj(["exe", "list"], "/p.3mf") == ["exe", "list"]
        assert inj(["slice"], None) == ["slice"]
