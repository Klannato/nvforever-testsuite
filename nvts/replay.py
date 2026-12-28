"""Play a recording again, unattended, and say how close it came.

``Plan`` turns a recording's timeline into the engine's test aids: where to
look, what to press, which conversations to hold. Real time cannot simply be
copied: a loading screen or a conversation takes as long as it takes. Each is a
``Stop`` with room to spare, and everything after it moves along.

The replay runs with the recorder too, so both sessions are described in the
same way. ``compare`` checks that the player stood and looked where they did in
the recording, and used the same things. A replay that got lost fails, whatever
else it shows.
"""
from __future__ import annotations

import json
import math
import os
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass

from . import cases as cases_mod
from . import image, timeline
from .checks import profile_hash_of
from .config import Config
from .engine import MAX_ENV_CHARS, CheckResult, RunResult, run_case
from .record import error_kinds, load_recording
from .timeline import Poses, RecordingError, Span, Timeline

# How far the replay may be from the recording: 150 game units are two metres.
MAX_ANGLE = 2.0
MAX_UNITS = 150.0
# The replay is compared this often, with the closest moment within SLACK_S.
POINT_EVERY_S = 2.0
SLACK_S = 0.15
NEAR_STOP_S = 3.0

# Seconds of play after the last mark: what the moment led to.
AFTER_MARK_S = 3.0
# Room that a stop gets beyond what it took: the replay's disk may be slower.
SPARE_S = {"load": 1.0, "door": 0.3, "talk": 1.0}
CHOICE_S = 0.5  # the TALK aid thinks for a quarter of a second

LOOK_STEP_S = 0.05
LOOK_EPS = 0.1  # degrees
# A look entry at least this often: the log says when each one came, which is how the
# replay's clock is read afterwards.
LOOK_BEAT_S = 2.0
MAX_AID_CHARS = MAX_ENV_CHARS - 1000

# Never pressed again: F10 opens the nearest container in a run with key aids.
NOT_REPLAYED = {"f10", "f12"}
MOVEMENT = ("Forward", "Back", "Slide Left", "Slide Right", "Sprint", "Run")
KEY_NAMES = {
    "left shift": "shift", "left ctrl": "ctrl", "left alt": "alt", "left mouse": "mouse-left",
    "right mouse": "mouse-right", "middle mouse": "mouse-middle", "page up": "pageup", "page down": "pagedown",
}
# The Pip-Boy's pages are menus of their own; these keys turn to them.
PIPBOY_PAGE = {"StatsMenu": "f1", "InventoryMenu": "f2", "MapMenu": "f3"}
MESSAGE, DIALOG = "MessageMenu", "DialogMenu"
# These close when what they are about is over.
CLOSE_THEMSELVES = {DIALOG, MESSAGE, "LoadingMenu"}


def key_of(action: str) -> str | None:
    """The NVF_PLAY_TEST_KEYS name of a recorded action."""
    name = action.removeprefix("rec.")
    if name in ("mark", "stop"):
        return None
    return name.replace("pad-Dpad", "pad-D-Pad ")


def _key_named(setting: str) -> str:
    name = setting.partition(",")[0].strip().lower()
    return KEY_NAMES.get(name, name)


def _turn(a: float, b: float) -> float:
    """The angle between two headings, in degrees."""
    return abs((a - b + 180.0) % 360.0 - 180.0)


@dataclass
class Stop:
    """A stretch both sessions wait out: its recorded bounds in play time, and its length in the replay."""

    start: float
    end: float
    length: float


