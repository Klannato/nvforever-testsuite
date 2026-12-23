---
name: nvts-testsuite
description: Use when the user wants to test an NVForever modpack, run the nvts test suite, boot-test or smoke-test the stack, verify a mod-list change, bisect a crash to a minimal mod subset, or record/replay a play-test bug. Covers `python3 -m nvts` in this repository.
---

# nvts — NVForever test suite

Autonomous headless test suite for NVForever mods and mod packs. It launches the real engine in isolation (throwaway NVForever home, hardlinked snapshot view, engine lock file), captures screenshots/logs/timings, and reports pass/fail per case. No third-party Python packages.

**Source of truth:** `README.md` in the repository root — setup (`nvts.json` / `nvts.example.json`), commands, case format, check-name table, and replay alignment flags. `docs/verified.md` records what was verified on NVForever 0.10.1. If this skill and the README disagree, the README wins.

## Workflow

1. Orient: `python3 -m nvts check` (validates paths, storage guard, template profile, view, cases), then `python3 -m nvts list`. Local paths live in the gitignored `nvts.json`.
2. Run cheap-first: `--layer L0` (engine alone, seconds) → `L1` (full-stack boot) → `L2` (TestMentats interior) → `L3` (cell-entry matrix). `python3 -m nvts run` does everything.
3. Read results in `artifacts/batches/<stamp>/summary.{md,json}`; per-case detail in `artifacts/runs/<stamp>-<case>/` (`result.json`, `engine.log`, `shots/`).
4. On failure: `python3 -m nvts bisect --case <id>` (or `run --case <id> --bisect`). Delta-debugging over enabled mods; a subset is kept only when it fails the *same* checks as the full stack, so boot-failures don't mask the real cause. Output: candidate reproducer `bisect.json` next to the run.
5. Human-reported bug: optionally make a checkpoint save with `python3 -m nvts play` (live profile, no test aids); then `python3 -m nvts record --name <slug> --save "<save>" --seconds N`. User plays, presses **F10** at the failure moment and **F12** for a screenshot, quits via Esc menu or `qqq`; **F11** is a logged stop marker only. Then `python3 -m nvts replay artifacts/recordings/<stamp>-<name>`. Replay maps recorder events from engine-log wall timestamps onto the engine trace clock, reports RMSE image distance, and runs hard alignment checks: `align:path` over recorded waypoints and `align:mark#N` at F10 marks (default 2°/150 units; override with `--max-align-angle` / `--max-align-pos`). Marks beyond the recording trace are skipped, not failed. It is a situation reproducer, not bit-exact input replay.
6. Housekeeping: `python3 -m nvts prune --keep-runs 20 --keep-recordings 10` (artifacts are large, never committed).

## Conventions

- The live profile and its saves are never modified. Exception: `nvts play` deliberately uses the live home so a new save lands in the live saves folder for `record` to copy.
- The snapshot view (`view_dir` in `nvts.json`) rebuilds automatically when `modlist.txt`/`plugins.txt` change (hardlink build, a few seconds for large packs).
- One engine at a time (lock file). Never launch the game manually while a run is active; conversely, never run the suite while the user is playing.
- Golden checks (`golden:<shot>=<ref>`) are **skipped, not failed**, until `golden/<ref>` exists. Seed goldens from your own pack's known-good run; none are committed.
- New cases are JSON in `cases/` (schema in README: `args`, `seconds`, `load`, `aids`, `shots`, `checks`, `world: view|engine`). Harness self-test without touching the live stack: `python3 tests/test_suite.py`.
- Bulk artifacts belong on the disk configured by `artifacts_dir` / `tmp_dir`; setting `required_mount` makes `check` fail loudly if that disk is missing.
- Replays made with an older recorder that did not bind `rec.shift` cannot reproduce a walk/run transition and may fail `align:path`.
- The suite replaces ad-hoc engine testing: prefer adding a case over a one-off `nvforever` command, so results accumulate as batches.
