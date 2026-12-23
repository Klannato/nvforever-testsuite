"""Recording a play session and replaying it."""
import json
import math
import os
import re
import shutil
import unittest

from common import REPO, SuiteTest
from nvts import record, replay, trace

HEADER = "t,heading,pitch,eye_x,eye_y,eye_z\n"


def motion(end=12.0, step=0.5, dx=0.0, turn=0.0):
    """A walk with a steady view; dx and turn (degrees) make another one that drifted."""
    rows = [
        f"{i * step:.3f},{1.2 + math.radians(turn):.6f},-0.1,{dx + i * step * 10:.3f},0,100"
        for i in range(round(end / step) + 1)
    ]
    return HEADER + "\n".join(rows) + "\n"


def key(name, t, pressed):
    return {"t": t, "wall": t, "name": name, "pressed": pressed}


def axis(t, x, y):
    return {"t": t, "wall": t, "move": [x, y], "look": [0.0, 0.0]}


class LogTests(SuiteTest):
    def test_events_are_put_on_the_real_clock(self):
        """The recorder's own clock stands still in menus; the log's time stamps do not."""
        parsed = record.parse_rec_log("\n".join([
            "2026-01-01T00:00:05.000Z  INFO nvf_play::loading: loading screen down after 54.0 s (cells ready)",
            "2026-01-01T00:00:06.000Z  INFO x: [REC] bind rec.mark -> F10 ok",
            "2026-01-01T00:00:06.000Z  INFO x: [REC] bind rec.tab -> Tab FAILED parser",
            "2026-01-01T00:00:10.017Z  INFO x: [REC] axis t=0.017 move=0.00,0.00 look=0.000,0.000",
            "2026-01-01T00:00:11.000Z  INFO x: [REC] key t=0.500 name=rec.aim pressed=true",
            "2026-01-01T00:00:12.000Z  INFO x: [REC] key t=0.550 name=rec.aim pressed=false",
            "2026-01-01T00:00:13.000Z  INFO x: [REC] MARK t=0.600 index=1",
        ]))
        self.assertEqual(parsed["binds"]["rec.tab"], {"bind": "Tab", "result": "FAILED"})
        self.assertEqual([k["wall"] for k in parsed["keys"]], [1.0, 2.0])
        self.assertEqual(parsed["marks"], [{"t": 0.6, "index": 1, "wall": 3.0}])
        self.assertEqual(parsed["clock"]["script_start_after_loading_s"], 5.0)

    def test_the_recorder_binds_only_names_the_engine_knows(self):
        """register_action says yes to any name; an unknown one is simply never pressed."""
        with open(os.path.join(REPO, "assets/nvf-recorder/main.luau"), encoding="utf-8") as fh:
            table = fh.read().split("local BINDINGS")[1].split("\n}")[0]
        binds = re.findall(r'\{ "(rec\.\w+)", "([^"]+)" \}', table)
        self.assertEqual(len(binds), 35)
        newer = {name for name, bind in binds if not record.bind_works(bind)}
        self.assertEqual(newer, {"rec.up", "rec.down", "rec.left", "rec.right"})
        self.assertLessEqual({b.lower() for n, b in binds if n in newer}, record.NEWER_ENGINE_BINDS)
        control = {"rec.mark", "rec.stop", "rec.f6", "rec.f7", replay.WALK_ACTION}
        self.assertEqual({n for n, _b in binds} - control, set(replay.KEYMAP) - {"rec.esc"})
        for dead in ("Left Mouse", "Esc", "Left Ctrl2", "Up"):
            self.assertFalse(record.bind_works(dead), dead)


