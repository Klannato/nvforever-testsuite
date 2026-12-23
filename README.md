# nvforever-testsuite

An autonomous test suite for **NVForever** mods and mod packs. It runs the
real engine headlessly, captures evidence (screenshots, logs, timings), records
a human play-test so a bug can be replayed later without a human, and can
bisect a failing mod list down to a smaller reproducer.

It is generic: point it at any NVForever engine, Fallout New Vegas `Data_Core`
and Mod Organizer 2 profile. No third-party Python packages are needed
(Python 3.11+; ImageMagick's `compare` is optional, for image distances and
goldens).

## Quick start

```bash
cp nvts.example.json nvts.json    # edit the paths; nvts.json is gitignored
python3 -m nvts check             # validate paths, storage, view and cases
python3 -m nvts view              # build/refresh the isolated launch view
python3 -m nvts list              # show cases
python3 -m nvts run --layer L0    # cheapest smoke tests
python3 -m nvts run               # every case, unattended
```

Results land in `<artifacts_dir>/batches/<stamp>/` (`summary.md`,
`summary.json`), one folder per case in `<artifacts_dir>/runs/<stamp>-<case>/`
(`result.json`, `engine.log`, `stdout.log`, `shots/`).

`check` is the fastest way to find a bad path. If a required path is empty or
wrong it reports `FAIL` and tells you which field to fix.

## Configuration

Paths and options come from (highest priority last):

1. built-in defaults (repo-relative `view/`, `artifacts/`, `golden/`, `cases/`,
   `assets/nvf-recorder/`; a temporary `tmp_dir`),
2. `NVTS_*` environment variables (`NVTS_ENGINE_DIR`, `NVTS_DATA_DIR`,
   `NVTS_PROFILE_DIR`, `NVTS_VIEW_DIR`, `NVTS_VIEW_PROFILE_NAME`,
   `NVTS_TEMPLATE_PROFILE_DIR`, `NVTS_ARTIFACTS_DIR`, `NVTS_TMP_DIR`,
   `NVTS_GOLDEN_DIR`, `NVTS_CASES_DIR`, `NVTS_RECORDER_DIR`,
   `NVTS_REQUIRED_MOUNT`),
3. `nvts.json` in the repository root (copy `nvts.example.json`),
4. `--config <file>` on the command line,
5. explicit flags such as `--engine-dir`, `--profile-dir`, `--view-dir`.

Important fields:

| field | meaning |
|---|---|
| `engine_dir` | directory containing the `nvforever` and `fnvtool` binaries and `schemas/` |
| `data_dir` | Fallout New Vegas `Data_Core` directory (base game data) |
| `profile_dir` | MO2 profile directory (`modlist.txt`, `plugins.txt`, `mods/`, `NVForever/`) |
| `view_dir` | where the suite builds its own snapshot view (rebuilt when the mod list changes) |
| `view_profile_name` | profile name inside the snapshot view (default `NVForever`) |
| `template_profile_dir` | optional profile/ini folder that seeds new views; empty searches `profile_dir` and its `ini files/` folder (case-insensitive) |
| `artifacts_dir` / `tmp_dir` | where runs, recordings, logs and scratch files go |
| `required_mount` | optional mount point (for example `/mnt/bigdisk`); when set, `artifacts_dir` and `tmp_dir` must live under it and the mount must be present, otherwise the suite refuses to run instead of filling another disk |
| `golden_dir` / `cases_dir` / `recorder_dir` | overrides for the repo folders |
| `retries`, `bisect_on_fail`, `bisect_max_runs` | failure handling defaults |
| `mark_key` / `stop_key` | recorder hotkeys (default `F10` / `F11`; both unbound in the stock game) |
| `extra_env` | extra environment variables passed to every engine launch |

