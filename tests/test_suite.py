#!/usr/bin/env python3
"""Self-tests of the suite: no game, no real engine, no live profile.

    python3 tests/test_suite.py              everything, one process per file
    python3 tests/test_suite.py view checks  only those files

The files can also be run one by one (``python3 tests/test_view.py``) or by any
unittest runner. The physics test needs `luau` and is skipped without it.
"""
from __future__ import annotations

import glob
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def main(names: list[str]) -> int:
    found = {os.path.basename(p)[5:-3]: p for p in sorted(glob.glob(os.path.join(HERE, "test_*.py")))}
    del found["suite"]
    unknown = sorted(set(names) - set(found))
    if unknown:
        print(f"no such test file: {', '.join(unknown)} (there are {', '.join(found)})", file=sys.stderr)
        return 2
    running = {
        name: subprocess.Popen([sys.executable, path], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for name, path in found.items() if not names or name in names
    }
    total = failed = 0
    for name, process in running.items():
        out = process.communicate()[0]
        last = out.strip().splitlines()[-1] if out.strip() else "no output"
        count = re.search(r"^Ran (\d+) tests?", out, re.MULTILINE)
        total += int(count[1]) if count else 0
        print(f"{name:<10} {count[1] if count else '?':>3} tests  {last}")
        if process.returncode or not count:
            failed += 1
            print(out)
    print(f"{total} tests in {len(running)} files: {f'{failed} file(s) with failures' if failed else 'all passed'}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