class ScheduleTests(SuiteTest):
    def schedule(self, end=10.0, **rec):
        self.write("rec/motion.csv", motion(end))
        return replay.build_schedule(rec, self.path("rec"))

    def moves(self, **rec):
        return self.schedule(**rec)["aids"]["NVF_PLAY_TEST_MOVE"]

    def keys(self, *events):
        return self.schedule(keys=list(events))["aids"].get("NVF_PLAY_TEST_KEYS")

    def test_look(self):
        rows = "".join(f"{i / 10},{math.radians(100 + 5 * i)},{math.radians(-10)}\n" for i in range(30))
        self.write("rec/motion.csv", "t,heading,pitch\n" + rows)
        look = replay.build_schedule({}, self.path("rec"))["aids"]["NVF_PLAY_TEST_LOOK"].split(",")
        self.assertEqual((look[0], look[-1]), ("0.000:100.00:-10.00", "2.900:245.00:-10.00"))

    def test_a_long_recording_still_fits(self):
        rows = "".join(f"{i / 20},{math.sin(i / 7)},{math.cos(i / 9) / 2}\n" for i in range(20 * 1200))
        self.write("rec/motion.csv", "t,heading,pitch\n" + rows)
        sched = replay.build_schedule({}, self.path("rec"))
        self.assertLessEqual(len(sched["aids"]["NVF_PLAY_TEST_LOOK"]), replay.MAX_LOOK_CHARS)
        self.assertGreater(sched["look"], 500)

    def test_moving(self):
        self.assertEqual(self.moves(axes=[axis(0, 0, 0), axis(0.5, 0, 1), axis(2, 1, 0), axis(3, 0, 0)]),
                         "0.50:1.00:0.00,2.00:0.00:1.00,3.00:0.00:0.00")

    def test_shift_walks(self):
        """A held MOVE ignores the walk key, so walking has to be said on the MOVE entry."""
        events = {
            "axes": [axis(0, 0, 1), axis(8, 0, 0)],
            "keys": [key("rec.shift", 2, True), key("rec.shift", 5, False)],
        }
        walked = "0.00:1.00:0.00,2.00:1.00:0.00:walk,5.00:1.00:0.00,8.00:0.00:0.00"
        ran = "0.00:1.00:0.00:walk,2.00:1.00:0.00,5.00:1.00:0.00:walk,8.00:0.00:0.00"
        self.assertEqual(self.moves(**events), walked)
        self.assertEqual(self.moves(**events, always_run=False), ran)
        self.assertNotIn("NVF_PLAY_TEST_KEYS", self.schedule(**events)["aids"])

    def test_keys(self):
        self.assertEqual(self.keys(key("rec.aim", 1, True), key("rec.aim", 2.5, False)), "1.00:mouse-right:1.50")
        self.assertEqual(self.keys(key("rec.e", 1, True), key("rec.e", 1.01, False)), "1.00:e")
        self.assertEqual(self.keys(key("rec.aim", 7, True)), "7.00:mouse-right:3.00")  # still down at the end
        self.assertEqual(self.keys(key("rec.e", 1, True), key("rec.e", 4, True), key("rec.e", 5, False)),
                         "1.00:e,4.00:e:1.00")  # a menu took the first release
        self.assertIsNone(self.keys(key("rec.mark", 1, True), key("rec.mark", 2, False), key("rec.e", 3, False)))

    def test_it_runs_past_the_last_mark(self):
        sched = self.schedule(marks=[{"t": 3, "index": 1}, {"t": 30, "index": 2}])
        self.assertEqual((sched["mark"], sched["end_seconds"]), (3, 38))


