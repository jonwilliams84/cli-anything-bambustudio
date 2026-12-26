"""Unit tests: list-length lint, presets, retarget, final G-code settings, plate sheet."""

from __future__ import annotations

import json

import pytest
from click.testing import CliRunner

from cli_anything.bambustudio import bambustudio_cli as cli_mod
from cli_anything.bambustudio.core import filament_layout as fl
from cli_anything.bambustudio.core import fixture as fixture_mod
from cli_anything.bambustudio.core import gcode as gcode_mod
from cli_anything.bambustudio.core import presets as presets_mod
from cli_anything.bambustudio.core import project as project_mod
from cli_anything.bambustudio.core import sheet as sheet_mod
from cli_anything.bambustudio.core.retarget import retarget
from cli_anything.bambustudio.core.threemf import MODEL_SETTINGS, Project3MF
from cli_anything.bambustudio.tests.fakes import GCODE, slice_info
from cli_anything.bambustudio.tests.test_core import MODEL_XML, make_3mf

X1C = "Bambu Lab X1 Carbon 0.4 nozzle"


def settings(n=3, **extra):
    s = {
        "printer_settings_id": X1C,
        "print_settings_id": "0.20mm Standard @BBL X1C",
        "printer_extruder_variant": ["Direct Drive Standard"],
        "nozzle_diameter": ["0.4"],
        "curr_bed_type": "Textured PEI Plate",
        "wall_loops": "3",
        "filament_colour": [f"#00000{i}" for i in range(n)],
        "filament_settings_id": [f"Old {i}" for i in range(n)],
        "filament_type": ["PETG"] * n,
        "filament_ids": ["GFG00"] * n,
        "filament_self_index": [str(i + 1) for i in range(n)],
        "filament_extruder_variant": ["Direct Drive Standard"] * n,
        "nozzle_temperature": [str(250 + i) for i in range(n)],
        "nozzle_temperature_initial_layer": ["250"] * n,
        "nozzle_temperature_range_low": ["230"] * n,
        "nozzle_temperature_range_high": ["260"] * n,
        "textured_plate_temp": ["70"] * n,
        "textured_plate_temp_initial_layer": ["70"] * n,
        "pressure_advance": ["0.05"] * n,
        "inherits_group": [""] * (n + 2),
        "different_settings_to_system": ["wall_loops", *[""] * (n + 1)],
        "flush_volumes_matrix": [
            "0" if a == b else str(100 * a + b) for a in range(n) for b in range(n)
        ],
        "flush_volumes_vector": ["140"] * (2 * n),
        "support_filament": "0",
    }
    return {**s, **extra}


def codes(s):
    return {(f["code"], f.get("key"), f["severity"]) for f in fl.lint_lengths(s)}


