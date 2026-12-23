"""Replay a recording by translating its trace into the engine's test aids.

The replay loads the recording's checkpoint save and drives the player with
NVF_PLAY_TEST_LOOK / MOVE / KEYS entries on the aids clock (scripts start).
It produces the same evidence bundle and flags hard failures; whether the
symptom matches is reported as an image distance and a human verdict.
"""
from __future__ import annotations

import csv
import json
import math
import os

from .checks import image_rmse
from .config import Config
from .engine import run_case
from .record import load_recording
from .view import ensure_view, profile_hash

# Registered action -> engine KEYS name. Actions that only exist for the
# recorder (mark/stop/F6/F7) are deliberately not replayed.
KEYMAP = {
    "rec.e": "e",
    "rec.tab": "tab",
    "rec.use": "mouse-left",
    "rec.aim": "mouse-right",
    "rec.middle": "mouse-middle",
    "rec.enter": "enter",
    "rec.esc": "esc",
    "rec.up": "up",
    "rec.down": "down",
    "rec.left": "left",
    "rec.right": "right",
    "rec.sneak": "ctrl",
    "rec.shift": "shift",
    "rec.space": "space",
    "rec.r": "r",
    "rec.v": "v",
    "rec.f": "f",
    "rec.c": "c",
    "rec.g": "g",
    "rec.q": "q",
    "rec.t": "t",
    "rec.z": "z",
    "rec.x": "x",
    **{f"rec.d{n}": str(n) for n in range(1, 10)},
}
# The motion trace writes heading and pitch in radians; NVF_PLAY_TEST_LOOK
# takes compass heading and pitch in degrees (0 north, 90 east).
LOOK_HZ = 20.0
LOOK_EPS_HEADING_RAD = 0.002   # ~0.11 degrees
LOOK_EPS_PITCH_RAD = 0.002
# Single environment variables are capped (~128 KB per argument on Linux), so
# keep the LOOK aid comfortably below that even for long recordings.
MAX_LOOK_CHARS = 90_000
MOVE_EPS = 0.02


def read_trace(path: str) -> tuple[list[dict], list[str]]:
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        first = fh.readline().strip()
        if not first:
            raise ValueError(f"{path}: empty motion trace")
        header = [h.strip().lower() for h in first.split(",")]
        need = {"t", "heading", "pitch"}
        if not need.issubset(header):
            raise ValueError(
                f"{path}: unexpected motion-trace header ({first[:200]}); "
                f"need {sorted(need)}"
            )
        rows = [r for r in csv.DictReader(fh, fieldnames=header) if r.get("t")]
    return rows, header


def _build_look(rows: list[dict], hz: float, eps_h: float, eps_p: float) -> list[str]:
    look: list[str] = []
    last_t = -1e9
    last_h = last_p = None
    step = 1.0 / hz
    for row in rows:
        try:
            t = float(row["t"])
            h = float(row["heading"])
            p = float(row["pitch"])
        except (TypeError, ValueError):
            continue
        if last_h is not None and t - last_t < step:
            continue
        if last_h is None or abs(h - last_h) > eps_h or abs(p - last_p) > eps_p:
            look.append(
                f"{t:.3f}:{math.degrees(h):.2f}:{math.degrees(p):.2f}"
            )
            last_t, last_h, last_p = t, h, p
    return look


def _event_time(entry: dict) -> float:
    """Time on the motion-trace / replay-aid clock.

    ``wall`` is derived from the engine log timestamps and follows the engine
    clock through pauses; old recordings without it fall back to ``t``.
    """
    if entry.get("wall") is not None:
        return float(entry["wall"])
    return float(entry["t"])


def _build_keys(key_events: list[dict]) -> list[str]:
    """Translate recorded presses into KEYS entries, pairing holds by wall time."""
    pending: dict[str, float] = {}
    entries: list[tuple[float, str]] = []
    for entry in key_events:
        key = KEYMAP.get(entry.get("name"))
        if not key:
            continue
        t = _event_time(entry)
        name = entry["name"]
        if entry.get("pressed"):
            pending[name] = t
        elif name in pending:
            t0 = pending.pop(name)
            hold = t - t0
            if hold >= 0.03:
                entries.append((t0, f"{t0:.2f}:{key}:{hold:.2f}"))
            else:
                entries.append((t0, f"{t0:.2f}:{key}"))
    for _name, t0 in pending.items():
        key = KEYMAP.get(_name)
        if key:
            entries.append((t0, f"{t0:.2f}:{key}"))
    entries.sort(key=lambda item: item[0])
    return [text for _t, text in entries]