class Plan:
    """What to press, and when. ``lost`` is a replay that lost its way: the next one waits
    as long as that one had to, and is put back where the player stood."""

    def __init__(self, rec: dict, tl: Timeline, lost: Timeline | None = None):
        self.tl = tl
        self.controls = {s: dict(v) for s, v in (rec.get("controls") or {}).items()}
        self.skip = NOT_REPLAYED | {k.lower().removeprefix("key") for k in rec.get("mark_keys") or []}
        self.until = self._until(rec)
        self.marks = [m for m in tl.marks if m["t"] <= self.until]
        self.stops = self._stops(_took(lost) if lost else {})
        self.chosen = any(a["button"] for a in tl.answers if a["t"] <= self.until)
        self.warnings: list[str] = []
        self.look_times: list[float] = []

        presses = self._presses()
        uses = self._uses(presses) if lost else []
        pads = sum(key.startswith("pad-") for _a, _b, key in presses)
        if pads > len(presses) / 2:
            self.controls.setdefault("Controls", {})["Input Device"] = "Controller"
        self.controller = self.controls.get("Controls", {}).get("Input Device") == "Controller"

        script, closing = self._menus()
        self.entries = {
            "NVF_PLAY_TEST_KEYS": self._keys(presses, closing),
            "NVF_PLAY_TEST_MOVE": self._moves(presses),
            "NVF_PLAY_TEST_TALK": self._talks(),
            "NVF_PLAY_TEST_SCRIPT": script + uses,
            "NVF_PLAY_TEST_LOOK": self._looks(),
            # GOTO counts from the start of the run even when the other aids are held back.
            "NVF_PLAY_TEST_GOTO": [(t + lost.aids_late, place) for t, place in self._places()] if lost else [],
        }

    # --- time ----------------------------------------------------------------

    def _until(self, rec: dict) -> float:
        """Where the replay ends, in recorded time: soon after the last mark."""
        if rec.get("crashed"):
            return self.tl.end
        ends = [m["t"] + AFTER_MARK_S for m in self.tl.marks]
        ends += [k["t"] for k in self.tl.keys if k["name"] == "rec.stop" and k["pressed"]]
        return min(self.tl.end, max(ends, default=self.tl.end))

    def _stops(self, measured: dict[tuple[str, int], float]) -> list[Stop]:
        out: list[Stop] = []
        count: Counter[str] = Counter()
        for span in sorted(self.tl.of("load", "door", "talk"), key=lambda s: s.start):
            nth = (span.kind, count[span.kind])
            count[span.kind] += 1
            if span.start >= self.until:
                continue
            start, end = self.tl.play(span.start), self.tl.play(self.tl.until(span))
            took = max(end - start, measured.get(nth, 0.0))
            if span.kind == "talk":
                took = max(took, span.said + CHOICE_S * (len(span.steps) + 1))
            more = took + SPARE_S[span.kind] - (end - start)
            if out and start <= out[-1].end:  # a door in a conversation, a load after a door
                last = out[-1]
                last.length += max(0.0, end - last.end) + more
                last.end = max(last.end, end)
            else:
                out.append(Stop(start, end, end - start + more))
        return out

    def at(self, t: float) -> float:
        """When recorded time ``t`` comes in the replay, on the test aids' clock."""
        t = self.tl.play(t)
        later = 0.0
        for stop in self.stops:
            if t < stop.end:
                return later + min(t, stop.start + stop.length)
            later += stop.length - (stop.end - stop.start)
        return t + later

    @property
    def seconds(self) -> int:
        """How long the replay runs. The aids' clock falls behind in a loading screen's long frames."""
        return math.ceil(self.at(self.until)) + 4 + 3 * len(self.tl.of("load"))

    # --- the test aids ---------------------------------------------------------

    def _presses(self) -> list[tuple[float, float, str]]:
        """(down, up, key) in recorded time, for the keys to press again."""
        movement = {_key_named(self.controls.get("Controls", {}).get(m, "")) for m in MOVEMENT} | set("wasd") | {"shift"}
        over = [self.tl.until(s) for s in self.tl.spans]
        menus: list[tuple[float, float]] = []
        for start, end in sorted((s.start, self.tl.until(s)) for s in self.tl.of("menu")):
            if menus and start - menus[-1][1] < 0.1:  # the Pip-Boy's next page
                start, end = menus[-1][0], max(end, menus.pop()[1])
            menus.append((start, end))
        found: list[tuple[float, float, str]] = []
        down: dict[str, float] = {}
        for event in [*self.tl.keys, *({"t": self.until, "name": n, "pressed": False} for n in
                                       {k["name"] for k in self.tl.keys})]:
            key, t = key_of(event["name"]), min(event["t"], self.until)
            if not key or key in self.skip:
                continue
            if event["pressed"]:
                # The recorder sees a key go up when a menu opens and down when it closes.
                held = next((p for p in reversed(found) if p[2] == key), None) if key in movement else None
                if held and any(abs(held[1] - a) < 0.08 and abs(t - b) < 0.08 for a, b in menus):
                    found.remove(held)
                    t = held[0]
                down.setdefault(key, t)
            elif key in down and (start := down.pop(key)) < self.until:
                found.append((start, t, key))
        # E starts a conversation; the TALK aid does that instead, and goes on to answer.
        for talk in self.tl.of("talk"):
            started = [p for p in found if talk.who and p[2] not in movement and -0.6 <= p[0] - talk.start <= 0.05]
            if started:
                found.remove(max(started))
        out = []
        for start, end, key in found:
            # The key that closed a menu is seen going down when the game goes on.
            if key not in movement and end - start < 0.5 and any(-0.05 <= start - t <= 0.1 for t in over):
                continue
            # A key held through a loading screen is let go before it; walking goes on after it.
            out += [(s, e, key) for s, e in self._outside(start, end) if s == start or key in movement]
        return sorted(out)

    def _outside(self, start: float, end: float) -> list[tuple[float, float]]:
        """The parts of a stretch of recorded time in which the player could act."""
        out = []
        for held, freed in self.tl.held_up():
            if held >= end:
                break
            if start <= held:  # the key that opened a door has the door's own time stamp
                out.append((start, held))
            start = max(start, freed)
        return out + ([(start, end)] if start < end or not out and start == end else [])

    def _menus(self) -> tuple[list[tuple[float, str]], list[tuple[float, str]]]:
        """(answers to message boxes, keys that close the other menus)."""
        script, closing = [], []
        menus = sorted((s for s in self.tl.of("menu") if s.start < self.until), key=lambda s: s.start)
        for menu in menus:
            if menu.who not in CLOSE_THEMSELVES:
                done = [d["what"] for d in self.tl.in_menus if menu.start <= d["t"] <= self.tl.until(menu)]
                self.warnings.append(f"{menu.who} at {menu.start:.0f} s: opened and closed, but what was done in it is "
                                     f"not repeated{': ' + '; '.join(done[:5]) if done else ''}")
            if menu.end is None or menu.end > self.until:
                continue
            when = self.at(menu.end)
            answer = next((a for a in self.tl.answers if abs(a["t"] - menu.end) < 0.1), None)
            following = next((m.who for m in menus if m is not menu and 0 <= m.start - menu.end < 0.1), None)
            if answer and self.chosen:
                script.append((when, "close" if answer["button"] is None else f"button:{answer['button']}"))
            elif answer:
                pass  # see aids(): boxes with nothing to choose go away by themselves
            elif menu.who in PIPBOY_PAGE and following in PIPBOY_PAGE:
                closing.append((when, PIPBOY_PAGE[following]))
            elif menu.who not in CLOSE_THEMSELVES:
                closing.append((when, "esc"))
        return script, closing

    def _keys(self, presses, closing) -> list[tuple[float, str]]:
        out = list(closing)
        for start, end, key in presses:
            if self.controller or key not in self._walking(presses):
                hold = self.at(end) - self.at(start)
                out.append((self.at(start), f"{key}:{hold:.2f}" if hold >= 0.03 else key))
        return out

    def _walking(self, presses) -> set[str]:
        """The movement keys, when the MOVE aid stands in for them."""
        keys = {_key_named(self.controls.get("Controls", {}).get(m, d)) for m, d in zip(MOVEMENT[:4], "WSAD")}
        moved = any(max(map(abs, a["move"])) > 0.1 for a in self.tl.axes if a["t"] <= self.until)
        return keys if moved and not any(key in keys for _a, _b, key in presses) else set()

    def _moves(self, presses) -> list[tuple[float, str]]:
        """The stick; or the movement keys, when they are keys the recorder cannot see."""
        if not self.controller and not self._walking(presses):
            return []
        events = [(a["t"], a["move"]) for a in self.tl.axes if a["t"] < self.until]
        for start, end in self.tl.held_up():
            going = [move for t, move in events if t <= start]
            back = [move for t, move in events if t <= end]
            events += [(start, [0.0, 0.0]), (end, back[-1] if back else (going or [[0.0, 0.0]])[-1])]
        out, last, last_t = [], (0.0, 0.0), -1.0
        for t, move in sorted([*events, (self.until, [0.0, 0.0])], key=lambda e: e[0]):
            now = (round(move[1], 1), round(move[0], 1))
            if now == last or (t - last_t < LOOK_STEP_S and now != (0.0, 0.0)):
                continue
            out.append((self.at(t), f"{now[0]:g}:{now[1]:g}"))
            last, last_t = now, t
        return out

    def _talks(self) -> list[tuple[float, str]]:
        out, free_from = [], 0.0
        for talk in sorted(self.tl.of("talk"), key=lambda s: s.start):
            if talk.start >= self.until:
                break
            steps = "=" + "|".join(talk.steps) if talk.steps else ""
            when = self.at(talk.start)
            # Steps for a conversation that a script begins wait for it.
            out.append((when, f"0x{talk.who}{steps}") if talk.who else (max(free_from, when - 10.0), f"*{steps}"))
            free_from = self.at(self.tl.until(talk))
        return out

    def _uses(self, presses: list) -> list[tuple[float, str]]:
        """What the player used, to be used wherever the crosshair is; takes the key presses for it out."""
        spoken_to = {t.who for t in self.tl.of("talk")}
        out = []
        for use in self.tl.used:
            # References made during play have another number next time; the TALK aid does the talking.
            if use["t"] > self.until or use["ref"].startswith("FF") or use["ref"] in spoken_to:
                continue
            for press in [p for p in presses if abs(p[0] - use["t"]) < 0.1 and p[1] - p[0] < 0.5]:
                presses.remove(press)
            out.append((self.at(use["t"]), f"activate:0x{use['ref']}"))
        return out

    def _places(self) -> list[tuple[float, str]]:
        """Where the player came to a stand or used something, to be put there again."""
        found, last, since, moved = [], None, 0.0, True
        for t, *place, _heading, _pitch in self.tl.poses.rows:
            if t > self.until:
                break
            if not self.tl.free(t):
                last, moved = None, True
            elif last is None or math.dist(place, last) > 1.0:
                moved, last, since = moved or last is not None, place, t
            elif moved and t - since > 0.3:
                found.append((since + 0.3, place))
                moved = False
        for use in self.tl.used:
            before = use["t"] - 0.25
            if use["t"] <= self.until and self.tl.free(before) and (pose := self.tl.poses.at(before)):
                found.append((before, pose[1:4]))
        # The feet go on whatever is under the point, so it is a little above them.
        return [(self.at(t), f"{x:.0f}:{y:.0f}:{z + 8:.0f}") for t, (x, y, z) in found]

    def _looks(self) -> list[tuple[float, str]]:
        """The view, as finely as one environment variable holds."""
        step, eps, beat = LOOK_STEP_S, LOOK_EPS, LOOK_BEAT_S
        while True:
            out, times, last = [], [], None
            for t, _x, _y, _z, heading, pitch in self.tl.poses.rows:
                if t > self.until:
                    break
                if not self.tl.free(t):
                    last = None
                    continue
                if last and (t - last[0] < step or (
                    t - last[0] < beat and _turn(heading, last[1]) <= eps and abs(pitch - last[2]) <= eps
                )):
                    continue
                last = (t, heading, pitch)
                times.append(self.at(t))
                out.append((times[-1], f"{heading:.1f}:{pitch:.1f}"))
            if sum(len(text) + 9 for _t, text in out) <= MAX_AID_CHARS or step > 2.0:
                self.look_times = times
                return out
            step, eps, beat = step * 1.4, eps * 1.2, beat * 1.2

    def aids(self) -> dict[str, str]:
        out = {}
        for name, entries in self.entries.items():
            if entries:
                between = ";" if name.endswith("TALK") else ","
                out[name] = between.join(f"{t:.2f}:{text}" for t, text in sorted(entries))
                if len(out[name]) > MAX_ENV_CHARS:
                    raise RecordingError(f"the recording is too long to replay: {name} needs {len(out[name])} "
                                         "characters; mark the moment sooner after the start")
        boxes = [self.tl.until(s) - s.start for s in self.tl.of("menu") if s.who == MESSAGE and s.start < self.until]
        if boxes and self.chosen:
            # Answered when they were; one the recording does not have still goes away.
            out["NVF_PLAY_TEST_SCRIPT_MENUS"] = str(math.ceil(max(boxes)) + 5)
        elif boxes:
            out["NVF_PLAY_TEST_SCRIPT_MENUS"] = f"{sum(boxes) / len(boxes):.2f}"
        return out

    def shots(self) -> list[tuple[float, str]]:
        out = []
        for i, mark in enumerate(self.marks or [{"t": self.until}], start=1):
            when, number = self.at(mark["t"]), "" if i == 1 else f"-{i}"
            out += [(max(0.0, when - 1.0), f"before-mark{number}.png"), (when, f"mark{number}.png"),
                    (when + 2.0, f"after-mark{number}.png")]
        return out


