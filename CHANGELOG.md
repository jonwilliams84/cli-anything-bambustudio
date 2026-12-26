# Changelog

All notable changes to this project are documented here.

## [1.1.0] — 2026-12-26

- `slice` watches the Windows process. A window (such as "Bambu Studio - Out of Memory"), a run
  that uses no CPU time (`stall_seconds`, default 90) or the timeout now ends the run with exit 4
  and the likely cause. Only this run's own `bambu-studio.exe` is stopped, also when the command
  itself gets Ctrl-C, SIGTERM or SIGHUP.
- `project lint` checks every per-filament list: `FILAMENT_LIST_LENGTH` and
  `FILAMENT_INDEX_INCOMPLETE` (Bambu Studio says "Success." but prints every slot with slot 1's
  temperatures). `slice` refuses lists that are known to crash it, unless `--ignore-lint`.
- New `project retarget`: swap filament presets from the installed profiles, add or remove slots,
  override values. New `filament list` and `filament show`.
- New `inspect settings` (what the final G-code does, with `--expect KEY=VALUE`) and
  `inspect sheet` (one picture of all plates; adds Pillow as a dependency).
- New `printer status`, `printer check`, `printer upload` and `printer start`, through Home
  Assistant and FTPS. Upload and start need `--confirm`. Exit code 6 = printer check failed.
- Pytest temp files stay under `~/.cache` when the tests are run from the repo root too.

## [1.0.1] — 2026-12-24

- XML inside 3MF archives is now parsed with `defusedxml` instead of
  `xml.etree.ElementTree`, so a 3MF containing a DOCTYPE entity declaration (XXE / billion laughs)
  is rejected with a clean CLI error instead of being expanded.

## [1.0.0] — 2026-12-01

- First release: the Bambu Studio harness.
- `project` group: info, lint, plates, filaments, set-filament, set-extruder, get/set-setting,
  fix-feature-filaments, rename-plate and make-test. Edits the 3MF ZIP directly and atomically.
- `slice` runs the real `bambu-studio`. It stages work on a Windows drive under WSL, uses a bare
  `--export-3mf` name, and passes an isolated `--datadir` when the version supports it (02.08.01+).
- A colour-assignment check runs after every slice. It exits 3 on COLOUR COLLAPSE and names the
  cause and the fix.
- Root cause of the 02.09 collapse: a global `wall_filament` / `sparse_infill_filament` /
  `solid_infill_filament` > 0 overrides every part's filament (`PrintObject.cpp`
  `region_config_from_model_volume`).
- `exe` (list, show, use, probe) and `doctor --probe [--all-installs]` choose the Bambu Studio
  version and detect the regression.
- `inspect` (info, thumbnails, gcode, result), `verify`, `preview` (preview-bundle/v1 from Bambu's
  own plate renders), and a REPL with undo/redo.
