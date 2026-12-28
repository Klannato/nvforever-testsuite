"""Record a play session: where it started, what was pressed, where the player went.

The recorder code mod (assets/nvf-recorder) writes it all into the engine log
and ``timeline`` reads it back. No NVF_PLAY_TEST_* variable is set: with one
the engine takes the session for an unattended run, closes message boxes and
leaves conversations by itself.

A recording is a folder that can be moved or sent to somebody else:
``recording.json``, ``poses.csv``, the checkpoint save, the player's
screenshots and the engine log.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time

from . import cases as cases_mod
from . import cells, checks, timeline
from .config import REPO_ROOT, Config
from .engine import (
    _read_text, base_command, base_env, engine_version, ini_section, launch, new_dir, prepare_home, read_codemod,
    resolve_save,
)
from .timeline import Poses, RecordingError, Timeline
from .view import ensure_view

SCHEMA = "nvts.recording/2"
FILE = "recording.json"
POSES = "poses.csv"
CHECKPOINT = "checkpoint.nvfsave"
# The parts of NVForever.ini that decide what a key does; the replay gets the same.
CONTROLS = ("Controls", "Controller")

# The names input.register_action understands (parse_dynamic_bind in NVForever
# 0.10.1), lower case, without spaces, '-' and '_'. register_action answers
# before the engine has read the name, so a name it does not know looks
# accepted and then never fires; the self-test checks the recorder against this.
ENGINE_BINDS = (
    {c for c in "abcdefghijklmnopqrstuvwxyz0123456789"}
    | {f"key{c}" for c in "abcdefghijklmnopqrstuvwxyz"}
    | {f"digit{n}" for n in range(10)}
    | {f"f{n}" for n in range(1, 13)}
    | {"space", "tab", "enter", "return", "shiftleft", "lshift", "leftshift", "shiftright", "rshift", "rightshift"}
    | {"controlleft", "lctrl", "leftcontrol", "ctrl", "controlright", "rctrl", "rightcontrol"}
    | {"altleft", "lalt", "leftalt", "alt", "altright", "ralt", "rightalt"}
    | {"mouseleft", "lmb", "mouse0", "mouseright", "rmb", "mouse1", "mousemiddle", "mmb", "mouse2"}
    | {"mouseback", "mouse3", "mouseforward", "mouse4"}
    | {f"pad{b}" for b in ("a", "b", "x", "y", "lb", "rb", "lt", "rt", "l3", "r3", "start", "back")}
    | {f"paddpad{d}" for d in ("up", "down", "left", "right")}
)
# Understood by engines newer than 0.10.1 only.
NEWER_ENGINE_BINDS = {"arrowup", "arrowdown", "arrowleft", "arrowright", "pageup", "pagedown"}


def bind_works(name: str) -> bool:
    """Whether NVForever 0.10.1 really binds this key name."""
    return re.sub(r"[-_ ]", "", name.strip().lower()) in ENGINE_BINDS


def slug(text: str) -> str:
    out = re.sub(r"[^A-Za-z0-9._-]+", "-", text.strip()).strip("-")
    return out[:80] or "recording"


def error_kinds(log: str) -> list[str]:
    """The log's ERROR lines without their time stamps and numbers, each once."""
    kinds = {}
    for line in log.splitlines():
        m = checks.LEVEL_RE.match(line)
        if m and m.group(1) == "ERROR":
            kinds[re.sub(r"0x[0-9A-Fa-f]+|\d+(?:\.\d+)?", "#", line[m.end() :]).strip()[:300]] = None
    return list(kinds)


def _instructions(name: str, seconds: int, cfg: Config) -> str:
    return (
        f"\nRecording {name!r} (up to {seconds} s of play)\n"
        f"  {cfg.mark_key}: this is the moment. A screenshot (F12) marks it too, also in a menu.\n"
        f"  {cfg.stop_key}: the replay may end here.\n"
        "  Quit through the Esc menu. Leave this terminal open until then.\n"
    )


