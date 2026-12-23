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

from . import image
from .checks import profile_hash_of
from .config import Config
from .engine import MAX_ENV_CHARS, CheckResult, run_case
from .record import load_recording, slug
from .trace import WAYPOINT_INTERVAL_S, Poses, RecordingError, read_trace, sample_waypoints
from .view import ensure_view

# The Run key. It is not replayed as a key: a held MOVE aid overrides the walk
# switch every frame (test_aid.rs, keys_and_controls), so only ":walk" on the
# MOVE entry itself makes the player walk.
WALK_ACTION = "rec.shift"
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
# Look samples are thinned until they fit one environment variable.
MAX_LOOK_CHARS = MAX_ENV_CHARS - 1000
MIN_LOOK_HZ = 0.5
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


def _build_keys(key_events: list[dict], t_end: float) -> list[str]:
    """Translate recorded presses into KEYS entries, pairing holds by wall time."""
    pending: dict[str, float] = {}
    entries: list[tuple[float, str]] = []

    def add(key: str, start: float, end: float | None) -> None:
        hold = "" if end is None or end - start < 0.03 else f":{end - start:.2f}"
        entries.append((start, f"{start:.2f}:{key}{hold}"))

    for entry in key_events:
        key = KEYMAP.get(entry.get("name"))
        if not key:
            continue
        t = _event_time(entry)
        if entry.get("pressed"):
            if key in pending:
                # The release was lost (a menu took it): keep the press, as a tap.
                add(key, pending[key], None)
            pending[key] = t
        elif key in pending:
            add(key, pending.pop(key), t)
    for key, start in pending.items():
        add(key, start, max(start, t_end))  # still down when the recording ended
    entries.sort(key=lambda item: item[0])
    return [text for _t, text in entries]


def _build_moves(rec: dict) -> list[str]:
    """MOVE entries from the recorded stick/key axes, walking while Shift was down.

    With Always Run on (the game's default) the Run key is the walk key; a
    recording made with it off says ``"always_run": false``.
    """
    always_run = rec.get("always_run", True)
    events = [(_event_time(e), "axis", e["move"]) for e in rec.get("axes") or []]
    events += [
        (_event_time(e), "run-key", bool(e.get("pressed")))
        for e in rec.get("keys") or []
        if e.get("name") == WALK_ACTION
    ]
    events.sort(key=lambda e: e[0])
    move, run_key, last, out = (0.0, 0.0), False, None, []
    for t, kind, value in events:
        if kind == "axis":
            move = (round(value[0], 2), round(value[1], 2))
        else:
            run_key = value
        still = max(abs(move[0]), abs(move[1])) <= MOVE_EPS
        walk = not still and run_key == always_run
        now = (*move, walk)
        if last and last[2] == walk and all(abs(a - b) <= MOVE_EPS for a, b in zip(now[:2], last[:2])):
            continue
        if last is None and still:
            continue
        last = now
        out.append(f"{t:.2f}:{move[1]:.2f}:{move[0]:.2f}{':walk' if walk else ''}")
    return out


def build_schedule(rec: dict, rec_dir: str) -> dict:
    trace_path = os.path.join(rec_dir, rec.get("motion_trace") or "motion.csv")
    rows, header = read_trace(trace_path)

    # Finest schedule that fits the environment-variable budget; coarse only
    # for very long recordings, never the whole tour in 11-degree steps.
    hz, eps_h, eps_p = LOOK_HZ, LOOK_EPS_HEADING_RAD, LOOK_EPS_PITCH_RAD
    look = _build_look(rows, hz, eps_h, eps_p)
    while len(",".join(look)) > MAX_LOOK_CHARS and hz > MIN_LOOK_HZ:
        hz, eps_h, eps_p = max(MIN_LOOK_HZ, hz * 0.75), eps_h * 1.2, eps_p * 1.2
        look = _build_look(rows, hz, eps_h, eps_p)

    t_end = Poses(rows).end or 0.0
    moves = _build_moves(rec)
    keys = _build_keys(rec.get("keys") or [], t_end)
    aids = {
        name: ",".join(entries)
        for name, entries in (
            ("NVF_PLAY_TEST_LOOK", look), ("NVF_PLAY_TEST_MOVE", moves), ("NVF_PLAY_TEST_KEYS", keys),
        )
        if entries
    }
    for name, value in aids.items():
        if len(value) > MAX_ENV_CHARS:
            raise RecordingError(f"the recording is too long to replay: {name} needs {len(value)} characters")

    marks = [_event_time(m) for m in rec.get("marks") or []]
    mark = marks[0] if marks else t_end
    return {
        "aids": aids,
        "look": len(look),
        "look_hz": round(hz, 2),
        "moves": len(moves),
        "keys": len(keys),
        "trace_rows": len(rows),
        "trace_header": header,
        "t_end": t_end,
        "mark": mark,
        "end_seconds": int(math.ceil(max(t_end, *marks, mark) + 8)),
    }


def _wrap_deg(delta: float) -> float:
    return (delta + 180.0) % 360.0 - 180.0


def _poses(path: str) -> Poses:
    try:
        return Poses(read_trace(path)[0])
    except (OSError, ValueError):
        return Poses([])


