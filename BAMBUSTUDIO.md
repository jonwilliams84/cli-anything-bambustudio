# Bambu Studio — Harness SOP

## TL;DR

Bambu Studio is a C++/wxWidgets slicer built on **libslic3r** (the PrusaSlicer
lineage). It has a real CLI in the same binary (`src/BambuStudio.cpp`, `CLI::run`).
This harness:

1. edits project 3MFs directly (a ZIP holding JSON and XML);
2. slices only by calling the real `bambu-studio --slice`;
3. checks every slice against the colours the parts are assigned. Bambu Studio
   02.09 silently collapses some multi-colour projects to one filament and still
   reports `Success.`.

Source analysed: `bambulab/BambuStudio` (tags `v02.07.01.62`, `v02.08.*`,
`v02.09.01.70`, `v02.09.02.62` and master `cf1945f`, 2026-11-30).

## Phase 1: Codebase analysis

### Backend and CLI entry

* `src/BambuStudio.cpp`, `CLI::run`. Options are defined in
  `src/libslic3r/PrintConfig.cpp`: `CLIActionsConfigDef`, `CLITransformConfigDef`
  and `CLIMiscConfigDef`.
* The options the harness uses:
  * `--slice N`: 0 means all plates.
  * `--outputdir DIR`.
  * `--export-3mf NAME`: a bare name, resolved inside `--outputdir`.
  * `--datadir DIR`: from 02.08.01 only.
  * `--debug N`.
  * `--load-settings` / `--load-filaments` (with `;` separators): pass these through with
    `--arg`.
  * `--allow-newer-file`.
  * `--filament-map`, `--allow-multicolor-oneplate`, `--uptodate` and
    `--min-save` are available through `--arg`.
* Results: `record_exit_reson()` writes `<outputdir>/result.json`. It contains
  `error_string`, `return_code` (the `CLI_*` codes from `src/libslic3r/Utils.hpp`,
  mirrored in `utils/bambustudio_backend.CLI_ERRORS`), `sliced_plates[]` (`id`,
  `total_predication` in seconds, `filament_change_times`, and `filaments[]` with
  `id` and `total_used_g`) and `warning_message`. It also writes `plate_N.gcode`.