# --- how close it came --------------------------------------------------------


class Clock:
    """The test aids' clock against the log's: the log has a line for every look entry."""

    def __init__(self, planned: list[float], logged: list[float]):
        self.planned, self.logged = planned[: len(logged)], logged[: len(planned)]

    def __call__(self, t: float) -> float:
        i = bisect_right(self.planned, t)
        if not self.planned:
            return t
        if 0 < i < len(self.planned) and self.planned[i] > self.planned[i - 1]:
            a, b = self.planned[i - 1], self.planned[i]
            return self.logged[i - 1] + (t - a) / (b - a) * (self.logged[i] - self.logged[i - 1])
        i = min(max(i - 1, 0), len(self.planned) - 1)
        return self.logged[i] + t - self.planned[i]


def _closest(want: tuple, poses: Poses, t: float, angle: float, units: float) -> tuple[float, float] | None:
    """(units away, degrees turned) of the replay's pose closest to ``want`` around ``t``."""
    near = poses.between(t - SLACK_S, t + SLACK_S)
    if (now := poses.at(t)) is not None:
        near = [now, *near]
    off = [(math.dist(want[1:4], got[1:4]), max(_turn(want[4], got[4]), abs(want[5] - got[5]))) for got in near]
    return min(off, key=lambda o: max(o[0] / units, o[1] / angle), default=None)


