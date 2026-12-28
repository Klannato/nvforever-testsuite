# nvforever-testsuite

An autonomous test suite for **NVForever** mods and mod packs. It runs the
real engine headlessly, captures evidence (screenshots, logs, timings), records
a human play-test so a bug can be replayed later without a human, and can
bisect a failing mod list down to a smaller reproducer.

It is generic: point it at any NVForever engine, Fallout New Vegas data folder
and Mod Organizer 2 profile. It needs Python 3.11 or newer and nothing else, on
Linux and Windows. (ImageMagick's `compare`, when installed, makes image
comparisons faster.)

The `vehicle` cases test a car you can drive,
[Klannato/nvforever-dustrunner](https://github.com/Klannato/nvforever-dustrunner).
They are skipped unless you clone it to `mods/dustrunner`.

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
passed on its second try is reported as **flaky**. One whose console commands came
late or never, because this machine was still loading, is reported as **too slow
to tell** and not as a failure of the mod. Compiled shaders are kept in
`<artifacts_dir>/shader-cache` from one run to the next, so the first run of all
is the slow one.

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
| `mark_key` / `stop_key` | recorder hotkeys (default `F12` / `F11`), as the engine names them: `F9`, `KeyM`, `MouseMiddle` |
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
| vehicle | The Dustrunner car: parks, drives, obeys the keys and a controller, works indoors, survives travel | ~45 s each |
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
- `ini`: settings to change in the run's own copy of `NVForever.ini`, for example
  `{"Controls": {"Input Device": "Controller"}}`.
- `console`: console commands, `{"t": <seconds>, "line": "<command>"}`.
- `codemods`: folders of code mods to load as well, switched on and approved;
  `{repo}` is this repository.
- `requires_plugins`: skip the case unless these plugins are enabled.
- `requires_paths`: skip the case unless these files or folders exist.
- `recording`: replay this recording. It decides `args`, `seconds`, `load`,
  `aids`, `shots`, `console` and `ini` itself; `align` changes its limits, as
  `{"units": 150, "degrees": 2}`. See [Keeping it as a test](#keeping-it-as-a-test).
- `seconds`, `run_timeout`: how long the game runs, and an optional limit on the
  whole run.
- `description`, `notes`: for people.

Anything else is an error when the file is loaded, and so are a check that does
not exist, a pattern that does not compile, and a check on a screenshot nobody
takes: a typo must not become a case that passes because it tests nothing. For the
same reason a run does not count when the engine refused one of the case's aids.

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

Use this when a bug only shows up while somebody plays. Start from a save close
to it:

```bash
python3 -m nvts play                       # live profile, no test aids: make a checkpoint save
python3 -m nvts record --name strip-door-crash --save "Save 2"
```

`record` plays from a copy of the save in a throwaway home, so nothing you do
there reaches your own saves. `--cell Goodsprings` starts a new game in a cell
instead, `--no-mods` leaves the mod list out, and `--codemod <folder>` adds a
code mod you are working on. `--replay` replays the session as soon as you quit.

While you play:

- **F12** at the moment that matters. It is the game's own screenshot key, so it
  marks the moment and shows what you saw; it works in menus as well. Set
  `mark_key` for another key.
- **F11** when there is nothing more to see. Without it the replay ends three
  seconds after the last mark.
- Quit through the Esc menu. A crash is fine too.

The recording is one folder, `<artifacts_dir>/recordings/<stamp>-<name>/`, and
may be moved or sent to somebody with the same mods: `recording.json` (what was
pressed, used, said and opened, and when), `poses.csv` (where you stood and
looked, 20 times a second), `checkpoint.nvfsave`, your screenshots,
`engine.log` and `script-trace.jsonl`. `record` exits with 1 when the session
left nothing to replay.

The recorder is a code mod, `assets/nvf-recorder/`, that writes to the engine's
log. It uses no test aid on purpose: with one, the engine takes the session for
an unattended run, closes message boxes and answers people by itself.

## Replaying a recording

```bash
python3 -m nvts replay artifacts/recordings/<stamp>-<name>
```

The replay looks, walks and presses what you did, holds the same conversations
with the same choices, answers the message boxes and goes through the same
doors. Time spent in the pause menu is left out. A loading screen or a
conversation gets as long as it needs, and everything after it moves along.

It then compares itself with the recording:

| check | holds when |
|---|---|
| `align:path` | every two seconds, the player stood within 150 units (two metres) and looked within 2° of the recording |
| `align:mark#N` | the same at each mark |
| `align:used` | it opened, took and activated the same things |
| `align:loads` | it went through as many loading screens |

A replay that got lost fails, whatever else it shows. It gets one more try first,
in which the player is put back where they stood each time they stopped, and uses
things directly, without aiming. `--max-align-pos` and `--max-align-angle`
change the limits.

It also says whether the recording's crash and errors came back, how far each
mark's screenshot is from yours, and what it could not repeat. Screenshots
`before-mark.png`, `mark.png` and `after-mark.png` are in the run's `shots/`
(`mark-2.png` for the second mark). Whether the bug is in the picture is for you
to judge.

What it cannot do:

- What you did **inside** the Pip-Boy, a container, a shop or a terminal is not
  repeated: 0.10.1 tells code mods about no key while a menu is open. The menu is
  opened and closed again, and the replay lists what was done in it. Make the
  save after such a step.
- People and creatures decide for themselves, so a fight goes another way. A vehicle
  does not take the same line twice either.
- Esc and, on 0.10.1, the arrow and page keys cannot be recorded.
- A controller works. The session has to be played with `Input Device` set to
  `Controller`, or the engine does not read it.
- Recordings made before recorder 0.4 are refused; record those again.

### Keeping it as a test

```bash
python3 -m nvts keep artifacts/recordings/<stamp>-<name> --id strip-door --check no_errors
python3 -m nvts run --case strip-door
```

`keep` copies what a replay needs into `cases/recordings/<id>/`, with a
`case.json` to edit. From then on `nvts run` replays it like any other case, and
`--layer R` runs only those. Name what has to hold with `--check`; the default is
that the game does not crash. The save goes with it, so look at what you commit.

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

## Places made for testing

```bash
python3 -m nvts cells                                            # list them
python3 -m nvts cells track --no-mods --codemod mods/dustrunner  # one mod on the bare game
python3 -m nvts cells loot-range                                 # with your whole mod list
```

A vehicle track with measured slopes, and rooms with bodies at measured distances. They exist only in runs of this
suite, never in your mods or saves. A case or recording gets them by naming the cell (`--cell NVTSTrack`). What is
where, and how to change it: [docs/test-cells.md](docs/test-cells.md).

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
without touching the game or the live profile. It takes about 30 seconds. Name
files to run only those: `python3 tests/test_suite.py view replay`. The car's
tests are skipped without `mods/dustrunner`, and its physics test without [`luau`](https://github.com/luau-lang/luau/releases) on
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
  record.py     recording a session, and keeping it as a case
  timeline.py   what happened in a run, read from its log onto one clock
  replay.py     recording -> test aids, and how close the replay came
  bisect.py     ddmin over enabled mods
  report.py     batch summary (JSON + Markdown)
  quests.py     quest chains offline, with and without mods
  cells.py      the places made for testing, written as a plugin
  cli.py        python3 -m nvts
cases/                L0-L3 and vehicle cases; recordings/ holds the kept ones
testcells/            layout of the places made for testing
quests/               quest suites: chains, changes, accepted findings
assets/nvf-recorder/  recorder code mod
mods/dustrunner/      optional: a clone of the car's repository
docs/verified.md      what has been verified on NVForever 0.10.1
docs/engine-bugs.md   engine bugs found on the way
.opencode/skills/     agent skill for using the suite
tests/                self-tests
```