class TestLint:
    def test_clean(self):
        assert fl.lint_lengths(settings()) == []
        assert fl.lint_lengths({}) == []

    def test_padded_colours_only(self):
        """The real incident: 3 slots padded to 4 in some lists and not in others."""
        s = settings()
        for k in ("filament_colour", "filament_settings_id", "filament_type"):
            s[k] = [*s[k], s[k][-1]]
        found = codes(s)
        assert ("FILAMENT_LIST_LENGTH", "flush_volumes_matrix", "error") in found
        assert ("FILAMENT_LIST_LENGTH", "inherits_group", "error") in found
        matrix = next(f for f in fl.lint_lengths(s) if f.get("key") == "flush_volumes_matrix")
        assert (matrix["actual"], matrix["expected"], matrix["blocks_slicing"]) == (9, 16, True)
        short = next(f for f in fl.lint_lengths(s) if "nozzle_temperature" in f.get("keys", []))
        assert short["severity"] == "error" and not short["blocks_slicing"]

    @pytest.mark.parametrize("key,cut,blocks", [
        ("filament_settings_id", 2, True), ("inherits_group", 4, True),
        ("flush_volumes_matrix", 8, True), ("different_settings_to_system", 4, False),
    ])  # fmt: skip
    def test_single_wrong_list(self, key, cut, blocks):
        s = settings()
        s[key] = s[key][:cut]
        found = fl.lint_lengths(s)
        assert [f["key"] for f in found] == [key]
        assert found[0]["blocks_slicing"] is blocks

    def test_two_nozzles_need_two_matrices(self):
        s = settings(nozzle_diameter=["0.4", "0.4"])
        assert ("FILAMENT_LIST_LENGTH", "flush_volumes_matrix", "error") in codes(s)
        s["flush_volumes_matrix"] *= 2
        assert fl.lint_lengths(s) == []

    def test_single_filament_with_big_matrix_is_only_a_warning(self):
        s = settings(1)
        s["flush_volumes_matrix"] = ["0"] * 16
        assert codes(s) == {("FILAMENT_LIST_LENGTH", "flush_volumes_matrix", "warning")}

    def test_one_value_means_all_slots_and_long_is_a_warning(self):
        s = settings(filament_cost=["1"], filament_density=["1"] * 7)
        assert codes(s) == {("FILAMENT_LIST_LENGTH", None, "warning")}

    def test_variant_lists(self):
        s = settings(2, filament_self_index=["1", "1", "2", "2"])
        for k in fl.VARIANT_KEYS & set(s):
            s[k] = [v for v in s[k] for _ in range(2)]
        assert fl.lint_lengths(s) == []
        s["nozzle_temperature"] = ["250", "251"]
        assert "nozzle_temperature" in fl.lint_lengths(s)[0]["keys"]

    def test_incomplete_self_index(self):
        for index in (["1"], None):
            s = settings(filament_self_index=index)
            if index is None:
                del s["filament_self_index"]
            assert codes(s) == {("FILAMENT_INDEX_INCOMPLETE", None, "error")}
            s["nozzle_temperature"] = ["250"] * 3
            assert fl.lint_lengths(s) == []  # equal values: harmless, so not reported

    def test_short_variant_list_hides_the_other_slots(self):
        for names in (None, ["Direct Drive Standard"]):
            s = settings(filament_extruder_variant=names)
            if names is None:
                del s["filament_extruder_variant"]
            (f,) = [x for x in fl.lint_lengths(s) if x["code"] == "FILAMENT_INDEX_INCOMPLETE"]
            assert "filament_extruder_variant must be as long" in f["message"]

    def test_slot_value_reads_like_the_slicer(self):
        temps = ["211", "221", "212", "222"]
        assert fl.slot_value(temps, 2, "nozzle_temperature", [1, 1, 2, 2]) == "212"
        assert fl.slot_value(["211", "212"], 2, "nozzle_temperature", [1]) == "211"
        assert fl.slot_value(["1", "2"], 2, "filament_type", [1]) == "2"
        assert fl.slot_value(["1"], 2, "filament_type", None) == "1"
        assert fl.slot_value([], 1, "filament_type", None) is None

    def test_slice_refuses_before_launching(self, tmp_path, monkeypatch):
        from cli_anything.bambustudio.utils import bambustudio_backend as backend

        exe = tmp_path / "bambu-studio"
        exe.write_text("#!/bin/sh\nexit 0\n")
        exe.chmod(0o755)
        monkeypatch.setenv("BAMBUSTUDIO_WORKDIR", str(tmp_path / "w"))
        monkeypatch.setattr(backend, "run_watched", lambda *a, **k: pytest.fail("launched"))
        p = make_3mf(tmp_path / "p.3mf", settings=settings(inherits_group=[""] * 3))
        r = CliRunner().invoke(
            cli_mod.cli, ["--json", "--exe", str(exe), "slice", p], standalone_mode=False
        )
        assert r.exception.exit_code == 4
        assert "inherits_group" in json.loads(r.stdout)["error"]


