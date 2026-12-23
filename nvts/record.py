"""Record a human play session: checkpoint save + engine pose trace + marks.

The recorder code mod (assets/nvf-recorder) binds mark_key (F10) to a MARK line
and logs registered key presses, move-axis changes and player movement ticks. The engine
also writes a per-frame pose CSV (NVF_PLAY_TEST_MOTION_TRACE) and periodic
screenshots/digests. Everything lands in one recording folder.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import time

from . import checks
from .config import Config
from .engine import base_command, base_env, engine_version, launch, new_dir, prepare_home, resolve_save
from .trace import RecordingError, read_trace, sample_waypoints
from .view import ensure_view

# Log prefix: 2026-12-23T00:29:42.803920Z  INFO target: message
LOG_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?)Z\s")
BIND_RE = re.compile(r"\[REC\] bind (\S+) -> (.+?) (ok|FAILED|ERROR)(?:\s|$)")
KEY_RE = re.compile(r"\[REC\] key t=([0-9.]+) name=(\S+) pressed=(true|false)")
MARK_RE = re.compile(r"\[REC\] MARK t=([0-9.]+) index=(\d+)")
AXIS_RE = re.compile(
    r"\[REC\] axis t=([0-9.]+) move=(-?[0-9.]+),(-?[0-9.]+) look=(-?[0-9.]+),(-?[0-9.]+)"
)
READY = "[REC] recorder probe initialized"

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
)
# Understood by engines newer than 0.10.1 only.
NEWER_ENGINE_BINDS = {"arrowup", "arrowdown", "arrowleft", "arrowright", "pageup", "pagedown"}


def bind_works(name: str) -> bool:
    """Whether NVForever 0.10.1 really binds this key name."""
    return re.sub(r"[-_ ]", "", name.strip().lower()) in ENGINE_BINDS


def slug(text: str) -> str:
    out = re.sub(r"[^A-Za-z0-9._-]+", "-", text.strip()).strip("-")
    return out[:80] or "recording"


def _line_ts(line: str) -> datetime.datetime | None:
    m = LOG_TS_RE.match(line)
    if not m:
        return None
    try:
        return datetime.datetime.fromisoformat(m.group(1) + "+00:00")
    except ValueError:
        return None


def parse_rec_log(log: str) -> dict:
    """Parse recorder lines and map each event onto the motion-trace clock.

    The recorder's ``t`` is the movement-tick clock: it stops while movement
    ticks are paused (Pip-Boy, pause menu, seamless-door black, VATS menus) and
    runs at the game's time scale, while the motion trace and the replay aids
    use the engine clock. Engine log lines carry wall timestamps, so the time
    between two [REC] lines is real elapsed time. ``wall`` is seconds since the
    estimated script-start instant (the minimum of log_ts - t, ~0.01 s after
    the loading screen drops), which is where motion-trace t = 0 and the
    replay aid clock start.
    """
    binds: dict[str, dict] = {}
    raw: list[tuple[str, dict, datetime.datetime | None]] = []
    loading_down: datetime.datetime | None = None
    for line in log.splitlines():
        if loading_down is None and "loading screen down after" in line:
            loading_down = _line_ts(line)
        if "[REC]" not in line:
            continue
        ts = _line_ts(line)
        m = BIND_RE.search(line)
        if m:
            binds[m.group(1)] = {"bind": m.group(2), "result": m.group(3)}
            continue
        m = KEY_RE.search(line)
        if m:
            raw.append(
                (
                    "key",
                    {"t": float(m.group(1)), "name": m.group(2), "pressed": m.group(3) == "true"},
                    ts,
                )
            )
            continue
        m = MARK_RE.search(line)
        if m:
            raw.append(("mark", {"t": float(m.group(1)), "index": int(m.group(2))}, ts))
            continue
        m = AXIS_RE.search(line)
        if m:
            raw.append(
                (
                    "axis",
                    {
                        "t": float(m.group(1)),
                        "move": [float(m.group(2)), float(m.group(3))],
                        "look": [float(m.group(4)), float(m.group(5))],
                    },
                    ts,
                )
            )

    # Wall - script_t is the script-start offset while running, and only grows
    # when the movement clock freezes; its minimum is the script-start instant.
    anchors = [ts - datetime.timedelta(seconds=ev["t"]) for _kind, ev, ts in raw if ts is not None]
    anchor = min(anchors) if anchors else None
    clock: dict | None = None
    if anchor is not None:
        clock = {
            "script_start_utc": anchor.isoformat(),
            "loading_down_utc": loading_down.isoformat() if loading_down else None,
        }
        if loading_down is not None:
            clock["script_start_after_loading_s"] = round((anchor - loading_down).total_seconds(), 3)

    keys: list[dict] = []
    axes: list[dict] = []
    marks: list[dict] = []
    bucket = {"key": keys, "axis": axes, "mark": marks}
    for kind, ev, ts in raw:
        if anchor is not None and ts is not None:
            ev["wall"] = round((ts - anchor).total_seconds(), 3)
        bucket[kind].append(ev)
    return {"binds": binds, "keys": keys, "axes": axes, "marks": marks, "clock": clock}


def _instructions(name: str, seconds: int, cfg: Config) -> str:
    return (
        f"\nRecording {name!r} (up to {seconds}s)\n"
        f"  {cfg.mark_key}: MARK the failure moment   {cfg.stop_key}: stop marker   "
        "F12: screenshot\n"
        "  Quit through the Esc menu (or the console: qqq). Play the problem area; "
        f"at the failure press F12, then {cfg.mark_key}.\n"
        "  The game runs in your session; leave this terminal open until you quit.\n"
    )


def record(
    cfg: Config,
    name: str,
    save: str | None = None,
    cell: str | None = None,
    seconds: int = 900,
    notes: str = "",
    interval: int = 10,
    no_mods: bool = False,
) -> dict:
    checkpoint_src = resolve_save(cfg, save) if save else None
    for key in (cfg.mark_key, cfg.stop_key):
        if not bind_works(key):
            raise RecordingError(f"the engine cannot bind {key!r}; set mark_key/stop_key to a name such as F10 or KeyM")
    view = None if no_mods else ensure_view(cfg).path
    rec_dir = new_dir(
        os.path.join(cfg.artifacts_dir, "recordings"), f"{time.strftime('%Y%m%d-%H%M%S')}-{slug(name)}"
    )
    os.makedirs(os.path.join(rec_dir, "shots"), exist_ok=True)
    os.makedirs(os.path.join(rec_dir, "user_shots"), exist_ok=True)

    checkpoint = None
    if save:
        checkpoint = os.path.join(rec_dir, "checkpoint.nvfsave")
        shutil.copy2(checkpoint_src, checkpoint)

    home = os.path.join(rec_dir, "home")
    prepare_home(cfg, home, recorder=True)

    times = list(range(max(1, interval), seconds + 1, max(1, interval)))
    # Relative, so a recording can be moved or sent to somebody else.
    shots = [{"t": float(t), "path": f"shots/play-{t}s.png"} for t in times]
    aids = {
        "NVF_PLAY_TEST_SHOTS": ",".join(f"{s['t']:g}:{os.path.join(rec_dir, s['path'])}" for s in shots),
        "NVF_PLAY_TEST_GAME_DIGEST": ",".join(str(t) for t in times),
        "NVF_PLAY_TEST_MOTION_TRACE": os.path.join(rec_dir, "motion.csv"),
    }

    env = base_env(cfg, home)
    env["NVF_PLAY_HANDS_ON"] = "1"
    env.update(aids)
    cmd = base_command(cfg, view) + ["--play"]
    if cell:
        cmd += ["--cell", cell]
    elif checkpoint:
        cmd += ["--load", checkpoint]
    cmd += ["--run-seconds", str(seconds)]

    print(_instructions(name, seconds, cfg), flush=True)
    t0_wall = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    ran = launch(cfg, cmd, env, rec_dir, home, seconds + cfg.run_timeout_slack)
    engine_log = ran.log

    user_shots: list[str] = []
    shot_src = os.path.join(home, "screenshots")
    if os.path.isdir(shot_src):
        for f in sorted(os.listdir(shot_src)):
            if f.lower().endswith((".png", ".jpg")):
                dst = os.path.join(rec_dir, "user_shots", f)
                shutil.copy2(os.path.join(shot_src, f), dst)
                user_shots.append(os.path.relpath(dst, rec_dir))

    log_text = checks._read(engine_log)
    parsed = parse_rec_log(log_text)
    ready = READY in log_text

    # Sample replay alignment checkpoints now, at recording time, so future
    # changes to sampling cannot move an old recording's marks.
    waypoints: list[dict] = []
    try:
        trace_rows, _header = read_trace(os.path.join(rec_dir, "motion.csv"))
        waypoints = sample_waypoints(trace_rows)
    except (OSError, ValueError):
        pass

    recording = {
        "schema": "nvts.recording/1",
        "name": name,
        "notes": notes,
        "created": t0_wall,
        "duration": ran.duration,
        "exit_code": ran.exit_code,
        "timed_out": ran.timed_out,
        "error": ran.error,
        "recorder_ready": ready,
        "engine_version": engine_version(cfg),
        "profile_hash": checks.profile_hash_of(cfg),
        "view_dir": view,
        "checkpoint": os.path.relpath(checkpoint, rec_dir),
        "motion_trace": "motion.csv",
        "engine_log": "engine.log" if engine_log else None,
        "shots": shots,
        "user_shots": user_shots,
        "marks": parsed["marks"],
        "keys": parsed["keys"],
        "axes": parsed["axes"],
        "binds": parsed["binds"],
        "clock": parsed.get("clock"),
        "waypoints": waypoints,
    }
    with open(os.path.join(rec_dir, "recording.json"), "w", encoding="utf-8") as fh:
        json.dump(recording, fh, indent=2)

    if ran.error:
        print(f"ERROR: {ran.error}", flush=True)
    elif not ready:
        print("WARNING: the recorder code mod did not initialize.", flush=True)
        for line in log_text.splitlines():
            if f"codemod[{cfg.recorder_id}]" in line:
                print("  " + line.split("codemod[", 1)[1][:200], flush=True)
                break
        print(
            "  the engine approves a code mod only when the permissions in "
            f"{os.path.join(home, 'codemods.ini')} match codemod.toml exactly",
            flush=True,
        )
    if not parsed["marks"]:
        print(f"WARNING: no {cfg.mark_key} mark was recorded.", flush=True)
    dead = [b["bind"] for b in parsed["binds"].values() if b["result"] != "ok" or not bind_works(b["bind"])]
    print(
        f"recorder: {len(parsed['binds']) - len(dead)}/{len(parsed['binds'])} binds usable"
        f"{' (not on this engine: ' + ', '.join(dead) + ')' if dead else ''}, "
        f"{len(parsed['keys'])} key events, {len(parsed['axes'])} axis changes, "
        f"{len(parsed['marks'])} marks, {len(user_shots)} game screenshots",
        flush=True,
    )
    print(f"recording: {rec_dir}", flush=True)
    # A crash is often what a recording is for; it is only useless when there
    # is nothing to replay.
    usable = ready and bool(waypoints or os.path.isfile(os.path.join(rec_dir, "motion.csv")))
    return {"dir": rec_dir, "recording": recording, "log": log_text, "parsed": parsed, "usable": usable}


def load_recording(path: str) -> tuple[dict, str]:
    if os.path.isdir(path):
        path = os.path.join(path, "recording.json")
    with open(path, "r", encoding="utf-8") as fh:
        try:
            rec = json.load(fh)
        except ValueError as exc:
            raise RecordingError(f"{path}: not valid JSON: {exc}") from exc
    if not isinstance(rec, dict) or rec.get("schema") != "nvts.recording/1":
        raise RecordingError(f"{path}: not an nvts recording")
    rec_dir = os.path.dirname(os.path.abspath(path))
    # Upgraded recordings written before wall-clock support: reparse the
    # engine log so events get their motion-trace ``wall`` times.
    events = list(rec.get("axes") or []) + list(rec.get("keys") or []) + list(rec.get("marks") or [])
    if rec.get("engine_log") and any("wall" not in e for e in events):
        log_path = os.path.join(rec_dir, rec["engine_log"])
        if os.path.isfile(log_path):
            with open(log_path, "r", encoding="utf-8", errors="replace") as fh:
                parsed = parse_rec_log(fh.read())
            if parsed["axes"] or parsed["keys"] or parsed["marks"]:
                rec["axes"] = parsed["axes"]
                rec["keys"] = parsed["keys"]
                rec["marks"] = parsed["marks"]
                rec["binds"] = parsed["binds"] or rec.get("binds") or {}
                if parsed.get("clock"):
                    rec["clock"] = parsed["clock"]
    return rec, rec_dir
