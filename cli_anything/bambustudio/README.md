# cli-anything-bambustudio

A command-line harness for **Bambu Studio**. It reads and edits Bambu project 3MFs
directly. It slices them with the **real** `bambu-studio` executable of your choice.
After **every** slice it checks that the filaments the parts are assigned to are the
filaments the slicer actually used.

## Why it exists

Bambu Studio's CLI reports `"error_string": "Success."` and exits 0 even when it has
collapsed a multi-colour project onto one filament. Bambu Studio **02.09** does this
to any project whose `Metadata/project_settings.config` sets a *global*
`wall_filament`, `sparse_infill_filament` or `solid_infill_filament` greater than 0.
Generated and older projects often carry `"1"` there. In 02.09 a global
feature filament overrides every part's own filament
(`src/libslic3r/PrintObject.cpp`, `region_config_from_model_volume`). 02.07 ignored these
globals. When this happens the harness exits **3** with
`COLOUR COLLAPSE: plate N: parts are assigned filaments [...] but the slice used only [...]`,
names the cause, and gives the fix:

```bash
cli-anything-bambustudio project fix-feature-filaments model.3mf   # edit the file
cli-anything-bambustudio slice model.3mf --fix-feature-filaments    # or fix only the staged copy
```

The full analysis is in `BAMBUSTUDIO.md` at the repo root.

## Requirements

* **Bambu Studio** is a hard dependency; the harness never slices in Python.
  Install it from <https://bambulab.com/en/download/studio>, or unpack a portable
  release from <https://github.com/bambulab/BambuStudio/releases>.
* Python ≥ 3.10.
* **WSL2 + Windows Bambu Studio** is supported and tested. The harness converts paths
  to Windows form and stages all work on a Windows drive (the default is
  `/mnt/c/Users/<you>/bambustudio-harness-work`). A native Linux `bambu-studio` or
  AppImage also works; give it with `--exe`.

## Install

```bash
python3 -m venv ~/.venvs/cli-anything-bambustudio
~/.venvs/cli-anything-bambustudio/bin/pip install -e .
ln -sf ~/.venvs/cli-anything-bambustudio/bin/cli-anything-bambustudio ~/.local/bin/
cli-anything-bambustudio doctor --probe --all-installs
```

## Choosing the Bambu Studio version

The harness picks the executable in this order:
`--exe PATH` > `--bs-version 02.07` > `$BAMBUSTUDIO_EXE` > config (`exe use`) > the newest install it finds.

It searches `Program Files`, `%LOCALAPPDATA%\Programs`, unpacked portable copies at
`C:\Users\*\bambu*\`, `PATH`, `/opt`, `~/Applications/*.AppImage`, and any
directories in `$BAMBUSTUDIO_SEARCH_DIRS`. It reads the version from the exe's PE
version resource.

```bash
cli-anything-bambustudio exe list            # * marks the active one
cli-anything-bambustudio exe use 02.07       # persist a discovered version (or a path)
cli-anything-bambustudio --bs-version 02.09 slice model.3mf
cli-anything-bambustudio exe probe           # regression probe for the active exe (exit 5 if it collapses)
```

Runs use an isolated `--datadir` inside the workdir, so your AppData profile is never
touched. Versions before 02.08.01 do not have `--datadir`, so with those the default
profile directory is used.

## Commands

| Group | Commands |
|-------|----------|
| `project` | `info`, `lint`, `plates`, `filaments`, `set-filament SLOT --colour/--type/--preset`, `set-extruder OBJ N [--part ID]`, `get-setting`, `set-setting KEY VALUE [--index] [--create]`, `fix-feature-filaments`, `rename-plate`, `make-test` |
| `slice` | `slice FILE [--plate N\|all] [-o DIR] [--fix-feature-filaments] [--allow-collapse] [--arg RAW]...` |
| `verify` | `verify FILE SLICED` (SLICED is a `.gcode.3mf` or a `result.json`) |
| `inspect` | `info`, `thumbnails -o DIR [--plate N] [--kind plate\|small\|no_light\|top\|pick]`, `gcode --plate N -o FILE`, `result RESULT.json [--project FILE]` |
| `exe` | `list`, `show`, `use PATH\|VERSION`, `probe` |
| `doctor` | environment checks; `--probe [--all-installs]` |
| `preview` | `recipes`, `capture FILE [--recipe plates\|quick]`, `latest` |
| `config` | `show`, `set exe\|workdir\|datadir\|timeout VALUE` |
| `repl` | interactive mode (the default with no command); `open FILE`, `undo`, `redo`, `status` |

Every command takes `--json`. Mutations write in place, or to `-o OUT`.

**Exit codes:** 0 ok · 1 error · 2 usage · **3 colour collapse** · 4 slicer error
(non-zero `result.json` `return_code`) · 5 lint errors or the probe found a regression.

## Examples

```bash
cli-anything-bambustudio project info cat.3mf
cli-anything-bambustudio project lint cat.3mf             # flags GLOBAL_FEATURE_FILAMENT_OVERRIDE
cli-anything-bambustudio project set-filament cat.3mf 2 --colour '#A9551D' --type PLA
cli-anything-bambustudio --json slice cat.3mf --plate all -o out/
cli-anything-bambustudio inspect info out/cat.gcode.3mf
cli-anything-bambustudio inspect thumbnails out/cat.gcode.3mf -o out/thumbs --kind plate --kind top
cli-anything-bambustudio verify cat.3mf out/cat.gcode.3mf
```

`slice` reports, for each plate, the time, grams, filament changes, the filaments used
with their colours, and any warnings. It then prints `OK:` or `FAIL: COLOUR COLLAPSE`.

## Preview

* **Producer:** `cli-anything-bambustudio preview capture model.3mf --recipe plates`
  publishes a `preview-bundle/v1` bundle. The bundle holds Bambu Studio's own plate
  renders (`Metadata/plate_N.png`, `top_N.png`) plus a per-plate summary (time, weight,
  filaments) and the colour verdict. If the input is not sliced yet, the harness slices
  it with the real backend first. Repeated captures of an unchanged file are served from
  cache. `preview latest` never renders.
* **Consumer:** `cli-hub previews inspect <bundle_dir>` (and `html`, `watch`, `open`).
  This is read-only.
* Nothing is drawn in Python. A bundle whose slice collapsed colours is marked
  `partial`, with the collapse message in `warnings`.

## Tests

```bash
cd <repo>
CLI_ANYTHING_FORCE_INSTALLED=1 ~/.venvs/cli-anything-bambustudio/bin/python -m pytest cli_anything/bambustudio/tests -v -s
```

`test_full_e2e.py` (marked `integration`) needs both 02.07.01.62 and 02.09.x installed,
because it uses 02.07 as the known-good backend. CI runs `-m "not integration"`. Results
are in `tests/TEST.md`.
