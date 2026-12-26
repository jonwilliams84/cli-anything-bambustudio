# TEST.md — cli-anything-bambustudio

## Part 1 — Test plan (written before the tests)

### Test inventory

| File | Kind | Planned |
|------|------|---------|
| `test_core.py` | Unit tests on synthetic 3MFs, XML and JSON. No Bambu Studio needed. Runs in CI. | ~75 |
| `test_full_e2e.py` | Marked `integration`. Calls the real `bambu-studio.exe` (02.07.01.62 portable + 02.09.02.62 installed) and the installed CLI via `_resolve_cli`. | ~22 |

`integration` tests are **required** on the WSL host and are not skipped when an exe
is missing: they fail. CI (ubuntu, no Windows exe) deselects them with
`-m "not integration"`.

Pytest temp dirs go under `~/.cache/cli-anything-bambustudio/pytest` (see
`conftest.py`), never `/tmp`. Slices stage in the configured workdir
(`/mnt/c/Users/<you>/bambustudio-harness-work`).

### Unit test plan (`test_core.py`)

* **`core/threemf.py`**: rejects a non-ZIP or a ZIP without `3D/3dmodel.model`; parses
  `model_settings.config` (objects, parts, subtypes, extruders, plates, the
  `<metadata face_count=…/>` form); parses `slice_info.config` (per-plate filaments,
  weight, prediction, warnings, client version); reads the `Application` stamp; a
  save round trip keeps every untouched entry byte-identical; detects MMU-painted
  objects; maps components. About 10 tests.
* **`core/project.py`**: filament resolution mirrors the importer (part, then object,
  then 1; single-volume objects use the object's extruder; out-of-range values become
  1); assigned filaments per plate; `info`; lint codes (`GLOBAL_FEATURE_FILAMENT_OVERRIDE`,
  `EXTRUDER_OUT_OF_RANGE`, `SINGLE_PART_EXTRUDER_IGNORED`, `PAINTED_PARTS`);
  `set_filament` (valid, bad colour, bad slot, no-op); `set_extruder` (part, object,
  adding a missing key, bad ids); `set_setting` (scalar, list, `--index`, `--create`,
  length mismatch); `fix_feature_filaments` (changes, then idempotent); `rename_plate`.
  About 25 tests.
* **`core/verify.py`**: `used_from_result` drops 0 g filaments; `used_from_slice_info`;
  `check` reports ok, COLLAPSED, not-sliced, empty and extra; the likely cause names the
  global feature filament when one is set, and says "unknown" otherwise. About 9 tests.
* **`utils/bambustudio_backend.py`**: WSL to Windows path conversion; reading the PE
  version from synthetic bytes; version normalisation and comparison; the `--datadir`
  version gate; `resolve_exe` precedence (`--exe` > `--bs-version` > `$BAMBUSTUDIO_EXE`
  > config > auto) and its errors; the CLI error table. About 12 tests.
* **`core/config.py`**: defaults, save/load, `timeout` validation, unknown key.
  About 4 tests.
* **`core/fixture.py`, `core/inspect.py`, `core/session.py`, `core/slicer.py` helpers**:
  the fixture is a valid project with the right assignments; `gcode_summary` counts
  real tool changes (ignores T255/T1000); thumbnail extraction and its error;
  undo/redo; `hms`, `_safe_stem`, `summarise_result`. About 10 tests.
* **CLI in-process (Click `CliRunner`)**: `project info --json`, `lint` exits 5,
  set-filament round trip, `make-test`, `verify` exits 3 on a synthetic collapsed
  export, `config show`, `preview recipes`, and REPL project injection. About 8 tests.

### E2E test plan (`test_full_e2e.py`, real backend)

* Discovery finds both installs and reads their versions (02.07.01.62 and 02.09.02.62).
* **Known-good backend (02.07)**: slice `fixtures/cat.3mf`. Plate 1 must use filaments
  1–4 with 9 changes. Check that the G-code exists and is non-empty, contains `T1`..`T3`
  tool changes, and that the exported 3MF is a ZIP with `slice_info.config` and PNG
  thumbnails (checked by magic bytes).