@pytest.fixture
def library(tmp_path):
    root = tmp_path / "profiles"
    fil = root / "BBL" / "filament"
    fil.mkdir(parents=True)
    files = {
        "fdm_filament_common": {
            "nozzle_temperature": ["200"], "nozzle_temperature_initial_layer": ["200"],
            "nozzle_temperature_range_low": ["190"], "nozzle_temperature_range_high": ["240"],
            "textured_plate_temp": ["60"], "textured_plate_temp_initial_layer": ["60"],
            "filament_type": ["PLA"], "filament_extruder_variant": ["Direct Drive Standard"],
            "filament_z_hop": ["0.4"], "slow_down_min_speed": ["20"], "filament_flow_ratio": ["1"],
        },
        "fdm_dual": {
            "filament_extruder_variant": ["Direct Drive Standard", "Direct Drive High Flow"],
            "filament_z_hop": ["nil", "nil"], "slow_down_min_speed": ["10", "10"],
            "filament_flow_ratio": ["0.95", "0.95"],
        },
        "Matte PLA @base": {"inherits": "fdm_filament_common", "filament_id": "GFA01"},
        "Matte PLA @X1C": {
            "inherits": "Matte PLA @base", "include": ["fdm_dual"],
            "nozzle_temperature": ["220", "230"], "compatible_printers": [X1C],
        },
        "Matte PLA @A1": {"inherits": "Matte PLA @base", "compatible_printers": ["Bambu Lab A1"]},
        "Loop": {"inherits": "Loop2"},
        "Loop2": {"inherits": "Loop"},
    }  # fmt: skip
    for name, body in files.items():
        (fil / f"{name}.json").write_text(json.dumps({"name": name, "type": "filament", **body}))
    index = [{"name": n, "sub_path": f"filament/{n}.json"} for n in files]
    (root / "BBL.json").write_text(json.dumps({"name": "x", "filament_list": index}))
    (root / "blacklist.json").write_text("[]")
    return presets_mod.PresetLibrary(str(root))


class TestPresets:
    def test_resolve_order(self, library):
        p = library.resolve("Matte PLA @X1C")
        s = p["settings"]
        assert p["filament_id"] == "GFA01" and p["compatible_printers"] == [X1C]
        assert s["nozzle_temperature"] == ["220", "230"]  # own value
        assert s["filament_flow_ratio"] == ["0.95", "0.95"]  # include beats the parent
        assert s["filament_z_hop"] == ["0.4"]  # an include's default does not
        assert s["slow_down_min_speed"] == ["20"]
        assert "compatible_printers" not in s and "include" not in s

    def test_names_and_errors(self, library, tmp_path):
        assert [n["name"] for n in library.names("matte x1c")] == ["Matte PLA @X1C"]
        with pytest.raises(ValueError, match="close names: Matte PLA @X1C"):
            library.resolve("Matte PLA @X1")
        with pytest.raises(RuntimeError, match="cyclic"):
            library.resolve("Loop")
        with pytest.raises(RuntimeError, match="no profiles next to"):
            presets_mod.profiles_dir(str(tmp_path / "bambu-studio.exe"))


NO_PAINT = MODEL_XML.replace("object_1.model", "none.model")


@pytest.fixture
def project(tmp_path):
    """A generated two-part project (slots 1 and 2 in use) with our small settings."""
    path = fixture_mod.build_multicolour_3mf(str(tmp_path / "p.3mf"), (1, 2))
    p = Project3MF(path)
    p.set_project_settings(settings())
    p.save()
    return Project3MF(path)


def check_consistent(s):
    assert fl.lint_lengths(s) == []
    n = len(s["filament_colour"])
    assert len(s["flush_volumes_matrix"]) == n * n
    assert len(s["flush_volumes_vector"]) == 2 * n
    assert len(s["inherits_group"]) == len(s["different_settings_to_system"]) == n + 2


