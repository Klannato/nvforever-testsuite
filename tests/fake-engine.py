#!/usr/bin/env python3
"""A stand-in for the NVForever engine, for the suite's self-tests.

It understands the parts of the real command line and of the test aids that the
harness uses, writes a run log into ``$NVFOREVER_HOME/logs`` and exits. What
goes wrong is chosen with FAKE_* variables:

FAKE_EXIT=N              exit code
FAKE_LOG=text            extra log lines
FAKE_NO_LOG=1            leave no log
FAKE_SLEEP=seconds       hang before the run ends
FAKE_ONCE=path           fail as long as this file does not exist, and make it
FAKE_NEEDS=a.esp+b.esp   log an error when the view has all of these files
FAKE_CLASH=c.esp         log another error when the view lacks this file
FAKE_BLANK=1             take screenshots of one colour

With the recorder code mod switched on somebody plays, see ``Player``:

FAKE_PLAYER={"KEYS": .., "LOOK": ..}   what they do, written as NVF_PLAY_TEST_* aids
FAKE_LOAD=seconds        how long the door's loading screen takes (1)
FAKE_SPEED=units         how far W walks in a second (100)
FAKE_MISS=1              E does not hit the door
FAKE_HELD=seconds        the scripts start late and hold the test aids back
"""
import datetime
import json
import os
import struct
import sys
import time
import zlib

START = datetime.datetime(2026, 1, 1)
DOOR = "0010636F"


def png(path, blank):
    side = 32
    rows = b"".join(
        b"\0" + b"".join(bytes((0, 0, 0) if blank else (x * 8, y * 8, x * y % 256)) for x in range(side))
        for y in range(side)
    )
    out = b"\x89PNG\r\n\x1a\n"
    for tag, body in (
        (b"IHDR", struct.pack(">IIBBBBB", side, side, 8, 2, 0, 0, 0)), (b"IDAT", zlib.compress(rows)), (b"IEND", b""),
    ):
        out += struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body))
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(out)


class Player:
    """W walks north. A door stands at y = 300: E goes through it, behind a loading screen, to x = 5000."""

    STEP = 0.05

    def __init__(self, env, home, say):
        self.env, self.home, self.say = env, home, say
        self.x = self.y = 0.0
        self.look = "0:0"
        self.held = set()
        self.loading = None  # until when
        self.shots = 0

    def todo(self, held):
        """(seconds, what, value) of everything to come, in order."""
        plan, out = json.loads(self.env.get("FAKE_PLAYER", "{}")), []
        for aid in ("KEYS", "LOOK", "GOTO", "SCRIPT"):
            text = self.env.get("NVF_PLAY_TEST_" + aid) or plan.get(aid, "")
            for entry in filter(None, text.split(",")):
                t, _, rest = entry.partition(":")
                t = float(t) + (0 if aid == "GOTO" else held)
                if aid != "KEYS":
                    out.append((t, aid, rest))
                    continue
                key, _, hold = rest.partition(":")
                out += [(t, "down", key), (t + max(float(hold or 0), self.STEP), "up", key)]
        return sorted(out, key=lambda e: e[0])

    def door(self, t):
        self.say(t, f"[REC] activate t={t:.3f} ref={DOOR}")
        self.say(t, "loading screen up: a picture for interior 00106185")
        self.loading = t + float(self.env.get("FAKE_LOAD", 1))
        self.x, self.y = 5000.0, 0.0
        self.held.clear()

    def do(self, t, what, value):
        if what == "LOOK":
            self.look = value
            self.say(t, "test aid: look heading {} pitch {}".format(*value.split(":")))
        elif what == "GOTO":
            self.x, self.y = map(float, value.split(":")[:2])
        elif what == "SCRIPT" and value == f"activate:0x{DOOR}":
            self.door(t)
        elif what == "down" and self.loading is None:
            self.held.add(value)
            self.say(t, f"[REC] key t={t:.3f} name=rec.{value} pressed=true")
            if value == "e" and self.x == 0 and abs(self.y - 300) < 100 and not self.env.get("FAKE_MISS"):
                self.door(t)
            elif value == "f12":
                self.shots += 1
                path = os.path.join(self.home, "screenshots", f"nvforever-{self.shots:03}.png")
                png(path, False)
                self.say(t, f"screenshot: {path}")
        elif what == "up" and value in self.held:
            self.held.remove(value)
            self.say(t, f"[REC] key t={t:.3f} name=rec.{value} pressed=false")

    def play(self, seconds):
        """Returns when it was over."""
        late = float(self.env.get("FAKE_HELD", 0))
        if late:
            self.say(0, f"test aids: clock starts when the scripts first run, at {late + 6.5} s: the world aids' "
                        f"steps come {late:.1f} s later than asked (a start after 6.5 s), as far apart as asked")
        todo, last, since = self.todo(late), None, 0
        steps = round((seconds + late) / self.STEP)
        for i in range(steps):
            t = i * self.STEP
            if self.loading is not None and t >= self.loading:
                self.loading = None
                self.say(t, "loading screen down after 1.0 s (cells ready)")
            while todo and todo[0][0] <= t + 1e-6:
                self.do(t, *todo.pop(0)[1:])
            if self.loading is not None:
                continue
            if "w" in self.held:
                self.y += float(self.env.get("FAKE_SPEED", 100)) * self.STEP
            pose = "pos={:.1f},{:.1f},0.0 heading={} pitch={}".format(self.x, self.y, *self.look.split(":"))
            if pose != last or t - since >= 1:
                last, since = pose, t
                self.say(t, f"[REC] pose t={t:.3f} {pose}")
        return steps * self.STEP