The live profile and its saves are **never modified**. Every run gets a
throwaway `NVFOREVER_HOME` seeded with the live settings and code mods, plus
its own `saves/`, `logs/` and screenshots, and uses the snapshot view. Runs are
serialized by a lock file so two engine processes never compete for CPU/GPU.
(One deliberate exception: `nvts play` launches with the live home; see
[Recording a play-test](#recording-a-play-test).)

## What is tested

| Layer | What | Cost |
|---|---|---|
| L0 | Engine alone: version, one rendered frame | seconds |
| L1 | Full stack boots to the main menu, exits cleanly | ~30 s |
| L2 | Interior smoke cell `TestMentats`, scripted look + screenshot (+ optional golden) | ~40 s |
| L3 | Cell-entry matrix: Goodsprings, Primm, Freeside, Boulder City, Strip, Megaton, Vault 101, Sharecropper Farms | ~35 s each |
| R | Replay of a recorded play session | recording length |

The example golden check is skipped until you add a reference image. To record
one for your own mod pack, run the case once, copy its screenshot into
`golden/<name>.png`, and rerun; the comparison is skipped on machines without
that file, so no pack-specific baseline is committed.

L4 (quest probes) and L6 (broad golden images) are future layers; the case
schema already supports them (`ACTIVATE`, `KEYS`, `golden:`). Replace or extend
the cases in `cases/` for your own mod pack — they are plain JSON and are
validated by `nvts check` / `nvts list`.

## Case format

`cases/*.json`, either a list or `{"cases": [...]}`:

```json
{
  "id": "l2-smoke-cell",
  "layer": "L2",
  "description": "Interior smoke cell: spawn, look around, screenshot.",
  "args": ["--play", "--cell", "TestMentats"],
  "seconds": 40,
  "load": "Save 2",
  "aids": {
    "NVF_PLAY_TEST_GOTO": "20:2373:2490:6989",
    "NVF_PLAY_TEST_LOOK": "26:0:-25"
  },
  "shots": ["30:mentats.png"],
  "env": {"NVF_PLAY_TEST_MUTE": "1"},
  "checks": ["exit_ok", "no_errors", "shot:mentats.png"]
}
```

- `world`: `view` (default; the snapshot view) or `engine` (no mods).
- `args`: extra engine arguments appended to the standard invocation.
- `load`: save name in the live profile's saves folder, or an absolute path.
- `aids`: any `NVF_PLAY_TEST_*` variable; `{run_dir}` is expanded.
- `shots`: `"<seconds>:<name>"`; written to `shots/<name>` and available to checks.
- `run_dir` also receives `--screenshot` output for `engine` cases.
- `run_timeout`: optional override for the per-case timeout (seconds).

Checks are per case. If a case lists none, it gets `exit_ok`, `no_errors` and
`exited_normally`. A crash, non-zero exit, timeout, `ERROR` log line or panic
is always a failure when the corresponding check is present (and the default
checks cover all of them).

| check | meaning |
|---|---|
| `exit_ok` | exit code 0 and not timed out |
| `no_errors` | no `ERROR` lines in the engine log |
| `no_warnings` | no `WARN` lines |
| `no_panic` | no Rust panic markers in the log |
| `no_script_errors` / `script_errors_max:N` | script-error lines within a limit |
| `exited_normally` | log has the clean-exit line |
| `ran` | log has the run-summary line |
| `fps_min:N` | run-summary fps at least N |
| `shot:<name>` | a requested screenshot exists and is non-empty |
| `file:<path>` | any file exists (`{run_dir}` allowed) |
| `log_re:<regex>` / `log_not_re:<regex>` | log contains / does not contain |
| `stdout_re:<regex>` / `stdout_not_re:<regex>` | same, against the engine's stdout (useful for `--version`) |
| `golden:<shot>=<ref>[;rmse=0.02]` | screenshot within RMSE of `golden/<ref>`; **skipped** (not failed) until the golden exists |

## Recording a play-test

Use this when a bug only shows up in an interactive sequence. First make a
checkpoint save in the live profile. `nvts play` launches the game with the
live profile and no test aids so saves land in its normal saves folder:

```bash
python3 -m nvts play                       # live profile, no test aids: make a checkpoint save
python3 -m nvts play --save "Save 2"       # or load an existing live save
python3 -m nvts record --name "strip-door-crash" --save "Save 2" --seconds 900
```

- The checkpoint save is copied into the recording folder; the game loads that
  copy, so the live save is never overwritten.
- While playing, press **F10** at the failure moment (press **F12** first if
  you want the game's own screenshot).
- **F11** is reserved as a stop marker (logged only; quit through the Esc menu
  or the console command `qqq`).
- **Esc** opens the pause menu. **F12** is the game's screenshot.
- The recorder logs bound key/button presses and releases, movement-axis
  changes, and periodic player movement ticks. The engine writes a per-frame
  pose CSV (`motion.csv`) and periodic screenshots/digests.
- Everything is written to `<artifacts_dir>/recordings/<stamp>-<name>/`:
  `checkpoint.nvfsave`, `recording.json` (including pose `waypoints` sampled
  every 10 s for replay alignment), `motion.csv`, `shots/`, `user_shots/`,
  `engine.log`.

The recorder code mod lives in `assets/nvf-recorder/` and is copied into the
throwaway home only for recordings. Its granted permissions are read from
`codemod.toml` and sorted alphabetically — the engine approves a code mod only
for exactly that declared set, in that order. On NVForever 0.10.1 all declared
bindings are accepted and plain registration does not steal the game's keys
(only `input.consume-control` does).

The recording clock detail matters for replay: the recorder's `t` is the
movement-tick clock, which freezes in menus, Pip-Boy, VATS and seamless-door
fades, while the motion trace and replay aids run on the engine clock. The
parser maps each event onto the engine clock using the engine log's wall
timestamps (anchored at the first movement tick) and stores both the raw `t`
and the mapped `wall` time in `recording.json`; replay schedules events on
`wall` and pairs press/release into key holds.

## Replaying a recording

```bash
python3 -m nvts replay artifacts/recordings/<stamp>-<name>
```

The replay loads the checkpoint and translates the recording into
`NVF_PLAY_TEST_LOOK` / `MOVE` / `KEYS` entries, producing `before-mark`,
`mark` and `after-mark` screenshots. It evaluates the hard checks and reports:

- **alignment checks**, which are hard pass/fail checks in `result.json`:
  - `align:path` compares the recorded pose (heading, pitch, eye position) at
    waypoints sampled from the recording trace against the replay trace. New
    recordings store these waypoints in `recording.json`; older recordings fall
    back to sampling their trace at replay time. Default limits are 2° and 150
    game units; override them with `--max-align-angle DEG` and
    `--max-align-pos UNITS`,
  - `align:mark#N` compares the pose at each F10 mark the same way. A mark past
    the end of the recording trace is reported as **skipped**, not compared
    against a frozen last row; a replay trace that stops before a covered
    point fails,
- an **image distance** (RMSE) to the nearest screenshots from the original
  run (when ImageMagick is available),
- **pose samples** spread across the covered trace to show open-loop drift.

A replay that drifts out of tolerance fails, even when the engine exits
cleanly. The replay captures each press/release pair as a held key, including
Shift (`rec.shift` is now bound by the recorder) so walking versus running is
reproduced rather than always using the engine's Always Run default.

A visual verdict on whether the symptom matches still needs a human (or a
later vision check): the goal is to recreate the situation with evidence, not
to replay inputs bit-for-bit. Known limits: activation targets are not
recorded (only the resulting movement, so use `GOTO`/`ACTIVATE` cases for
those), and only bound inputs listed in `assets/nvf-recorder/main.luau` are
captured; tool/weapon state comes from the checkpoint save. Recordings made
with an older recorder that did not bind `rec.shift` cannot reproduce a
walk/run transition and will fail `align:path` if the player changed pace.

## Bisecting a failing mod list

When a case fails, run:

```bash
python3 -m nvts run --case l3-freeside --bisect
# or on its own
python3 -m nvts bisect --case l3-freeside --max-runs 14
```

This rebuilds views from subsets of the enabled mods (delta-debugging / ddmin)
and keeps a subset only when it fails the **same checks** as the full stack, so
a subset that merely fails to start is rejected. The result is a *candidate
reproducer*, saved as `bisect.json` next to the run (or in
`<artifacts_dir>/bisect/`), with every step recorded. Use `--keep <mod>` to pin
a mod in every subset, or `--trust-failure` to skip the baseline run.

## Storage and cleanup

```bash
python3 -m nvts prune --keep-runs 20 --keep-recordings 10 --keep-batches 40
```

Artifacts are large; they are never committed (`artifacts/`, `view/` and
`nvts.json` are gitignored). If you keep them on a separate disk, set
`required_mount` so a disconnected drive fails loudly rather than silently
writing elsewhere.

## Agent skill

An OpenCode skill for working with this repository is included at
`.opencode/skills/nvts-testsuite/SKILL.md`. It is discovered automatically when
the repository is opened in OpenCode; for other projects or a global install,
copy that folder into `~/.config/opencode/skills/`.

## Self-test

```bash
python3 tests/test_suite.py
```

Uses a fake engine and a temporary fake profile to exercise the view builder,
isolation, checks, recording parser, replay schedule, alignment checks and
walk/run key replay without touching the game or the live profile.

## Layout

```
nvts/
  config.py     paths, defaults and config loading
  storage.py    optional storage guard, space report, prune
  view.py       snapshot view builder (hardlinked merge, template lookup)
  cases.py      case loading/validation
  checks.py     pass/fail checks over log + screenshots
  engine.py     launch, isolation, result.json
  record.py     hands-on recording and log/timestamp parser
  trace.py      motion-trace reader and pose waypoint sampler
  replay.py     trace -> test aids, pose/image comparison, alignment checks
  bisect.py     ddmin over enabled mods
  report.py     batch summary (JSON + Markdown)
  cli.py        python3 -m nvts
cases/          example L0-L3 cases
assets/nvf-recorder/  recorder code mod
.opencode/skills/     agent skill for using the suite
docs/verified.md      what has been verified on NVForever 0.10.1
tests/          harness self-test
```