* **Regression detection (02.09)**: slicing the same `cat.3mf` must report
  COLOUR COLLAPSE (missing [2, 3, 4]), with a likely cause that names `wall_filament`.
  The CLI must exit 3.
* **Remediation (02.09)**: `--fix-feature-filaments` gives filaments 1–4 and 9 changes,
  and the source file's SHA-256 is unchanged.
* **Programmatic 2-colour fixture**: on 02.09, the control case uses {1, 2} and the
  trigger case collapses to {1}. On 02.07 both cases use {1, 2}.
* **Probe**: 02.07 gives verdict `ok`; 02.09 gives verdict `global-feature-override`.
* **Workflow**: make-test → set-filament colour → fix → slice → inspect thumbnails →
  PNG magic → verify against the export.
* **Preview**: `capture` on an unsliced project publishes a `preview-bundle/v1`
  manifest whose artifacts are real PNGs. `latest` returns the same bundle.
* **Subprocess (`_resolve_cli`)**: `--help`, `--json project info`,
  `--json slice` (exit 3 on 02.09 cat), `--bs-version 02.07 slice` (exit 0),
  `--json doctor --probe --all-installs` (exit 5, both verdicts), `--json exe list`.

### Realistic workflow scenarios

1. **Multi-colour picture-frame print (the cat)**
   * *Simulates:* slicing a generated 4-colour inlay frame for an X1C with AMS.
   * *Operations:* `project lint` → `slice` on 02.09 (collapse, exit 3) →
     `slice --fix-feature-filaments` → `inspect info` on the export.
   * *Verified:* lint flags the override; the collapse is detected; after the fix,
     filaments 1–4 and 9 changes, matching 02.07.
2. **Version qualification**
   * *Simulates:* checking a newly installed Bambu Studio before trusting it.
   * *Operations:* `exe list` → `doctor --probe --all-installs`.
   * *Verified:* the verdict for each exe.
3. **Recolour and re-slice**
   * *Simulates:* changing an AMS colour and checking the plate render.
   * *Operations:* make-test → set-filament → slice → thumbnails.
   * *Verified:* `slice_info` records the new colour; the thumbnails are PNGs.

### Plan for 1.1.0 (list lengths, retarget, stopped runs, printer)

| File | Kind | Tests |
|------|------|-------|
| `test_filaments.py` | Unit: list-length lint, preset inheritance on a small profile tree, retarget, G-code settings, plate sheet | in CI |
| `test_watch.py` | Unit: dialog, stall and timeout detection with a stand-in executable; the stop command matches only this run | in CI |
| `test_printer.py` | Status, matching, refusals, upload and start against fakes. One test uses the real `cli-anything-homeassistant` command against a fake server; it is skipped when that is not installed (CI) | in CI |
| `test_full_e2e.py` | + `TestStoppedRuns`, `TestRetargetReal` on the real Bambu Studio | local |

* **No test reaches a real printer or Home Assistant.** `conftest.py` points the HA connection at a
  closed port; `fakes.py` holds the fake FTPS server (implicit TLS, certificates made at run time)
  and the fake HA server.
* **Real slices run one at a time.** Before each one the tests wait until no other
  `bambu-studio.exe --slice` runs on the PC.
* **The access code must not leak:** every printer test checks the output; the fake server
  repeats a wrong password in its error on purpose.

## Part 2 — Test results, 1.1.0

Run on 2026-12-26: WSL2, Bambu Studio 02.09.02.62 (installed) and 02.07.01.62 (portable).

| Suite | Tests | Passed | Time |
|-------|-------|--------|------|
| Unit (`-m "not integration"`), Python 3.12 and 3.10 | 179 | 179 | ~21 s |
| Integration, real Bambu Studio | 24 | 24 | 126 s, with waits for other slices on the PC |
| **Total** | **203** | **203 (100%)** | |

