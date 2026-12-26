---
name: "cli-anything-bambustudio"
description: "Drive the real Bambu Studio slicer from the shell: inspect and edit project 3MFs (plates, parts, filament slots, settings), slice with a chosen bambu-studio version (02.07 / 02.09 / any install or portable copy), and VERIFY after every slice that the filaments the parts are assigned are the filaments actually used. Bambu Studio 02.09 says Success while collapsing multi-colour projects onto filament 1 when project_settings carries a global wall/sparse/solid_infill_filament > 0; this harness exits 3 with the cause and a one-command fix (fix-feature-filaments). Also: per-plate time/grams/filament changes, thumbnails, G-code extraction, a regression probe for any exe, preview bundles. Swap the filament preset of a project (PETG file to PLA Matte, bed 45 C, add or remove slots), check the final G-code against what was asked, make one picture of all plates, and print: printer and AMS status, does a sliced file fit the loaded filament (ams_mapping), upload over FTPS and start through Home Assistant."
---

# cli-anything-bambustudio

A command-line harness for **Bambu Studio**. It reads and edits Bambu project 3MFs directly. It slices them with the **real** `bambu-studio` executable of your choice. After **every** slice it checks that the filaments the parts are assigned to are the filaments the slicer actually used.

## Installation

This CLI is installed as part of the cli-anything-bambustudio package:

```bash
pip install -e .   # from the repo; symlink the entry point into ~/.local/bin
```

**Prerequisites:**
- Python 3.10+
- Bambu Studio installed (Windows build under WSL2, or a Linux build/AppImage). It is a hard
  dependency: every slice is the real `bambu-studio --slice`. Check with `cli-anything-bambustudio doctor`.

## Usage

### Basic Commands

```bash
# Show help
cli-anything-bambustudio --help

# Start interactive REPL mode
cli-anything-bambustudio

# What is in a project (plates, parts -> filament, filaments, lint)
cli-anything-bambustudio project info model.3mf

# Slice every plate and verify colours (exit 3 = COLOUR COLLAPSE)
cli-anything-bambustudio --json slice model.3mf --plate all -o out/

# Pick the Bambu Studio version
cli-anything-bambustudio exe list
cli-anything-bambustudio --bs-version 02.07 slice model.3mf -o out/
```

## Command Groups

### Cli

Bambu Studio harness: inspect/edit project 3MFs, slice with the real slicer, verify colours.

| Command | Description |
|---------|-------------|
| `slice` | Slice with the real Bambu Studio, then verify the colour assignment (exit 3 on collapse). |
| `verify` | Check an existing slice (a .gcode.3mf or result.json) against FILE's part filaments (exit 3 on collapse). |
| `doctor` | Environment checks: installs, versions, workdir, datadir; optional regression probe. |
| `repl` | Interactive mode (default when no command is given). |

### Project

Read and edit a project 3MF (plates, objects, parts, filaments, settings).

| Command | Description |
|---------|-------------|
| `info` | Plates, objects, parts with their filament, filaments, printer, prime tower, lint. |
| `lint` | Problems that would make a slice diverge from the assigned colours (exit 5 on errors). |
| `filaments` | Filament slots: colour, type, preset. |
| `plates` | Plates with their objects and assigned filaments. |
| `set-filament` | Change a filament slot's colour / type / preset. |
| `set-extruder` | Assign an object (or one --part of it) to a filament slot (0 = inherit). |
| `get-setting` | Read one key from project_settings.config. |
| `set-setting` | Set a project_settings.config key (lists: comma-separated or --index). |
| `fix-feature-filaments` | Zero global wall/sparse/solid filament so part colours survive Bambu Studio 02.09+. |
| `retarget` | Swap the whole filament preset, add or remove slots, override values (bed, nozzle, any setting). |
| `rename-plate` | Rename a plate. |
| `make-test` | Write a tiny multi-colour test project (boxes on an X1C plate). |

### Inspect

Read sliced exports (.gcode.3mf) and result.json without re-slicing.

| Command | Description |
|---------|-------------|
| `info` | Plates, per-plate time/weight/filaments, thumbnails, G-code presence, verification. |
| `thumbnails` | Extract Bambu Studio's own plate renders from a sliced 3MF. |
| `gcode` | Extract one plate's G-code and summarise its tool changes. |
| `result` | Summarise a result.json (optionally verifying it against the project). |
| `settings` | What the final G-code will do; `--expect KEY=VALUE` fails (exit 5) on a difference. |
| `sheet` | One picture of all sliced plates with name, time and weight. |

### Filament

Filament presets of the installed Bambu Studio (names for `project retarget`).

| Command | Description |
|---------|-------------|
| `list` | Preset names containing every given word. |
| `show` | One preset with its inheritance resolved. |

### Printer

The printer, through Home Assistant. `--printer NAME` chooses one.

| Command | Description |
|---------|-------------|
| `status` | State, temperatures, AMS slots with type, colour and remaining amount. Read-only. |
| `check` | Does a sliced file fit the loaded filament? Gives the `ams_mapping` (exit 6 if not). Read-only. |
| `upload` | Copy the sliced file to the printer over FTPS. Needs `--confirm`. |
| `start` | START the print. Needs `--confirm`. |

### Exe

Choose which Bambu Studio executable/version the harness drives.

| Command | Description |
|---------|-------------|
| `list` | Discovered installs (installed + portable + PATH), newest first. |
| `show` | The executable a slice would use right now, and why. |
| `use` | Persist the executable to use: a path, or a version of a discovered install ('' to auto). |
| `probe` | Slice two tiny 2-colour projects to detect the colour-collapse regression (exit 5 if found). |

