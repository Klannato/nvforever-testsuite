"""Loading and validating case definitions (cases/*.json).

Everything that can be wrong with a case is reported when it is loaded: an
unknown key, a check that does not exist, a screenshot nobody asked for. A
typo must not turn into a case that passes because it tests nothing.
"""
from __future__ import annotations

import glob
import json
import os
import re

from . import checks
from .config import REPO_ROOT, Config

WORLDS = {"view", "engine"}
KEYS = {
    "id", "layer", "description", "notes", "world", "view_profile", "args", "seconds",
    "run_timeout", "load", "aids", "env", "shots", "checks", "console", "codemods",
    "requires_plugins", "requires_paths", "ini", "recording", "align",
}
# What a recording decides itself.
NOT_WITH_RECORDING = {"args", "seconds", "load", "aids", "shots", "console", "ini", "view_profile"}
SHOT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.png$")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
# The screenshots of a replay: before-mark.png, mark.png, after-mark.png, mark-2.png ...
MARK_SHOT_RE = re.compile(r"^(?:before-|after-)?mark(?:-\d+)?\.png$")
RECORDINGS = "recordings"


class CaseError(ValueError):
    pass


def shot_entry(item) -> tuple[float, str]:
    """``"<seconds>:<name>"``, ``"<seconds>"`` or ``{"t": .., "name": ..}`` as (seconds, name)."""
    if isinstance(item, dict):
        when, name = item.get("t"), item.get("name")
    else:
        when, _, name = str(item).partition(":")
    seconds = float(when)
    return seconds, str(name) if name else f"shot-{seconds:g}s.png"


def console_aid(entries: list[dict]) -> str:
    """NVF_PLAY_TEST_CONSOLE for ``[{"t": 20, "line": "..."}, ...]``.

    Running a line opens the console, which pauses the world, so each line is
    followed by a ``close`` at the same time.
    """
    out = []
    for entry in sorted(entries, key=lambda e: e["t"]):
        out += [f"{entry['t']:g}:{entry['line']}", f"{entry['t']:g}:close"]
    return ";".join(out)


def expand(cfg: Config, text: str, run_dir: str = "{run_dir}") -> str:
    """Replace {repo}, {cases_dir} and {run_dir} in a case's text."""
    return (
        str(text)
        .replace("{repo}", str(REPO_ROOT))
        .replace("{cases_dir}", cfg.cases_dir)
        .replace("{run_dir}", run_dir)
    )


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0