All 96 tests of 1.0.0 are included and pass. Unit coverage is 78% (CI floor 60%).

```
cli_anything/bambustudio/tests/test_full_e2e.py::TestDiscovery::test_both_versions_found PASSED
cli_anything/bambustudio/tests/test_full_e2e.py::TestKnownGood207::test_cat_slices_in_four_colours PASSED
cli_anything/bambustudio/tests/test_full_e2e.py::TestRegression209::test_cat_collapse_detected PASSED
cli_anything/bambustudio/tests/test_full_e2e.py::TestRegression209::test_fix_feature_filaments_restores_colours PASSED
cli_anything/bambustudio/tests/test_full_e2e.py::TestProgrammaticFixture::test_two_colour[02.09-0-expected0] PASSED
cli_anything/bambustudio/tests/test_full_e2e.py::TestProgrammaticFixture::test_two_colour[02.09-1-expected1] PASSED
cli_anything/bambustudio/tests/test_full_e2e.py::TestProgrammaticFixture::test_two_colour[02.07-0-expected2] PASSED
cli_anything/bambustudio/tests/test_full_e2e.py::TestProgrammaticFixture::test_two_colour[02.07-1-expected3] PASSED
cli_anything/bambustudio/tests/test_full_e2e.py::TestProbe::test_probe_207_ok PASSED
cli_anything/bambustudio/tests/test_full_e2e.py::TestProbe::test_probe_209_regression PASSED
cli_anything/bambustudio/tests/test_full_e2e.py::TestWorkflow::test_recolour_fix_slice_thumbnails_verify PASSED
cli_anything/bambustudio/tests/test_full_e2e.py::TestStoppedRuns::test_window_is_reported_and_only_this_run_stopped PASSED
cli_anything/bambustudio/tests/test_full_e2e.py::TestStoppedRuns::test_killed_command_leaves_no_slicer_behind PASSED
cli_anything/bambustudio/tests/test_full_e2e.py::TestRetargetReal::test_retarget_slice_and_check_gcode PASSED
cli_anything/bambustudio/tests/test_full_e2e.py::TestRetargetReal::test_incomplete_self_index_really_uses_slot_1 PASSED
cli_anything/bambustudio/tests/test_full_e2e.py::TestPreview::test_capture_and_latest PASSED
cli_anything/bambustudio/tests/test_full_e2e.py::TestCLISubprocess::test_help PASSED
cli_anything/bambustudio/tests/test_full_e2e.py::TestCLISubprocess::test_project_info_json PASSED
cli_anything/bambustudio/tests/test_full_e2e.py::TestCLISubprocess::test_exe_list_json PASSED
cli_anything/bambustudio/tests/test_full_e2e.py::TestCLISubprocess::test_slice_209_exits_3 PASSED
cli_anything/bambustudio/tests/test_full_e2e.py::TestCLISubprocess::test_slice_207_exits_0 PASSED
cli_anything/bambustudio/tests/test_full_e2e.py::TestCLISubprocess::test_slice_209_with_fix_exits_0 PASSED
cli_anything/bambustudio/tests/test_full_e2e.py::TestCLISubprocess::test_doctor_probe_all PASSED
cli_anything/bambustudio/tests/test_full_e2e.py::TestCLISubprocess::test_full_cli_workflow PASSED
```

**Proved on the real slicer**

* A project with a short `inherits_group` opens "Bambu Studio - Out of Memory" on 02.09. The run
  is stopped after 2 to 5 s with the window's title and text, exactly one Windows process is
  stopped, and none of this run is left. The same holds when the command gets SIGTERM.
* A retargeted project (PLA Matte, one slot added, bed 45, 4 walls) slices with "Success." and
  the G-code commands bed 45 and nozzle 220.