* When the input is a 3MF, `--load-filament-ids` and `--clone-objects` are rejected with
  `CLI_INVALID_PARAMS` (`BambuStudio.cpp`: "can not load 3mf when set loaded_filament_ids
  or clone_objects"). `--load-settings` and `--load-filaments` switch the printer and
  filament presets and go through a long compatibility path. A failure there exits with
  `CLI_CONFIG_FILE_ERROR` (-5) and similar codes. The CLI also refuses a file whose
  `Application` version is newer than its own major.minor (`CLI_FILE_VERSION_NOT_SUPPORTED`,
  -24) unless you pass `--allow-newer-file`.

### Data model (3MF), from `src/libslic3r/Format/bbs_3mf.cpp`

| Entry | Format | Harness use |
|-------|--------|-------------|
| `3D/3dmodel.model` | 3MF core XML | `Application` stamp. A stamp starting with `BambuStudio` means "is_bbl_3mf", and only then are the settings loaded. It also holds the top-level objects with `<components>` |
| `3D/Objects/object_N.model` | 3MF mesh XML | MMU paint detection (`paint_color`) |
| `Metadata/project_settings.config` | JSON | Filaments (arrays per slot), printer and process settings, prime tower, **global feature filaments** |
| `Metadata/model_settings.config` | XML | Per-object and per-part `extruder`, subtypes, plates (`plater_id`, `model_instance`) |
| `Metadata/slice_info.config` | XML (sliced exports only) | Per-plate prediction, weight, filaments used, warnings |
| `Metadata/plate_N.png`, `top_N.png`, `pick_N.png`, `plate_N.gcode` | sliced exports only | Thumbnails and G-code |

The importer normalises extruders after load (`bbs_3mf.cpp`, the loop over
`max_filament_id`). An object `extruder` of 0 or above the filament count becomes 1.
A single-volume object drops the volume's own `extruder`. A part above the count
becomes 1. `core/project.resolve_assignment` mirrors these rules.

### The 02.09 colour collapse: root cause

**Symptom:** on 02.09.02.62, `cat.3mf` (four parts assigned to filaments 1–4) slices
as filament 1 only, with 0 changes and `Success.`. On 02.07.01.62 the same file gives
filaments 1–4 and 9 changes.

**Cause:** the project's `project_settings.config` contains

```json
"wall_filament": "1", "sparse_infill_filament": "1", "solid_infill_filament": "1"
```

* 02.07: these per-feature filament options were `comDevelop` (hidden). Region
  resolution used a global value only as a fallback when nothing else set it, and the
  part's `extruder` had already set all three. The globals were therefore inert
  (`PrintObject.cpp@v02.07.01.62`, `region_config_from_model_volume` →
  `resolve_filament_value`, `return previous_value;`, line 3195).
* 02.09: the options became `comAdvanced` (the GUI's "Walls/Infill filament",
  `PrintConfig.cpp@v02.09.02.62:5574`). Region resolution gained this rule:

  ```cpp
  // Nothing set locally: a global feature filament overrides the part extruder.
  if (!has_local_value && volume.is_model_part() && default_or_parent > 0)
      return default_or_parent;
  ```

  (`src/libslic3r/PrintObject.cpp@v02.09.02.62:3885-3887`.)
  `ModelVolume::get_extruders` (`Model.cpp@v02.09.02.62:3466-3477`) falls back to
  `global_filament` in the same way. With all three globals at 1, every wall and every
  infill of every part is printed with filament 1, so the parts' own colours vanish. The
  behaviour is the same in `v02.09.01.70` and absent in `v02.08.04.61`.

**Why the earlier attempts did not help:** prime tower, filament types,
`filament_map`/`filament_map_mode`, `--filament-map`, `--load-filaments`,
`--allow-multicolor-oneplate`, `prefered_filament_map_mode`, and the `Application`
stamp all act after region resolution, or on unrelated logic.

**Fix:** set the three globals to `"0"`, Bambu Studio's own default
(`resources/profiles/BBL/process/fdm_process_common.json`). For per-feature colours,
set them per object or per part instead.
`project fix-feature-filaments` does this. `slice --fix-feature-filaments` does it
on the staged copy only. Verified: `cat.3mf` on 02.09.02.62 then gives filaments
1–4 and 9 changes, the same as 02.07.

### Platform notes (WSL2 + Windows build)

* `bambu-studio.exe` is a GUI-subsystem exe. `--help` and the log produce nothing on a
  captured pipe, so `result.json` is the only channel.
* Inputs, `--outputdir` and `--datadir` must be Windows paths on a Windows drive. The
  harness stages into `workdir/runs/<stamp>-<name>/{in,out}`, converts paths
  (`/mnt/c/...` → `C:\...`), and copies the outputs to `-o`.
* `--export-3mf` with a full path fails with -13 ("Failed exporting 3mf files") even
  though slicing succeeded, so the harness always passes a bare name.
* `--datadir` exists from 02.08.01. On 02.07 it is an unknown option and the CLI
  exits 254 (-2) before slicing. The harness passes it only when the version supports it.
* The version comes from the PE `VS_FIXEDFILEINFO` of `bambu-studio.exe`.
  `BambuStudio.dll` carries none.

## Phase 2: CLI architecture

* **Interaction:** one-shot subcommands, plus a REPL (the default). The REPL keeps the
  open project and an undo/redo stack of file snapshots.
* **State:** the project file is the state, and edits rewrite the ZIP atomically. Harness
  config is in `~/.config/cli-anything-bambustudio/config.json`, saved under a lock.
* **Groups:** `project` (data layer), `slice` + `verify` (backend + check), `inspect`
  (sliced exports), `exe` / `doctor` (version selection, regression probe), `preview`
  (`preview-bundle/v1`), `config`.
* **Output:** human-readable by default; `--json` everywhere; distinct exit codes (3 means
  colour collapse, 6 a failed printer check).

## Verification design

For each sliced plate, *assigned* is the union of the resolved filaments of normal
parts, modifier parts with an explicit extruder, and explicit per-object/per-part feature
filaments. *Used* is the set of `result.json` filament ids with grams > 0, cross-checked
against `slice_info.config` in the export. Any assigned filament missing from *used* is a
COLLAPSE. Extra filaments (supports, globals) are reported but do not fail. MMU-painted
colours are not decoded; painted parts are flagged (`PAINTED_PARTS`) and the check is a
lower bound.

`doctor --probe` / `exe probe` slices two generated 2-part projects. The control has
globals at 0 and the trigger has globals at 1. Verdicts: `ok` (02.07/02.08),
`global-feature-override` (02.09+), `broken` (the control collapses too), `error`.

## Per-filament lists: what a wrong length does

Measured on 2026-12-26 with real slices of a 4-slot project, one list wrong at a time
(n = slots, k = nozzles). `core/filament_layout.py` holds the rules.

| List | Right length | Wrong length on 02.09.02.62 |
|------|--------------|-----------------------------|
| `inherits_group` | n + 2 | modal "Bambu Studio - Out of Memory" window; hangs (02.07: exit 5, no `result.json`) |
| `filament_settings_id` | n | too short: the same window; too long: slices |
| `flush_volumes_matrix` | n² × k | exit 156, `return_code` -100 `CLI_SLICING_ERROR`, on 02.07 too. Not the window |
| `filament_colour` | n (it defines n) | -100 when it differs from the rest |
| `nozzle_temperature`, `filament_type`, `filament_diameter`, `filament_ids`, `flush_volumes_vector` | n (vector 2n) | "Success."; missing slots silently use entry 0 |
| `different_settings_to_system` | n + 2 | slices |
| `filament_self_index` with `filament_extruder_variant` | one entry per slot and nozzle variant | "Success.", but **every slot not found there prints with slot 1's values**, nozzle temperature included |

The last row is the dangerous one. The slicer finds a slot's position in the variant lists
(temperatures, flow, retraction, ...) through *both* `filament_self_index` and
`filament_extruder_variant`. A project with temperatures 211/212/213/214 and either list at
length 1 is printed at 211 throughout. Hand-made projects often have this.

Padding a 3-slot project to 4 by hand breaks several of these at once. The window then comes from
`inherits_group` / `filament_settings_id`; the 9-value matrix alone gives -100.

## Presets

`core/presets.py` reads `resources/profiles` next to the exe. Order of resolution, checked
against `Preset.cpp`: the `inherits` chain, then each `include` file (values equal to the engine
default are skipped), then the preset's own keys. `core/retarget.py` unpacks every per-filament
list into one record per slot, changes the records, and writes all lists back, so lengths cannot
drift apart. Changed keys are listed in `different_settings_to_system`, as the GUI does.

## Watching a run

`bambu-studio.exe` is a GUI program: a modal window blocks the headless run and nothing reaches
stdout. `data/watch_run.ps1` only reads: it finds the process whose command line holds `--slice`
and this run's unique directory name, and reports CPU time, window title and window text each
second. A normal headless slice never has a window title. `run_watched` stops the run after two
readings with a title, after `stall_seconds` without CPU time, or at the timeout, by Windows pid.
Killing the WSL side alone leaves the `.exe` running, so SIGINT, SIGTERM and SIGHUP also stop it.

## Printer side

* **State and start:** Home Assistant, `bambu_lab` integration. One template reads the sensors;
  tray RFID ids, camera tokens, the serial number and the address are never printed.
  `bambu_lab.print_project_file` starts a plate: `ams_mapping` is comma-separated text with one
  entry per project slot, value (AMS - 1) * 4 + slot - 1, or -1 for unused slots.
* **Upload:** implicit FTPS on port 990, user `bblp`, access code as password, data connections
  reuse the TLS session. The size is read back afterwards.

## Gap report (2026-12-26)

Closed in 1.1.0: hangs on a slicer window; wrong list lengths; no change of filament preset or
slot count; no check of the final G-code; no printer side; no picture of all plates.

Open:

* MMU paint is not decoded, so painted slots cannot be removed or renumbered.
* User presets from AppData are not read, only the installed system profiles.
* Purge volumes for new colours are not estimated the way the GUI does it.
* `slice` does not wait for, or warn about, another slice already running on the PC.
* A native Linux Bambu Studio has only the timeout: no window or stall detection.
* Printer: no AMS HT, external spool or two-nozzle mapping; no pause, resume or stop; no
  monitoring until the print ends.
* `project set-setting`, `set-filament` and the other edits leave old G-code in a sliced file; only
  `retarget` drops it.
* `retarget` leaves the `filament_dev_ams_drying_*` lists as they are.
* No check that parts stay clear of the purge area at the front of the bed.

## Not implemented / limits

* MMU paint (`paint_color`) is detected but not decoded into filament ids.
* There are no mesh operations (add, scale or arrange objects). The CLI's own `--arrange`,
  `--orient` and `--scale` can be passed with `--arg`, but they are untested here.
* The `--load-settings` / `--load-filaments` pass-through is not wrapped in typed options.
