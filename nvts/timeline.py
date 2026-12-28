"""What happened in one run of the engine, read from its log onto one clock.

The recorder code mod (assets/nvf-recorder) writes ``[REC]`` lines and the
engine its own; both carry the log's time stamps, so real time orders them all.
Times here are seconds since the first loading screen came down, which is when
the engine starts its test aids and ``--run-seconds``.

Some stretches of a session last as long as they last: a loading screen, a
conversation. They are ``Span``s, and a replay is planned around them. The time
in the pause menu is not part of the play: ``Timeline.play`` leaves it out.
"""
from __future__ import annotations

import csv
import datetime
import json
import os
import re
from bisect import bisect_right
from dataclasses import asdict, dataclass, field


class RecordingError(ValueError):
    """A recording that cannot be used; printed without a traceback."""


# Log prefix: 2026-12-23T00:29:42.803920Z  INFO target: message
LOG_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?)Z\s")
REC_RE = re.compile(r"\[REC\] (\w+) (.*)$")
BIND_RE = re.compile(r"(\S+) -> (.+?) (ok|FAILED|ERROR)(?:\s|$)")
FIELD_RE = re.compile(r"(\w+)=(\S+)")
READY = "[REC] recorder ready"
LOAD_UP, LOAD_DOWN = "loading screen up:", "loading screen down after"
HOLD_RE = re.compile(r"menu pause: the picture stands still \((.+)\)")
HOLD_OVER = "menu pause: the picture runs again"
# The picture held by the player, and by a seamless door. A loading screen has its
# own lines, and a menu that holds the picture (--menu-pause original) is a menu.
HELD_BY_PLAYER = {"the pause menu", "photo mode", "the free camera"}
HELD_BY_DOOR = "a seamless door's black"
SCREENSHOT_RE = re.compile(r"INFO nvforever: screenshot: .*?([^\\/]+\.\w+)\s*$")
AID_LOOK = "test aid: look heading "
AIDS_LATE_RE = re.compile(r"test aids: clock starts when .* come (\d+\.\d+) s later than asked")
TALK_TO_RE = re.compile(r'activated by 0x00000014: \{"result":"talk","actor":"0x([0-9A-Fa-f]{8})"')
TALK_START_RE = re.compile(r"dialogue: conversation with (.+) started \(")
TALK_SAYS_RE = re.compile(r"dialogue: .+? says \[.*?\((\d+(?:\.\d+)?) s\): ")
TALK_CHOICE_RE = re.compile(r"dialogue: choice (\d+) made: ")
TALK_END_RE = re.compile(r"dialogue: conversation with .+ ended \((.+?), \d+ lines?\)")
# What the player did in the inventory, a container or a shop: "menu: Take(3): ...".
MENU_DONE_RE = re.compile(r" menu: ([A-Z]\w*(?:\([^)]*\))?: .+)$")

# A pose stands until the next one; the recorder repeats it every second.
POSE_LASTS = 1.5
# The mark key and the screenshot key are often one key, or pressed together.
SAME_MARK = 0.5


@dataclass
class Span:
    """A stretch of ``kind`` pause, load, door, talk or menu."""

    kind: str
    start: float
    end: float | None = None  # None: still going when the run ended
    who: str = ""  # menu: its name; talk: the reference the player spoke to, "" when a script began it
    steps: list[str] = field(default_factory=list)  # talk: the choices made
    said: float = 0.0  # talk: how long its lines are


class Poses:
    """Where the player stood and looked: rows of (t, x, y, z, heading, pitch), angles in degrees."""

    FIELDS = ("t", "x", "y", "z", "heading", "pitch")

    def __init__(self, rows=()):
        self.rows = sorted(rows)
        self.times = [r[0] for r in self.rows]

    def __bool__(self) -> bool:
        return bool(self.rows)

    @property
    def end(self) -> float:
        return self.times[-1] if self.times else 0.0

    def at(self, t: float) -> tuple | None:
        """The row that stands at ``t``; None before the first and after the last."""
        i = bisect_right(self.times, t + 1e-6) - 1
        return self.rows[i] if i >= 0 and t - self.times[i] <= POSE_LASTS else None

    def between(self, start: float, end: float) -> list[tuple]:
        return self.rows[bisect_right(self.times, start) : bisect_right(self.times, end)]

    def write(self, path: str) -> None:
        with open(path, "w", encoding="utf-8", newline="") as fh:
            out = csv.writer(fh)
            out.writerow(self.FIELDS)
            out.writerows(self.rows)

    @classmethod
    def read(cls, path: str) -> "Poses":
        try:
            with open(path, "r", encoding="utf-8", newline="") as fh:
                return cls([tuple(float(r[k]) for k in cls.FIELDS) for r in csv.DictReader(fh)])
        except OSError as exc:
            raise RecordingError(f"{path}: {exc.strerror or exc}") from exc
        except (KeyError, TypeError, ValueError) as exc:
            raise RecordingError(f"{path}: not a list of poses: {exc!r}") from exc