def main(argv):
    if "--version" in argv:
        print("nvforever 0.0.0-fake")
        return 0
    env = os.environ
    home = env["NVFOREVER_HOME"]
    lines = []

    def log(level, text, at=0.0):
        stamp = (START + datetime.timedelta(seconds=at)).isoformat(timespec="microseconds")
        lines.append(f"{stamp}Z {level:>5} nvforever: {text}")

    log("INFO", "fake engine started")
    shaders = os.path.join(home, "cache", "pipelines")
    seen = {"argv": argv, "env": {k: v for k, v in env.items() if k.startswith("NVF")},
            "shaders": sorted(os.listdir(shaders)) if os.path.isdir(shaders) else []}
    with open(os.path.join(home, "seen.json"), "w", encoding="utf-8") as fh:
        json.dump(seen, fh)
    time.sleep(float(env.get("FAKE_SLEEP", 0)))
    code = int(env.get("FAKE_EXIT", 0))

    mods = os.path.join(argv[argv.index("--mo2") + 1], "mods", argv[argv.index("--profile") + 1]) if "--mo2" in argv else ""
    have = set(os.listdir(mods)) if mods else set()
    needs = env.get("FAKE_NEEDS")
    if needs and set(needs.split("+")) <= have:
        log("ERROR", f"record 0x{len(have):08X} is broken")
    clash = env.get("FAKE_CLASH")
    if clash and clash not in have:
        log("ERROR", "a master file is missing")
    once = env.get("FAKE_ONCE")
    if once and not os.path.exists(once):
        open(once, "w").close()
        log("ERROR", "a hiccup")

    for i, arg in enumerate(argv):
        if arg == "--screenshot":
            png(argv[i + 1], False)
    for entry in filter(None, env.get("NVF_PLAY_TEST_SHOTS", "").split(",")):
        png(entry.partition(":")[2], bool(env.get("FAKE_BLANK")))
    end = 9
    with open(os.path.join(home, "codemods.ini"), encoding="utf-8") as fh:
        if "nvf-recorder=1" in fh.read() and "--play" in argv:
            log("INFO", "[REC] bind rec.e -> KeyE ok", 1)
            log("INFO", "[REC] recorder ready", 1)
            log("INFO", "loading screen down after 5.0 s (the start)", 5)
            player = Player(env, home, lambda t, text: log("INFO", text, 5 + t))
            end = 5 + player.play(float(argv[argv.index("--run-seconds") + 1]))
    lines += filter(None, env.get("FAKE_LOG", "").split("\n"))
    log("INFO", "scripts: 10 frames, unhandled calls 2, stubbed 1", end)
    log("INFO", "run finished after 1.0s (60.0 per second)", end)
    if code == 0:
        log("INFO", "the game exited normally", end)
    if not env.get("FAKE_NO_LOG"):
        os.makedirs(os.path.join(home, "logs"), exist_ok=True)
        with open(os.path.join(home, "logs", "nvforever-fake.log"), "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    print("fake engine: done")
    return code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