def compare(plan: Plan, played: Timeline, angle: float = MAX_ANGLE, units: float = MAX_UNITS) -> dict:
    """Where the replay was against the recording: at the marks, along the way, and what it used."""
    clock = Clock(plan.look_times, played.looks)

    def point(t: float) -> dict | None:
        want = plan.tl.poses.at(t)
        if want is None:
            return None
        off = _closest(want, played.poses, clock(plan.at(t)), angle, units)
        if off is None:
            return {"t": round(t, 1), "ok": False}
        return {"t": round(t, 1), "ok": off[0] <= units and off[1] <= angle,
                "units": round(off[0], 1), "degrees": round(off[1], 2)}

    edges = [t for stretch in plan.tl.held_up() for t in stretch]

    def fair(t: float) -> bool:
        """Not while either is held up: somebody walks up to talk a little sooner or later."""
        near = any(abs(t - edge) < NEAR_STOP_S for edge in edges)
        return plan.tl.free(t) and (played.free(clock(plan.at(t))) or not near)

    ticks = [POINT_EVERY_S * i for i in range(1, int(plan.until / POINT_EVERY_S) + 1)]
    path = [p for t in ticks if fair(t) and (p := point(t))]
    # References made during play get their number from what happened before.
    used = [u for u in plan.tl.used if u["t"] <= plan.until and not u["ref"].startswith("FF")]
    have = Counter(u["ref"] for u in played.used)
    missed = []
    for u in used:
        have[u["ref"]] -= 1
        if have[u["ref"]] < 0:
            missed.append(u)
    doors = [s.start for s in plan.tl.of("load") if s.start < plan.until]
    return {"limits": {"units": units, "degrees": angle}, "path": path,
            "marks": [point(m["t"]) for m in plan.marks], "used": len(used), "not_used": missed,
            # Coordinates start anew indoors, so being in the wrong place can look right.
            "not_loaded": [round(t, 1) for t in doors[len(played.of("load")) :]]}