class AlignmentTests(SuiteTest):
    def align(self, recorded, replayed, marks=(), waypoints=None, **limits):
        path = self.write("rec/motion.csv", recorded)
        rec = {"marks": [{"t": t, "index": i} for i, t in enumerate(marks, 1)]}
        if waypoints:
            rec["waypoints"] = trace.sample_waypoints(trace.read_trace(path)[0], waypoints)
        out = replay.evaluate_alignment(rec, self.path("rec"), self.write("rep.csv", replayed), **limits)
        return {c.name: c for c in replay.alignment_checks(out)}

    def test_the_same_walk(self):
        checks = self.align(motion(20), motion(20), marks=[7], waypoints=5)
        self.assertEqual([c.ok for c in checks.values()], [True, True])
        self.assertIn("4 waypoints within", checks["align:path"].detail)

    def test_a_walk_that_drifted(self):
        for drift in ({"dx": 400}, {"turn": 5}):
            checks = self.align(motion(20), motion(20, **drift), marks=[7])
            self.assertEqual([c.ok for c in checks.values()], [False, False], drift)
        checks = self.align(motion(20), motion(20, dx=400), marks=[7], max_pos_units=1000)
        self.assertEqual([c.ok for c in checks.values()], [True, True])
        self.assertAlmostEqual(replay._wrap_deg(359 - 1), -2)

    def test_a_replay_that_stopped_early(self):
        self.assertIs(self.align(motion(20), motion(5))["align:path"].ok, False)
        self.assertIs(self.align(motion(20), "")["align:path"].ok, False)

    def test_a_mark_after_the_end_of_the_trace_proves_nothing(self):
        checks = self.align(motion(20), motion(40), marks=[30])
        self.assertIsNone(checks["align:mark#1"].ok)
        self.assertIn("ends at 20.00s", checks["align:mark#1"].detail)

    def test_waypoints(self):
        rows, _header = trace.read_trace(self.write("m.csv", motion(25)))
        points = trace.sample_waypoints(rows)
        self.assertEqual([p["t"] for p in points], [10.0, 20.0])
        self.assertEqual((points[0]["x"], points[0]["z"]), (100.0, 100.0))
        with self.assertRaises(trace.RecordingError):
            trace.read_trace(self.write("n.csv", "time,x\n1,2\n"))


class SessionTests(SuiteTest):
    def record(self, **env):
        os.environ.update({"FAKE_MOTION_TRACE": self.write("walk.csv", motion()), **env})
        code, text = self.nvts("record", "--name", "My walk!", "--save", "Save 1", "--seconds", "20")
        folder = self.path("artifacts/recordings", sorted(os.listdir(self.path("artifacts/recordings")))[-1])
        return code, text, folder

    def test_record_and_replay(self):
        code, text, folder = self.record()
        self.assertEqual(code, 0, text)
        self.assertIn("1/1 binds usable, 2 key events, 1 axis changes, 1 marks", text)
        with open(os.path.join(folder, "recording.json"), encoding="utf-8") as fh:
            rec = json.load(fh)
        self.assertEqual([w["t"] for w in rec["waypoints"]], [10.0])
        self.assertEqual([s["path"] for s in rec["shots"]], ["shots/play-10s.png", "shots/play-20s.png"])

        # A recording is often sent to somebody else.
        moved = shutil.move(folder, self.path("inbox"))
        code, text = self.nvts("replay", moved)
        self.assertEqual(code, 0, text)
        self.assertIn("align:path: pass", text)
        self.assertIn("RMSE 0.0000", text)

        os.environ["FAKE_MOTION_TRACE"] = self.write("drift.csv", motion(dx=400))
        code, text = self.nvts("replay", moved)
        self.assertEqual(code, 1)
        self.assertIn("align:path: FAIL", text)
        self.assertEqual(self.nvts("replay", moved, "--max-align-pos", "1000")[0], 0)

    def test_a_crash_is_worth_keeping(self):
        self.assertEqual(self.record(FAKE_EXIT="1")[0], 0)

    def test_a_session_without_a_trace_is_not(self):
        os.environ["FAKE_NO_LOG"] = "1"
        code, text = self.nvts("record", "--name", "x", "--save", "Save 1", "--seconds", "5")
        self.assertEqual(code, 1)
        self.assertIn("did not initialize", text)

    def test_a_mark_key_the_engine_cannot_bind(self):
        self.make_config(mark_key="Esc")
        code, text = self.nvts("record", "--name", "x", "--save", "Save 1")
        self.assertEqual((code, "'Esc'" in text), (2, True))

    def test_not_a_recording(self):
        for content in ("{", "[]", '{"schema": "other"}'):
            self.write("rec/recording.json", content)
            self.assertEqual(self.nvts("replay", self.path("rec"))[0], 2, content)


if __name__ == "__main__":
    unittest.main()
