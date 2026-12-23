"""Replay a recording by translating its trace into the engine's test aids.

The replay loads the recording's checkpoint save and drives the player with
NVF_PLAY_TEST_LOOK / MOVE / KEYS entries on the aids clock. It produces the
same evidence bundle and flags hard failures; whether the symptom matches is
reported as an image distance and a human verdict.

Alignment checks are part of the result: recorded poses at regular waypoints
and at each F10 mark are compared with the replay's motion trace. A replay
that drifts out of tolerance fails its `align:path` / `align:mark#N` checks.
"""
from __future__ import annotations

import json
import math
import os

from .checks import image_rmse
from .config import Config
from .engine import CheckResult, run_case
from .record import load_recording
from .trace import (
    WAYPOINT_INTERVAL_S,
    nearest_pose,
    nearest_pose_at,
    read_trace,
    rows_end_s,
    sample_waypoints,
)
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

# Replay alignment defaults. An open-loop replay is never bit-exact, but it
# should stay in the right spot: 150 game units is a couple of metres, 2
# degrees barely moves the reticle. Override per run on the command line.
DEFAULT_MAX_ALIGN_ANGLE_DEG = 2.0
DEFAULT_MAX_ALIGN_POS_UNITS = 150.0
TRACE_COVERAGE_TOLERANCE_S = 0.75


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
    return nearest_pose_at(path, t_target)


def _wrap_deg(delta: float) -> float:
    return (delta + 180.0) % 360.0 - 180.0


