"""Recording a play session and replaying it."""
import json
import math
import os
import re
import shutil
import unittest

from common import REPO, SuiteTest
from nvts import record, replay, timeline
from nvts.timeline import Poses, RecordingError, Span, Timeline

READY = "2026-01-01T00:00:01.000000Z  INFO x: [REC] recorder ready"
DOWN = "2026-01-01T00:00:05.000000Z  INFO nvf_play::loading: loading screen down after 54.0 s (the start)"


def log(*events):
    """An engine log: (seconds after the start's loading screen, text)."""
    lines = [f"2026-01-01T00:00:{5 + t:09.6f}Z  INFO {text}" for t, text in events]
    return "\n".join([READY, DOWN, *lines])


def rec(t, text):
    return t, f"fnv_codemod::runtime: codemod[nvf-recorder]: [REC] {text}"


def walk(end=20.0, step=0.05, speed=100.0, dx=0.0, turn=0.0):
    """North along y with a steady view; dx and turn make another one that drifted."""
    return Poses((round(i * step, 3), dx, i * step * speed, 0.0, 10.0 + turn, -5.0) for i in range(round(end / step) + 1))


def press(name, start, end):
    return [{"t": start, "name": f"rec.{name}", "pressed": True}, {"t": end, "name": f"rec.{name}", "pressed": False}]


def session(end=20.0, keys=(), poses=None, **more):
    return Timeline(ready=True, end=end, poses=poses or walk(end), keys=sorted(sum(keys, []), key=lambda k: k["t"]), **more)


class LogTests(unittest.TestCase):
    def test_everything_is_put_on_the_logs_clock(self):
        """The recorder's own clock stands still in the pause menu; the log's time stamps do not."""
        tl = timeline.parse(log(
            rec(1, "bind rec.tab -> Tab FAILED parser"),
            rec(1, "pose t=0.5 pos=1.0,2.0,3.0 heading=90.00 pitch=-5.00"),
            rec(2, "key t=0.5 name=rec.e pressed=true"),
            rec(2.5, "axis t=0.6 move=0.00,1.00"),
            rec(3, "activate t=0.7 ref=0010636F"),
            rec(4, "pose t=0.8 pos=1.0"),  # cut short
        ))
        self.assertTrue(tl.ready)
        self.assertEqual(tl.binds["rec.tab"]["result"], "FAILED")
        self.assertEqual(tl.poses.rows, [(1.0, 1.0, 2.0, 3.0, 90.0, -5.0)])
        self.assertEqual(tl.keys, [{"t": 2.0, "name": "rec.e", "pressed": True}])
        self.assertEqual((tl.axes[0]["move"], tl.used), ([0.0, 1.0], [{"t": 3.0, "ref": "0010636F"}]))
        self.assertEqual(tl.end, 4.0)
        self.assertFalse(timeline.parse("").ready)

    def test_a_mark_and_its_screenshot_are_one(self):
        shot = r"nvforever: screenshot: C:\home\screenshots\nvforever-00{}.png"
        tl = timeline.parse(log(rec(3, "MARK t=3 index=1"), (3.1, shot.format(1)), (9, shot.format(2)), rec(12, "MARK t=9 index=2")))
        self.assertEqual(tl.marks, [{"t": 3.0, "shot": "nvforever-001.png"}, {"t": 9.0, "shot": "nvforever-002.png"},
                                    {"t": 12.0, "shot": None}])

    def test_the_pause_menu_is_not_play(self):
        tl = timeline.parse(log(
            (4, "x: menu pause: the picture stands still (the pause menu)"), (9, "x: menu pause: the picture runs again"),
            (12, "x: menu pause: the picture stands still (a menu)"),
            (15, "x: menu pause: the picture stands still (the pause menu)"), (18, "x: goodbye"),
        ))
        self.assertEqual([(s.kind, s.start, s.end) for s in tl.spans], [("pause", 4.0, 9.0), ("pause", 15.0, None)])
        self.assertEqual((tl.play(3), tl.play(6), tl.play(10)), (3, 4, 5))
        self.assertEqual(tl.end, 15.0)  # the player quit there

    def test_a_conversation(self):
        tl = timeline.parse(log(
            (1, 'script: 0x00104C80 activated by 0x00000014: {"result":"talk","actor":"0x00104c80"}'),
            (1.1, "nvf_play::dialogue: dialogue: conversation with EasyPeteRef started (topic GREETING)"),
            (1.1, "nvf_play::dialogue: dialogue: EasyPeteRef says [0x1 #1] (3.25 s): \"Hello\""),
            (5, "nvf_play::dialogue: dialogue: choice 2 made: \"Bye\""),
            (6, "nvf_play::dialogue: dialogue: conversation with EasyPeteRef ended (left, 2 lines)"),
            (9, "nvf_play::dialogue: dialogue: conversation with TrudyREF started (topic GREETING)"),
            (12, "nvf_play::dialogue: dialogue: conversation with TrudyREF ended (goodbye, 2 lines)"),
        ))
        self.assertEqual(tl.of("talk"), [Span("talk", 1.1, 6.0, "00104C80", ["2", "leave"], 3.25), Span("talk", 9.0, 12.0)])

    def test_answers_to_message_boxes(self):
        """The script trace has a clock of its own; the boxes' closing times say how far it is off."""
        boxes = [rec(t, f"menu t=1 {word} MessageMenu") for t, word in ((2, "open"), (3, "close"), (4, "open"), (6.5, "close"))]
        trace = "\n".join(json.dumps({"kind": "menu_answer", "button": b, "by": "player", "t": t})
                          for t, b in ((103.0, None), (106.52, 1), (190.0, 3))) + '\n{"kind": "menu_answer", "t'
        self.assertEqual(timeline.parse(log(*boxes), trace).answers, [{"t": 3.0, "button": None}, {"t": 6.52, "button": 1}])
        self.assertEqual(timeline.parse(log(), trace).answers, [])

    def test_it_survives_being_written_down(self):
        tl = session(keys=[press("e", 1, 2)], spans=[Span("talk", 3.0, 4.0, "00104C80", ["0"], 2.0)], marks=[{"t": 5, "shot": None}])
        again = Timeline.from_dict(json.loads(json.dumps(tl.to_dict())), tl.poses)
        self.assertEqual(again.to_dict(), tl.to_dict())
        with self.assertRaises(RecordingError):
            Timeline.from_dict({"spans": [{"what": 1}]}, tl.poses)


