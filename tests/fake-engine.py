#!/usr/bin/env python3
"""Minimal stand-in for the NVForever engine, used by the suite's self-test.

Understands just enough of the real invocation to exercise the harness:
``--version``, ``--screenshot <path>``, ``--run-seconds``, and the screenshot
and digest aids. Writes an engine log into ``$NVFOREVER_HOME/logs``.
"""
import base64
import os
import shutil
import sys

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def png(path):
    path = os.path.abspath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(PNG)


def main(argv):
    if "--version" in argv:
        print("nvforever fake 0.0.0")
        return 0

    home = os.environ.get("NVFOREVER_HOME", ".")
    logs = os.path.join(home, "logs")
    os.makedirs(logs, exist_ok=True)
    log = os.path.join(logs, "nvforever-fake.log")
    with open(log, "w", encoding="utf-8") as fh:
        fh.write("2026-01-01T00:00:00Z  INFO nvforever: fake engine started\n")

    if os.environ.get("FAKE_FAIL"):
        with open(log, "a", encoding="utf-8") as fh:
            fh.write("2026-01-01T00:00:01Z ERROR nvforever::fake: injected failure\n")
        print("injected failure")
        return 3

    for i, arg in enumerate(argv):
        if arg == "--screenshot" and i + 1 < len(argv):
            png(argv[i + 1])

    shots = os.environ.get("NVF_PLAY_TEST_SHOTS", "")
    for entry in [s for s in shots.split(",") if s]:
        _seconds, _, path = entry.partition(":")
        png(path or "shot.png")

    trace_src = os.environ.get("FAKE_MOTION_TRACE")
    trace_dst = os.environ.get("NVF_PLAY_TEST_MOTION_TRACE")
    if trace_src and trace_dst and os.path.isfile(trace_src):
        os.makedirs(os.path.dirname(os.path.abspath(trace_dst)), exist_ok=True)
        shutil.copyfile(trace_src, trace_dst)

    with open(log, "a", encoding="utf-8") as fh:
        fh.write("2026-01-01T00:00:01Z  INFO nvforever: scripts: 10 frames, unhandled calls 0, stubbed 0\n")
        fh.write("2026-01-01T00:00:02Z  INFO nvforever: run finished after 1.0s (60.0 per second)\n")
        fh.write("2026-01-01T00:00:02Z  INFO nvforever: the game exited normally\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