* With an incomplete `filament_self_index` or `filament_extruder_variant`, slot 2 prints at slot
  1's temperature although the slicer says "Success."; with both complete it does not.
* By hand: `printer status` and `printer check` read a real printer through Home Assistant.

**Proved only against fakes**

* `printer upload` and `printer start`. Not known until the first real use: whether the
  certificate shipped with Bambu Studio verifies the printer's TLS certificate, and whether the
  certificate's name is the serial number. If not, the upload stops before the code is sent.
* Stall detection (no CPU time) has not been seen on a real slicer run.

## Results of 1.0.0 (2026-12-01)

Run on 2026-12-01: WSL2 (Linux 6.18 microsoft), Python 3.12, Bambu Studio
02.09.02.62 (installed) and 02.07.01.62 (portable). The command was:

```bash
CLI_ANYTHING_FORCE_INSTALLED=1 ~/.venvs/cli-anything-bambustudio/bin/python -m pytest cli_anything/bambustudio/tests -v --tb=no
```

The subprocess tests used the installed command (`[_resolve_cli] Using installed
command: ~/.local/bin/cli-anything-bambustudio`).

```
cli_anything/bambustudio/tests/test_core.py::TestThreeMF::test_rejects_non_zip PASSED [  1%]
cli_anything/bambustudio/tests/test_core.py::TestThreeMF::test_rejects_missing_model PASSED [  2%]
cli_anything/bambustudio/tests/test_core.py::TestThreeMF::test_missing_file PASSED [  3%]
cli_anything/bambustudio/tests/test_core.py::TestThreeMF::test_parse_model_settings PASSED [  4%]
cli_anything/bambustudio/tests/test_core.py::TestThreeMF::test_parse_slice_info PASSED [  5%]
cli_anything/bambustudio/tests/test_core.py::TestThreeMF::test_parse_application PASSED [  6%]
cli_anything/bambustudio/tests/test_core.py::TestThreeMF::test_roundtrip_preserves_untouched_entries PASSED [  7%]
cli_anything/bambustudio/tests/test_core.py::TestThreeMF::test_painted_and_components PASSED [  8%]
cli_anything/bambustudio/tests/test_core.py::TestThreeMF::test_snapshot_is_valid_zip PASSED [  9%]
cli_anything/bambustudio/tests/test_core.py::TestThreeMF::test_no_model_settings PASSED [ 10%]
cli_anything/bambustudio/tests/test_core.py::TestProject::test_filament_count_and_table PASSED [ 11%]
cli_anything/bambustudio/tests/test_core.py::TestProject::test_resolution_mirrors_importer PASSED [ 12%]
cli_anything/bambustudio/tests/test_core.py::TestProject::test_plate_assignment_excludes_negative_and_plain_modifiers PASSED [ 13%]
cli_anything/bambustudio/tests/test_core.py::TestProject::test_feature_filament_overrides_counted PASSED [ 14%]
cli_anything/bambustudio/tests/test_core.py::TestProject::test_info_and_global_lint PASSED [ 15%]
cli_anything/bambustudio/tests/test_core.py::TestProject::test_no_global_lint_when_zero PASSED [ 16%]
cli_anything/bambustudio/tests/test_core.py::TestProject::test_global_out_of_range_ignored PASSED [ 17%]
cli_anything/bambustudio/tests/test_core.py::TestProject::test_set_filament PASSED [ 18%]
cli_anything/bambustudio/tests/test_core.py::TestProject::test_set_filament_errors[kwargs0-out of range] PASSED [ 19%]
cli_anything/bambustudio/tests/test_core.py::TestProject::test_set_filament_errors[kwargs1-#RRGGBB] PASSED [ 20%]
cli_anything/bambustudio/tests/test_core.py::TestProject::test_set_filament_errors[kwargs2-nothing to change] PASSED [ 21%]
cli_anything/bambustudio/tests/test_core.py::TestProject::test_set_extruder_part_and_object PASSED [ 22%]
cli_anything/bambustudio/tests/test_core.py::TestProject::test_set_extruder_errors[args0-no object] PASSED [ 23%]
cli_anything/bambustudio/tests/test_core.py::TestProject::test_set_extruder_errors[args1-no part] PASSED [ 25%]
cli_anything/bambustudio/tests/test_core.py::TestProject::test_set_extruder_errors[args2-out of range] PASSED [ 26%]
cli_anything/bambustudio/tests/test_core.py::TestProject::test_set_setting_scalar_list_index PASSED [ 27%]
cli_anything/bambustudio/tests/test_core.py::TestProject::test_set_setting_errors[nope-1-None-not in project_settings] PASSED [ 28%]
cli_anything/bambustudio/tests/test_core.py::TestProject::test_set_setting_errors[filament_type-PLA-None-comma-separated] PASSED [ 29%]
cli_anything/bambustudio/tests/test_core.py::TestProject::test_set_setting_errors[filament_type-PLA-9-out of range] PASSED [ 30%]
cli_anything/bambustudio/tests/test_core.py::TestProject::test_set_setting_errors[layer_height-0.1-0-only applies to list] PASSED [ 31%]
cli_anything/bambustudio/tests/test_core.py::TestProject::test_get_setting_missing PASSED [ 32%]
cli_anything/bambustudio/tests/test_core.py::TestProject::test_fix_feature_filaments_idempotent PASSED [ 33%]
cli_anything/bambustudio/tests/test_core.py::TestProject::test_rename_plate PASSED [ 34%]
cli_anything/bambustudio/tests/test_core.py::TestVerify::test_used_from_result_drops_zero_grams PASSED [ 35%]
cli_anything/bambustudio/tests/test_core.py::TestVerify::test_used_from_slice_info PASSED [ 36%]
cli_anything/bambustudio/tests/test_core.py::TestVerify::test_ok PASSED  [ 37%]
cli_anything/bambustudio/tests/test_core.py::TestVerify::test_collapse_with_global_cause PASSED [ 38%]
cli_anything/bambustudio/tests/test_core.py::TestVerify::test_collapse_unknown_cause PASSED [ 39%]
cli_anything/bambustudio/tests/test_core.py::TestVerify::test_slice_info_fallback_and_mismatch PASSED [ 40%]
cli_anything/bambustudio/tests/test_core.py::TestVerify::test_nothing_to_verify PASSED [ 41%]
cli_anything/bambustudio/tests/test_core.py::TestBackend::test_to_windows_path PASSED [ 42%]
cli_anything/bambustudio/tests/test_core.py::TestBackend::test_on_windows_drive PASSED [ 43%]
cli_anything/bambustudio/tests/test_core.py::TestBackend::test_pe_version PASSED [ 44%]
cli_anything/bambustudio/tests/test_core.py::TestBackend::test_version_from_filename PASSED [ 45%]
cli_anything/bambustudio/tests/test_core.py::TestBackend::test_version_helpers PASSED [ 46%]
cli_anything/bambustudio/tests/test_core.py::TestBackend::test_supports_datadir PASSED [ 47%]
cli_anything/bambustudio/tests/test_core.py::TestBackend::test_resolve_explicit_and_env PASSED [ 48%]
cli_anything/bambustudio/tests/test_core.py::TestBackend::test_resolve_config PASSED [ 50%]
cli_anything/bambustudio/tests/test_core.py::TestBackend::test_resolve_by_version PASSED [ 51%]
cli_anything/bambustudio/tests/test_core.py::TestBackend::test_search_dirs PASSED [ 52%]
cli_anything/bambustudio/tests/test_core.py::TestBackend::test_error_table_and_paths PASSED [ 53%]
cli_anything/bambustudio/tests/test_core.py::TestBackend::test_resolve_workdir_refuses_linux_path_for_windows_exe PASSED [ 54%]
cli_anything/bambustudio/tests/test_core.py::TestBackend::test_resolve_datadir PASSED [ 55%]
cli_anything/bambustudio/tests/test_core.py::TestConfig::test_defaults_and_set PASSED [ 56%]
cli_anything/bambustudio/tests/test_core.py::TestConfig::test_bad_values PASSED [ 57%]
cli_anything/bambustudio/tests/test_core.py::TestConfig::test_corrupt_config PASSED [ 58%]
cli_anything/bambustudio/tests/test_core.py::TestFixture::test_builds_valid_project PASSED [ 59%]
cli_anything/bambustudio/tests/test_core.py::TestFixture::test_box_mesh_is_closed PASSED [ 60%]
cli_anything/bambustudio/tests/test_core.py::TestInspect::test_gcode_summary PASSED [ 61%]
cli_anything/bambustudio/tests/test_core.py::TestInspect::test_inspect_sliced PASSED [ 62%]
cli_anything/bambustudio/tests/test_core.py::TestInspect::test_extract_thumbnails_and_gcode PASSED [ 63%]
cli_anything/bambustudio/tests/test_core.py::TestInspect::test_thumbnails_missing PASSED [ 64%]
cli_anything/bambustudio/tests/test_core.py::TestInspect::test_read_result PASSED [ 65%]
cli_anything/bambustudio/tests/test_core.py::TestSession::test_undo_redo PASSED [ 66%]
cli_anything/bambustudio/tests/test_core.py::TestSession::test_open_missing PASSED [ 67%]
cli_anything/bambustudio/tests/test_core.py::TestSlicerHelpers::test_hms_and_stem PASSED [ 68%]
cli_anything/bambustudio/tests/test_core.py::TestSlicerHelpers::test_summarise_result PASSED [ 69%]
cli_anything/bambustudio/tests/test_core.py::TestSlicerHelpers::test_bad_plate PASSED [ 70%]
cli_anything/bambustudio/tests/test_core.py::TestCLIInProcess::test_project_info_json PASSED [ 71%]
cli_anything/bambustudio/tests/test_core.py::TestCLIInProcess::test_lint_exit_code PASSED [ 72%]
cli_anything/bambustudio/tests/test_core.py::TestCLIInProcess::test_set_filament_and_fix PASSED [ 73%]
cli_anything/bambustudio/tests/test_core.py::TestCLIInProcess::test_make_test_and_plates PASSED [ 75%]
cli_anything/bambustudio/tests/test_core.py::TestCLIInProcess::test_verify_collapse_exit_3 PASSED [ 76%]
cli_anything/bambustudio/tests/test_core.py::TestCLIInProcess::test_config_and_recipes PASSED [ 77%]
cli_anything/bambustudio/tests/test_core.py::TestCLIInProcess::test_missing_file_is_usage_error PASSED [ 78%]
cli_anything/bambustudio/tests/test_core.py::TestCLIInProcess::test_repl_injects_open_project PASSED [ 79%]
cli_anything/bambustudio/tests/test_full_e2e.py::TestDiscovery::test_both_versions_found PASSED [ 80%]
cli_anything/bambustudio/tests/test_full_e2e.py::TestKnownGood207::test_cat_slices_in_four_colours PASSED [ 81%]
cli_anything/bambustudio/tests/test_full_e2e.py::TestRegression209::test_cat_collapse_detected PASSED [ 82%]
cli_anything/bambustudio/tests/test_full_e2e.py::TestRegression209::test_fix_feature_filaments_restores_colours PASSED [ 83%]
cli_anything/bambustudio/tests/test_full_e2e.py::TestProgrammaticFixture::test_two_colour[02.09-0-expected0] PASSED [ 84%]
cli_anything/bambustudio/tests/test_full_e2e.py::TestProgrammaticFixture::test_two_colour[02.09-1-expected1] PASSED [ 85%]
cli_anything/bambustudio/tests/test_full_e2e.py::TestProgrammaticFixture::test_two_colour[02.07-0-expected2] PASSED [ 86%]
cli_anything/bambustudio/tests/test_full_e2e.py::TestProgrammaticFixture::test_two_colour[02.07-1-expected3] PASSED [ 87%]
cli_anything/bambustudio/tests/test_full_e2e.py::TestProbe::test_probe_207_ok PASSED [ 88%]
cli_anything/bambustudio/tests/test_full_e2e.py::TestProbe::test_probe_209_regression PASSED [ 89%]
cli_anything/bambustudio/tests/test_full_e2e.py::TestWorkflow::test_recolour_fix_slice_thumbnails_verify PASSED [ 90%]
cli_anything/bambustudio/tests/test_full_e2e.py::TestPreview::test_capture_and_latest PASSED [ 91%]
cli_anything/bambustudio/tests/test_full_e2e.py::TestCLISubprocess::test_help PASSED [ 92%]
cli_anything/bambustudio/tests/test_full_e2e.py::TestCLISubprocess::test_project_info_json PASSED [ 93%]
cli_anything/bambustudio/tests/test_full_e2e.py::TestCLISubprocess::test_exe_list_json PASSED [ 94%]
cli_anything/bambustudio/tests/test_full_e2e.py::TestCLISubprocess::test_slice_209_exits_3 PASSED [ 95%]
cli_anything/bambustudio/tests/test_full_e2e.py::TestCLISubprocess::test_slice_207_exits_0 PASSED [ 96%]
cli_anything/bambustudio/tests/test_full_e2e.py::TestCLISubprocess::test_slice_209_with_fix_exits_0 PASSED [ 97%]
cli_anything/bambustudio/tests/test_full_e2e.py::TestCLISubprocess::test_doctor_probe_all PASSED [ 98%]
cli_anything/bambustudio/tests/test_full_e2e.py::TestCLISubprocess::test_full_cli_workflow PASSED [100%]
======================== 96 passed in 63.94s (0:01:03) =========================
```