class BindTests(unittest.TestCase):
    def test_the_recorder_binds_only_names_both_sides_know(self):
        """register_action says yes to any name; an unknown one is simply never pressed. The key
        aid gives up on the whole list at one unknown name."""
        with open(os.path.join(REPO, "assets/nvf-recorder/main.luau"), encoding="utf-8") as fh:
            table = fh.read().split("local BINDINGS")[1].split("\n}")[0]
        binds = re.findall(r'\{ "(rec\.[\w.:-]+)", "([^"]+)" \}', table)
        self.assertEqual(len(binds), 31)
        newer = {name for name, bind in binds if not record.bind_works(bind)}
        self.assertEqual(newer, {"rec.up", "rec.down", "rec.left", "rec.right", "rec.pageup", "rec.pagedown"})
        self.assertLessEqual({b.lower() for n, b in binds if n in newer}, record.NEWER_ENGINE_BINDS)
        # What NVF_PLAY_TEST_KEYS takes besides letters, digits and F keys (real_input in NVForever 0.10.1).
        known = {"ctrl", "shift", "alt", "space", "tab", "esc", "enter", "up", "down", "left", "right", "pageup", "pagedown",
                 "mouse-left", "mouse-right", "mouse-middle"}
        known |= {f"pad-{b}" for b in ("A", "B", "X", "Y", "LB", "RB", "LT", "RT", "LS", "RS", "Back", "Start",
                                       "D-Pad Up", "D-Pad Down", "D-Pad Left", "D-Pad Right")}
        self.assertLessEqual({replay.key_of(name) for name, _bind in binds}, known)
        self.assertEqual((replay.key_of("rec.mark"), replay.key_of("rec.stop")), (None, None))
        for dead in ("Left Mouse", "Esc", "Left Ctrl2", "Up"):
            self.assertFalse(record.bind_works(dead), dead)