class TestRetarget:
    def test_swap_all_with_bed_override(self, project, library):
        project.replace("Metadata/plate_1.gcode", b"old")
        project.replace("Metadata/slice_info.config", slice_info().encode())
        r = retarget(project, library, preset="Matte PLA @X1C", bed=45)
        s = project.project_settings()
        check_consistent(s)
        assert s["nozzle_temperature"] == ["220"] * 3  # the standard variant only
        assert s["filament_type"] == ["PLA"] * 3 and s["filament_ids"] == ["GFA01"] * 3
        assert s["textured_plate_temp"] == s["textured_plate_temp_initial_layer"] == ["45"] * 3
        assert s["filament_flow_ratio"] == ["0.95"] * 3  # key the project did not have
        assert s["pressure_advance"] == ["0.02"] * 3  # not in the preset: engine default
        assert s["different_settings_to_system"][1] == (
            "textured_plate_temp;textured_plate_temp_initial_layer"
        )
        assert s["different_settings_to_system"][0] == "wall_loops"
        assert s["filament_colour"] == ["#000000", "#000001", "#000002"]
        assert not project.has("Metadata/plate_1.gcode") and project.slice_info() is None
        assert len(r["dropped_sliced_data"]) == 2 and r["lint"] == []

    def test_one_slot_keeps_the_others(self, project, library):
        retarget(project, library, slot_presets={2: "Matte PLA @X1C"}, colours={2: "#abcdef"})
        s = project.project_settings()
        check_consistent(s)
        assert s["nozzle_temperature"] == ["250", "220", "252"]
        assert s["filament_type"] == ["PETG", "PLA", "PETG"]
        assert s["filament_colour"][1] == "#ABCDEF"
        assert s["flush_volumes_matrix"] == settings()["flush_volumes_matrix"]
        assert "filament_flow_ratio" not in s  # the kept slots have no value for it

    def test_add_slot(self, project, library):
        r = retarget(
            project, library, add=[("#112233", "Matte PLA @X1C")], flush_volume=300, nozzle=None
        )
        s = project.project_settings()
        check_consistent(s)
        assert len(r["slots"]) == 4 and r["slots"][3]["was"] is None
        m = s["flush_volumes_matrix"]
        assert m[0 * 4 + 1] == "1" and m[2 * 4 + 1] == "201" and m[3] == "300" and m[15] == "0"
        assert any("300 mm3" in w for w in r["warnings"])

    def test_remove_slot_renumbers(self, project, library):
        with pytest.raises(ValueError, match="part 1 uses slot 1.*--reassign"):
            retarget(project, None, remove=[1])
        project = Project3MF(project.path)
        r = retarget(project, None, remove=[1], reassign={1: 3})
        s = project.project_settings()
        check_consistent(s)
        assert s["nozzle_temperature"] == ["251", "252"]
        assert s["flush_volumes_matrix"] == ["0", "102", "201", "0"]
        parts = project_mod.resolve_assignment(project)["objects"][0]["parts"]
        assert [p["filament"] for p in parts] == [2, 1]  # 1 -> old 3 = 2; old 2 = 1
        assert r["renumbered"]

    def test_remove_refuses_painted(self, tmp_path):
        p = Project3MF(make_3mf(tmp_path / "x.3mf", settings=settings()))
        with pytest.raises(ValueError, match="painted"):
            retarget(p, None, remove=[3])

    def test_plate_maps_follow(self, project, library):
        xml = project.read(MODEL_SETTINGS).decode()
        project.replace(MODEL_SETTINGS, xml.replace(
            '<metadata key="locked" value="false"/>',
            '<metadata key="locked" value="false"/><metadata key="filament_maps" value="1 2 1"/>',
        ).encode())  # fmt: skip
        retarget(project, library, remove=[3], add=[("#112233", "Matte PLA @X1C")])
        md = project.model_settings()["plates"][0]["metadata"]
        assert md["filament_maps"] == "1 2 1"

    def test_repairs_wrong_lengths(self, project, library):
        s = settings(inherits_group=[""], flush_volumes_matrix=["0"] * 4, filament_self_index=["1"])
        s["filament_type"] = ["PETG"]
        project.set_project_settings(s)
        retarget(project, library, preset="Matte PLA @X1C")
        check_consistent(project.project_settings())

    def test_missing_variant_names_are_added(self, project, library):
        s = settings()
        del s["filament_extruder_variant"]
        project.set_project_settings(s)
        retarget(project, None, bed=45)
        s = project.project_settings()
        check_consistent(s)
        assert s["filament_extruder_variant"] == ["Direct Drive Standard"] * 3
        assert s["nozzle_temperature"] == ["250", "251", "252"]

    def test_keeps_all_variants_when_the_project_has_them(self, project, library):
        s = settings(2, filament_self_index=["1", "1", "2", "2"])
        for k in fl.VARIANT_KEYS & set(s):
            s[k] = [v for v in s[k] for _ in range(2)]
        project.set_project_settings(s)
        retarget(project, library, slot_presets={2: "Matte PLA @X1C"})
        s = project.project_settings()
        check_consistent(s)
        assert s["nozzle_temperature"] == ["250", "250", "220", "230"]
        assert s["filament_self_index"] == ["1", "1", "2", "2"]

    def test_plate_with_its_own_bed_type(self, project, library):
        xml = project.read(MODEL_SETTINGS).decode()
        project.replace(MODEL_SETTINGS, xml.replace(
            '<metadata key="locked" value="false"/>',
            '<metadata key="curr_bed_type" value="Cool Plate"/>',
        ).encode())  # fmt: skip
        retarget(project, library, preset="Matte PLA @X1C", bed=45)
        s = project.project_settings()
        assert s["cool_plate_temp"] == s["textured_plate_temp"] == ["45"] * 3

    @pytest.mark.parametrize("kw,match", [
        ({}, "nothing to change"),
        ({"slot_presets": {9: "x"}}, "slot 9 out of range"),
        ({"preset": "Matte PLA @A1"}, "not listed for printer"),
        ({"preset": "fdm_filament_common"}, "base profile"),
        ({"remove": [1, 2, 3]}, "at least one"),
        ({"colours": {1: "red"}}, "#RRGGBB"),
        ({"add": [("#112233", None)]}, "needs a preset"),
        ({"overrides": {"nope": "1"}}, "not a filament setting"),
        ({"overrides": {"filament_colour": "1"}}, "cannot change"),
        ({"preset": "Matte PLA @X1C", "reassign": {1: 2}}, "only applies"),
        ({"bed_type": "Table"}, "unknown bed type"),
    ])  # fmt: skip
    def test_errors(self, project, library, kw, match):
        with pytest.raises(ValueError, match=match):
            retarget(project, library, **kw)

    def test_overrides_and_range_warning(self, project, library):
        r = retarget(
            project, library, preset="Matte PLA @X1C", nozzle=290, overrides={"wall_loops": "5"}
        )
        s = project.project_settings()
        assert s["wall_loops"] == "5"
        assert any("outside the filament's 190-240" in w for w in r["warnings"])

    def test_cli(self, project, library, tmp_path):
        out = str(tmp_path / "out.3mf")
        r = CliRunner().invoke(cli_mod.cli, [
            "--json", "project", "retarget", project.path, "--preset", "Matte PLA @X1C",
            "--colour", "1=#FFFFFF", "--add", "#112233", "--bed", "45", "--set", "wall_loops=4",
            "--profiles-dir", library.root, "-o", out,
        ], standalone_mode=False)  # fmt: skip
        assert r.exception is None, r.output
        assert json.loads(r.stdout)["saved"] == out
        s = Project3MF(out).project_settings()
        assert s["filament_colour"] == ["#FFFFFF", "#000001", "#000002", "#112233"]
        assert Project3MF(project.path).project_settings() == settings()  # source untouched
        r = CliRunner().invoke(
            cli_mod.cli, ["project", "retarget", out, "--colour", "x=1"], standalone_mode=False
        )
        assert "SLOT=VALUE" in str(r.exception)

    def test_filament_commands(self, library):
        args = ["--profiles-dir", library.root]
        r = CliRunner().invoke(cli_mod.cli, ["--json", "filament", "list", "a1", *args])
        assert [p["name"] for p in json.loads(r.stdout)] == ["Matte PLA @A1"]
        r = CliRunner().invoke(cli_mod.cli, ["filament", "show", "Matte PLA @X1C", *args])
        assert "nozzle_temperature = 220, 230" in r.output


