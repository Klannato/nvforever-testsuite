"""Run the car's physics on made-up ground, without the game.

    python tools/vehicle/simulate.py [MOD_FOLDER]

Needs the `luau` command (https://github.com/luau-lang/luau/releases) on PATH or
named in the LUAU environment variable. Exits 1 when a test fails and 2 when
there is no luau.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PARTS = ("car.luau", "physics.luau", "tests/sim.luau")


def main() -> int:
    mod = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "..", "..", "mods", "dustrunner")
    luau = os.environ.get("LUAU") or shutil.which("luau")
    if not luau:
        print("luau is not installed: put it on PATH or set LUAU", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory() as tmp:
        # The engine runs a mod's files in order with shared globals; so does this.
        whole = os.path.join(tmp, "sim.luau")
        with open(whole, "w", encoding="utf-8") as out:
            for part in PARTS:
                with open(os.path.join(mod, part), encoding="utf-8") as fh:
                    out.write(f"do\n{fh.read()}\nend\n")
        return 1 if subprocess.run([luau, whole]).returncode else 0


if __name__ == "__main__":
    raise SystemExit(main())