def _off(p: dict) -> str:
    return f"{p['units']:g} units and {p['degrees']:g} degrees off" if "units" in p else "the replay was over by then"


def alignment_checks(found: dict) -> list[CheckResult]:
    limits = f"limits {found['limits']['units']:g} units, {found['limits']['degrees']:g} degrees"
    out = []
    path = found["path"]
    if not path:
        out.append(CheckResult("align:path", None, "nothing to compare"))
    elif bad := [p for p in path if not p["ok"]]:
        out.append(CheckResult("align:path", False, f"left the recorded path at {bad[0]['t']:g} s: {_off(bad[0])}; "
                                                    f"{len(bad)}/{len(path)} points out ({limits})"))
    else:
        far, turned = max(path, key=lambda p: p["units"]), max(path, key=lambda p: p["degrees"])
        out.append(CheckResult("align:path", True, f"{len(path)} points; at most {far['units']:g} units off (at {far['t']:g} s) "
                                                   f"and {turned['degrees']:g} degrees (at {turned['t']:g} s) ({limits})"))
    for i, mark in enumerate(found["marks"], start=1):
        if mark is None:
            out.append(CheckResult(f"align:mark#{i}", None, "the recording has no pose there"))
        else:
            out.append(CheckResult(f"align:mark#{i}", mark["ok"], f"{_off(mark)} ({limits})"))
    if found["not_loaded"]:
        out.append(CheckResult("align:loads", False, f"{len(found['not_loaded'])} loading screen(s) of the recording did "
                                                     "not come: it went through a door that the replay did not"))
    if found["used"]:
        missed = found["not_used"]
        what = ", ".join(f"{u['ref']} (at {u['t']:.0f} s)" for u in missed[:5])
        out.append(CheckResult("align:used", not missed, f"did not use {what}" if missed else
                               f"used the same {found['used']} thing(s)"))
    return out