@dataclass
class Timeline:
    ready: bool = False
    binds: dict[str, dict] = field(default_factory=dict)
    keys: list[dict] = field(default_factory=list)  # {"t", "name", "pressed"}
    axes: list[dict] = field(default_factory=list)  # {"t", "move": [right, forward]}
    marks: list[dict] = field(default_factory=list)  # {"t", "shot": file name or None}
    used: list[dict] = field(default_factory=list)  # {"t", "ref"}: what the player activated
    spans: list[Span] = field(default_factory=list)
    answers: list[dict] = field(default_factory=list)  # {"t", "button"}: message boxes; None closes
    in_menus: list[dict] = field(default_factory=list)  # {"t", "what"}: done in a menu
    looks: list[float] = field(default_factory=list)  # when each NVF_PLAY_TEST_LOOK entry came
    aids_late: float = 0.0  # how long the engine held the test aids back at the start
    end: float = 0.0
    poses: Poses = field(default_factory=Poses)

    def of(self, *kinds: str) -> list[Span]:
        return [s for s in self.spans if s.kind in kinds]

    def until(self, span: Span) -> float:
        return self.end if span.end is None else span.end

    def held_up(self) -> list[tuple[float, float]]:
        """The stretches in which nothing the player presses reaches the game."""
        return sorted((s.start, self.until(s)) for s in self.of("pause", "load", "door", "talk"))

    def free(self, t: float) -> bool:
        return not any(start <= t < end for start, end in self.held_up())

    def play(self, t: float) -> float:
        """``t`` without the time spent in the pause menu before it."""
        return t - sum(max(0.0, min(t, self.until(s)) - s.start) for s in self.of("pause"))

    def to_dict(self) -> dict:
        out = {k: v for k, v in vars(self).items() if k not in ("poses", "looks", "aids_late", "binds", "ready")}
        return {**out, "spans": [asdict(s) for s in self.spans]}

    @classmethod
    def from_dict(cls, data: dict, poses: Poses) -> "Timeline":
        try:
            return cls(**{**data, "spans": [Span(**s) for s in data["spans"]], "poses": poses, "ready": True})
        except (KeyError, TypeError) as exc:
            raise RecordingError(f"the recording's timeline is damaged: {exc!r}") from exc


def _stamp(line: str) -> datetime.datetime | None:
    m = LOG_TS_RE.match(line)
    try:
        return datetime.datetime.fromisoformat(m.group(1)) if m else None
    except ValueError:
        return None


def _numbers(text: str) -> list[float]:
    return [float(v) for v in text.split(",")]


