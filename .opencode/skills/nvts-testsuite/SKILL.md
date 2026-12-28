---
name: nvts-testsuite
description: Use when the user wants to test an NVForever modpack, run the nvts test suite, boot-test or smoke-test the stack, verify a mod-list change, bisect a crash to a minimal mod subset, record/replay a play-test bug, or work on the drivable car (mods/dustrunner, tools/vehicle). Covers `python3 -m nvts` in this repository.
---

# nvts — NVForever test suite

Autonomous headless test suite for NVForever mods and mod packs. It launches the real engine in isolation (throwaway NVForever home, hardlinked snapshot view, engine lock file), captures screenshots/logs/timings, and reports pass/fail per case. No third-party Python packages.

**Source of truth:** `README.md` in the repository root — setup (`nvts.json` / `nvts.example.json`), commands, case format, check-name table, and replay alignment flags. `docs/vehicles.md` covers the car and its tools. `docs/verified.md` records what was verified on NVForever 0.10.1. If this skill and the README disagree, the README wins.

## Workflow

1. Orient: `python3 -m nvts check` (validates paths, storage guard, template profile, view, cases), then `python3 -m nvts list`. Local paths live in the gitignored `nvts.json`.
2. Run cheap-first: `--layer L0` (engine alone, seconds) → `L1` (full-stack boot) → `L2` (TestMentats interior) → `L3` (cell-entry matrix). `--layer vehicle` drives the Dustrunner; `vehicle-keys` needs the game window in front. `python3 -m nvts run` does everything.
3. Read results in `artifacts/batches/<stamp>/summary.{md,json}`; per-case detail in `artifacts/runs/<stamp>-<case>/` (`result.json`, `engine.log`, `shots/`). Exit codes: 0 passed, 1 failed, 2 bad configuration or arguments, 3 another run is active. **flaky** means that it passed only on the second try: look into it.
4. On failure: `python3 -m nvts bisect --case <id>` (or `run --case <id> --bisect`). Delta-debugging over enabled mods; a subset is kept only when it fails the *same* checks with the same symptom as the full stack, so boot-failures don't mask the real cause. `--from-run <folder>` starts from a run that already failed. Output: candidate reproducer `bisect.json` next to the run.
5. Human-reported bug: optionally make a checkpoint save with `python3 -m nvts play` (live profile, no test aids); then `python3 -m nvts record --name <slug> --save "<save>" --seconds N`. User plays, presses **F10** at the failure moment and **F12** for a screenshot, quits via Esc menu or `qqq`; **F11** is a logged stop marker only. Then `python3 -m nvts replay artifacts/recordings/<stamp>-<name>`. Replay maps recorder events from engine-log wall timestamps onto the engine trace clock, reports RMSE image distance, and runs hard alignment checks: `align:path` over recorded waypoints and `align:mark#N` at F10 marks (default 2°/150 units; override with `--max-align-angle` / `--max-align-pos`). Marks beyond the recording trace are skipped, not failed. It is a situation reproducer, not bit-exact input replay.
6. Quest scripting: `python3 -m nvts quests` plays the Fallout 3 main story offline, with and without the mods (no game window, no run lock; about 90 s). `--only mq05`, `--bisect`. Review a new finding before adding it to `accepted` in `quests/*.json`, always with a reason; `"bug": true` for a real bug. It does not see travel, fights or blocked doors.
7. Housekeeping: `python3 -m nvts prune --keep-runs 20 --keep-recordings 10` (artifacts are large, never committed).

## Conventions

- The live profile and its saves are never modified. Exception: `nvts play` deliberately uses the live home so a new save lands in the live saves folder for `record` to copy.
- The snapshot view (`view_dir` in `nvts.json`) rebuilds automatically when `modlist.txt`, `plugins.txt` or any mod file changes (hardlink build, a few seconds for large packs). Never edit files in it: they are the live mods' own.
- One engine at a time (lock file). Never launch the game manually while a run is active; conversely, never run the suite while the user is playing.
- Golden checks (`golden:<shot>=<ref>`) are **skipped, not failed**, until `golden/<ref>` exists. Seed goldens from your own pack's known-good run; none are committed.
- New cases are JSON in `cases/` (schema in README: `args`, `seconds`, `load`, `aids`, `shots`, `console`, `codemods`, `checks`, `world: view|engine`). A misspelt key or check is refused. Test one code mod with `run --codemod <folder>`. Harness self-test without touching the live stack: `python3 tests/test_suite.py`.
- Bulk artifacts belong on the disk configured by `artifacts_dir` / `tmp_dir`; setting `required_mount` makes `check` fail loudly if that disk is missing.
- Recordings made with recorder 0.2 have no mouse buttons, Ctrl or arrow keys in them; record again.
- A passing case shows only what its checks look at. For something that moves, have the mod log numbers and check them with `log_peak:`; the upstream buggy passed `no_errors` and `shot:` while it flew into the sky.
- Cars converted with `tools/vehicle/from_nif.py` hold the game's artwork. Never commit or share them; `my-mods/` is ignored by git.
- The suite replaces ad-hoc engine testing: prefer adding a case over a one-off `nvforever` command, so results accumulate as batches.
