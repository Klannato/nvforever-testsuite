#!/usr/bin/env python3
"""Self-test for the suite's harness (no real engine, no live profile).

Run: python3 tests/test_suite.py
Builds a temporary fake game tree and exercises the view builder, case runner,
checks, recording parser and replay schedule.
"""
from __future__ import annotations

import contextlib
import io
import json
import math
import os
import shutil
import stat
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from nvts import checks, record, replay, trace  # noqa: E402
from nvts.config import Config, load_config  # noqa: E402
from nvts.engine import prepare_home, run_case  # noqa: E402
from nvts.view import build_view, enabled_mods, profile_hash, view_manifest  # noqa: E402

ROOT = ""


def _write(path: str, text: str = "") -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def trace_text(
    end: float = 20.0,
    step: float = 0.5,
    heading: float = 1.2,
    pitch: float = -0.1,
    dx: float = 0.0,
    dyaw_deg: float = 0.0,
) -> str:
    """A motion trace with a regular pose; dx/dyaw make a drifting replay."""
    lines = ["t,heading,pitch,eye_x,eye_y,eye_z"]
    h = heading + math.radians(dyaw_deg)
    n = int(round(end / step))
    for i in range(n + 1):
        t = i * step
        lines.append(
            f"{t:.3f},{h:.6f},{pitch:.6f},"
            f"{dx + t * 10:.3f},{-20 + t * 2:.3f},{100.0 + t:.3f}"
        )
    return "\n".join(lines) + "\n"


def _recording_dir(name: str, motion: str, marks: list[dict] | None = None,
                   waypoints: bool = True, interval: float = 5.0) -> tuple[str, dict]:
    rec_dir = os.path.join(ROOT, name)
    trace_path = os.path.join(rec_dir, "motion.csv")
    _write(trace_path, motion)
    rows, _header = trace.read_trace(trace_path)
    rec: dict = {
        "schema": "nvts.recording/1",
        "name": name,
        "motion_trace": "motion.csv",
        "marks": marks or [],
    }
    if waypoints:
        rec["waypoints"] = trace.sample_waypoints(rows, interval=interval)
    return rec_dir, rec


def make_tree() -> Config:
    if os.path.isdir(ROOT):
        shutil.rmtree(ROOT)
    engine = os.path.join(ROOT, "engine")
    os.makedirs(os.path.join(engine, "schemas", "fnv"), exist_ok=True)
    os.makedirs(os.path.join(engine, "schemas", "nif"), exist_ok=True)
    binary = os.path.join(engine, "nvforever")
    shutil.copy2(os.path.join(REPO, "tests", "fake-engine.py"), binary)
    os.chmod(binary, os.stat(binary).st_mode | stat.S_IXUSR)
    _write(os.path.join(engine, "fnvtool"), "#!/bin/sh\nexit 0\n")
    os.chmod(os.path.join(engine, "fnvtool"), 0o755)

    data = os.path.join(ROOT, "data")
    os.makedirs(data, exist_ok=True)
    _write(os.path.join(data, "FalloutNV.esm"), "")

    profile = os.path.join(ROOT, "profile")
    _write(os.path.join(profile, "modlist.txt"), "# generated\n+ModA\n+ModB\n-ModC\n")
    _write(os.path.join(profile, "plugins.txt"), "# generated\nFalloutNV.esm\nModA.esm\nModB.esp\nMissing.esm\n")
    _write(os.path.join(profile, "NVForever", "NVForever.ini"), "[General]\n")
    _write(os.path.join(profile, "NVForever", "codemods.ini"), "[CodeMods]\ntarget-name=1\n")
    _write(os.path.join(profile, "NVForever", "saves", "Save 1.nvfsave"), "save")

    mods = os.path.join(profile, "mods")
    _write(os.path.join(mods, "ModA", "Data", "ModA.esm"), "a")
    _write(os.path.join(mods, "ModA", "Data", "meshes", "a.nif"), "a")
    _write(os.path.join(mods, "ModA", "meta.ini"), "x")
    _write(os.path.join(mods, "ModB", "ModB.esp"), "b")
    _write(os.path.join(mods, "ModB", "textures", "b.dds"), "b")

    template = os.path.join(ROOT, "template")
    for name in ("Fallout.ini", "FalloutPrefs.ini", "FalloutCustom.ini", "settings.ini", "archives.txt"):
        _write(os.path.join(template, name), "; template\n")
    _write(os.path.join(template, "archives.txt"), "ModA - Main.bsa\n")

    cfg = Config(
        engine_dir=engine,
        data_dir=data,
        profile_dir=profile,
        view_dir=os.path.join(ROOT, "view"),
        template_profile_dir=template,
        artifacts_dir=os.path.join(ROOT, "artifacts"),
        tmp_dir=ROOT,
    )
    return cfg


class HarnessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global ROOT
        ROOT = tempfile.mkdtemp(prefix="nvts-selftest-")
        cls.cfg = make_tree()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(ROOT, ignore_errors=True)

    def test_enabled_mods(self):
        self.assertEqual(enabled_mods(self.cfg.profile_dir), ["ModA", "ModB"])

    def test_view(self):
        info = build_view(self.cfg)
        merge = os.path.join(info.path, "mods", self.cfg.view_profile_name)
        self.assertTrue(os.path.isfile(os.path.join(merge, "ModA.esm")))
        self.assertTrue(os.path.isfile(os.path.join(merge, "ModB.esp")))
        self.assertTrue(os.path.isfile(os.path.join(merge, "textures", "b.dds")))
        self.assertTrue(os.path.isfile(os.path.join(merge, "meshes", "a.nif")))
        with open(
            os.path.join(info.path, "profiles", self.cfg.view_profile_name, "plugins.txt")
        ) as fh:
            plugins = fh.read()
        self.assertIn("ModA.esm", plugins)
        self.assertIn("ModB.esp", plugins)
        self.assertNotIn("Missing.esm", plugins)
        manifest = view_manifest(self.cfg)
        self.assertEqual(manifest["profile_hash"], profile_hash(self.cfg))
        self.assertEqual(manifest["mods"], 2)

    def test_template_fallback_mo2_ini_folder(self):
        """A stock MO2 profile keeps lowercase Fallout*.ini in an 'ini files' folder."""
        cfg = self.cfg
        original = cfg.template_profile_dir
        try:
            cfg.template_profile_dir = ""
            ini_dir = os.path.join(cfg.profile_dir, "ini files")
            for name in ("fallout.ini", "falloutprefs.ini", "falloutcustom.ini"):
                _write(os.path.join(ini_dir, name), f"; {name}\n")
            _write(os.path.join(cfg.profile_dir, "archives.txt"), "\n")
            info = build_view(cfg)
            pdir = os.path.join(info.path, "profiles", cfg.view_profile_name)
            self.assertTrue(os.path.isfile(os.path.join(pdir, "Fallout.ini")))
            self.assertTrue(os.path.isfile(os.path.join(pdir, "FalloutPrefs.ini")))
            self.assertTrue(os.path.isfile(os.path.join(pdir, "FalloutCustom.ini")))
            self.assertTrue(os.path.isfile(os.path.join(pdir, "archives.txt")))
        finally:
            cfg.template_profile_dir = original
            shutil.rmtree(os.path.join(cfg.profile_dir, "ini files"), ignore_errors=True)
            _write(os.path.join(cfg.profile_dir, "archives.txt"), "; template\n")

    def test_home_isolation(self):
        home = os.path.join(ROOT, "home-test")
        meta = prepare_home(self.cfg, home, recorder=False)
        live_ini = os.path.join(self.cfg.live_nvforever_home, "NVForever.ini")
        self.assertTrue(os.path.isfile(os.path.join(home, "NVForever.ini")))
        self.assertEqual(open(live_ini).read(), "[General]\n")
        self.assertIn("target-name", meta["codemods_enabled"])
        self.assertFalse(os.path.exists(os.path.join(home, "saves", "Save 1.nvfsave")))

    def test_pass_case(self):
        case = {
            "id": "t-pass",
            "world": "view",
            "args": ["--play", "--cell", "TestMentats"],
            "seconds": 5,
            "shots": ["2:shot.png"],
            "checks": ["exit_ok", "no_errors", "exited_normally", "shot:shot.png", "fps_min:10"],
        }
        result = run_case(self.cfg, case, view_dir=self.cfg.view_dir, quiet=True, tag="t-pass")
        self.assertEqual(result.status, "pass", result.describe())
        self.assertTrue(os.path.isfile(result.shots["shot.png"]))
        self.assertEqual(result.meta["fps"], 60.0)

    def test_fail_case(self):
        case = {
            "id": "t-fail",
            "world": "view",
            "args": ["--play"],
            "env": {"FAKE_FAIL": "1"},
            "seconds": 5,
            "checks": ["exit_ok", "no_errors"],
        }
        result = run_case(self.cfg, case, view_dir=self.cfg.view_dir, quiet=True, tag="t-fail")
        self.assertEqual(result.status, "fail")
        self.assertEqual([c.name for c in result.failed()], ["exit_ok", "no_errors"])
        self.assertEqual(result.exit_code, 3)

    def test_golden_skipped(self):
        case = {
            "id": "t-golden",
            "world": "view",
            "args": ["--play"],
            "seconds": 5,
            "shots": ["1:s.png"],
            "checks": ["golden:s.png=absent.png;rmse=0.1"],
        }
        result = run_case(self.cfg, case, view_dir=self.cfg.view_dir, quiet=True, tag="t-golden")
        self.assertEqual(result.status, "pass", result.describe())
        self.assertIsNone(result.checks[0].ok)

    def test_record_parsing(self):
        log = "\n".join(
            [
                "x [REC] bind rec.mark -> F10 ok",
                "x [REC] bind rec.use -> Left Mouse ok",
                "x [REC] bind rec.sneak -> Left Ctrl ok",
                "x [REC] bind rec.tab -> Tab FAILED parser",
                "x [REC] key t=1.500 name=rec.e pressed=true",
                "x [REC] key t=1.700 name=rec.e pressed=false",
                "x [REC] MARK t=2.000 index=1",
                "x [REC] axis t=3.000 move=0.00,1.00 look=0.000,0.000",
                "x [REC] recorder probe initialized",
            ]
        )
        parsed = record.parse_rec_log(log)
        self.assertEqual(parsed["binds"]["rec.mark"]["result"], "ok")
        self.assertEqual(parsed["binds"]["rec.use"]["bind"], "Left Mouse")
        self.assertEqual(parsed["binds"]["rec.sneak"]["bind"], "Left Ctrl")
        self.assertEqual(parsed["binds"]["rec.tab"]["result"], "FAILED")
        self.assertEqual(len(parsed["keys"]), 2)
        self.assertEqual(parsed["marks"], [{"t": 2.0, "index": 1}])
        self.assertEqual(parsed["axes"][0]["move"], [0.0, 1.0])
        self.assertNotIn("wall", parsed["marks"][0])
        self.assertIsNone(parsed["clock"])

    def test_record_wall_clock(self):
        log = "\n".join(
            [
                "2026-01-01T00:00:05.000Z  INFO nvf_play::loading: loading screen down after 54.0 s (cells ready)",
                "2026-01-01T00:00:10.017Z  INFO x: [REC] axis t=0.017 move=0.00,0.00 look=0.000,0.000",
                "2026-01-01T00:00:11.000Z  INFO x: [REC] key t=0.500 name=rec.aim pressed=true",
                "2026-01-01T00:00:11.500Z  INFO x: [REC] axis t=0.900 move=1.00,0.00 look=0.000,0.000",
                "2026-01-01T00:00:12.000Z  INFO x: [REC] key t=0.550 name=rec.aim pressed=false",
                "2026-01-01T00:00:13.000Z  INFO x: [REC] MARK t=0.600 index=1",
            ]
        )
        parsed = record.parse_rec_log(log)
        self.assertAlmostEqual(parsed["clock"]["script_start_after_loading_s"], 5.0, places=3)
        self.assertAlmostEqual(parsed["axes"][0]["wall"], 0.017, places=3)
        self.assertAlmostEqual(parsed["keys"][0]["wall"], 1.0, places=3)
        self.assertAlmostEqual(parsed["axes"][1]["wall"], 1.5, places=3)
        self.assertAlmostEqual(parsed["keys"][1]["wall"], 2.0, places=3)
        self.assertAlmostEqual(parsed["marks"][0]["wall"], 3.0, places=3)
        # The 0.25 s movement clock freeze is ignored: keys keep wall time and hold.
        rec_dir = os.path.join(ROOT, "rec-wall")
        os.makedirs(rec_dir, exist_ok=True)
        with open(os.path.join(rec_dir, "motion.csv"), "w", encoding="utf-8") as fh:
            fh.write("t,heading,pitch\n0,0,0\n4,0,0\n")
        rec = {
            "schema": "nvts.recording/1",
            "name": "wall",
            "motion_trace": "motion.csv",
            "marks": parsed["marks"],
            "axes": parsed["axes"],
            "keys": parsed["keys"],
        }
        sched = replay.build_schedule(rec, rec_dir)
        self.assertEqual(sched["aids"]["NVF_PLAY_TEST_MOVE"], "0.02:0.00:0.00,1.50:0.00:1.00")
        self.assertEqual(sched["aids"]["NVF_PLAY_TEST_KEYS"], "1.00:mouse-right:1.00")
        self.assertEqual(sched["mark"], 3.0)
        self.assertEqual(sched["end_seconds"], 12)

    def test_replay_schedule(self):
        rec_dir = os.path.join(ROOT, "rec")
        os.makedirs(rec_dir, exist_ok=True)
        with open(os.path.join(rec_dir, "motion.csv"), "w", encoding="utf-8") as fh:
            fh.write("t,heading,pitch,x,y,z\n")
            # The trace is in radians; the LOOK aid wants degrees.
            for i in range(30):
                fh.write(
                    f"{i / 10:.2f},{math.radians(100 + i * 5)},"
                    f"{math.radians(-10 - i * 0.5)}\n"
                )
        rec = {
            "schema": "nvts.recording/1",
            "name": "unit",
            "motion_trace": "motion.csv",
            "marks": [{"t": 2.0, "index": 1}],
            "axes": [{"t": 0.5, "move": [0.0, 1.0], "look": [0.0, 0.0]}],
            "keys": [{"t": 1.0, "name": "rec.e", "pressed": True}],
        }
        sched = replay.build_schedule(rec, rec_dir)
        self.assertIn("NVF_PLAY_TEST_LOOK", sched["aids"])
        self.assertEqual(sched["aids"]["NVF_PLAY_TEST_MOVE"], "0.50:1.00:0.00")
        self.assertEqual(sched["aids"]["NVF_PLAY_TEST_KEYS"], "1.00:e")
        self.assertGreater(sched["look"], 20)
        self.assertEqual(sched["mark"], 2.0)
        look = sched["aids"]["NVF_PLAY_TEST_LOOK"].split(",")
        t0, h0, p0 = look[0].split(":")
        self.assertEqual(float(t0), 0.0)
        self.assertAlmostEqual(float(h0), 100.0, places=1)
        self.assertAlmostEqual(float(p0), -10.0, places=1)
        t1, h1, p1 = look[-1].split(":")
        self.assertAlmostEqual(float(t1), 2.9, places=2)
        self.assertAlmostEqual(float(h1), 245.0, places=1)
        self.assertAlmostEqual(float(p1), -24.5, places=1)

    def test_pose_comparison_trace_coverage(self):
        rec_trace = os.path.join(ROOT, "rec-trace.csv")
        rep_trace = os.path.join(ROOT, "rep-trace.csv")
        rows = "t,heading,pitch,eye_x,eye_y,eye_z\n" + "".join(
            f"{t / 2:.1f},0,0,0,0,0\n" for t in range(5)
        )
        _write(rec_trace, rows)
        _write(rep_trace, rows)
        ok = replay._pose_comparison(rec_trace, rep_trace, 1.0)
        self.assertIn("delta_heading_deg", ok)
        # Mark past the end of the recording trace must be reported as skipped,
        # not compared against the last frozen pose.
        late = replay._pose_comparison(rec_trace, rep_trace, 5.0)
        self.assertIn("skipped", late)
        self.assertNotIn("delta_heading_deg", late)

    def test_walk_shift_schedule(self):
        with open(
            os.path.join(REPO, "assets", "nvf-recorder", "main.luau"),
            encoding="utf-8",
        ) as fh:
            self.assertIn('"rec.shift", "Left Shift"', fh.read())
        rec_dir, rec = _recording_dir("rec-walk", trace_text(end=10.0), waypoints=False)
        rec["axes"] = [{"t": 0.0, "wall": 0.0, "move": [0.0, 1.0], "look": [0.0, 0.0]}]
        rec["keys"] = [
            {"t": 0.2, "wall": 1.0, "name": "rec.shift", "pressed": True},
            {"t": 0.2, "wall": 6.5, "name": "rec.shift", "pressed": False},
        ]
        sched = replay.build_schedule(rec, rec_dir)
        # The recorder captures Shift release; replay must press/hold Left Shift
        # (the engine's Run key) so the default run does not outpace a walk.
        self.assertEqual(replay.KEYMAP["rec.shift"], "shift")
        self.assertEqual(sched["aids"]["NVF_PLAY_TEST_KEYS"], "1.00:shift:5.50")
        self.assertEqual(sched["aids"]["NVF_PLAY_TEST_MOVE"], "0.00:1.00:0.00")

    def test_sample_waypoints(self):
        path = os.path.join(ROOT, "sample-waypoints.csv")
        _write(path, trace_text(end=25.0, step=0.5))
        rows, _header = trace.read_trace(path)
        waypoints = trace.sample_waypoints(rows, interval=10.0)
        self.assertEqual([w["t"] for w in waypoints], [10.0, 20.0])
        self.assertAlmostEqual(waypoints[0]["trace_t"], 10.0, places=3)
        self.assertAlmostEqual(waypoints[0]["heading_deg"], math.degrees(1.2), places=2)
        self.assertAlmostEqual(waypoints[0]["x"], 100.0, places=1)

    def test_alignment_pass_with_stored_waypoints(self):
        motion = trace_text(end=20.0)
        rec_dir, rec = _recording_dir(
            "rec-align-pass",
            motion,
            marks=[{"t": 7.0, "index": 1, "wall": 7.0}],
            interval=5.0,
        )
        self.assertEqual([w["t"] for w in rec["waypoints"]], [5.0, 10.0, 15.0, 20.0])
        replay_trace = os.path.join(ROOT, "rep-align-pass.csv")
        _write(replay_trace, motion)
        alignment = replay.evaluate_alignment(rec, rec_dir, replay_trace)
        self.assertEqual(alignment["waypoints_source"], "recording.json")
        self.assertTrue(all(w["ok"] is True for w in alignment["waypoints"]))
        self.assertTrue(alignment["marks"][0]["ok"] is True)
        by_name = {c.name: c for c in replay.alignment_checks(alignment)}
        self.assertTrue(by_name["align:path"].ok)
        self.assertTrue(by_name["align:mark#1"].ok)
        self.assertIn("within tolerance", by_name["align:path"].detail)

    def test_alignment_drift_fails_and_tolerances_override(self):
        rec_dir, rec = _recording_dir(
            "rec-align-drift",
            trace_text(end=20.0),
            marks=[{"t": 7.0, "index": 1, "wall": 7.0}],
            interval=5.0,
        )
        replay_trace = os.path.join(ROOT, "rep-align-drift.csv")
        _write(replay_trace, trace_text(end=20.0, dx=400.0, dyaw_deg=5.0))
        alignment = replay.evaluate_alignment(
            rec, rec_dir, replay_trace, max_angle_deg=2.0, max_pos_units=150.0
        )
        by_name = {c.name: c for c in replay.alignment_checks(alignment)}
        self.assertFalse(by_name["align:path"].ok)
        self.assertIn("out of tolerance", by_name["align:path"].detail)
        self.assertFalse(by_name["align:mark#1"].ok)
        # A looser per-run tolerance can accept the same drift.
        loose = replay.evaluate_alignment(
            rec, rec_dir, replay_trace, max_angle_deg=10.0, max_pos_units=1000.0
        )
        self.assertTrue(all(c.ok is True for c in replay.alignment_checks(loose)))

    def test_alignment_late_mark_skipped_and_fallback_waypoints(self):
        rec_dir, rec = _recording_dir(
            "rec-align-late",
            trace_text(end=20.0),
            marks=[{"t": 30.0, "index": 1, "wall": 30.0}],
            waypoints=False,
        )
        replay_trace = os.path.join(ROOT, "rep-align-late.csv")
        _write(replay_trace, trace_text(end=20.0))
        alignment = replay.evaluate_alignment(rec, rec_dir, replay_trace)
        self.assertEqual(alignment["waypoints_source"], "recorded trace every 10s")
        self.assertEqual([w["t"] for w in alignment["waypoints"]], [10.0, 20.0])
        mark = alignment["marks"][0]
        self.assertIsNone(mark["ok"])
        self.assertIn("recording trace ends at 20.00s", mark["skipped"])
        by_name = {c.name: c for c in replay.alignment_checks(alignment)}
        self.assertTrue(by_name["align:path"].ok)
        self.assertIsNone(by_name["align:mark#1"].ok)
        self.assertIn("ends at 20.00s", by_name["align:mark#1"].detail)

        # If the replay trace stops before a covered mark, the mark fails.
        short_trace = os.path.join(ROOT, "rep-align-short.csv")
        _write(short_trace, trace_text(end=5.0))
        short = replay.evaluate_alignment(
            rec, rec_dir, short_trace, max_angle_deg=2.0, max_pos_units=150.0
        )
        # Recording rows exist at 10/20 s but the replay trace ends at 5 s.
        self.assertTrue(all(w["ok"] is False for w in short["waypoints"]))

    def test_record_and_replay_alignment_end_to_end(self):
        motion_path = os.path.join(ROOT, "fake-record-motion.csv")
        _write(motion_path, trace_text(end=12.0))
        drift_path = os.path.join(ROOT, "fake-drift-motion.csv")
        _write(drift_path, trace_text(end=12.0, dx=400.0))
        old_env = os.environ.get("FAKE_MOTION_TRACE")
        os.environ["FAKE_MOTION_TRACE"] = motion_path
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                rec_out = record.record(
                    self.cfg, name="selftest-align", save="Save 1", seconds=2
                )
            rec_dir = rec_out["dir"]
            with open(os.path.join(rec_dir, "recording.json"), encoding="utf-8") as fh:
                saved = json.load(fh)
            self.assertEqual([w["t"] for w in saved["waypoints"]], [10.0])
            self.assertIn("motion_trace", saved)
            self.assertEqual(saved["view_dir"], os.path.join(ROOT, "view"))

            payload = replay.replay(self.cfg, rec_dir)
            self.assertEqual(payload["result"]["status"], "pass", payload["result"])
            self.assertEqual(payload["alignment"]["waypoints_source"], "recording.json")
            names = {c["name"]: c for c in payload["result"]["checks"]}
            self.assertTrue(names["align:path"]["ok"])

            os.environ["FAKE_MOTION_TRACE"] = drift_path
            drifted = replay.replay(self.cfg, rec_dir)
            self.assertEqual(drifted["result"]["status"], "fail")
            names = {c["name"]: c for c in drifted["result"]["checks"]}
            self.assertFalse(names["align:path"]["ok"])
        finally:
            if old_env is None:
                os.environ.pop("FAKE_MOTION_TRACE", None)
            else:
                os.environ["FAKE_MOTION_TRACE"] = old_env

    def test_rmse(self):
        a = os.path.join(ROOT, "a.png")
        b = os.path.join(ROOT, "b.png")
        _write(a, "not an image")
        _write(b, "also not an image")
        # Non-images: ImageMagick fails cleanly and the check reports unavailable.
        self.assertIsNone(checks.image_rmse(a, b))


if __name__ == "__main__":
    unittest.main(verbosity=2)