def build_schedule(rec: dict, rec_dir: str) -> dict:
    trace_path = os.path.join(rec_dir, rec.get("motion_trace") or "motion.csv")
    rows, header = read_trace(trace_path)

    # Finest schedule that fits the environment-variable budget; coarse only
    # for very long recordings, never the whole tour in 11-degree steps.
    hz, eps_h, eps_p = LOOK_HZ, LOOK_EPS_HEADING_RAD, LOOK_EPS_PITCH_RAD
    look = _build_look(rows, hz, eps_h, eps_p)
    while len(",".join(look)) > MAX_LOOK_CHARS and hz > 2.0:
        hz = max(2.0, hz * 0.75)
        eps_h *= 1.5
        eps_p *= 1.5
        look = _build_look(rows, hz, eps_h, eps_p)

    moves: list[str] = []
    prev = None
    for entry in rec.get("axes") or []:
        mx, my = entry["move"]
        key = (round(mx, 2), round(my, 2))
        if prev is not None and abs(key[0] - prev[0]) <= MOVE_EPS and abs(key[1] - prev[1]) <= MOVE_EPS:
            continue
        prev = key
        moves.append(f"{_event_time(entry):.2f}:{my:.2f}:{mx:.2f}")

    keys = _build_keys(rec.get("keys") or [])

    aids = {}
    if look:
        aids["NVF_PLAY_TEST_LOOK"] = ",".join(look)
    if moves:
        aids["NVF_PLAY_TEST_MOVE"] = ",".join(moves)
    if keys:
        aids["NVF_PLAY_TEST_KEYS"] = ",".join(keys)

    t_end = float(rows[-1]["t"]) if rows else 0.0
    marks = [_event_time(m) for m in rec.get("marks") or []]
    mark = marks[0] if marks else t_end
    return {
        "aids": aids,
        "look": len(look),
        "moves": len(moves),
        "keys": len(keys),
        "trace_rows": len(rows),
        "trace_header": header,
        "t_end": t_end,
        "mark": mark,
        "end_seconds": int(math.ceil(max(t_end, mark) + 8)),
    }


def _nearest_pose(path: str, t_target: float) -> dict | None:
    try:
        rows, _header = read_trace(path)
    except (OSError, ValueError):
        return None
    best = None
    best_dt = None
    for row in rows:
        try:
            t = float(row["t"])
        except (TypeError, ValueError):
            continue
        dt = abs(t - t_target)
        if best_dt is None or dt < best_dt:
            best, best_dt = row, dt
    if best is None:
        return None
    out = {
        "t": float(best["t"]),
        "heading_deg": math.degrees(float(best["heading"])),
        "pitch_deg": math.degrees(float(best["pitch"])),
    }
    for axis in ("x", "y", "z"):
        key = f"eye_{axis}"
        if key in best and best[key] not in ("", None):
            try:
                out[axis] = float(best[key])
            except ValueError:
                pass
    return out


def _wrap_deg(delta: float) -> float:
    return (delta + 180.0) % 360.0 - 180.0


def _pose_comparison(
    rec_trace: str, replay_trace: str, t_target: float, tolerance: float = 0.75
) -> dict | None:
    if not os.path.isfile(replay_trace):
        return None
    rec_pose = _nearest_pose(rec_trace, t_target)
    rep_pose = _nearest_pose(replay_trace, t_target)
    if not rec_pose or not rep_pose:
        return None
    if abs(rec_pose["t"] - t_target) > tolerance:
        return {
            "target_time_s": round(t_target, 3),
            "skipped": (
                f"recording trace ends at {rec_pose['t']:.2f}s, "
                f"before the target at {t_target:.2f}s"
            ),
        }
    if abs(rep_pose["t"] - t_target) > tolerance:
        return {
            "target_time_s": round(t_target, 3),
            "skipped": (
                f"replay trace nearest row is {rep_pose['t']:.2f}s, "
                f"not within {tolerance:.2f}s of {t_target:.2f}s"
            ),
        }
    out = {
        "target_time_s": round(t_target, 3),
        "recorded": rec_pose,
        "replay": rep_pose,
        "delta_time_s": round(rep_pose["t"] - rec_pose["t"], 3),
        "delta_heading_deg": round(_wrap_deg(rep_pose["heading_deg"] - rec_pose["heading_deg"]), 2),
        "delta_pitch_deg": round(rep_pose["pitch_deg"] - rec_pose["pitch_deg"], 2),
    }
    if all(k in rec_pose and k in rep_pose for k in ("x", "y", "z")):
        dist = math.sqrt(sum((rep_pose[k] - rec_pose[k]) ** 2 for k in ("x", "y", "z")))
        out["delta_pos_units"] = round(dist, 1)
    return out