# --- running it ----------------------------------------------------------------


def _symptoms(rec: dict, result: RunResult, log: str) -> list[str]:
    """What went wrong in the recording, and whether it did again."""
    out = []
    crashed = bool(result.exit_code) and not result.timed_out
    if rec.get("crashed"):
        out.append("the game ended with an error again" if crashed else "the game did not end with an error this time")
    elif crashed:
        out.append("the game ended with an error, which it did not in the recording")
    before, now = rec.get("errors") or [], error_kinds(log)
    for words, kinds in (("again", [e for e in now if e in before]), ("new", [e for e in now if e not in before]),
                         ("gone", [e for e in before if e not in now])):
        out += [f"error {words}: {e}" for e in kinds[:10]]
    return out


def _case(cfg: Config, case: dict, rec: dict, folder: str, plan: Plan) -> dict:
    """The recording as an ordinary case."""
    start, shots = rec.get("start") or {}, plan.shots()
    out = {k: v for k, v in case.items() if k not in ("recording", "align")}
    out["world"] = case.get("world") or ("view" if rec.get("mods") else "engine")
    out["args"] = ["--play"] + (["--cell", start["cell"]] if start.get("cell") else [])
    if start.get("load"):
        out["load"] = os.path.join(folder, start["load"])
    out["seconds"] = plan.seconds
    out["aids"] = plan.aids()
    out["ini"] = plan.controls
    out["shots"] = [f"{t:.2f}:{name}" for t, name in shots]
    marks = [f"shot:{name}" for _t, name in shots if name.startswith("mark")]
    out["checks"] = case.get("checks") or ["exit_ok", "no_panic", "exited_normally", *marks]
    out["codemods"] = [*case.get("codemods", rec.get("codemods") or []), cfg.recorder_dir]
    return out