class PlanTests(unittest.TestCase):
    def aids(self, tl, lost=None, **recording):
        self.plan = replay.Plan(recording, tl, lost)
        return {name.removeprefix("NVF_PLAY_TEST_"): text for name, text in self.plan.aids().items()}

    def test_keys(self):
        tl = session(keys=[press("e", 1, 1.01), press("mouse-right", 2, 3.5), press("pad-DpadUp", 5, 5.2), press("f12", 6, 6.1),
                           press("f10", 7, 7.1), press("m", 8, 8.1), press("space", 9, 99)])
        self.assertEqual(self.aids(tl, mark_keys=["KeyM", "F11"])["KEYS"],
                         "1.00:e,2.00:mouse-right:1.50,5.00:pad-D-Pad Up:0.20,9.00:space:11.00")

    def test_it_ends_soon_after_the_last_mark(self):
        tl = session(60, keys=[press("e", 40, 41)], marks=[{"t": 10, "shot": None}, {"t": 20, "shot": None}])
        self.assertNotIn("KEYS", self.aids(tl))
        self.assertEqual((self.plan.until, self.plan.seconds), (23, 27))
        self.assertEqual([name for _t, name in self.plan.shots()][::3], ["before-mark.png", "before-mark-2.png"])
        self.aids(tl, crashed=True)  # what led to it may be all that matters
        self.assertEqual(self.plan.until, 60)

    def test_the_pause_menu_is_left_out(self):
        tl = session(keys=[press("e", 5, 5.1), press("space", 12, 12.1)], spans=[Span("pause", 6.0, 10.0)])
        self.assertEqual(self.aids(tl)["KEYS"], "5.00:e:0.10,8.00:space:0.10")

    def test_a_loading_screen_gets_room(self):
        tl = session(keys=[press("w", 1, 14), press("e", 5, 5.1), press("space", 15, 15.1)], spans=[Span("load", 5.0, 8.0)])
        # One second more than it took. W is let go at the door and goes on behind it.
        self.assertEqual(self.aids(tl)["KEYS"], "1.00:w:4.00,5.00:e,9.00:w:6.00,16.00:space:0.10")
        slower = session(spans=[Span("load", 5.0, 13.0)])
        self.assertIn("21.00:space", self.aids(tl, slower)["KEYS"])

    def test_a_conversation_is_held_by_its_own_aid(self):
        tl = session(keys=[press("e", 4.95, 5.05), press("e", 7, 7.1), press("w", 12, 13)],
                     spans=[Span("talk", 5.0, 10.0, "00104C80", ["0", "2"], 3.0), Span("talk", 15.0, 16.0, "", ["1"], 1.0)])
        aids = self.aids(tl)
        self.assertEqual(aids["TALK"], "5.00:0x00104C80=0|2;11.00:*=1")
        self.assertEqual(aids["KEYS"], "13.00:w:1.00")

    def test_menus_are_closed_again(self):
        tl = session(keys=[press("tab", 5, 5.05), press("tab", 9, 9.05), press("w", 4, 5.06), press("w", 9.0, 11)],
                     spans=[Span("menu", 5.06, 7.0, "InventoryMenu"), Span("menu", 7.0, 9.0, "MapMenu")],
                     in_menus=[{"t": 6, "what": "Equip: Stimpak"}])
        # W was held all the time: the recorder sees it go up and down with the menu.
        self.assertEqual(self.aids(tl)["KEYS"], "4.00:w:7.00,5.00:tab:0.05,7.00:f3,9.00:esc")
        self.assertIn("InventoryMenu at 5 s", self.plan.warnings[0])
        self.assertIn("Equip: Stimpak", self.plan.warnings[0])

    def test_message_boxes(self):
        boxes = [Span("menu", 2.0, 4.0, "MessageMenu"), Span("menu", 5.0, 6.0, "MessageMenu")]
        only_ok = self.aids(session(spans=boxes, answers=[{"t": 4.0, "button": None}, {"t": 6.0, "button": 0}]))
        self.assertEqual((only_ok.get("SCRIPT"), only_ok["SCRIPT_MENUS"]), (None, "1.50"))
        chosen = self.aids(session(spans=boxes, answers=[{"t": 4.0, "button": None}, {"t": 6.0, "button": 1}]))
        self.assertEqual((chosen["SCRIPT"], chosen["SCRIPT_MENUS"]), ("4.00:close,6.00:button:1", "7"))

    def test_the_view(self):
        poses = Poses((i / 10, 0, 0, 0, (100 + 5 * i) % 360, -10) for i in range(30))
        look = self.aids(session(3, poses=poses))["LOOK"].split(",")
        self.assertEqual((look[0], look[-1]), ("0.00:100.0:-10.0", "2.90:245.0:-10.0"))
        still = self.aids(session(10, poses=walk(10)))["LOOK"].split(",")
        self.assertEqual(len(still), 6)  # one every two seconds keeps the clock

    def test_a_long_recording_still_fits(self):
        poses = Poses((i / 20, 0, 0, 0, 90 * math.sin(i / 7) % 360, 30 * math.cos(i / 9)) for i in range(20 * 1200))
        self.assertLessEqual(len(self.aids(session(1200, poses=poses))["LOOK"]), replay.MAX_ENV_CHARS)
        self.assertGreater(len(self.plan.look_times), 500)

    def test_a_controller(self):
        tl = session(keys=[press("pad-A", 9, 9.1)], spans=[Span("load", 3.0, 4.0)],
                     axes=[{"t": 1.0, "move": [0.0, 1.0]}, {"t": 6.0, "move": [-0.5, 0.0]}, {"t": 8.0, "move": [0.0, 0.0]}])
        self.assertEqual(self.aids(tl)["MOVE"], "1.00:1:0,3.00:0:0,5.00:1:0,7.00:0:-0.5,9.00:0:0")
        self.assertEqual(self.plan.controls["Controls"]["Input Device"], "Controller")
        # On a keyboard the axis is the movement keys, which are pressed themselves.
        self.assertNotIn("MOVE", self.aids(session(keys=[press("w", 1, 2)], axes=tl.axes)))
        # Unless they are keys the recorder cannot see.
        moved = self.aids(session(axes=tl.axes), controls={"Controls": {"Forward": "Numpad 8"}})
        self.assertTrue(moved["MOVE"].startswith("1.00:1:0"))

    def test_after_losing_the_way(self):
        """The second try is put where the player stood, and uses what they used."""
        poses = Poses([(i / 20, 0, min(i / 20, 5) * 100, 0, 0, 0) for i in range(400)])
        tl = session(keys=[press("w", 0, 5), press("e", 8, 8.1)], poses=poses, used=[{"t": 8.02, "ref": "0010636F"}])
        self.assertNotIn("GOTO", self.aids(tl))
        lost = Timeline(aids_late=2.0)
        aids = self.aids(tl, lost)
        self.assertEqual(aids["KEYS"], "0.00:w:5.00")
        self.assertEqual(aids["SCRIPT"], "8.02:activate:0x0010636F")
        # GOTO's clock starts with the game, the others with the scripts.
        self.assertEqual(aids["GOTO"], "7.30:0:500:8,9.77:0:500:8")


