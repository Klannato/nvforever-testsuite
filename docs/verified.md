# Verified against NVForever 0.10.1

This file records what the harness has been checked against and the engine
behaviour that shaped it. The checks were done on a 508-mod Fallout New Vegas
stack with 202 enabled plugins; paths and profile names are intentionally
omitted. Any NVForever mod pack can be used by editing `nvts.json`.

## Case sweep

| Case | Result | Notes |
|---|---|---|
| `l0-engine-version` | pass | `nvforever 0.10.1` on stdout |
| `l0-engine-screenshot` | pass | engine alone, Goodsprings frame, ~9 s |
| `l1-boot-menu` | pass | full view boots to main menu, clean exit, ~42 s wall |
| `l2-testmentats` | pass | interior smoke cell, 0 errors, 80 fps, ~71 s |
| `l2-testmentats-golden` | pass locally | RMSE 0.0002 against a locally captured golden (limit 0.02), stable across runs; the golden is not shipped |
| `l3-*` (8 cells) | pass | Goodsprings, Primm, Freeside, Boulder City, Strip, Megaton, Vault 101, Sharecropper Farms |

The full 13-case sweep passed in about 13 minutes. The TestMentats screenshot
rendered the weapons table, the HUD and a correct item card; the earlier
blank-name / camera-tilt symptom was not present in that list.

## Recording and replay

A hands-on recording (`mechanics-tour`) exercised menus, movement, a seamless
door transition and VATS from a checkpoint save:

- 20 key events, 63 axis changes, 1 F10 mark, 90 periodic screenshots,
  1 F12 user screenshot, 12,623 motion-trace rows (trace clock 0–137.5 s),
  235 s wall time, clean exit through the pause menu.
- All 37 recorder bindings were accepted by `input.register_action`; binding
  does not steal the game's own keys (`input.consume-control` is the explicit
  way to do that). The binds exercised during the hands-on tour (movement,
  `Tab`, `E`, `Left Mouse`, `Enter`, `Esc`, arrows, `Left Ctrl`, `F10`)
  reached the recorder in-world and in menus. Tab opened/closed the Pip-Boy and
  the pause menu without interference, and Esc quit normally.
- The first replay of the tour passed its hard checks (exit 0, clean exit) and
  reproduced the pose with heading/pitch within 0.01° and an eye distance of
  about 5072 units at the mark; screenshots were compared by RMSE.

### Clock findings

- The recorder's `t` is the **movement-tick clock**: it freezes while movement
  ticks pause (Pip-Boy ~21 s, pause menu, VATS, seamless-door black). The
  motion trace and the replay aids use the **engine clock** (`Time`), which
  keeps running through those pauses. Scheduling replay from raw recorder `t`
  put events ~23 s early.
- Engine log lines carry UTC timestamps. Mapping each `[REC]` event with
  `wall = log_ts - anchor`, where the anchor is the minimum of `log_ts - raw_t`
  across events (≈ 0.013 s after the "loading screen down" line), puts events
  on the same clock as the motion trace and replay aids. Cross-checks: Tab open
  and close mapped to 51.55 s / 72.99 s against Pip-Boy menu open/close
  51.64–72.80 s; the door `E` press mapped to 93.37 s against the cell teleport
  in the trace at 93.41 s.
- The recording trace ended at 137.5 s (when VATS stopped pose updates) while
  the F10 mark was at 163.2 s. Pose comparison therefore reports `skipped`
  when the recording trace does not cover the target, instead of comparing
  against the last frozen row.
- One replay also hit a 43.9 s wall-clock hitch that the engine clock clamped
  to ~0.25 s; aids and trace lost the same time and stayed aligned.

### Alignment checks and walk/run

- Every replay now turns recorded waypoints and F10 marks into hard checks:
  `align:path` over waypoints (new recordings store them in `recording.json`,
  sampled every 10 s; older recordings are sampled from `motion.csv` at replay
  time) and `align:mark#N` over each F10 mark. Default tolerances are 0.75 s
  trace coverage, 2° heading/pitch and 150 game units of eye position,
  overridable with `--max-align-angle` / `--max-align-pos`.
- Marks beyond the recording trace are skipped explicitly (as for the tour's
  F10 mark at wall 163.20 s against a trace ending at 137.51 s), never
  compared with the trace's frozen last row.
- Re-evaluating the old `mechanics-tour` replay with alignment exposed the
  walk/run mismatch: 11/13 waypoints were out of tolerance, the first at 30 s
  (328.4 units) and the worst at 110 s (4967.7 units eye drift). The recording
  had only the 13 earlier recorder binds, with no `rec.shift` key event; the
  motion trace showed ~84 units/s walking until ~20.05 s and then the ~344
  units/s run speed.
- The current `assets/nvf-recorder/main.luau` binds `rec.shift -> Left Shift`,
  and `KEYMAP` replays it as `NVF_PLAY_TEST_KEYS` `shift`. The engine's
  test-aid source accepts `shift` (Left Shift) and binds Run to Left Shift;
  with Always Run on by default, Shift held is the walk mode. A fresh hands-on
  recording with the updated recorder is still needed to confirm the
  walk/run transition end to end.

## Engine and harness findings baked in

- The MO2 loader expects the `# This file was automatically generated by Mod
  Organizer.` header in `plugins.txt`; many live profiles omit it, so the view
  builder writes it. Plugins with no file in the merged view or `Data_Core` are
  dropped and listed in `plugins-dropped.txt`.
- `--version` prints to stdout and writes no engine log, so those cases use
  stdout checks (`stdout_re:`).
- A run's engine log lands in `<home>/logs/nvforever-*.log`; the suite copies
  the newest into the run folder as `engine.log`.
- With `--play`, the suite sets `NVF_PLAY_AIDS_FROM_SCRIPTS=1` so aid times
  line up with the first in-world frame, not with loading.
- Snapshot views use hardlinks, so rebuilding a 508-mod view takes a couple of
  seconds; only a changed `modlist.txt` / `plugins.txt` hash forces a rebuild.
- The engine approves a code mod only when the permissions in `codemods.ini`
  are exactly the set `codemod.toml` declares, **in alphabetical order**. Any
  other order (or a subset) leaves it disabled. The suite derives the list from
  `codemod.toml` and sorts it.
- Binds may contain spaces (`Left Mouse`, `Left Ctrl`); the log parser reads
  the whole bind string before the `ok` / `FAILED` result.
- Template lookup accepts MO2's `ini files/` subfolder and is case-insensitive,
  since stock MO2 profiles store lowercase `fallout.ini` there.

## Still to verify

- A fresh hands-on recording with the current recorder (`rec.shift` captured)
  replays its walk/run transitions and passes `align:path` on the real engine.
- Whether every additional recorder binding (VATS, aim, middle mouse, letters,
  digits) stays inert in menus during a full hands-on pass; registration was
  accepted and plain binds do not consume keys.
- Recording mouse clicks inside Pip-Boy/VATS menus: the bound actions exist,
  but a hands-on pass has not yet confirmed they all emit `input-action`.
- Long-session replay drift beyond the first tour; `align:path` / `align:mark#N`
  now fail outside tolerance, and `pose_samples` in `replay.json` show where
  an optional periodic resync would be needed.