def _took(played: Timeline) -> dict[tuple[str, int], float]:
    """How long each stop of a replay took."""
    count: Counter[str] = Counter()
    took = {}
    for span in sorted(played.of("load", "door", "talk"), key=lambda s: s.start):
        took[span.kind, count[span.kind]] = played.until(span) - span.start
        count[span.kind] += 1
    return took


def replay(cfg: Config, case: dict, view_dir: str | None = None, tag: str | None = None, quiet: bool = False,
           codemods: list[str] | None = None) -> RunResult:
    """Run a case with a ``recording``; ``engine.run_case`` hands those over."""
    rec, tl, folder = load_recording(cases_mod.expand(cfg, case["recording"]))
    if not tl.poses:
        raise RecordingError(f"{folder}: nothing was recorded, so there is nothing to replay")
    limits = case.get("align") or {}
    lost: Timeline | None = None
    for attempt in range(2):
        plan = Plan(rec, tl, lost)
        result = run_case(cfg, _case(cfg, case, rec, folder, plan), view_dir=view_dir, quiet=quiet, codemods=codemods,
                          tag=f"{tag}-again" if tag and attempt else tag)
        if result.status in ("skip", "error"):
            return result
        log = timeline.read_text(result.engine_log)
        played = timeline.parse(log)
        found = compare(plan, played, limits.get("degrees", MAX_ANGLE), limits.get("units", MAX_UNITS))
        aligned = alignment_checks(found)
        if attempt or result.exit_code != 0 or all(c.ok is not False for c in aligned):
            break
        # What the player pressed was not enough: random events and the frame rate differ.
        lost = played
        if not quiet:
            print(f"    lost the way ({next(c.detail for c in aligned if c.ok is False)});\n"
                  "    once more, put back where the player stood", flush=True)

    result.checks += aligned
    pictures = []
    for i, mark in enumerate(plan.marks, start=1):
        got = result.shots.get("mark.png" if i == 1 else f"mark-{i}.png")
        if mark["shot"] and got and os.path.isfile(got):
            try:
                pictures.append({"mark": i, "rmse": round(image.rmse(got, os.path.join(folder, mark["shot"])), 4)})
            except (image.ImageError, OSError) as exc:
                pictures.append({"mark": i, "error": str(exc)})
    current = profile_hash_of(cfg) if rec.get("mods") else None
    result.meta["replay"] = {
        "recording": folder,
        "symptoms": _symptoms(rec, result, log),
        "warnings": plan.warnings,
        "steered": lost is not None,
        "pictures": pictures,
        "same_mods": current == rec.get("profile_hash"),
        "entries": {name.removeprefix("NVF_PLAY_TEST_"): len(entries) for name, entries in plan.entries.items()},
    }
    with open(os.path.join(result.run_dir, "replay.json"), "w", encoding="utf-8") as fh:
        json.dump({**result.meta["replay"], "alignment": found}, fh, indent=1)
    result.finish()
    return result
