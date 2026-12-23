"""Command line entry point: python3 -m nvts <command>."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

from . import bisect as bisect_mod
from . import checks, record as record_mod, replay as replay_mod, report, storage
from .cases import CaseError, load_cases
from .config import Config, dump_config, load_config
from .engine import EngineBusy, _engine_version, resolve_save, run_case
from .view import ViewError, build_view, enabled_mods, ensure_view, profile_hash, resolve_template, view_manifest


def _add_common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--config", help="JSON config file (default: nvts.json in the repo root)")
    p.add_argument("--engine-dir")
    p.add_argument("--data-dir")
    p.add_argument("--profile-dir")
    p.add_argument("--view-dir")
    p.add_argument("--artifacts-dir")
    p.add_argument("--tmp-dir")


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


def cmd_check(args) -> int:
    cfg = _cfg(args)
    bad = 0

    def item(label: str, ok: bool, detail: str = "") -> None:
        nonlocal bad
        if not ok:
            bad += 1
        print(f"{'ok  ' if ok else 'FAIL'}  {label:<26} {detail}")

    try:
        storage.ensure_storage(cfg)
        if cfg.required_mount:
            item("storage", True, f"{cfg.required_mount} mounted, artifacts and tmp on it")
        else:
            item("storage", True, "artifacts and tmp directories ready")
    except storage.StorageError as exc:
        item("storage", False, str(exc))

    item("engine", os.access(cfg.engine, os.X_OK), cfg.engine)
    item("engine version", True, _engine_version(cfg))
    item("data dir", os.path.isdir(cfg.data_dir), cfg.data_dir)
    item("fnvtool", os.access(cfg.fnvtool, os.X_OK), cfg.fnvtool)
    item("profile", os.path.isdir(cfg.profile_dir), cfg.profile_dir)
    item("modlist", os.path.isfile(os.path.join(cfg.profile_dir, "modlist.txt")))
    item("plugins", os.path.isfile(os.path.join(cfg.profile_dir, "plugins.txt")))
    try:
        template = resolve_template(cfg)
        item("template profile", True, os.path.dirname(next(iter(template.values()))))
    except ViewError as exc:
        item("template profile", False, str(exc))
    try:
        mods = enabled_mods(cfg.profile_dir)
        item("enabled mods", True, str(len(mods)))
    except ViewError as exc:
        item("enabled mods", False, str(exc))

    manifest = view_manifest(cfg)
    if manifest:
        fresh = manifest.get("profile_hash") == profile_hash(cfg)
        item("view", True, f"{cfg.view_dir} ({'fresh' if fresh else 'STALE'}, {manifest.get('mods')} mods)")
        if not fresh:
            print("      rebuild with: python3 -m nvts view")
    else:
        item("view", False, f"not built at {cfg.view_dir}")

    try:
        cases = load_cases(cfg)
        item("cases", True, f"{len(cases)} in {cfg.cases_dir}")
        by_layer: dict[str, int] = {}
        for c in cases:
            by_layer[c.get("layer", "?")] = by_layer.get(c.get("layer", "?"), 0) + 1
        if by_layer:
            print("      layers: " + ", ".join(f"{k}={v}" for k, v in sorted(by_layer.items())))
    except CaseError as exc:
        item("cases", False, str(exc))

    rec = os.path.join(cfg.recorder_dir, "codemod.toml")
    if os.path.isfile(rec):
        out = subprocess.run(
            [cfg.fnvtool, "codemod", "check", cfg.recorder_dir],
            capture_output=True,
            text=True,
        )
        detail = (out.stderr or out.stdout).strip().splitlines()[0] if (out.stderr or out.stdout).strip() else ""
        item("recorder codemod", out.returncode == 0, detail[:110])
    else:
        item("recorder codemod", False, f"missing {rec}")

    for label, path in (("artifacts", cfg.artifacts_dir), ("tmp", cfg.tmp_dir)):
        try:
            s = storage.space(path)
            item(f"{label} space", s.free_gb > 20, f"{s.free_gb} GB free of {s.total_gb}")
        except OSError as exc:
            item(f"{label} space", False, str(exc))

    print()
    print("config: " + json.dumps(dump_config(cfg), indent=2))
    return 0 if bad == 0 else 1


def cmd_view(args) -> int:
    cfg = _cfg(args)
    storage.ensure_storage(cfg)
    info = build_view(cfg, dest=cfg.view_dir) if args.force else ensure_view(cfg)
    state = "reused" if info.reused else "built"
    print(f"view {state}: {info.path}")
    print(f"  mods={info.mods} plugins={info.plugins} hash={info.profile_hash[:12]}")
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


def cmd_run(args) -> int:
    cfg = _cfg(args)
    storage.ensure_storage(cfg)
    cases = load_cases(cfg, layers=args.layer, only=args.case)
    if not cases:
        print("no cases matched", file=sys.stderr)
        return 2

    view = None
    if any(c.get("world", "view") == "view" for c in cases):
        view = None if args.no_view else ensure_view(cfg).path
        print(f"view: {view}")

    results = []
    failures = 0
    for case in cases:
        attempt = 0
        while True:
            tag = None
            if attempt:
                tag = f"{time.strftime('%Y%m%d-%H%M%S')}-{case['id']}-retry{attempt}"
            try:
                result = run_case(
                    cfg, case, view_dir=view, quiet=args.quiet, tag=tag,
                    extra_env={"NVF_PLAY_AIDS_FROM_SCRIPTS": "1"} if case.get("world", "view") == "view" else None,
                )
            except EngineBusy as exc:
                print(f"  {case['id']}: {exc}", file=sys.stderr)
                return 3
            print(f"  {case['id']}: {result.status}  {result.describe()}", flush=True)
            if result.status == "fail" and attempt < cfg.retries:
                attempt += 1
                print(f"    retry {attempt}/{cfg.retries}", flush=True)
                continue
            if result.status == "pass" and attempt:
                print(f"    passed on retry {attempt}")
            break
        results.append(result)
        if result.status != "pass":
            failures += 1
            if args.bisect or cfg.bisect_on_fail:
                payload = bisect_mod.bisect(
                    cfg, case, baseline=result, progress=lambda m: print(m, flush=True)
                )
                path = os.path.join(result.run_dir, "bisect.json")
                bisect_mod.write(path, payload)
                print(
                    f"    bisect: {payload['status']} "
                    f"({payload.get('mods_minimal', '?')}/{payload.get('mods_total', '?')} mods) -> {path}",
                    flush=True,
                )
            if args.stop_on_fail:
                break

    extra = {
        "view": view,
        "profile_hash": profile_hash(cfg) if os.path.isdir(cfg.profile_dir) else None,
        "layers": args.layer or ["all"],
    }
    batch = report.write_report(cfg, results, extra)
    passed = sum(1 for r in results if r.status == "pass")
    print(f"\n{passed}/{len(results)} passed; report: {batch}/summary.md")
    return 0 if failures == 0 else 1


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
        no_view=args.no_view,
    )
    return 0


def cmd_replay(args) -> int:
    cfg = _cfg(args)
    storage.ensure_storage(cfg)
    payload = replay_mod.replay(
        cfg,
        args.recording,
        no_view=args.no_view,
        max_angle_deg=args.max_align_angle,
        max_pos_units=args.max_align_pos,
    )
    status = payload["result"]["status"]
    print(f"replay: {status}  schedule={payload['schedule']}  aids={payload['aids_bytes']}")
    for c in payload["result"]["checks"]:
        if not c["name"].startswith("align:"):
            continue
        tag = "pass" if c["ok"] is True else ("skip" if c["ok"] is None else "FAIL")
        print(f"  {c['name']}: {tag}  {c['detail']}")
    for d in payload.get("image_distance") or []:
        print(f"  distance to {d['recorded']}: RMSE {d['rmse']:.4f}")
    print(f"run: {payload['result']['run_dir']}")
    if not payload["profile_hash_matches"]:
        print("  note: the live profile changed since the recording; the view was rebuilt.")
    return 0 if status == "pass" else 1


def cmd_play(args) -> int:
    """Launch the game by hand against the live profile, with no test aids.

    The live NVForever home is used, so saves the player makes land in the
    profile's own saves folder where `record` can pick them up.
    """
    cfg = _cfg(args)
    storage.ensure_storage(cfg)
    view = None if args.no_view else ensure_view(cfg).path
    env = dict(os.environ)
    env.update(cfg.extra_env)
    env["NVFOREVER_HOME"] = cfg.live_nvforever_home
    env["TMPDIR"] = cfg.tmp_dir
    cmd = [cfg.engine, "--esm-schema", os.path.join(cfg.sdk_schema_dir, "fnv"),
           "--nif-schema", os.path.join(cfg.sdk_schema_dir, "nif"),
           "--data", cfg.data_dir]
    if view:
        cmd += ["--mo2", view, "--profile", cfg.view_profile_name]
    cmd += ["--play"]
    if args.save:
        cmd += ["--load", resolve_save(cfg, args.save)]
    print(f"launching: {' '.join(cmd[-6:])}")
    print(f"  home: {env['NVFOREVER_HOME']}")
    print(f"  saves: {cfg.live_saves_dir}")
    print("  Esc -> Quit when done; new saves land in the saves folder above.")
    sys.stdout.flush()
    proc = subprocess.Popen(cmd, cwd=args.cwd or cfg.tmp_dir, env=env)
    return proc.wait()


def cmd_bisect(args) -> int:
    cfg = _cfg(args)
    storage.ensure_storage(cfg)
    cases = load_cases(cfg, only=[args.case])
    if not cases:
        print(f"no case {args.case!r}", file=sys.stderr)
        return 2
    view = None if args.no_view else ensure_view(cfg).path
    baseline = None
    if not args.trust_failure:
        baseline = run_case(cfg, cases[0], view_dir=view)
        print(f"baseline: {baseline.describe()}")
    payload = bisect_mod.bisect(
        cfg,
        cases[0],
        baseline=baseline,
        max_runs=args.max_runs,
        keep=args.keep or None,
        progress=lambda m: print(m, flush=True),
    )
    path = os.path.join(cfg.artifacts_dir, "bisect", f"{args.case}.json")
    bisect_mod.write(path, payload)
    print(f"\n{payload['status']}: {payload.get('mods_minimal')}/{payload.get('mods_total')} mods, "
          f"{payload.get('runs')} runs -> {path}")
    return 0 if payload["status"] == "found" else 1


def cmd_prune(args) -> int:
    cfg = _cfg(args)
    removed = storage.prune(cfg, args.keep_runs, args.keep_recordings, args.keep_batches)
    for path in removed:
        print(f"removed {path}")
    print(f"{len(removed)} item(s) removed")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="nvts", description="Autonomous test suite for NVForever mods and mod packs: cases, play-test recording, replay and bisection.")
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
    r.add_argument("--layer", action="append", help="L0 L1 L2 ... (repeatable)")
    r.add_argument("--case", action="append", help="case id (repeatable)")
    r.add_argument("--no-view", action="store_true", help="use the live profile instead of a snapshot")
    r.add_argument("--bisect", action="store_true", help="bisect mods on failure")
    r.add_argument("--quiet", action="store_true")
    r.add_argument("--stop-on-fail", action="store_true")
    r.set_defaults(func=cmd_run)

    pl = sub.add_parser("play", help="play by hand against the live profile (no test aids)")
    _add_common(pl)
    pl.add_argument("--save", help="save name in the live saves folder, or a path")
    pl.add_argument("--no-view", action="store_true")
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
    rec.add_argument("--no-view", action="store_true")
    rec.set_defaults(func=cmd_record)

    rep = sub.add_parser("replay", help="replay a recording from its checkpoint")
    _add_common(rep)
    rep.add_argument("recording", help="recording folder or recording.json")
    rep.add_argument("--no-view", action="store_true")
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
    b.add_argument("--max-runs", type=int)
    b.add_argument("--keep", action="append", help="pin a mod in every subset")
    b.add_argument("--trust-failure", action="store_true", help="skip the baseline run")
    b.add_argument("--no-view", action="store_true")
    b.set_defaults(func=cmd_bisect)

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
    except (ViewError, CaseError, storage.StorageError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