def _pose_samples(rec_trace: str, replay_trace: str, count: int = 8) -> list[dict]:
    """Pose deltas at points spread across the recorded trace's coverage."""
    try:
        rows, _ = read_trace(rec_trace)
        rep_rows, _ = read_trace(replay_trace)
    except (OSError, ValueError):
        return []
    if not rows or not rep_rows:
        return []
    rec_end = float(rows[-1]["t"])
    rep_end = float(rep_rows[-1]["t"])
    end = min(rec_end, rep_end)
    if end <= 0:
        return []
    out: list[dict] = []
    for i in range(count):
        t = end * (0.1 + 0.85 * i / max(1, count - 1))
        cmp_ = _pose_comparison(rec_trace, replay_trace, t)
        if cmp_ and "skipped" not in cmp_:
            out.append(
                {
                    "t": round(t, 2),
                    "d_heading_deg": cmp_["delta_heading_deg"],
                    "d_pitch_deg": cmp_["delta_pitch_deg"],
                    "d_pos_units": cmp_.get("delta_pos_units"),
                }
            )
    return out


def replay(cfg: Config, recording_path: str, no_view: bool = False) -> dict:
    rec, rec_dir = load_recording(recording_path)
    sched = build_schedule(rec, rec_dir)
    view = None if no_view else ensure_view(cfg).path

    current_hash = None
    try:
        current_hash = profile_hash(cfg)
    except Exception:
        pass
    hash_matches = bool(rec.get("profile_hash")) and rec.get("profile_hash") == current_hash

    marks = [_event_time(m) for m in rec.get("marks") or []]
    mark = marks[0] if marks else sched["t_end"]
    shots = [
        {"t": round(max(0.0, mark - 1.0), 1), "name": "before-mark.png"},
        {"t": round(mark, 1), "name": "mark.png"},
        {"t": round(mark + 2.0, 1), "name": "after-mark.png"},
    ]
    case = {
        "id": f"replay-{rec.get('name') or 'recording'}",
        "layer": "R",
        "world": "view",
        "args": ["--play"],
        "load": os.path.join(rec_dir, rec.get("checkpoint") or "checkpoint.nvfsave"),
        "seconds": sched["end_seconds"],
        "aids": sched["aids"],
        "env": {"NVF_PLAY_TEST_MOTION_TRACE": "{run_dir}/replay-motion.csv"},
        "shots": [f"{s['t']:g}:{s['name']}" for s in shots],
        "checks": [
            "exit_ok",
            "no_errors",
            "no_panic",
            "exited_normally",
            "shot:mark.png",
        ],
    }
    result = run_case(
        cfg,
        case,
        view_dir=view,
        extra_env={"NVF_PLAY_AIDS_FROM_SCRIPTS": "1"},
        tag=None,
    )

    # Informational visual distance against the recording's nearest evidence.
    distances = []
    rec_shots = []
    for s in rec.get("shots") or []:
        rec_shots.append((abs(float(s["t"]) - mark), os.path.join(rec_dir, s["path"])))
    for rel in rec.get("user_shots") or []:
        rec_shots.append((0.0, os.path.join(rec_dir, rel)))
    got = result.shots.get("mark.png")
    if got and os.path.isfile(got):
        for _distance, path in sorted(rec_shots)[:3]:
            if os.path.isfile(path):
                value = image_rmse(got, path)
                if value is not None:
                    distances.append({"recorded": os.path.relpath(path, rec_dir), "rmse": value})

    pose_at_mark = _pose_comparison(
        os.path.join(rec_dir, rec.get("motion_trace") or "motion.csv"),
        os.path.join(result.run_dir, "replay-motion.csv"),
        mark,
    )
    pose_samples = _pose_samples(
        os.path.join(rec_dir, rec.get("motion_trace") or "motion.csv"),
        os.path.join(result.run_dir, "replay-motion.csv"),
    )

    payload = {
        "schema": "nvts.replay/1",
        "recording": rec.get("name"),
        "recording_dir": rec_dir,
        "profile_hash_matches": hash_matches,
        "current_profile_hash": current_hash,
        "recording_profile_hash": rec.get("profile_hash"),
        "clock": rec.get("clock"),
        "schedule": {k: v for k, v in sched.items() if k != "aids"},
        "aids_bytes": {k: len(v) for k, v in sched["aids"].items()},
        "notes": [
            "activation targets are not recorded (no ref in the trace); use FACE/ACTIVATE cases for those",
            "menu keys replay only as well as the recorder captured them",
            "recorder event times are mapped from engine-log wall timestamps onto the motion-trace clock",
        ],
        "pose_at_mark": pose_at_mark,
        "pose_samples": pose_samples,
        "image_distance": distances,
        "result": result.to_dict(),
    }
    with open(os.path.join(result.run_dir, "replay.json"), "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
    return payload
