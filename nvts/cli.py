"""Command line entry point: python3 -m nvts <command>."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

from . import bisect as bisect_mod
from . import quests as quests_mod, record as record_mod, replay as replay_mod, report, storage
from .cases import CaseError, load_cases
from .config import Config, ConfigError, dump_config, load_config
from .engine import (
    CodeModError, EngineBusy, _stop, base_command, base_env, engine_version, read_codemod, resolve_save, run_case,
)
from .lock import run_lock
from .trace import RecordingError
from .view import ViewError, build_view, enabled_mods, ensure_view, resolve_template, view_is_fresh, view_manifest

EXIT_CODES = "exit codes: 0 all passed, 1 something failed, 2 bad configuration or arguments, 3 another run is active"


def _add_common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--config", help="JSON config file (default: nvts.json in the repo root)")
    p.add_argument("--engine-dir")
    p.add_argument("--data-dir")
    p.add_argument("--profile-dir")
    p.add_argument("--view-dir")
    p.add_argument("--artifacts-dir")
    p.add_argument("--tmp-dir")


def _add_no_mods(p: argparse.ArgumentParser) -> None:
    p.add_argument("--no-mods", "--no-view", dest="no_mods", action="store_true",
                   help="launch the base game without the mod view (does it also happen without mods?)")


def _cfg(args) -> Config:
    overrides = {
        "engine_dir": getattr(args, "engine_dir", None),
        "data_dir": getattr(args, "data_dir", None),
        "profile_dir": getattr(args, "profile_dir", None),
        "view_dir": getattr(args, "view_dir", None),
        "artifacts_dir": getattr(args, "artifacts_dir", None),
        "tmp_dir": getattr(args, "tmp_dir", None),
    }
    return load_config(getattr(args, "config", None), {k: v for k, v in overrides.items() if v})


def _tool_check(cfg: Config, folder: str) -> tuple[bool, str]:
    """``fnvtool codemod check`` on one code mod folder."""
    try:
        out = subprocess.run([cfg.fnvtool, "codemod", "check", folder], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"cannot run fnvtool: {exc}"
    text = (out.stderr or out.stdout).strip()
    return out.returncode == 0, "" if out.returncode == 0 else (text.splitlines() or ["failed"])[-1][:160]


def cmd_check(args) -> int:
    cfg = _cfg(args)
    bad = 0

    def item(label: str, ok: bool | None, detail: str = "") -> None:
        nonlocal bad
        bad += ok is False
        print(f"{'ok  ' if ok else 'note' if ok is None else 'FAIL'}  {label:<26} {detail}")

    def path_item(label: str, field: str, ok: bool, path: str) -> None:
        item(label, ok, path if path else f"not set; give {field} in nvts.json")

    try:
        storage.ensure_storage(cfg)
        where = f"{cfg.required_mount} mounted, artifacts and tmp on it" if cfg.required_mount else \
            "artifacts and tmp directories ready"
        item("storage", True, where)
    except storage.StorageError as exc:
        item("storage", False, str(exc))

    path_item("engine", "engine_dir", os.path.isfile(cfg.engine), cfg.engine)
    if os.path.isfile(cfg.engine):
        version = engine_version(cfg)
        item("engine version", bool(version), version or "`nvforever --version` did not run")
    path_item("schemas", "engine_dir", os.path.isdir(os.path.join(cfg.schema_dir, "fnv")), cfg.schema_dir)
    path_item("data dir", "data_dir", os.path.isdir(cfg.data_dir), cfg.data_dir)
    if os.path.isdir(cfg.data_dir):
        item("FalloutNV.esm", "falloutnv.esm" in {n.lower() for n in os.listdir(cfg.data_dir)}, "in the data dir")
    has_tool = os.path.isfile(cfg.fnvtool)
    path_item("fnvtool", "engine_dir", has_tool, cfg.fnvtool)
    path_item("profile", "profile_dir", os.path.isdir(cfg.profile_dir), cfg.profile_dir)
    if os.path.isdir(cfg.profile_dir):
        for name in ("modlist.txt", "plugins.txt"):
            item(name, os.path.isfile(os.path.join(cfg.profile_dir, name)))
        try:
            template = resolve_template(cfg)
            item("template profile", True, os.path.dirname(next(iter(template.values()))))
            mods = enabled_mods(cfg.profile_dir)
            absent = [m for m in mods if not os.path.isdir(os.path.join(cfg.live_mods_dir, m))]
            detail = f"{len(mods)} in {cfg.live_mods_dir}"
            if absent:
                detail += f"; {len(absent)} have no folder there: {', '.join(absent[:5])}"
            item("enabled mods", not absent, detail)
            item("overwrite", None if not cfg.live_overwrite_dir else True, cfg.live_overwrite_dir or "none found")
            manifest = view_manifest(cfg)
            if manifest and view_is_fresh(cfg):
                item("view", True, f"{cfg.view_dir} (up to date, {manifest['mods']} mods)")
            else:
                state = "out of date" if manifest else "not built yet"
                item("view", None, f"{cfg.view_dir} is {state}; the next run builds it")
        except ViewError as exc:
            item("mod list", False, str(exc))

    try:
        cases = load_cases(cfg)
        by_layer: dict[str, int] = {}
        for c in cases:
            by_layer[c.get("layer", "?")] = by_layer.get(c.get("layer", "?"), 0) + 1
        layers = ", ".join(f"{k}={v}" for k, v in sorted(by_layer.items()))
        item("cases", True, f"{len(cases)} in {cfg.cases_dir} ({layers})")
    except CaseError as exc:
        cases = []
        item("cases", False, str(exc))

    from .cases import expand

    folders = {cfg.recorder_dir} | {expand(cfg, f) for c in cases for f in c.get("codemods") or []}
    for folder in sorted(folders):
        try:
            mod_id, _permissions = read_codemod(folder)
        except CodeModError as exc:
            item("code mod", False, str(exc))
            continue
        ok, detail = _tool_check(cfg, folder) if has_tool else (None, "not checked: no fnvtool")
        item(f"code mod {mod_id}", ok, detail or folder)

    for label, path in (("artifacts", cfg.artifacts_dir), ("tmp", cfg.tmp_dir)):
        try:
            s = storage.space(path)
            item(f"{label} space", s.free_gb > 20, f"{s.free_gb} GB free of {s.total_gb}")
        except OSError as exc:
            item(f"{label} space", False, str(exc))

    print("\nconfig: " + json.dumps(dump_config(cfg), indent=2))
    return 0 if bad == 0 else 1


def _view(cfg: Config, no_mods: bool, force: bool = False) -> str | None:
    """Build or refresh the view and say what it leaves out."""
    if no_mods:
        print("no mods: the base game only")
        return None
    info = ensure_view(cfg, force=force)
    print(f"view {'reused' if info.reused else 'built'}: {info.path} "
          f"({info.mods} mods, {info.plugins} plugins, {info.profile_hash[:12]})")
    for text in info.warnings():
        print(f"  WARNING: {text}")
    if info.unlisted_archives:
        print(f"  note: {len(info.unlisted_archives)} mod archive(s) are not ticked in archives.txt, so neither the "
              "game nor this view mounts them by that list")
    return info.path


def cmd_view(args) -> int:
    cfg = _cfg(args)
    storage.ensure_storage(cfg)
    _view(cfg, no_mods=False, force=args.force)
    return 0


def cmd_list(args) -> int:
    cfg = _cfg(args)
    cases = load_cases(cfg, layers=args.layer, only=args.case)
    if args.json:
        print(json.dumps(cases, indent=2))
        return 0
    for c in cases:
        print(f"{c.get('layer', '?'):<3} {c['id']:<34} {c.get('description') or ''}")
    print(f"\n{len(cases)} case(s)")
    return 0


def _run_with_retries(cfg: Config, case: dict, view: str | None, quiet: bool, codemods: list[str]):
    """Run a case, again after a failure; a pass on a later try stays marked as flaky."""
    failed: list[str] = []
    while True:
        tag = f"{time.strftime('%Y%m%d-%H%M%S')}-{case['id']}" + (f"-retry{len(failed)}" if failed else "")
        result = run_case(cfg, case, view_dir=view, quiet=quiet, tag=tag, codemods=codemods)
        if failed:
            result.failed_attempts = list(failed)
            result.save()
        print(f"  {result.describe()}", flush=True)
        if result.status == "skip":
            print(f"    skipped: {result.meta['skip_reason']}")
        if result.status != "fail" or len(failed) >= cfg.retries:
            return result
        failed.append(result.run_dir)
        print(f"    retry {len(failed)}/{cfg.retries}", flush=True)


def cmd_run(args) -> int:
    cfg = _cfg(args)
    storage.ensure_storage(cfg)
    cases = load_cases(cfg, layers=args.layer, only=args.case)
    extra_mods = [os.path.abspath(f) for f in args.codemod or []]
    for folder in extra_mods:
        read_codemod(folder)  # a wrong folder stops here, not in the first case
    if args.no_mods:
        cases = [{**c, "world": "engine"} for c in cases]
    view = None
    if any(c.get("world", "view") == "view" for c in cases):
        view = _view(cfg, no_mods=False)

    results = []
    stopped = None
    try:
        for case in cases:
            result = _run_with_retries(cfg, case, view, args.quiet, extra_mods)
            results.append(result)
            if result.status in ("pass", "skip"):
                continue
            if result.status == "fail" and view and (args.bisect or cfg.bisect_on_fail) \
                    and case.get("world", "view") == "view":
                payload = bisect_mod.bisect(cfg, case, baseline=result, progress=lambda m: print(m, flush=True))
                path = bisect_mod.write(os.path.join(result.run_dir, "bisect.json"), payload)
                print(f"    bisect: {payload['status']} "
                      f"({payload.get('mods_minimal', '?')}/{payload['mods_total']} mods) -> {path}", flush=True)
            if args.stop_on_fail:
                stopped = f"stopped after {case['id']} failed"
                break
    except (EngineBusy, KeyboardInterrupt) as exc:
        # Keep the report of what did run.
        stopped = str(exc) or "interrupted"
        raise
    finally:
        if results:
            left = len(cases) - len(results)
            batch = report.write_report(cfg, results, {
                "view": view,
                "engine": engine_version(cfg),
                "layers": ", ".join(args.layer or []) or "all",
                "code mods added": ", ".join(extra_mods),
                "not run": f"{left} case(s): {stopped}" if left else None,
            })
            print(f"\n{report.headline(results)}; report: {os.path.join(batch, 'summary.md')}")
    return 1 if any(r.status in ("fail", "error") for r in results) else 0


def cmd_record(args) -> int:
    cfg = _cfg(args)
    storage.ensure_storage(cfg)
    out = record_mod.record(
        cfg,
        name=args.name,
        save=args.save,
        cell=getattr(args, "cell", None),
        seconds=args.seconds,
        notes=args.notes or "",
        interval=args.interval,
        no_mods=args.no_mods,
    )
    return 0 if out["usable"] else 1


def cmd_replay(args) -> int:
    cfg = _cfg(args)
    storage.ensure_storage(cfg)
    payload = replay_mod.replay(
        cfg,
        args.recording,
        no_mods=args.no_mods,
        max_angle_deg=args.max_align_angle,
        max_pos_units=args.max_align_pos,
    )
    status = payload["result"]["status"]
    replayed = payload["schedule"]
    print(f"replay: {status}  ({replayed['look']} look, {replayed['moves']} move and {replayed['keys']} key entries)")
    for c in payload["result"]["checks"]:
        if not c["name"].startswith("align:"):
            continue
        tag = "pass" if c["ok"] is True else ("skip" if c["ok"] is None else "FAIL")
        print(f"  {c['name']}: {tag}  {c['detail']}")
    for d in payload.get("image_distance") or []:
        print(f"  distance to {d['recorded']}: " + (f"RMSE {d['rmse']:.4f}" if "rmse" in d else d["error"]))
    print(f"run: {payload['result']['run_dir']}")
    if not payload["profile_hash_matches"]:
        print("  note: the live profile changed since the recording; the view was rebuilt.")
    return 0 if status == "pass" else 1


def cmd_play(args) -> int:
    """Launch the game by hand with the live home and no test aids.

    The live NVForever home is used, so saves the player makes land in the
    profile's own saves folder where `record` can pick them up. The mods come
    from the snapshot view, as in every other command.
    """
    cfg = _cfg(args)
    storage.ensure_storage(cfg)
    if not os.path.isdir(cfg.profile_dir):
        raise ViewError(f"no profile folder at {cfg.profile_dir or '(profile_dir is not set)'}")
    view = _view(cfg, args.no_mods)
    env = base_env(cfg, cfg.live_nvforever_home)
    cmd = base_command(cfg, view) + ["--play"]
    if args.save:
        cmd += ["--load", resolve_save(cfg, args.save)]
    print(f"  home: {env['NVFOREVER_HOME']}")
    print(f"  saves: {cfg.live_saves_dir}")
    print("  Esc -> Quit when done; new saves land in the saves folder above.", flush=True)
    with run_lock(cfg, timeout=0):
        proc = subprocess.Popen(
            cmd, cwd=args.cwd or cfg.tmp_dir, env=env, start_new_session=os.name != "nt"
        )
        try:
            return proc.wait()
        finally:
            _stop(proc)


def cmd_bisect(args) -> int:
    cfg = _cfg(args)
    storage.ensure_storage(cfg)
    case = load_cases(cfg, only=[args.case])[0]
    baseline = bisect_mod.load_result(args.from_run) if args.from_run else None
    if baseline and baseline.case_id != case["id"]:
        raise ViewError(f"{args.from_run} is a run of {baseline.case_id}, not of {case['id']}")
    payload = bisect_mod.bisect(
        cfg,
        case,
        baseline=baseline,
        max_runs=args.max_runs,
        keep=args.keep or None,
        progress=lambda m: print(m, flush=True),
    )
    path = bisect_mod.write(
        os.path.join(cfg.artifacts_dir, "bisect", f"{time.strftime('%Y%m%d-%H%M%S')}-{case['id']}.json"), payload
    )
    print(f"baseline: {payload['baseline']}")
    if payload["status"] == "not-failing":
        print(f"the case does not fail with every mod on, so there is nothing to bisect -> {path}")
        return 1
    print(f"\n{payload['status']}: {payload['mods_minimal']}/{payload['mods_total']} mods, "
          f"{payload['runs']} runs -> {path}")
    if not payload["finished"]:
        print("the run limit ended the search; a larger --max-runs may find fewer mods")
    for name in payload["minimal_mods"][:20]:
        print(f"  {name}")
    return 0 if payload["status"] == "found" else 1


def cmd_quests(args) -> int:
    cfg = _cfg(args)
    storage.ensure_storage(cfg)
    suite = quests_mod.load_suite(args.suite)
    chains = quests_mod.pick(suite, args.only)
    if args.list:
        for c in chains:
            print(f"{c['id']:<42} {c.get('title') or c.get('notes') or ''}")
        print(f"\n{len(chains)} chain(s)")
        return 0
    payload = quests_mod.run(
        cfg, suite, chains, jobs=args.jobs or quests_mod.default_jobs(), folder=args.chains,
        bisect_new=args.bisect, progress=lambda m: print(m, flush=True),
    )
    print(f"\n{payload['headline']}; report: {os.path.join(payload['folder'], 'summary.md')}")
    states = [r["status"] for r in payload["results"]]
    if set(states) == {"skip"}:
        print("nothing ran")
        return 1
    return 1 if "fail" in states else 0


def cmd_prune(args) -> int:
    cfg = _cfg(args)
    removed, failed = storage.prune(cfg, args.keep_runs, args.keep_recordings, args.keep_batches)
    for path in removed:
        print(f"removed {path}")
    for reason in failed:
        print(f"could not remove {reason}", file=sys.stderr)
    print(f"{len(removed)} item(s) removed")
    return 1 if failed else 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="nvts", description="Autonomous test suite for NVForever mods and mod packs: cases, play-test recording, replay and bisection.", epilog=EXIT_CODES)
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("check", help="validate paths, storage, view and cases")
    _add_common(c)
    c.set_defaults(func=cmd_check)

    v = sub.add_parser("view", help="build or refresh the snapshot view")
    _add_common(v)
    v.add_argument("--force", action="store_true")
    v.set_defaults(func=cmd_view)

    ls = sub.add_parser("list", help="list cases")
    _add_common(ls)
    ls.add_argument("--layer", action="append")
    ls.add_argument("--case", action="append")
    ls.add_argument("--json", action="store_true")
    ls.set_defaults(func=cmd_list)

    r = sub.add_parser("run", help="run cases unattended")
    _add_common(r)
    r.add_argument("--layer", action="append", help="L0, L1, L2 ... (repeatable or comma-separated)")
    r.add_argument("--case", action="append", help="case id (repeatable or comma-separated)")
    _add_no_mods(r)
    r.add_argument("--codemod", action="append", metavar="FOLDER",
                   help="also load this code mod in every case, switched on and approved (repeatable)")
    r.add_argument("--bisect", action="store_true", help="bisect mods on failure")
    r.add_argument("--quiet", action="store_true")
    r.add_argument("--stop-on-fail", action="store_true")
    r.set_defaults(func=cmd_run)

    pl = sub.add_parser("play", help="play by hand with the live home and saves (no test aids)")
    _add_common(pl)
    pl.add_argument("--save", help="save name in the live saves folder, or a path")
    _add_no_mods(pl)
    pl.add_argument("--cwd", help="working directory for the engine process")
    pl.set_defaults(func=cmd_play)

    rec = sub.add_parser("record", help="record a hands-on play session")
    _add_common(rec)
    rec.add_argument("--name", required=True)
    rec.add_argument("--save", help="save name in the live saves folder, or a path")
    rec.add_argument("--cell", help="spawn into this cell with a new game instead of loading a save")
    rec.add_argument("--seconds", type=int, default=900)
    rec.add_argument("--interval", type=int, default=10, help="seconds between evidence screenshots")
    rec.add_argument("--notes", default="")
    _add_no_mods(rec)
    rec.set_defaults(func=cmd_record)

    rep = sub.add_parser("replay", help="replay a recording from its checkpoint")
    _add_common(rep)
    rep.add_argument("recording", help="recording folder or recording.json")
    _add_no_mods(rep)
    rep.add_argument(
        "--max-align-angle", type=float,
        default=replay_mod.DEFAULT_MAX_ALIGN_ANGLE_DEG, metavar="DEG",
        help="fail alignment when heading/pitch drift exceeds DEG",
    )
    rep.add_argument(
        "--max-align-pos", type=float,
        default=replay_mod.DEFAULT_MAX_ALIGN_POS_UNITS, metavar="UNITS",
        help="fail alignment when eye position drift exceeds UNITS",
    )
    rep.set_defaults(func=cmd_replay)

    b = sub.add_parser("bisect", help="shrink a failing stack to fewer mods")
    _add_common(b)
    b.add_argument("--case", required=True)
    b.add_argument("--max-runs", type=int, help="engine runs allowed, the baseline included")
    b.add_argument("--from-run", metavar="FOLDER", help="use this failed run as the baseline instead of a new one")
    b.add_argument("--keep", action="append", help="pin a mod in every subset (repeatable)")
    b.set_defaults(func=cmd_bisect)

    q = sub.add_parser("quests", help="play quests offline, with and without your mods (no game window)")
    _add_common(q)
    q.add_argument("--suite", default="fallout3-main", help="a file of quests/, or a path (default: fallout3-main)")
    q.add_argument("--only", action="append", metavar="TEXT", help="chains whose id contains this (repeatable or comma-separated)")
    q.add_argument("--list", action="store_true", help="list the chains and stop")
    q.add_argument("--jobs", type=int, help="runs at once, about 4 GB each (default: from free memory, at most 3)")
    q.add_argument("--chains", metavar="FOLDER", help="take the chain files from here instead of downloading them")
    q.add_argument("--bisect", action="store_true", help="find which plugins bring a new finding")
    q.set_defaults(func=cmd_quests)

    pr = sub.add_parser("prune", help="delete old runs, recordings and batches")
    _add_common(pr)
    pr.add_argument("--keep-runs", type=int, default=20)
    pr.add_argument("--keep-recordings", type=int, default=10)
    pr.add_argument("--keep-batches", type=int, default=40)
    pr.set_defaults(func=cmd_prune)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except EngineBusy as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3
    except (
        ConfigError, ViewError, CaseError, CodeModError, RecordingError, storage.StorageError, FileNotFoundError,
        quests_mod.QuestError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
