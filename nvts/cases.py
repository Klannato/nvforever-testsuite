"""Loading and validating case definitions (cases/*.json)."""
from __future__ import annotations

import glob
import json
import os

from .config import Config

WORLDS = {"view", "engine"}


class CaseError(ValueError):
    pass


def _validate(case: dict, source: str) -> None:
    if not isinstance(case, dict):
        raise CaseError(f"{source}: each case must be an object")
    cid = case.get("id")
    if not isinstance(cid, str) or not cid:
        raise CaseError(f"{source}: case without a string id")
    if case.get("world", "view") not in WORLDS:
        raise CaseError(f"{source}: {cid}: world must be one of {sorted(WORLDS)}")
    for key in ("args", "shots", "checks"):
        if key in case and not isinstance(case[key], list):
            raise CaseError(f"{source}: {cid}: {key} must be a list")
    for item in case.get("shots") or []:
        if isinstance(item, str):
            if ":" not in item:
                raise CaseError(f"{source}: {cid}: shot {item!r} needs <seconds>:<name>")
        elif not isinstance(item, dict) or "t" not in item:
            raise CaseError(f"{source}: {cid}: shot entries need a time")
    if "seconds" in case and not isinstance(case["seconds"], (int, float)):
        raise CaseError(f"{source}: {cid}: seconds must be a number")


def load_cases(cfg: Config, layers: list[str] | None = None, only: list[str] | None = None) -> list[dict]:
    paths = sorted(glob.glob(os.path.join(cfg.cases_dir, "*.json")))
    if not paths:
        raise CaseError(f"no case files in {cfg.cases_dir}")
    cases: list[dict] = []
    for path in paths:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        items = data.get("cases") if isinstance(data, dict) else data
        if not isinstance(items, list):
            raise CaseError(f"{path}: expected a list or {{\"cases\": [...]}}")
        for item in items:
            _validate(item, path)
            cases.append(dict(item))
    if layers:
        wanted = {l.strip().upper() for l in layers if l.strip()}
        cases = [c for c in cases if str(c.get("layer", "")).upper() in wanted]
    if only:
        wanted = {c.strip() for c in only if c.strip()}
        cases = [c for c in cases if c["id"] in wanted]
    ids = [c["id"] for c in cases]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        raise CaseError(f"duplicate case ids: {', '.join(dupes)}")
    return cases
