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
FAKE_MOTION_TRACE=path   copy this file as the motion trace
FAKE_BLANK=1             take screenshots of one colour
"""
import json
import os
import shutil
import struct
import sys
import time
import zlib

STAMP = "2026-01-01T00:00:{:09.6f}Z"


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


def main(argv):
    if "--version" in argv:
        print("nvforever 0.0.0-fake")
        return 0
    env = os.environ
    home = env["NVFOREVER_HOME"]
    lines = []

    def log(level, text, at=0.0):
        lines.append(f"{STAMP.format(at)} {level:>5} nvforever: {text}")

    log("INFO", "fake engine started")
    with open(os.path.join(home, "seen.json"), "w", encoding="utf-8") as fh:
        json.dump({"argv": argv, "env": {k: v for k, v in env.items() if k.startswith("NVF")}}, fh)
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
    trace, wanted = env.get("FAKE_MOTION_TRACE"), env.get("NVF_PLAY_TEST_MOTION_TRACE")
    if trace and wanted:
        shutil.copyfile(trace, wanted)
    with open(os.path.join(home, "codemods.ini"), encoding="utf-8") as fh:
        if "nvf-recorder=1" in fh.read():
            for at, text in (
                (1, "bind rec.mark -> F10 ok"), (1, "recorder probe initialized"), (2, "axis t=1.000 move=0.00,1.00 look=0.000,0.000"),
                (3, "key t=2.000 name=rec.e pressed=true"), (3.5, "key t=2.500 name=rec.e pressed=false"), (5, "MARK t=4.000 index=1"),
            ):
                log("INFO", "[REC] " + text, at)
    lines += filter(None, env.get("FAKE_LOG", "").split("\n"))
    log("INFO", "scripts: 10 frames, unhandled calls 2, stubbed 1", 9)
    log("INFO", "run finished after 1.0s (60.0 per second)", 9)
    if code == 0:
        log("INFO", "the game exited normally", 9)
    if not env.get("FAKE_NO_LOG"):
        os.makedirs(os.path.join(home, "logs"), exist_ok=True)
        with open(os.path.join(home, "logs", "nvforever-fake.log"), "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    print("fake engine: done")
    return code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