class _Reader:
    """One pass over the log, holding what is still open."""

    def __init__(self) -> None:
        self.out = Timeline()
        self.open: dict[tuple[str, str], Span] = {}
        self.poses: list[tuple] = []
        self.talk_to = (-1e9, "")

    def begin(self, kind: str, t: float, who: str = "", key: str = "") -> None:
        if (kind, key) not in self.open:
            span = self.open[kind, key] = Span(kind, t, who=who)
            self.out.spans.append(span)

    def finish(self, kind: str, t: float, key: str = "") -> Span | None:
        span = self.open.pop((kind, key), None)
        if span:
            span.end = t
        return span

    def mark(self, t: float, shot: str | None = None) -> None:
        last = self.out.marks[-1] if self.out.marks else None
        if last and t - last["t"] < SAME_MARK:
            last["shot"] = last["shot"] or shot
        else:
            self.out.marks.append({"t": t, "shot": shot})

    def recorder(self, t: float, kind: str, rest: str) -> None:
        got = dict(FIELD_RE.findall(rest))
        if kind == "pose":
            self.poses.append((t, *_numbers(got["pos"]), float(got["heading"]), float(got["pitch"])))
        elif kind == "key":
            self.out.keys.append({"t": t, "name": got["name"], "pressed": got["pressed"] == "true"})
        elif kind == "axis":
            self.out.axes.append({"t": t, "move": _numbers(got["move"])})
        elif kind == "activate":
            self.out.used.append({"t": t, "ref": got["ref"]})
        elif kind == "MARK":
            self.mark(t)
        elif kind == "menu":
            word, name = rest.split()[-2:]
            if word == "open":
                self.begin("menu", t, who=name, key=name)
            else:
                self.finish("menu", t, key=name)

    def engine(self, t: float, line: str) -> None:
        if LOAD_UP in line:
            self.begin("load", t)
        elif LOAD_DOWN in line:
            self.finish("load", t)
        elif AID_LOOK in line:
            self.out.looks.append(t)
        elif m := HOLD_RE.search(line):
            if m.group(1) in HELD_BY_PLAYER:
                self.begin("pause", t)
            elif m.group(1) == HELD_BY_DOOR:
                self.begin("door", t)
        elif HOLD_OVER in line:
            self.finish("pause", t)
            self.finish("door", t)
        elif m := SCREENSHOT_RE.search(line):
            self.mark(t, m.group(1))
        elif m := TALK_TO_RE.search(line):
            self.talk_to = (t, m.group(1).upper())
        elif TALK_START_RE.search(line):
            self.begin("talk", t, who=self.talk_to[1] if t - self.talk_to[0] < SAME_MARK else "")
        elif m := MENU_DONE_RE.search(line):
            self.out.in_menus.append({"t": t, "what": m.group(1)[:160]})
        elif talk := self.open.get(("talk", "")):
            if m := TALK_SAYS_RE.search(line):
                talk.said = round(talk.said + float(m.group(1)), 2)
            elif m := TALK_CHOICE_RE.search(line):
                talk.steps.append(m.group(1))
            elif m := TALK_END_RE.search(line):
                self.finish("talk", t)
                if m.group(1) != "goodbye":
                    talk.steps.append("leave")


def parse(log: str, script_trace: str = "") -> Timeline:
    """The timeline of one engine log, and of its NVF_PLAY_SCRIPT_TRACE when there is one."""
    reader = _Reader()
    out = reader.out
    down = None
    t = 0.0
    for line in log.splitlines():
        ts = _stamp(line)
        if ts is None:
            continue
        m = REC_RE.search(line)
        if READY in line:
            out.ready = True
        elif m and m.group(1) == "bind":
            if b := BIND_RE.match(m.group(2)):
                out.binds[b.group(1)] = {"bind": b.group(2), "result": b.group(3)}
        elif late := AIDS_LATE_RE.search(line):
            out.aids_late = float(late.group(1))
        elif down is None:
            if LOAD_DOWN in line:
                down = ts
        else:
            t = round((ts - down).total_seconds(), 3)
            if not m:
                reader.engine(t, line)
                continue
            try:
                reader.recorder(t, *m.groups())
            except (KeyError, ValueError, TypeError):
                continue  # a line cut short by a crash
    out.poses = Poses(p for p in reader.poses if len(p) == 6)
    out.end = t
    # The player quits through the pause menu: the play ended where that was opened.
    if quitting := reader.open.get(("pause", "")):
        out.end = quitting.start
    out.answers = _answers(script_trace, out)
    return out


def _answers(script_trace: str, timeline: Timeline) -> list[dict]:
    """What the player answered to message boxes, from the script trace.

    The trace counts from when the scripts started, a constant distance from the
    log's clock. The boxes' closing times are in both, and show how far.
    """
    given = []
    for line in script_trace.splitlines():
        if '"menu_answer"' in line:
            try:
                entry = json.loads(line)
                given.append((float(entry["t"]), entry["button"]))
            except (KeyError, TypeError, ValueError):
                continue
    closed = [s.end for s in timeline.of("menu") if s.end is not None]
    if not given or not closed:
        return []

    def near(t: float) -> float:
        return min(abs(t - c) for c in closed)

    shifts = [c - g for c in closed for g, _button in given[:3]]
    shift = max(shifts, key=lambda s: sum(near(g + s) < 0.1 for g, _button in given))
    return [{"t": round(g + shift, 3), "button": b} for g, b in given if near(g + shift) < 0.1]


def read_text(path: str | None) -> str:
    if path and os.path.isfile(path):
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    return ""
