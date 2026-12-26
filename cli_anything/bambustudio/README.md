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
| `project retarget` | `--preset NAME`, `--slot N=PRESET`, `--colour N=#HEX`, `--add '#HEX[=PRESET]'`, `--remove N`, `--reassign N=M`, `--bed C`, `--nozzle C`, `--bed-type NAME`, `--set KEY=VALUE`, `--flush-volume MM3` |
| `filament` | `list [WORDS]`, `show NAME` (presets of the installed Bambu Studio, inheritance resolved) |
| `slice` | `slice FILE [--plate N\|all] [-o DIR] [--fix-feature-filaments] [--allow-collapse] [--ignore-lint] [--arg RAW]...` |
| `verify` | `verify FILE SLICED` (SLICED is a `.gcode.3mf` or a `result.json`) |
| `inspect` | `info`, `thumbnails -o DIR [--plate N] [--kind plate\|small\|no_light\|top\|pick]`, `gcode --plate N -o FILE`, `result RESULT.json [--project FILE]`, `settings FILE [--plate N] [--expect KEY=VALUE]...`, `sheet FILE -o OUT.png` |
| `printer` | `status`, `check FILE`, `upload FILE --confirm`, `start FILE --confirm` (see [Printer](#printer)) |
| `exe` | `list`, `show`, `use PATH\|VERSION`, `probe` |
| `doctor` | environment checks; `--probe [--all-installs]` |
| `preview` | `recipes`, `capture FILE [--recipe plates\|quick]`, `latest` |
| `config` | `show`, `set KEY VALUE` (`exe`, `workdir`, `datadir`, `timeout`, `stall_seconds`, `ha_cli`, `printer`, `printer_...`) |
| `repl` | interactive mode (the default with no command); `open FILE`, `undo`, `redo`, `status` |

Every command takes `--json`. Mutations write in place, or to `-o OUT`.

**Exit codes:** 0 ok · 1 error · 2 usage · **3 colour collapse** · 4 slicer error
(non-zero `result.json` `return_code`, or the run was stopped) · 5 lint errors, a probe
regression, or a G-code value that is not the `--expect` one · 6 the printer check failed or the
printer refused.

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

## Print with the filament that is loaded

```bash
cli-anything-bambustudio filament list matte x1c                  # find the preset name
cli-anything-bambustudio project retarget frame.3mf --preset "Bambu PLA Matte @BBL X1C" --bed 45 -o pla.3mf
cli-anything-bambustudio slice pla.3mf --plate 1 -o out/
cli-anything-bambustudio inspect settings out/pla.gcode.3mf --expect bed=45 --expect type=PLA --expect nozzle=220
```

* `retarget` replaces the **whole** preset, not only the temperatures. It writes every
  per-filament list and the purge matrix with the right length, keeps the slots you do not name,
  and lists your changes the way Bambu Studio does. It drops old G-code from the file, because
  that was made for the old filament. Slot numbers are the ones before the change.
* Removing a slot that parts use needs `--reassign N=M`. Slots used by MMU paint cannot be removed.
* Purge volumes of new slot pairs are copied from the largest existing one, or set with
  `--flush-volume`. Bambu Studio's own colour-based estimate is not computed.
* `inspect settings` reads the final G-code: the settings block and the temperatures that are
  really commanded. `--expect bed=45` checks both.

## When Bambu Studio cannot finish

Wrong list lengths in a project make Bambu Studio 02.09 open a "Bambu Studio - Out of Memory"
window, which a headless run can never answer. `slice` now refuses such a file with the name of
the list. If a window opens anyway, or the process stops using CPU time, the run is stopped within
seconds (stall: `stall_seconds`), with exit 4 and the window's title and text. The harness finds
the Windows process by the unique run directory on its command line together with `--slice`, so it
never touches a Bambu Studio window or somebody else's slice. A SIGKILL of the harness itself
cannot be caught; the `.exe` then keeps running.

## Printer

State and the start command go through Home Assistant (integration `bambu_lab`, reached with
`cli-anything-homeassistant`, which holds the server URL and
token). Files go straight to the printer over FTPS.

```bash
cli-anything-bambustudio printer status
cli-anything-bambustudio printer check out/pla.gcode.3mf          # exit 6 if it does not fit
cli-anything-bambustudio printer upload out/pla.gcode.3mf --confirm
cli-anything-bambustudio printer start out/pla.gcode.3mf --confirm
```

* `check` gives each filament an AMS slot of the same type, preferring enough filament, then the
  same Bambu filament, then the nearest colour, and prints the `ams_mapping`. Problems: no slot of
  that type, too little left (`--allow-short` accepts it), another printer model or nozzle size.
  Another colour, or an unknown amount, is a warning.
* `upload` and `start` run the same check and also refuse when the printer is not idle. Without
  `--confirm` they show the plan, change nothing and exit 2. `upload` never starts a print.
  `start` compares the size of the printer's copy with your file, sends the command, then waits
  until the printer reports that it began (`--wait`).
* **Access code:** taken from the first of `--access-code-file PATH`, `$BAMBU_ACCESS_CODE`,
  `config set printer_access_code_file PATH`, `config set printer_access_code_command 'COMMAND'`
  (any command that prints the code, such as a password store's). It is never printed, logged or
  stored, and there is no option to type it on the command line. A file that other users can read
  is refused.
* **TLS:** the printer's certificate is checked against the CA file that ships with Bambu Studio
  (or `printer_ca_file`) and its name against the serial number in Home Assistant, before the code
  is sent. `--no-verify-tls` turns this off. The check has only been tested against a fake
  server; see `tests/TEST.md`.
* Not supported: AMS HT, the external spool, printers with two nozzles.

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

Tests never reach a real printer: Home Assistant and the FTPS server are fakes (`tests/fakes.py`).

```bash
cd <repo>
CLI_ANYTHING_FORCE_INSTALLED=1 ~/.venvs/cli-anything-bambustudio/bin/python -m pytest cli_anything/bambustudio/tests -v -s
```

`test_full_e2e.py` (marked `integration`) needs both 02.07.01.62 and 02.09.x installed,
because it uses 02.07 as the known-good backend. CI runs `-m "not integration"`. Results
are in `tests/TEST.md`.