class CompareTests(unittest.TestCase):
    def checks(self, recorded, played, **limits):
        plan = replay.Plan({}, recorded)
        played.looks = played.looks or plan.look_times
        return {c.name: c for c in replay.alignment_checks(replay.compare(plan, played, **limits))}

    def test_the_same_walk(self):
        checks = self.checks(session(marks=[{"t": 7, "shot": None}]), session())
        self.assertEqual([c.ok for c in checks.values()], [True, True])
        self.assertIn("5 points", checks["align:path"].detail)

    def test_a_walk_that_drifted(self):
        for drift in ({"dx": 400}, {"turn": 5}):
            checks = self.checks(session(marks=[{"t": 7, "shot": None}]), session(poses=walk(**drift)))
            self.assertEqual([c.ok for c in checks.values()], [False, False], drift)
        checks = self.checks(session(), session(poses=walk(dx=400)), units=1000)
        self.assertTrue(checks["align:path"].ok)
        self.assertAlmostEqual(replay._turn(359, 1), 2)

    def test_the_replays_clock_is_read_from_its_log(self):
        """The aids may be held back; being late is not being lost."""
        late = 3.0
        played = session(25, poses=Poses((r[0] + late, *r[1:]) for r in walk().rows))
        played.looks = [t + late for t in replay.Plan({}, session()).look_times]
        self.assertTrue(self.checks(session(), played, units=20)["align:path"].ok)

    def test_a_replay_that_stopped_early(self):
        checks = self.checks(session(), session(5, looks=[0.0, 2.0, 4.0]))
        self.assertIs(checks["align:path"].ok, False)
        self.assertIn("over by then", checks["align:path"].detail)
        self.assertIs(self.checks(session(), Timeline(looks=[0.0]))["align:path"].ok, False)

    def test_what_was_used(self):
        used = [{"t": 3, "ref": "0010636F"}, {"t": 5, "ref": "0010636F"}, {"t": 6, "ref": "FF000801"}]
        self.assertTrue(self.checks(session(used=used), session(used=used[:2]))["align:used"].ok)
        self.assertIn("(at 5 s)", self.checks(session(used=used), session(used=used[:1]))["align:used"].detail)

    def test_a_door_that_stayed_shut(self):
        """Coordinates start anew indoors: the wrong place can have the right numbers."""
        checks = self.checks(session(spans=[Span("load", 5.0, 6.0)]), session())
        self.assertIs(checks["align:loads"].ok, False)