def _pose_comparison(
    recorded: Poses, replayed: Poses, t_target: float, tolerance: float = TRACE_COVERAGE_TOLERANCE_S
) -> dict | None:
    rec_pose, rep_pose = recorded.nearest(t_target), replayed.nearest(t_target)
    if not rec_pose or not rep_pose:
        return None
    out: dict = {"target_time_s": round(t_target, 3)}
    if abs(rec_pose["t"] - t_target) > tolerance:
        out["skipped"] = (
            f"recording trace ends at {rec_pose['t']:.2f}s, before the target at {t_target:.2f}s"
        )
    elif abs(rep_pose["t"] - t_target) > tolerance:
        out["skipped"] = (
            f"replay trace nearest row is {rep_pose['t']:.2f}s, not within {tolerance:.2f}s of {t_target:.2f}s"
        )
    else:
        out.update(recorded=rec_pose, replay=rep_pose, **_pose_delta(rec_pose, rep_pose))
    return out


def _pose_samples(recorded: Poses, replayed: Poses, count: int = 8) -> list[dict]:
    """Pose deltas at points spread across the recorded trace's coverage."""
    end = min(recorded.end or 0.0, replayed.end or 0.0)
    if end <= 0:
        return []
    out: list[dict] = []
    for i in range(count):
        t = end * (0.1 + 0.85 * i / max(1, count - 1))
        cmp_ = _pose_comparison(recorded, replayed, t)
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


def _waypoint_pose(entry: dict, recorded: Poses) -> tuple[float, dict | None]:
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
    return target_t, recorded.nearest(target_t)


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

    recorded, replayed = Poses(rec_rows), Poses(rep_rows)
    waypoints: list[dict] = []
    for wp in raw_waypoints:
        target_t, rec_pose = _waypoint_pose(wp, recorded)
        rep_pose = replayed.nearest(target_t)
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
        rec_pose, rep_pose = recorded.nearest(target_t), replayed.nearest(target_t)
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

    _text, worst = _worst(waypoints + marks)
    out = {
        "limits": limits,
        "waypoints_source": source,
        "recording_trace_end_s": recorded.end,
        "replay_trace_end_s": replayed.end,
        "waypoints": waypoints,
        "marks": marks,
        "worst": worst,
    }
    if error:
        out["error"] = error
    return out


def _entry_delta_text(entry: dict) -> str:
    if "delta_heading_deg" not in entry:
        return entry.get("detail") or "not compared"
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


def _evidence(rec: dict, rec_dir: str, when: float) -> list[str]:
    """The recording's own screenshots, nearest ``when`` first."""
    timed = []
    for s in rec.get("shots") or []:
        path = os.path.join(rec_dir, s["path"])
        if not os.path.isfile(path):  # recordings used to store absolute paths
            path = os.path.join(rec_dir, "shots", os.path.basename(s["path"].replace("\\", "/")))
        timed.append((abs(float(s["t"]) - when), path))
    timed += [(0.0, os.path.join(rec_dir, rel)) for rel in rec.get("user_shots") or []]
    return [path for _d, path in sorted(timed) if os.path.isfile(path)]


def replay(
    cfg: Config,
    recording_path: str,
    no_mods: bool = False,
    max_angle_deg: float = DEFAULT_MAX_ALIGN_ANGLE_DEG,
    max_pos_units: float = DEFAULT_MAX_ALIGN_POS_UNITS,
) -> dict:
    rec, rec_dir = load_recording(recording_path)
    sched = build_schedule(rec, rec_dir)
    view = None if no_mods else ensure_view(cfg).path
    current_hash = profile_hash_of(cfg)
    hash_matches = bool(rec.get("profile_hash")) and rec.get("profile_hash") == current_hash

    # The first mark keeps the plain names; later ones get their number.
    marks = [_event_time(m) for m in rec.get("marks") or []] or [sched["t_end"]]
    shots, shot_checks = [], []
    for i, when in enumerate(marks, start=1):
        suffix = "" if i == 1 else f"-{i}"
        for word, at in (("before-mark", max(0.0, when - 1.0)), ("mark", when), ("after-mark", when + 2.0)):
            shots.append(f"{at:.1f}:{word}{suffix}.png")
        shot_checks.append(f"shot:mark{suffix}.png")
    mark = marks[0]
    case = {
        "id": f"replay-{slug(rec.get('name') or 'recording')}",
        "layer": "R",
        "world": "view" if view else "engine",
        "args": ["--play"],
        "load": os.path.join(rec_dir, rec.get("checkpoint") or "checkpoint.nvfsave"),
        "seconds": sched["end_seconds"],
        "aids": sched["aids"],
        "env": {"NVF_PLAY_TEST_MOTION_TRACE": "{run_dir}/replay-motion.csv"},
        "shots": shots,
        "checks": ["exit_ok", "no_errors", "no_panic", "exited_normally", *shot_checks],
    }
    result = run_case(cfg, case, view_dir=view)

    # Informational visual distance against the recording's nearest evidence.
    distances = []
    got = result.shots.get("mark.png")
    if got and os.path.isfile(got):
        for path in _evidence(rec, rec_dir, mark)[:3]:
            entry: dict = {"recorded": os.path.relpath(path, rec_dir)}
            try:
                entry["rmse"] = image.rmse(got, path)
            except (image.ImageError, OSError) as exc:
                entry["error"] = str(exc)
            distances.append(entry)

    replay_trace = os.path.join(result.run_dir, "replay-motion.csv")
    recorded = _poses(os.path.join(rec_dir, rec.get("motion_trace") or "motion.csv"))
    replayed = _poses(replay_trace)
    pose_at_mark = _pose_comparison(recorded, replayed, mark)
    pose_samples = _pose_samples(recorded, replayed)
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
    result.finish()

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
            "menu keys replay only as well as the recorder captured them; NVForever 0.10.1 lets a code "
            "mod bind neither Esc nor the arrow keys, so those presses are never in a recording",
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
