"""Shrink a failing full stack to a smaller failing set of mods.

A controlled A/B view: rebuild a view from a subset and rerun the same case.
This module automates delta-debugging (ddmin) over the enabled mod list. A
subset counts as failing only when the run fails the same checks as the
original AND shows the same symptom (exit code, panic or at least one of the
same errors), so removing a mod that merely breaks the game in another way is
not mistaken for a smaller reproducer.
"""
from __future__ import annotations

import json
import os
import re
import time

from . import checks
from .config import Config
from .engine import CheckResult, RunResult, run_case
from .lock import run_lock
from .view import ViewError, build_view, enabled_mods


def _normal(line: str) -> str:
    """A log line without what differs from run to run: time, numbers, ids, paths."""
    line = re.sub(r"^\S+Z?\s+(?=(?:ERROR|WARN)\b)", "", line.strip())
    line = re.sub(r"(?:[A-Za-z]:)?[\\/][^\s\"']*[\\/]", "", line)
    line = re.sub(r"\b0x[0-9A-Fa-f]+\b|\b[0-9A-Fa-f]{8}\b", "#", line)
    return re.sub(r"\d+(?:\.\d+)?", "#", line)


def signature(result: RunResult) -> dict:
    """How a run failed, in terms that can be compared between runs."""
    log = checks._read(result.engine_log)
    errors = [l for l in log.splitlines() if (m := checks.LEVEL_RE.match(l)) and m.group(1) == "ERROR"]
    panic = checks.PANIC_RE.search(log) or checks.PANIC_RE.search(checks._read(result.stdout))
    return {
        "checks": sorted(c.name for c in result.failed()),
        "exit": "timeout" if result.timed_out else result.exit_code,
        "errors": sorted({_normal(l) for l in errors}),
        "panic": _normal(panic.string[panic.start() :].splitlines()[0]) if panic else None,
    }


def same_failure(want: dict, got: dict) -> bool:
    if any(want[k] != got[k] for k in ("checks", "exit", "panic")):
        return False
    return not want["errors"] or bool(set(want["errors"]) & set(got["errors"]))


def _split(items: list[str], parts: int) -> list[list[str]]:
    """``items`` in ``parts`` pieces whose sizes differ by at most one."""
    size, extra = divmod(len(items), parts)
    out, at = [], 0
    for i in range(parts):
        end = at + size + (i < extra)
        out.append(items[at:end])
        at = end
    return [chunk for chunk in out if chunk]


class _Budget(Exception):
    pass


def bisect(
    cfg: Config,
    case: dict,
    baseline: RunResult | None = None,
    max_runs: int | None = None,
    keep: list[str] | None = None,
    progress=None,
) -> dict:
    """Return the smallest subset this search found, plus every step it took.

    ``baseline`` is a run of the case that already failed with every mod on;
    without one it is run first. ``max_runs`` counts every engine run here.
    """
    if case.get("world", "view") != "view":
        raise ViewError(f"case {case.get('id')} runs without mods, so there are none to bisect")
    dest = cfg.view_dir + "-bisect"
    limit = max_runs or cfg.bisect_max_runs
    pool = enabled_mods(cfg.profile_dir)
    unknown = [m for m in keep or [] if m not in pool]
    if unknown:
        raise ViewError(f"--keep names mods that are not enabled: {', '.join(unknown)}")
    pinned = [m for m in pool if m in set(keep or [])]
    # Every session has its own run folders: a reused one would let an old
    # log or screenshot decide the verdict.
    session = f"{time.strftime('%Y%m%d-%H%M%S')}-bisect-{case.get('id')}"
    runs = 0
    steps: list[dict] = []

    def run(mods: list[str] | None, label: str) -> RunResult:
        nonlocal runs
        if runs >= limit:
            raise _Budget
        runs += 1
        if progress:
            progress(f"    bisect {label}: {len(pool if mods is None else mods)} mods ({runs}/{limit})")
        with run_lock(cfg):
            view = build_view(cfg, dest=dest, mods=pool if mods is None else mods)
        return run_case(cfg, case, view_dir=view.path, tag=f"{session}-{runs:02d}", quiet=True)

    if baseline is None:
        baseline = run(None, "baseline")
    want = signature(baseline)
    report = {
        "schema": "nvts.bisect/2",
        "case": case.get("id"),
        "baseline": baseline.describe(),
        "failing": want["checks"],
        "signature": want,
        "mods_total": len(pool),
    }
    if baseline.status != "fail":
        return {**report, "status": "not-failing", "runs": runs, "steps": steps}
    steps.append({"kind": "baseline", "mods": len(pool), "failing": want["checks"], "run": baseline.run_dir})

    tried: dict[tuple[str, ...], bool] = {}

    def fails(mods: list[str], label: str) -> bool:
        chosen = [m for m in pool if m in set(mods) or m in set(pinned)]
        key = tuple(chosen)
        if key not in tried:
            result = run(chosen, label)
            got = signature(result)
            tried[key] = result.status == "fail" and same_failure(want, got)
            steps.append({
                "kind": label, "mods": len(chosen), "status": result.status, "failing": got["checks"],
                "same": tried[key], "signature": got, "run": result.run_dir,
            })
        return tried[key]

    current = [m for m in pool if m not in set(pinned)]
    finished = False
    try:
        parts = 2
        while len(current) >= 2:
            chunks = _split(current, parts)
            # A failing chunk shrinks the list fastest; else leave one out.
            tests = [(c, f"only chunk {i}/{len(chunks)}", 2) for i, c in enumerate(chunks, 1)]
            if len(chunks) > 2:
                tests += [
                    ([m for m in current if m not in set(c)], f"without chunk {i}/{len(chunks)}", max(parts - 1, 2))
                    for i, c in enumerate(chunks, 1)
                ]
            for mods, label, next_parts in tests:
                if fails(mods, label):
                    current, parts = mods, next_parts
                    break
            else:
                if parts >= len(current):
                    break
                parts = min(len(current), parts * 2)
        if len(current) == 1 and fails([], "no movable mods"):
            current = []
        finished = True
    except _Budget:
        pass

    minimal = [m for m in pool if m in set(current) or m in set(pinned)]
    return {
        **report,
        "status": "found" if len(minimal) < len(pool) else "no-reduction",
        # False: the run limit ended the search, so fewer mods may be enough.
        "finished": finished,
        "runs": runs,
        "mods_minimal": len(minimal),
        "minimal_mods": minimal,
        "removed_mods": [m for m in pool if m not in set(minimal)],
        "steps": steps,
        "caveat": (
            "A subset is a candidate reproducer, not a root cause. Plugins whose master is not in "
            "the subset are left out of it. Verify by rerunning the case with only these mods."
        ),
    }


def load_result(run_dir: str) -> RunResult:
    """The RunResult an earlier run saved in its folder."""
    path = os.path.join(run_dir, "result.json") if os.path.isdir(run_dir) else run_dir
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        data.pop("flaky", None)
        data["checks"] = [CheckResult(**c) for c in data["checks"]]
        return RunResult(**data)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ViewError(f"{path} is not the result of a run: {exc}") from exc


def write(path: str, payload: dict) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
    return path
