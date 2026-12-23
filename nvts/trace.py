"""Motion-trace reading and pose checkpoints.

The engine writes a per-frame pose CSV when NVF_PLAY_TEST_MOTION_TRACE is set:
``t`` (seconds on the engine clock), ``heading`` and ``pitch`` in radians, and
``eye_x``/``eye_y``/``eye_z`` in game units. The replay clock is the same
clock, so sampled poses make practical alignment checkpoints.
"""
from __future__ import annotations

import csv
import math
import os

WAYPOINT_INTERVAL_S = 10.0
WAYPOINT_COVERAGE_S = 0.25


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


def pose_from_row(row: dict) -> dict:
    """A JSON-friendly pose from one motion-trace row."""
    out = {
        "t": float(row["t"]),
        "heading_deg": math.degrees(float(row["heading"])),
        "pitch_deg": math.degrees(float(row["pitch"])),
    }
    for axis in ("x", "y", "z"):
        key = f"eye_{axis}"
        value = row.get(key)
        if value not in ("", None):
            try:
                out[axis] = float(value)
            except (TypeError, ValueError):
                pass
    return out


def nearest_pose(rows: list[dict], t_target: float) -> dict | None:
    """Pose of the trace row nearest ``t_target`` (no coverage limit)."""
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
    return pose_from_row(best) if best is not None else None


def nearest_pose_at(path: str, t_target: float) -> dict | None:
    try:
        rows, _header = read_trace(path)
    except (OSError, ValueError):
        return None
    return nearest_pose(rows, t_target)


def sample_waypoints(
    rows: list[dict],
    interval: float = WAYPOINT_INTERVAL_S,
    coverage: float = WAYPOINT_COVERAGE_S,
) -> list[dict]:
    """Pose checkpoints at regular engine-clock times inside the trace.

    A checkpoint is kept only when the trace actually has a row near the
    requested time. Each entry is flat so it is easy to read in recording.json:
    ``{"t": 10.0, "trace_t": 10.01, "heading_deg": ..., "x": ..., ...}``.
    """
    if not rows or interval <= 0:
        return []
    times: list[float] = []
    for row in rows:
        try:
            times.append(float(row["t"]))
        except (TypeError, ValueError):
            pass
    if not times:
        return []
    end = max(times)
    out: list[dict] = []
    target = interval
    while target <= end + 1e-6:
        pose = nearest_pose(rows, target)
        if pose and abs(pose["t"] - target) <= coverage:
            entry = {"t": round(target, 3), "trace_t": round(pose["t"], 3)}
            for key in ("heading_deg", "pitch_deg", "x", "y", "z"):
                if key in pose:
                    entry[key] = round(pose[key], 4)
            out.append(entry)
        target += interval
    return out


def rows_end_s(rows: list[dict]) -> float | None:
    times: list[float] = []
    for row in rows:
        try:
            times.append(float(row["t"]))
        except (TypeError, ValueError, KeyError):
            pass
    return max(times) if times else None


def trace_end_s(path: str) -> float | None:
    try:
        rows, _header = read_trace(path)
    except (OSError, ValueError):
        return None
    return rows_end_s(rows)


def find_trace(rec_dir: str, rec: dict, key: str = "motion_trace", default: str = "motion.csv") -> str:
    return os.path.join(rec_dir, rec.get(key) or default)