### Config

Harness settings (exe, workdir, datadir, timeouts, printer).

| Command | Description |
|---------|-------------|
| `show` | Show the harness config and where it lives. |
| `set` | Set a key that `config show` lists. |

### Preview

Publish preview bundles of Bambu Studio's own plate renders (inspect with `cli-hub previews`).

| Command | Description |
|---------|-------------|
| `recipes` | List preview recipes and what they emit. |
| `capture` | Slice if needed, then bundle the plate renders + per-plate summary. |
| `latest` | Newest existing bundle (never renders). |

## Examples

### Slice a multi-colour project safely

```bash
cli-anything-bambustudio project lint cat.3mf          # exit 5: GLOBAL_FEATURE_FILAMENT_OVERRIDE
cli-anything-bambustudio slice cat.3mf -o out/         # exit 3 on 02.09: COLOUR COLLAPSE ... missing [2, 3, 4]
cli-anything-bambustudio project fix-feature-filaments cat.3mf
cli-anything-bambustudio slice cat.3mf -o out/         # OK: colour assignment verified on 2 plate(s)
cli-anything-bambustudio inspect thumbnails out/cat.gcode.3mf -o out/thumbs
```

### Recolour a slot and re-slice

```bash
cli-anything-bambustudio project set-filament model.3mf 3 --colour '#2050C0' --type PLA
cli-anything-bambustudio project set-extruder model.3mf 6 3 --part 2   # object 6, part 2 -> filament 3
cli-anything-bambustudio --json slice model.3mf --plate 1 -o out/
```

### Print a project with the filament that is loaded

```bash
cli-anything-bambustudio --json printer status                    # what is in the AMS
cli-anything-bambustudio project retarget frame.3mf --preset "Bambu PLA Matte @BBL X1C" --bed 45 -o pla.3mf
cli-anything-bambustudio --json slice pla.3mf --plate 1 -o out/
cli-anything-bambustudio --json inspect settings out/pla.gcode.3mf --expect bed=45 --expect type=PLA
cli-anything-bambustudio --json printer check out/pla.gcode.3mf   # read ams_mapping and warnings
# Only when the user has asked for the print:
cli-anything-bambustudio --json printer upload out/pla.gcode.3mf --confirm
cli-anything-bambustudio --json printer start out/pla.gcode.3mf --confirm
```

### Qualify a Bambu Studio install

```bash
cli-anything-bambustudio --json doctor --probe --all-installs   # verdict per exe: ok | global-feature-override | broken
```

### Interactive REPL Session

Start an interactive session with undo/redo support.

```bash
cli-anything-bambustudio
# Enter commands interactively
# Use 'help' to see available commands
# Use 'undo' and 'redo' for history navigation
```

## For AI Agents

1. **Always use `--json`**. On failure, stdout is still JSON (`{"ok": false, "error": ...}` or the
   full slice report) and stderr carries `Error: ...`.
2. **Exit codes matter:** 0 ok · 1 error · 2 usage · **3 COLOUR COLLAPSE** · 4 slicer error
   (`return_code`/`error_name` in the report, or `stopped` when it opened a window or stalled) ·
   5 lint errors / probe regression / `--expect` mismatch · 6 printer check failed or refused.
3. **Never trust `error_string: "Success."` on its own.** Read `verification.ok`,
   `verification.plates[].missing`, `likely_cause` and `fix` in the slice report.
4. Run `project lint` before slicing. A `GLOBAL_FEATURE_FILAMENT_OVERRIDE` error means
   Bambu Studio 02.09+ will collapse the colours. Fix it with `project fix-feature-filaments`
   (this edits the file) or with `slice --fix-feature-filaments` (this edits only the
   staged copy).
5. The source file is never modified by `slice`. Outputs (result.json, plate_N.gcode,
   `<name>.gcode.3mf`) go to `-o DIR`.
6. Under WSL the exe needs a Windows-drive workdir (`config set workdir /mnt/c/...`). The
   harness stages and converts paths itself; do not pass Windows paths in.
7. Per-plate facts are in the report's `plates[]`: `time_s`, `time`, `weight_g`,
   `filament_change_times`, `filaments[{id, grams, colour}]` and `warning_message`.
8. Never edit per-filament lists by hand to add a slot. Use `project retarget`; `project lint`
   shows wrong lengths (`FILAMENT_LIST_LENGTH`, `FILAMENT_INDEX_INCOMPLETE`).
9. `printer upload` and `printer start` act on a real machine. Pass `--confirm` only when the user
   asked for that print, after reading `printer check`. Look at the colours: another colour is a
   warning, not a refusal. Never put the access code on a command line or in a reply; the
   harness reads it from a file, `$BAMBU_ACCESS_CODE` or a configured command.

## Preview (producer vs consumer)

- **Producer:** `cli-anything-bambustudio --json preview capture model.3mf --recipe plates`
  slices if needed, then publishes a `preview-bundle/v1` bundle of Bambu Studio's own plate
  renders (`plate`, `top`) plus a per-plate summary and the colour verdict. A bundle whose
  slice collapsed is `partial`. `preview latest` never renders. Recipes: `plates`, `quick`.
- **Consumer (read-only):** `cli-hub previews inspect <_bundle_dir>` / `html` / `watch` / `open`.
- There is no live or diff mode. Images are never drawn in Python.

## Version

1.1.0