def sliced(tmp_path, plates=(1,), extra=None, **kw):
    return make_3mf(
        tmp_path / "s.gcode.3mf",
        settings=settings(),
        extra={
            "Metadata/slice_info.config": slice_info(plates=plates, **kw),
            **{f"Metadata/plate_{p}.gcode": GCODE for p in plates},
            **(extra or {}),
        },
    )


class TestGcodeSettings:
    def test_summary(self, tmp_path):
        s = gcode_mod.summary(sliced(tmp_path))
        assert s["time"] == "1h05m00s" and s["weight_g"] == 55
        assert (s["walls"], s["infill"], s["supports"], s["prime_tower"]) == (
            "3",
            "15%",
            False,
            True,
        )
        assert s["commanded"] == {"nozzle": [215.0, 220.0], "bed": [45.0]}
        assert [f["slot"] for f in s["filaments"]] == [1, 3]
        assert [f["nozzle"] for f in s["filaments"]] == ["220", "215"]
        assert s["filaments"][0]["bed"] == "45" and s["slot_count"] == 3

    def test_expect(self, tmp_path):
        s = gcode_mod.summary(sliced(tmp_path))
        want = {"bed": "45", "walls": "3", "infill": "15", "supports": "off", "type": "pla",
                "nozzle-first-layer": "220", "print_sequence": "by layer"}  # fmt: skip
        assert all(c["ok"] for c in gcode_mod.check_expected(s, want))
        bad = gcode_mod.check_expected(s, {"nozzle": "220", "bed": "55", "tower": "off"})
        assert not any(c["ok"] for c in bad)  # slot 3 prints at 215
        with pytest.raises(ValueError, match="not in the G-code"):
            gcode_mod.check_expected(s, {"nope": "1"})

    def test_bed_must_match_the_commands_too(self, tmp_path):
        g = GCODE.replace("M190 S45", "M190 S60")
        s = gcode_mod.summary(sliced(tmp_path, extra={"Metadata/plate_1.gcode": g}))
        assert not gcode_mod.check_expected(s, {"bed": "45"})[0]["ok"]

    def test_plate_choice(self, tmp_path):
        p = sliced(tmp_path, plates=(1, 2))
        with pytest.raises(ValueError, match="choose one with --plate"):
            gcode_mod.summary(p)
        assert gcode_mod.summary(p, 2)["plate"] == 2
        with pytest.raises(ValueError, match="no G-code for plate 7"):
            gcode_mod.summary(p, 7)

    def test_cli_exit_codes(self, tmp_path):
        p = sliced(tmp_path)
        ok = CliRunner().invoke(cli_mod.cli, ["inspect", "settings", p, "--expect", "bed=45"])
        assert ok.exit_code == 0 and "OK  bed" in ok.output
        bad = CliRunner().invoke(
            cli_mod.cli, ["--json", "inspect", "settings", p, "--expect", "walls=4"],
            standalone_mode=False,
        )  # fmt: skip
        assert bad.exception.exit_code == 5
        assert json.loads(bad.stdout)["expected"][0]["actual"] == "3"


class TestSheet:
    def test_sheet(self, tmp_path):
        image = pytest.importorskip("PIL.Image")
        png = tmp_path / "a.png"
        image.new("RGBA", (512, 512), (200, 30, 30, 255)).save(png)
        extra = {f"Metadata/plate_{i}.png": png.read_bytes() for i in (1, 2)}
        p = sliced(tmp_path, plates=(1, 2), extra=extra)
        r = sheet_mod.build(p, str(tmp_path / "out" / "sheet.png"), columns=2)
        assert [x["name"] for x in r["plates"]] == ["first", ""]
        with image.open(r["path"]) as im:
            assert list(im.size) == r["size"] and im.size[0] > im.size[1]
            assert im.getpixel((200, 200)) == (200, 30, 30)

    def test_needs_a_slice(self, tmp_path):
        pytest.importorskip("PIL")
        with pytest.raises(ValueError, match="run `slice` first"):
            sheet_mod.build(make_3mf(tmp_path / "p.3mf"), str(tmp_path / "s.png"))
