# nvforever-testsuite

An autonomous test suite for **NVForever** mods and mod packs. It runs the
real engine headlessly, captures evidence (screenshots, logs, timings), records
a human play-test so a bug can be replayed later without a human, and can
bisect a failing mod list down to a smaller reproducer.

It is generic: point it at any NVForever engine, Fallout New Vegas data folder
and Mod Organizer 2 profile. It needs Python 3.11 or newer and nothing else, on
Linux and Windows. (ImageMagick's `compare`, when installed, makes image
comparisons faster.)

It also holds a car you can drive and the tools to make more:
[Klannato/nvforever-dustrunner](https://github.com/Klannato/nvforever-dustrunner).

## Quick start

```bash
cp nvts.example.json nvts.json    # edit the paths; nvts.json is gitignored
python3 -m nvts check             # validate paths, storage, view and cases
python3 -m nvts view              # build/refresh the isolated launch view
python3 -m nvts list              # show cases
python3 -m nvts run --layer L0    # cheapest smoke tests
python3 -m nvts run               # every case, unattended
```

On Windows, type `python` for `python3`.

Results land in `<artifacts_dir>/batches/<stamp>/` (`summary.md`,
`summary.json`), one folder per case in `<artifacts_dir>/runs/<stamp>-<case>/`
(`result.json`, `engine.log`, `stdout.log`, `shots/`).

Exit codes: 0 everything passed, 1 something failed, 2 wrong configuration or
arguments, 3 another run holds the lock, 130 interrupted. A case that failed and
passed on its second try is reported as **flaky**.

`check` is the fastest way to find a bad path. If a required path is empty or
wrong it reports `FAIL` and tells you which field to fix.

## Configuration

Paths and options come from (the last one wins):

1. built-in defaults (repo-relative `view/`, `artifacts/`, `golden/`, `cases/`,
   `assets/nvf-recorder/`; a temporary `tmp_dir`),
2. `NVTS_*` environment variables (`NVTS_ENGINE_DIR`, `NVTS_DATA_DIR`,
   `NVTS_PROFILE_DIR`, `NVTS_MODS_DIR`, `NVTS_OVERWRITE_DIR`, `NVTS_VIEW_DIR`, `NVTS_VIEW_PROFILE_NAME`,
   `NVTS_TEMPLATE_PROFILE_DIR`, `NVTS_ARTIFACTS_DIR`, `NVTS_TMP_DIR`,
   `NVTS_GOLDEN_DIR`, `NVTS_CASES_DIR`, `NVTS_RECORDER_DIR`,
   `NVTS_REQUIRED_MOUNT`),
3. `nvts.json` in the repository root (copy `nvts.example.json`),
4. `--config <file>` on the command line,
5. explicit flags such as `--engine-dir`, `--profile-dir`, `--view-dir`.

A relative path in a config file is relative to that file. A setting that does
not exist, or a `--config` file that does not, is an error.

Important fields:

| field | meaning |
|---|---|
| `engine_dir` | directory containing the `nvforever` and `fnvtool` binaries and `schemas/` |
| `data_dir` | the base game's data folder: `Data`, or `Data_Core` in a stock-game setup |
| `profile_dir` | MO2 profile directory (`modlist.txt`, `plugins.txt`, `NVForever/`) |
| `mods_dir`, `overwrite_dir` | where the mods and MO2's overwrite folder are; empty looks in the profile, then in the MO2 instance around it (`ModOrganizer.ini` included) |
| `view_dir` | where the suite builds its own snapshot view (rebuilt when the mod list, the plugins or any mod file changes) |
| `view_profile_name` | profile name inside the snapshot view (default `NVForever`) |
| `template_profile_dir` | optional profile/ini folder that seeds new views; empty searches `profile_dir` and its `ini files/` folder (case-insensitive) |
| `artifacts_dir` / `tmp_dir` | where runs, recordings, logs and scratch files go |
| `required_mount` | optional mount point (for example `/mnt/bigdisk`); when set, `artifacts_dir` and `tmp_dir` must live under it and the mount must be present, otherwise the suite refuses to run instead of filling another disk |
| `golden_dir` / `cases_dir` / `recorder_dir` | overrides for the repo folders |
| `retries`, `bisect_on_fail`, `bisect_max_runs` | failure handling defaults |
| `lock_timeout` | seconds to wait for another run to finish (default an hour) |
| `launcher` | command to put in front of the engine, for example `["gamescope", "--"]` |
| `mark_key` / `stop_key` | recorder hotkeys (default `F10` / `F11`; both unbound in the stock game), as the engine names them: `F9`, `KeyM`, `MouseMiddle` |
| `extra_env` | extra environment variables passed to every engine launch |

The live profile and its saves are **never modified**. Every run gets a
throwaway `NVFOREVER_HOME` seeded with the live settings and code mods, plus
its own `saves/`, `logs/` and screenshots, and uses the snapshot view. The view
follows the engine's own rules: the first mod in `modlist.txt` wins, the
overwrite folder beats every mod, and the case of file names does not matter.
Its files are hard links where the disk allows it, so change mods in their own
folders, never in the view. A lock file keeps two runs with the same
`artifacts_dir` from competing for the machine, or from rebuilding a view that a
game is using.
(One deliberate exception: `nvts play` launches with the live home; see
[Recording a play-test](#recording-a-play-test).)

## What is tested

| Layer | What | Cost |
|---|---|---|
| L0 | Engine alone: version, one rendered frame | seconds |
| L1 | Full stack boots to the main menu, exits cleanly | ~30 s |
| L2 | Interior smoke cell `TestMentats`, scripted look + screenshot (+ optional golden) | ~40 s |
| L3 | Cell-entry matrix: Goodsprings, Primm, Freeside, Boulder City, Strip, Sharecropper Farms, and on TTW Megaton and Vault 101 | ~35 s each |
| vehicle | The Dustrunner car: parks, drives, obeys the keys, works indoors, survives travel | ~45 s each |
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
- `console`: console commands, `{"t": <seconds>, "line": "<command>"}`.
- `codemods`: folders of code mods to load as well, switched on and approved;
  `{repo}` is this repository.
- `requires_plugins`: skip the case unless these plugins are enabled.
- `seconds`, `run_timeout`: how long the game runs, and an optional limit on the
  whole run.
- `description`, `notes`: for people.

Anything else is an error when the file is loaded, and so are a check that does
not exist, a pattern that does not compile, and a check on a screenshot nobody
takes: a typo must not become a case that passes because it tests nothing.

To test one code mod you are working on with every case:

```bash
python3 -m nvts run --layer L1 --codemod path/to/my-mod
```

Checks are per case. If a case lists none, it gets `exit_ok`, `no_errors` and
`exited_normally`. Checks that read the engine log fail when there is no log.

| check | meaning |
|---|---|
| `exit_ok` | exit code 0 and not timed out |
| `no_errors` | no line of level `ERROR` in the engine log |
| `no_warnings` | no line of level `WARN` |
| `no_panic` | no Rust panic markers in the log |
| `no_script_errors` / `script_errors_max:N` | script errors within a limit; a code mod that failed or was stopped by the engine counts |
| `exited_normally` | log has the clean-exit line |
| `ran` | log has the run-summary line |
| `fps_min:N` | run-summary fps at least N |
| `shot:<name>` | a requested screenshot exists |
| `not_blank:<name>` | it exists and is not one flat colour |
| `file:<path>` | any file exists (`{run_dir}` allowed) |
| `log_re:<regex>` / `log_not_re:<regex>` | log contains / does not contain |
| `log_peak:<regex> >= N` or `<= N` | the largest number the regex's one group finds in the log, for mods that log what they measure |
| `stdout_re:<regex>` / `stdout_not_re:<regex>` | same, against the engine's stdout (useful for `--version`) |
| `golden:<shot>=<ref>[;rmse=0.02]` | screenshot within RMSE of `golden/<ref>`; **skipped** (not failed) until the golden exists; another size fails |

## Recording a play-test

Use this when a bug only shows up in an interactive sequence. First make a
checkpoint save in the live profile. `nvts play` launches the game with the
live profile and no test aids so saves land in its normal saves folder:

```bash
python3 -m nvts play                       # live profile, no test aids: make a checkpoint save
python3 -m nvts play --save "Save 2"       # or load an existing live save
python3 -m nvts record --name "strip-door-crash" --save "Save 2" --seconds 900
```

- `--no-mods` plays without the mod view: does it also happen without mods?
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
throwaway home only for recordings. It binds keys by the names the engine's own
parser knows. That matters because `input.register_action` says yes to any name,
and one it does not know simply never fires. On 0.10.1 there is no such name for
Esc or the arrow keys, so those are not recorded; everything else that replay
needs is. `record` ends by saying how many binds are usable, and exits with 1
when a session left nothing to replay.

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
cleanly. Presses are replayed as held keys. Shift is different: the engine's
movement aid ignores the walk key, so a held Shift becomes `:walk` on the
movement entries (or the reverse with Always Run off).

A visual verdict on whether the symptom matches still needs a human (or a
later vision check): the goal is to recreate the situation with evidence, not
to replay inputs bit-for-bit. Known limits: activation targets are not
recorded (only the resulting movement, so use `GOTO`/`ACTIVATE` cases for
those), and only bound inputs listed in `assets/nvf-recorder/main.luau` are
captured; tool/weapon state comes from the checkpoint save. Recordings made with recorder
0.2 have no mouse buttons, Ctrl or arrow keys in them: record those again.

## Bisecting a failing mod list

When a case fails, run:

```bash
python3 -m nvts run --case l3-freeside --bisect
# or on its own
python3 -m nvts bisect --case l3-freeside --max-runs 14
```

This rebuilds views from subsets of the enabled mods (delta-debugging / ddmin)
and keeps a subset only when it fails the **same checks** with the **same
symptom** (exit code, panic or one of the same errors), so a subset that breaks
in some other way is rejected. Plugins whose master is not in a subset are left
out of it. The result is a *candidate reproducer*, saved as `bisect.json`
next to the run (or in `<artifacts_dir>/bisect/`), with every step recorded. Use
`--keep <mod>` to pin a mod in every subset, or `--from-run <folder>` to start
from a run that already failed.

## Playing quests offline

```bash
python3 -m nvts quests                      # the Fallout 3 main story (Tale of Two Wastelands)
python3 -m nvts quests --only mq05,mq06     # some of it; --list names the chains
python3 -m nvts quests --bisect             # also find the plugins behind a new finding
```

Runs quest chains with the engine's `fnvtool`: the real quest scripts and dialogue, no graphics. Each chain runs
on the plugins it was written for and on your whole load order. It fails on a missed step, a stage that is no
longer set or does not exist, a changed answer or a new script error, and says whether that also happens without
your mods. It opens no game window, takes no run lock and leaves the view alone, so it can run beside a game.

It does **not** see what needs the world: people who never arrive, blocked doors, fights. Each chain starts from a
prepared state, so nothing carries over from one quest to the next.

The chains belong to NVForever (GPL-3). They are downloaded at the tag of your engine into
`<artifacts_dir>/quest-chains/`; `--chains FOLDER` uses files you have. `quests/<suite>.json` says which to run,
what to change in them (`given`, `edits`) and which findings are `accepted`, each with a reason. `when_plugin`
limits an entry to load orders with that plugin. `"bug": true` marks a known bug: it stays in the report and does
not fail the run. What goes wrong only *without* your mods is listed as fixed by them. An entry whose finding is gone is named, so that it can be removed.

A run takes about 4 GB. `--jobs` sets how many go at once (default: what free memory allows, at most 3).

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

Uses a fake engine and a temporary fake profile to exercise the view, isolation,
checks, bisection, recording, replay, the vehicle tools and the car's physics
without touching the game or the live profile. It takes about 15 seconds. Name
files to run only those: `python3 tests/test_suite.py view replay`. The physics
test is skipped without [`luau`](https://github.com/luau-lang/luau/releases) on
the path or in `LUAU`.

## Layout

```
nvts/
  config.py     paths, defaults and config loading
  storage.py    optional storage guard, space report, prune
  lock.py       one engine run at a time
  view.py       snapshot view builder (hardlinked merge)
  cases.py      case loading/validation
  checks.py     pass/fail checks over log + screenshots
  image.py      screenshot comparison
  engine.py     launch, isolation, result.json
  record.py     hands-on recording and log/timestamp parser
  trace.py      motion-trace reader and pose waypoint sampler
  replay.py     trace -> test aids, pose/image comparison, alignment checks
  bisect.py     ddmin over enabled mods
  report.py     batch summary (JSON + Markdown)
  quests.py     quest chains offline, with and without mods
  cli.py        python3 -m nvts
cases/                L0-L3 and vehicle cases
quests/               quest suites: chains, changes, accepted findings
assets/nvf-recorder/  recorder code mod
mods/dustrunner/      a car you can drive
tools/vehicle/        builds, checks, converts and simulates cars
docs/vehicles.md      using the car, and making another
docs/verified.md      what has been verified on NVForever 0.10.1
docs/engine-bugs.md   engine bugs found on the way
.opencode/skills/     agent skill for using the suite
tests/                self-tests
```
