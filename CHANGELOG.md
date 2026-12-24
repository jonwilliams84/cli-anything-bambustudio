# Changelog

All notable changes to this project are documented here.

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