def _pose_comparison(
    rec_trace: str, replay_trace: str, t_target: float,
    tolerance: float = TRACE_COVERAGE_TOLERANCE_S,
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


def _pose_delta(rec_pose: dict, rep_pose: dict) -> dict:
    out = {
        "delta_time_s": round(rep_pose["t"] - rec_pose["t"], 3),
        "delta_heading_deg": round(
            _wrap_deg(rep_pose["heading_deg"] - rec_pose["heading_deg"]), 2
        ),
        "delta_pitch_deg": round(rep_pose["pitch_deg"] - rec_pose["pitch_deg"], 2),
    }
    if all(k in rec_pose and k in rep_pose for k in ("x", "y", "z")):
        dist = math.sqrt(
            sum((rep_pose[k] - rec_pose[k]) ** 2 for k in ("x", "y", "z"))
        )
        out["delta_pos_units"] = round(dist, 1)
    return out


def _alignment_entry(
    kind: str,
    t_target: float,
    rec_pose: dict | None,
    rep_pose: dict | None,
    max_angle_deg: float,
    max_pos_units: float,
    index: int | None = None,
) -> dict:
    entry: dict = {"kind": kind, "t": round(t_target, 3)}
    if index is not None:
        entry["index"] = index
    if rec_pose is None or abs(rec_pose["t"] - t_target) > TRACE_COVERAGE_TOLERANCE_S:
        if rec_pose is not None and rec_pose["t"] < t_target:
            why = (
                f"recording trace ends at {rec_pose['t']:.2f}s, "
                f"before the target at {t_target:.2f}s"
            )
        elif rec_pose is not None:
            why = (
                f"recording trace nearest row is {rec_pose['t']:.2f}s, "
                f"not within {TRACE_COVERAGE_TOLERANCE_S:.2f}s of {t_target:.2f}s"
            )
        else:
            why = "recording trace is empty"
        entry.update(ok=None, skipped=why)
        return entry
    if rep_pose is None:
        entry.update(ok=False, detail="replay trace is empty")
        return entry
    if abs(rep_pose["t"] - t_target) > TRACE_COVERAGE_TOLERANCE_S:
        entry.update(
            ok=False,
            detail=(
                f"replay trace nearest row is {rep_pose['t']:.2f}s, "
                f"not within {TRACE_COVERAGE_TOLERANCE_S:.2f}s of {t_target:.2f}s"
            ),
        )
        return entry
    delta = _pose_delta(rec_pose, rep_pose)
    angle = max(abs(delta["delta_heading_deg"]), abs(delta["delta_pitch_deg"]))
    pos = delta.get("delta_pos_units")
    ok = angle <= max_angle_deg and (pos is None or pos <= max_pos_units)
    entry.update(ok=ok, recorded=rec_pose, replay=rep_pose)
    entry.update(delta)
    return entry


def _waypoint_pose(entry: dict, rows: list[dict]) -> tuple[float, dict | None]:
    """Read a stored or sampled waypoint as (target time, recorded pose)."""
    target = entry.get("t")
    pose = entry.get("pose")
    if isinstance(pose, dict):
        target_t = float(target if target is not None else pose.get("t", 0.0))
        out = dict(pose)
        out["t"] = float(out.get("t", target_t))
        return target_t, out
    if target is None:
        return 0.0, None
    target_t = float(target)
    if "heading_deg" in entry and "pitch_deg" in entry:
        out = {
            "t": float(entry.get("trace_t", target_t)),
            "heading_deg": float(entry["heading_deg"]),
            "pitch_deg": float(entry["pitch_deg"]),
        }
        for axis in ("x", "y", "z"):
            if axis in entry:
                out[axis] = float(entry[axis])
        return target_t, out
    return target_t, nearest_pose(rows, target_t)


def _worst(entries: list[dict]) -> tuple[str, dict]:
    worst_angle = None
    worst_pos = None
    for entry in entries:
        if "delta_heading_deg" not in entry:
            continue
        angle = max(abs(entry["delta_heading_deg"]), abs(entry["delta_pitch_deg"]))
        if worst_angle is None or angle > worst_angle[0]:
            worst_angle = (angle, entry)
        pos = entry.get("delta_pos_units")
        if pos is not None and (worst_pos is None or pos > worst_pos[0]):
            worst_pos = (pos, entry)
    bits = []
    if worst_pos is not None:
        bits.append(f"eye {worst_pos[0]:.1f} units @{worst_pos[1]['t']:.2f}s")
    if worst_angle is not None:
        bits.append(f"angle {worst_angle[0]:.2f} deg @{worst_angle[1]['t']:.2f}s")
    worst = {}
    if worst_pos is not None:
        worst["pos_units"] = round(worst_pos[0], 1)
        worst["pos_t"] = worst_pos[1]["t"]
    if worst_angle is not None:
        worst["angle_deg"] = round(worst_angle[0], 2)
        worst["angle_t"] = worst_angle[1]["t"]
    return (", ".join(bits) if bits else "no compared points"), worst


def evaluate_alignment(
    rec: dict,
    rec_dir: str,
    replay_trace: str,
    max_angle_deg: float = DEFAULT_MAX_ALIGN_ANGLE_DEG,
    max_pos_units: float = DEFAULT_MAX_ALIGN_POS_UNITS,
    interval: float = WAYPOINT_INTERVAL_S,
) -> dict:
    """Compare recorded waypoints and F10 marks with the replay trace.

    New recordings carry ``waypoints`` sampled from their motion trace every
    ``interval`` seconds. Older recordings fall back to sampling the recorded
    trace at replay time, so the check works for them too. Each F10 mark is
    checked at the wall-clock time it was pressed; if the recording trace ends
    before that time the mark is reported as unverified (skipped), never
    compared against the frozen last trace row.
    """
    rec_trace = os.path.join(rec_dir, rec.get("motion_trace") or "motion.csv")
    limits = {
        "angle_deg": float(max_angle_deg),
        "pos_units": float(max_pos_units),
        "coverage_s": TRACE_COVERAGE_TOLERANCE_S,
    }
    rec_rows: list[dict] = []
    rep_rows: list[dict] = []
    error = None
    try:
        rec_rows, _ = read_trace(rec_trace)
    except (OSError, ValueError) as exc:
        error = f"cannot read recording trace: {exc}"
    try:
        rep_rows, _ = read_trace(replay_trace)
    except (OSError, ValueError) as exc:
        if error is None:
            error = f"cannot read replay trace: {exc}"

    stored = rec.get("waypoints")
    if isinstance(stored, list) and stored:
        source = "recording.json"
        raw_waypoints = stored
    else:
        source = f"recorded trace every {interval:g}s"
        raw_waypoints = sample_waypoints(rec_rows, interval) if rec_rows else []

    waypoints: list[dict] = []
    for wp in raw_waypoints:
        target_t, rec_pose = _waypoint_pose(wp, rec_rows)
        rep_pose = nearest_pose(rep_rows, target_t) if rep_rows else None
        waypoints.append(
            _alignment_entry(
                "waypoint",
                target_t,
                rec_pose,
                rep_pose,
                limits["angle_deg"],
                limits["pos_units"],
            )
        )

    marks: list[dict] = []
    for i, mark in enumerate(rec.get("marks") or [], start=1):
        target_t = _event_time(mark)
        index = int(mark.get("index") or i)
        rec_pose = nearest_pose(rec_rows, target_t) if rec_rows else None
        rep_pose = nearest_pose(rep_rows, target_t) if rep_rows else None
        marks.append(
            _alignment_entry(
                "mark",
                target_t,
                rec_pose,
                rep_pose,
                limits["angle_deg"],
                limits["pos_units"],
                index=index,
            )
        )

    worst_text, worst = _worst(waypoints + marks)
    out = {
        "limits": limits,
        "waypoints_source": source,
        "recording_trace_end_s": rows_end_s(rec_rows),
        "replay_trace_end_s": rows_end_s(rep_rows),
        "waypoints": waypoints,
        "marks": marks,
        "worst": worst,
    }
    if error:
        out["error"] = error
    return out


def _entry_delta_text(entry: dict) -> str:
    bits = [
        f"heading {entry['delta_heading_deg']:+.2f} deg",
        f"pitch {entry['delta_pitch_deg']:+.2f} deg",
    ]
    if "delta_pos_units" in entry:
        bits.append(f"eye {entry['delta_pos_units']:.1f} units")
    return ", ".join(bits)


def alignment_checks(alignment: dict) -> list[CheckResult]:
    """Turn an alignment payload into pass/fail/skipped test checks."""
    limits = alignment.get("limits") or {}
    max_ang = float(limits.get("angle_deg", DEFAULT_MAX_ALIGN_ANGLE_DEG))
    max_pos = float(limits.get("pos_units", DEFAULT_MAX_ALIGN_POS_UNITS))
    limit_text = f"limits eye {max_pos:g} units, angle {max_ang:g} deg"
    checks: list[CheckResult] = []

    waypoints = alignment.get("waypoints") or []
    if alignment.get("error"):
        checks.append(CheckResult("align:path", False, alignment["error"]))
    elif not waypoints:
        checks.append(CheckResult("align:path", None, "no waypoints in the recording"))
    else:
        bad = [w for w in waypoints if w.get("ok") is False]
        skipped = [w for w in waypoints if w.get("ok") is None]
        passed = sum(1 for w in waypoints if w.get("ok") is True)
        worst_text, _worst_obj = _worst(waypoints)
        if bad:
            first = bad[0]
            detail = (
                f"{len(bad)}/{len(waypoints)} waypoints out of tolerance ({limit_text}); "
                f"first at {first['t']:.2f}s ({_entry_delta_text(first)}); worst {worst_text}"
            )
            checks.append(CheckResult("align:path", False, detail))
        elif skipped and not passed:
            checks.append(
                CheckResult("align:path", None, f"{len(skipped)} waypoints skipped; {worst_text}")
            )
        elif skipped:
            checks.append(
                CheckResult(
                    "align:path",
                    True,
                    f"{passed}/{len(waypoints)} compared within tolerance ({limit_text}); "
                    f"{len(skipped)} skipped; worst {worst_text}",
                )
            )
        else:
            checks.append(
                CheckResult(
                    "align:path",
                    True,
                    f"{len(waypoints)} waypoints within tolerance ({limit_text}); worst {worst_text}",
                )
            )

    for mark in alignment.get("marks") or []:
        name = f"align:mark#{mark.get('index')}"
        if mark.get("ok") is None:
            checks.append(CheckResult(name, None, mark.get("skipped") or "not verifiable"))
        elif mark.get("ok") is False and mark.get("detail"):
            checks.append(CheckResult(name, False, mark["detail"]))
        else:
            checks.append(
                CheckResult(
                    name,
                    bool(mark.get("ok")),
                    f"{_entry_delta_text(mark)} ({limit_text})",
                )
            )
    return checks


def replay(
    cfg: Config,
    recording_path: str,
    no_view: bool = False,
    max_angle_deg: float = DEFAULT_MAX_ALIGN_ANGLE_DEG,
    max_pos_units: float = DEFAULT_MAX_ALIGN_POS_UNITS,
) -> dict:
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

    replay_trace = os.path.join(result.run_dir, "replay-motion.csv")
    rec_trace = os.path.join(rec_dir, rec.get("motion_trace") or "motion.csv")
    pose_at_mark = _pose_comparison(rec_trace, replay_trace, mark)
    pose_samples = _pose_samples(rec_trace, replay_trace)
    alignment = evaluate_alignment(
        rec,
        rec_dir,
        replay_trace,
        max_angle_deg=max_angle_deg,
        max_pos_units=max_pos_units,
    )
    # Alignment checks are real checks: a replay that drifts away from the
    # recorded path (or misses a posed mark) fails, rather than passing only
    # because the engine did not crash.
    result.checks.extend(alignment_checks(alignment))
    if result.status != "error":
        result.status = "fail" if result.failed() else "pass"
    with open(os.path.join(result.run_dir, "result.json"), "w", encoding="utf-8") as fh:
        json.dump(result.to_dict(), fh, indent=2)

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
        "alignment": alignment,
        "image_distance": distances,
        "result": result.to_dict(),
    }
    with open(os.path.join(result.run_dir, "replay.json"), "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
    return payload
