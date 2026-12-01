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
  colour collapse).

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

## Not implemented / limits

* MMU paint (`paint_color`) is detected but not decoded into filament ids.
* There are no mesh operations (add, scale or arrange objects). The CLI's own `--arrange`,
  `--orient` and `--scale` can be passed with `--arg`, but they are untested here.
* Adding or removing filament slots is not supported; only existing slots are edited.
* The `--load-settings` / `--load-filaments` pass-through is not wrapped in typed options.