class SessionTests(SuiteTest):
    # To the door, through it, on for two seconds; F12; a little more.
    PLAYER = {"LOOK": "0.5:0:0,6:90:-5", "KEYS": "1:w:3,4.5:e,7:w:2,9.5:f12,11:w:1"}

    def record(self, *argv, **env):
        os.environ.update({"FAKE_PLAYER": json.dumps(self.PLAYER), **env})
        code, text = self.nvts("record", "--name", "My walk!", "--save", "Save 1", "--seconds", "20", *argv)
        for name in ("FAKE_PLAYER", *env):
            del os.environ[name]
        recordings = self.path("artifacts/recordings")
        return code, text, os.path.join(recordings, sorted(os.listdir(recordings))[-1])

    def replay(self, folder, *argv, **env):
        os.environ.update(env)
        code, text = self.nvts("replay", folder, *argv)
        for name in env:
            del os.environ[name]
        return code, text

    def test_record_and_replay(self):
        code, text, folder = self.record()
        self.assertEqual(code, 0, text)
        self.assertIn("5 presses, 1 marks (1 with a screenshot), 1 things used, 0 conversations, 1 loading screens", text)
        self.assertLessEqual({"recording.json", "poses.csv", "checkpoint.nvfsave", "nvforever-001.png"}, set(os.listdir(folder)))
        # No test aid: with one the engine would take the session for an unattended run.
        with open(os.path.join(folder, "home/seen.json"), encoding="utf-8") as fh:
            self.assertEqual([k for k in json.load(fh)["env"] if k.startswith("NVF_PLAY_TEST_")], [])

        # A recording is often sent to somebody else.
        moved = shutil.move(folder, self.path("inbox"))
        code, text = self.replay(moved)
        self.assertEqual(code, 0, text)
        self.assertIn("align:mark#1: pass", text)
        self.assertIn("RMSE 0.0000", text)
        self.assertNotIn("lost the way", text)

    def test_the_second_try(self):
        folder = self.record()[2]
        for env in ({"FAKE_MISS": "1"}, {"FAKE_LOAD": "4"}, {"FAKE_MISS": "1", "FAKE_HELD": "2.5"}):
            code, text = self.replay(folder, **env)
            self.assertEqual(code, 0, f"{env}: {text}")
            self.assertIn("lost the way", text)
            self.assertIn("put back", text)

    def test_a_replay_that_stays_lost_fails(self):
        folder = self.record()[2]
        code, text = self.replay(folder, FAKE_SPEED="1000")
        self.assertEqual(code, 1)
        self.assertIn("align:path: FAIL", text)
        self.assertEqual(self.replay(folder, "--max-align-pos", "9000", FAKE_SPEED="1000")[0], 0)

    def test_errors_are_compared(self):
        error = "2026-01-01T00:00:03Z ERROR x: record 0x{} is broken"
        folder = self.record(FAKE_LOG=error.format("12AB"))[2]
        self.assertIn("error again: x: record # is broken", self.replay(folder, FAKE_LOG=error.format("34CD"))[1])
        self.assertIn("error gone: x: record # is broken", self.replay(folder)[1])

    def test_a_kept_recording_is_a_case(self):
        folder = self.record("--notes", "The walk that crashed")[2]
        code, text = self.nvts("keep", folder, "--check", "no_errors", "--check", "shot:mark.png")
        self.assertEqual(code, 0, text)
        shutil.rmtree(folder)
        self.assertIn("The walk that crashed", self.nvts("list")[1])
        code, text = self.nvts("run", "--case", "my-walk")
        self.assertEqual(code, 0, text)
        os.environ["FAKE_SPEED"] = "1000"
        code, text = self.nvts("run")
        self.assertEqual((code, "align:path" in text), (1, True), text)
        self.assertEqual(self.nvts("keep", self.path("cases/recordings/my-walk"))[0], 2)  # the id is taken

    def test_a_crash_is_worth_keeping(self):
        code, text, folder = self.record(FAKE_EXIT="1")
        self.assertEqual(code, 0, text)
        self.assertIn("did not end with an error this time", self.replay(folder)[1])

    def test_a_session_without_a_log_is_not(self):
        code, text, folder = self.record(FAKE_NO_LOG="1")
        self.assertEqual(code, 1)
        self.assertIn("did not start", text)
        self.assertEqual(self.replay(folder)[0], 2)

    def test_a_mark_key_the_engine_cannot_bind(self):
        self.make_config(mark_key="Esc")
        code, text = self.nvts("record", "--name", "x", "--save", "Save 1")
        self.assertEqual((code, "'Esc'" in text), (2, True))

    def test_not_a_recording(self):
        for content in ("{", "[]", '{"schema": "other"}', '{"schema": "nvts.recording/1"}', '{"schema": "nvts.recording/2"}'):
            self.write("rec/recording.json", content)
            self.assertEqual(self.nvts("replay", self.path("rec"))[0], 2, content)
        self.write("rec/recording.json", '{"schema": "nvts.recording/1"}')
        self.assertIn("record it again", self.nvts("replay", self.path("rec"))[1])


if __name__ == "__main__":
    unittest.main()
