"""Shrink a failing full stack to a smaller failing set of mods.

The proven workflow on this pack is a controlled A/B view: rebuild a view from a
subset and rerun the same case. This module automates delta-debugging (ddmin)
over the enabled mod list. A subset counts as failing only when the run fails
the same checks as the original, so removing a mod that merely prevents the
game from starting is not mistaken for a smaller reproducer.
"""
from __future__ import annotations

import json
import os

from .config import Config
from .engine import run_case
from .view import build_view, enabled_mods


def _failing_names(result) -> list[str]:
    return sorted(c.name for c in result.failed())


def _run_subset(cfg: Config, case: dict, mods: list[str], dest: str, tag: str):
    build_view(cfg, dest=dest, mods=mods)
    return run_case(
        cfg,
        case,
        view_dir=dest,
        tag=tag,
        quiet=True,
        extra_env={"NVTS_SUBSET": "1"},
    )


def _split(items: list[str], parts: int) -> list[list[str]]:
    size = max(1, (len(items) + parts - 1) // parts)
    return [items[i : i + size] for i in range(0, len(items), size)]


def bisect(
    cfg: Config,
    case: dict,
    baseline=None,
    max_runs: int | None = None,
    keep: list[str] | None = None,
    progress=None,
) -> dict:
    """Return the smallest subset this search found, plus every step it took."""
    dest = cfg.view_dir + "-bisect"
    max_runs = max_runs or cfg.bisect_max_runs
    pool = enabled_mods(cfg.profile_dir)
    pinned = [m for m in (keep or []) if m in pool]
    movable = [m for m in pool if m not in pinned]

    runs = 0
    steps: list[dict] = []

    if baseline is None or baseline.status == "pass":
        baseline = _run_subset(cfg, case, pool, dest, "bisect-baseline")
        runs += 1
    wanted = _failing_names(baseline)
    if baseline.status != "fail":
        return {
            "schema": "nvts.bisect/1",
            "status": "not-failing",
            "baseline": baseline.describe(),
            "runs": runs,
            "steps": steps,
        }
    steps.append({"kind": "baseline", "mods": len(pool), "failing": wanted, "run": baseline.run_dir})

    def fails(mods: list[str], label: str) -> bool:
        nonlocal runs
        runs += 1
        if progress:
            progress(f"    bisect {label}: {len(mods)} mods ({runs}/{max_runs})")
        r = _run_subset(cfg, case, mods, dest, f"bisect-{runs:02d}")
        names = _failing_names(r)
        same = r.status == "fail" and names == wanted
        steps.append(
            {
                "kind": label,
                "mods": len(mods),
                "status": r.status,
                "failing": names,
                "same": same,
                "run": r.run_dir,
            }
        )
        return same

    current = list(movable)
    parts = 2
    while len(current) >= 2 and runs < max_runs:
        chunks = _split(current, parts)
        reduced = False
        for i in range(len(chunks)):
            candidate = [m for j, chunk in enumerate(chunks) if j != i for m in chunk]
            if not candidate:
                continue
            if fails(pinned + candidate, f"remove chunk {i + 1}/{len(chunks)}"):
                current = candidate
                parts = max(parts - 1, 2)
                reduced = True
                break
            if runs >= max_runs:
                break
        if not reduced:
            if parts >= len(current):
                break
            parts = min(len(current), parts * 2)

    minimal = pinned + current
    status = "found" if len(minimal) < len(pool) else "no-reduction"
    return {
        "schema": "nvts.bisect/1",
        "status": status,
        "case": case.get("id"),
        "runs": runs,
        "baseline": baseline.describe(),
        "failing": wanted,
        "mods_total": len(pool),
        "mods_minimal": len(minimal),
        "minimal_mods": minimal,
        "removed_mods": [m for m in pool if m not in minimal],
        "steps": steps,
        "caveat": (
            "A subset is a candidate reproducer, not a root cause: the run must fail the "
            "same checks. Verify by rerunning the case against the subset view."
        ),
    }


def write(path: str, payload: dict) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
    return path