def _validate(case: dict, source: str) -> None:
    if not isinstance(case, dict):
        raise CaseError(f"{source}: each case must be an object")
    cid = case.get("id")
    if not isinstance(cid, str) or not ID_RE.match(cid):
        raise CaseError(f"{source}: every case needs an id of letters, digits, '.', '_' and '-', not {cid!r}")

    def bad(text: str) -> CaseError:
        return CaseError(f"{source}: {cid}: {text}")

    unknown = sorted(set(case) - KEYS)
    if unknown:
        raise bad(f"unknown key(s) {', '.join(unknown)} (known: {', '.join(sorted(KEYS))})")
    if case.get("world", "view") not in WORLDS:
        raise bad(f"world must be one of {sorted(WORLDS)}")
    for key in ("layer", "description", "notes", "view_profile", "load", "recording"):
        if key in case and not isinstance(case[key], str):
            raise bad(f"{key} must be text")
    for key in ("args", "shots", "checks", "codemods", "requires_plugins", "requires_paths", "console"):
        if key in case and not isinstance(case[key], list):
            raise bad(f"{key} must be a list")
    for key in ("codemods", "requires_plugins", "requires_paths"):
        if not all(isinstance(v, str) and v for v in case.get(key) or []):
            raise bad(f"{key} must be a list of names")
    for key in ("seconds", "run_timeout"):
        if key in case and not _is_number(case[key]):
            raise bad(f"{key} must be a number")
    for key in ("aids", "env"):
        if key in case and not isinstance(case[key], dict):
            raise bad(f"{key} must be an object")
    for section, values in (case.get("ini") or {}).items() if isinstance(case.get("ini", {}), dict) else [(None, None)]:
        if not isinstance(values, dict) or not all(isinstance(v, (str, int, float)) for v in values.values()):
            raise bad('ini must be {"<section>": {"<setting>": <value>}}')
    if case.get("recording") and NOT_WITH_RECORDING & set(case):
        raise bad(f"{', '.join(sorted(NOT_WITH_RECORDING & set(case)))} come(s) from the recording")
    align = case.get("align", {})
    if not isinstance(align, dict) or set(align) - {"units", "degrees"} or not all(map(_is_number, align.values())):
        raise bad('align must be {"units": <number>, "degrees": <number>}')
    if align and not case.get("recording"):
        raise bad("align is for a case with a recording")
    for name in case.get("aids") or {}:
        if not name.startswith("NVF_"):
            raise bad(f"aid {name!r} is not an NVF_* variable (use env for others)")

    names: set[str] = set()
    last = 0.0
    for item in case.get("shots") or []:
        try:
            when, name = shot_entry(item)
        except (TypeError, ValueError):
            raise bad(f"shot {item!r} needs <seconds>:<name>") from None
        if not SHOT_NAME_RE.match(name):
            raise bad(f"shot name {name!r} must be a plain .png file name")
        if name in names:
            raise bad(f"two shots are called {name}")
        names.add(name)
        last = max(last, when)
    for entry in case.get("console") or []:
        if not (isinstance(entry, dict) and set(entry) == {"t", "line"} and _is_number(entry["t"])
                and isinstance(entry["line"], str) and entry["line"].strip()):
            raise bad(f"console entry {entry!r} must be {{\"t\": <seconds>, \"line\": \"<command>\"}}")
        if ";" in entry["line"] or "\n" in entry["line"]:
            raise bad(f"console line {entry['line']!r} must be one command without ';'")
        last = max(last, entry["t"])
    if case.get("console") and "NVF_PLAY_TEST_CONSOLE" in (case.get("aids") or {}):
        raise bad("give console lines in console or in aids, not both")
    if "seconds" in case and last > case["seconds"]:
        raise bad(f"something is due at {last:g}s, after the run ends at {case['seconds']:g}s")

    for spec in case.get("checks") or []:
        try:
            checks.parse(spec)
        except checks.CheckError as exc:
            raise bad(f"check {exc}") from None
        shot = checks.shots_named(spec)
        if case.get("recording") and shot and MARK_SHOT_RE.match(shot):
            continue
        if shot is not None and shot not in names:
            raise bad(f"check {spec!r} is about a screenshot the case does not take")


def _read(path: str) -> list:
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except ValueError as exc:
        raise CaseError(f"{path}: not valid JSON: {exc}") from exc
    items = data.get("cases") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise CaseError(f"{path}: expected a list or {{\"cases\": [...]}}")
    return items


def _split(values: list[str] | None) -> list[str]:
    """Repeated and comma-separated command-line values as one list."""
    return [part.strip() for value in values or [] for part in value.split(",") if part.strip()]


def load_cases(cfg: Config, layers: list[str] | None = None, only: list[str] | None = None) -> list[dict]:
    """Every case, or those of the named layers/ids; a name that matches nothing is an error."""
    folder = glob.escape(cfg.cases_dir)
    paths = sorted(glob.glob(os.path.join(folder, "*.json")))
    paths += sorted(glob.glob(os.path.join(folder, RECORDINGS, "*", "case.json")))
    if not paths:
        raise CaseError(f"no case files in {cfg.cases_dir}")
    cases: list[dict] = []
    seen: dict[str, str] = {}
    for path in paths:
        for item in _read(path):
            _validate(item, path)
            if item.get("recording") and not os.path.exists(expand(cfg, item["recording"])):
                raise CaseError(f"{path}: {item['id']}: no recording at {expand(cfg, item['recording'])}")
            if item["id"] in seen:
                raise CaseError(f"duplicate case id {item['id']} in {seen[item['id']]} and {path}")
            seen[item["id"]] = path
            cases.append(dict(item))

    want_layers = {l.upper() for l in _split(layers)}
    want_ids = set(_split(only))
    have_layers = {str(c.get("layer", "")).upper() for c in cases}
    if want_layers - have_layers:
        raise CaseError(f"no case has layer {', '.join(sorted(want_layers - have_layers))} "
                        f"(there are {', '.join(sorted(filter(None, have_layers)))})")
    if want_ids - set(seen):
        raise CaseError(f"no case called {', '.join(sorted(want_ids - set(seen)))}; see `nvts list`")
    if want_layers:
        cases = [c for c in cases if str(c.get("layer", "")).upper() in want_layers]
    if want_ids:
        cases = [c for c in cases if c["id"] in want_ids]
    return cases