### Summary

| Suite | Tests | Passed | Time |
|-------|-------|--------|------|
| `test_core.py` (unit, CI) | 76 | 76 | ~2.5 s |
| `test_full_e2e.py` (integration, real Bambu Studio) | 20 | 20 | ~60–80 s |
| **Total** | **96** | **96 (100%)** | ~64 s |

Unit-only coverage (`-m "not integration"`, with the vendored `repl_skin.py` omitted) is
65%. The CI floor is 60%.

### What the E2E run proved

* 02.07.01.62 slices `fixtures/cat.3mf` with filaments 1–4 and 9 changes. The export holds
  `slice_info.config`, PNG plate renders and G-code (tools 1–4).
* 02.09.02.62 slices the same file as "Success." on filament 1 only. The harness reports
  COLOUR COLLAPSE (missing [2, 3, 4]), names `wall_filament=1` as the cause, and the CLI
  exits 3.
* With `--fix-feature-filaments`, 02.09.02.62 gives filaments 1–4 and 9 changes, and the
  source file is byte-identical afterwards.
* With the generated 2-colour fixture, 02.09 gives [1, 2] for the control and [1] for the
  trigger (global = 1). 02.07 gives [1, 2] for both. The probe verdicts are `ok` (02.07) and
  `global-feature-override` (02.09).
* Preview bundles contain real Bambu PNG renders, and a second capture comes from the cache.

### Coverage notes and gaps

* MMU-painted colours are detected but not decoded, so the collapse check covers only
  part and object filaments.
* The REPL is covered by `_inject_project` unit tests and a manual piped session. There is
  no pty-driven test.
* The `--arg` pass-through (for example `--load-settings`, `--load-filaments`) is not
  E2E-tested. Older versions reportedly exit 5 with those options alongside a project 3MF.
* A native Linux `bambu-studio` / AppImage backend is supported by the code paths, but
  it has not been run.