def record(
    cfg: Config,
    name: str,
    save: str | None = None,
    cell: str | None = None,
    seconds: int = 900,
    notes: str = "",
    no_mods: bool = False,
    codemods: list[str] | None = None,
) -> dict:
    if bool(save) == bool(cell):
        raise RecordingError("a recording starts from a save or in a cell: give either --save or --cell")
    source = resolve_save(cfg, save) if save else None
    for key in (cfg.mark_key, cfg.stop_key):
        if not bind_works(key):
            raise RecordingError(f"the engine cannot bind {key!r}; set mark_key/stop_key to a name such as F12 or KeyM")
    codemods = [os.path.abspath(f) for f in codemods or []]
    for folder in codemods:
        read_codemod(folder)
    view = None if no_mods else ensure_view(cfg).path
    rec_dir = new_dir(
        os.path.join(cfg.artifacts_dir, "recordings"), f"{time.strftime('%Y%m%d-%H%M%S')}-{slug(name)}"
    )
    if source:
        shutil.copy2(source, os.path.join(rec_dir, CHECKPOINT))
    home = os.path.join(rec_dir, "home")
    prepare_home(cfg, home, recorder=True, codemods=codemods, live_codemods=bool(view))
    settings = _read_text(os.path.join(home, "NVForever.ini"))
    controls = {s: values for s in CONTROLS if (values := ini_section(settings, s))}

    trace = os.path.join(rec_dir, "script-trace.jsonl")
    env = base_env(cfg, home)
    env["NVF_PLAY_SCRIPT_TRACE"] = trace  # has the answers to message boxes
    profile, extra = cells.attach(cfg, view, rec_dir, ["--cell", cell]) if cell and cell.startswith(cells.PREFIX) else (None, [])
    cmd = base_command(cfg, view, profile) + ["--play"]
    cmd += ["--load", os.path.join(rec_dir, CHECKPOINT)] if source else ["--cell", cell, *extra]
    cmd += ["--run-seconds", str(seconds)]

    print(_instructions(name, seconds, cfg), flush=True)
    created = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    ran = launch(cfg, cmd, env, rec_dir, home, seconds + cfg.run_timeout_slack)

    log = timeline.read_text(ran.log)
    tl = timeline.parse(log, timeline.read_text(trace))
    tl.poses.write(os.path.join(rec_dir, POSES))
    taken = os.path.join(home, "screenshots")
    for mark in tl.marks:
        path = os.path.join(taken, mark["shot"] or "")
        if mark["shot"] and os.path.isfile(path):
            shutil.copy2(path, os.path.join(rec_dir, mark["shot"]))
        else:
            mark["shot"] = None

    recording = {
        "schema": SCHEMA,
        "name": name,
        "notes": notes,
        "created": created,
        "start": {"load": CHECKPOINT} if source else {"cell": cell},
        "mods": bool(view),
        "codemods": codemods,
        "controls": controls,
        "mark_keys": [cfg.mark_key, cfg.stop_key],
        "duration": ran.duration,
        "exit_code": ran.exit_code,
        "crashed": bool(ran.exit_code) and not ran.timed_out,
        "error": ran.error,
        "errors": error_kinds(log),
        "engine_version": engine_version(cfg),
        "profile_hash": checks.profile_hash_of(cfg) if view else None,
        "timeline": tl.to_dict(),
    }
    with open(os.path.join(rec_dir, FILE), "w", encoding="utf-8") as fh:
        json.dump(recording, fh, indent=1)

    _report(cfg, recording, tl, log, home)
    print(f"recording: {rec_dir}", flush=True)
    # A crash is often what a recording is for; it is only useless when there
    # is nothing to replay.
    return {"dir": rec_dir, "recording": recording, "usable": tl.ready and bool(tl.poses)}


def _report(cfg: Config, recording: dict, tl: Timeline, log: str, home: str) -> None:
    if recording["error"]:
        print(f"ERROR: {recording['error']}")
    elif not tl.ready:
        print("WARNING: the recorder code mod did not start.")
        said = next((l for l in log.splitlines() if f"codemod[{cfg.recorder_id}]" in l), None)
        if said:
            print("  " + said.split("codemod[", 1)[1][:200])
        print("  the engine approves a code mod only when the permissions in "
              f"{os.path.join(home, 'codemods.ini')} match codemod.toml exactly")
    elif not tl.poses:
        print("WARNING: the recorder saw no play.")
    if tl.ready and not tl.marks:
        print(f"WARNING: nothing was marked ({cfg.mark_key}); a replay checks the whole session instead.")
    shots = sum(bool(m["shot"]) for m in tl.marks)
    talks = tl.of("talk")
    presses = sum(k["pressed"] for k in tl.keys)
    print(f"recorded {tl.end:.0f} s: {presses} presses, {len(tl.marks)} marks ({shots} with a screenshot), "
          f"{len(tl.used)} things used, {len(talks)} conversations, {len(tl.of('load'))} loading screens")


def load_recording(path: str) -> tuple[dict, Timeline, str]:
    """(recording.json, its timeline, its folder)."""
    if os.path.isdir(path):
        path = os.path.join(path, FILE)
    with open(path, "r", encoding="utf-8") as fh:
        try:
            rec = json.load(fh)
        except ValueError as exc:
            raise RecordingError(f"{path}: not valid JSON: {exc}") from exc
    schema = rec.get("schema") if isinstance(rec, dict) else None
    if schema == "nvts.recording/1":
        raise RecordingError(f"{path}: made by an older version of the suite, on two clocks that drift apart; "
                             "record it again")
    if schema != SCHEMA:
        raise RecordingError(f"{path}: not an nvts recording")
    folder = os.path.dirname(os.path.abspath(path))
    return rec, Timeline.from_dict(rec.get("timeline") or {}, Poses.read(os.path.join(folder, POSES))), folder


def keep(cfg: Config, path: str, case_id: str | None, given: list[str], description: str) -> str:
    """Copy a recording into the cases, where ``nvts run`` finds it; returns the case's folder."""
    rec, tl, folder = load_recording(path)
    case_id = slug(case_id or rec.get("name") or "recording").lower()
    target = os.path.join(cfg.cases_dir, cases_mod.RECORDINGS, case_id)
    if os.path.exists(target):
        raise RecordingError(f"{target} exists; give another --id or delete it first")
    case = {
        "id": case_id,
        "layer": "R",
        "description": description or rec.get("notes") or f"Replays {rec.get('name')!r}.",
        "world": "view" if rec.get("mods") else "engine",
        "recording": f"{{cases_dir}}/{cases_mod.RECORDINGS}/{case_id}",
        "checks": given or ["exit_ok", "no_panic", "exited_normally"],
    }
    if rec.get("codemods"):
        root = os.path.join(str(REPO_ROOT), "")
        case["codemods"] = [("{repo}/" + f[len(root) :] if f.startswith(root) else f).replace("\\", "/")
                            for f in rec["codemods"]]
    cases_mod._validate(case, "keep")
    files = [FILE, POSES, (rec.get("start") or {}).get("load"), *(m["shot"] for m in tl.marks)]
    os.makedirs(target)
    for name in dict.fromkeys(filter(None, files)):
        shutil.copy2(os.path.join(folder, name), os.path.join(target, name))
    with open(os.path.join(target, "case.json"), "w", encoding="utf-8") as fh:
        json.dump([case], fh, indent=2)
    return target
