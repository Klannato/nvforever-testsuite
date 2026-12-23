"""What the self-tests share: a small game, mod list and engine in a temporary folder."""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from nvts import cli, config  # noqa: E402
from nvts.config import Config  # noqa: E402


def plugin(*masters: str) -> bytes:
    """The start of a plugin file that names its masters."""
    body = b"".join(b"MAST" + struct.pack("<H", len(m) + 1) + m.encode() + b"\0" for m in masters)
    return b"TES4" + struct.pack("<I", len(body)) + bytes(16) + body


class SuiteTest(unittest.TestCase):
    """A fresh folder for every test, holding a fake engine and an MO2 profile.

    ModA is above ModB in modlist.txt, so ModA wins. The real nvts.json and
    NVTS_* variables of whoever runs the tests are out of the picture.
    """

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="nvts-selftest-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("NVTS_", "FAKE_", "NVF"))}
        for patch in (
            mock.patch.object(config, "REPO_ROOT", Path(self.root, "repo")),
            mock.patch.dict(os.environ, clean, clear=True),
        ):
            patch.start()
            self.addCleanup(patch.stop)

        shutil.copyfile(os.path.join(REPO, "tests", "fake-engine.py"), self.write("engine/nvforever"))
        for name in ("fnv", "nif"):
            os.makedirs(self.path("engine/schemas", name))
        self.write("data/FalloutNV.esm")
        self.write("profile/modlist.txt", "# made by MO2\n+ModA\n+ModB\n-ModC\n+Looks_separator\n")
        self.write("profile/plugins.txt", "# made by MO2\nFalloutNV.esm\nModA.esm\nModB.esp\n")
        for name in ("Fallout.ini", "FalloutPrefs.ini"):
            self.write(f"profile/{name}", "; settings\n")
        self.write("profile/mods/ModA/ModA.esm", plugin("FalloutNV.esm"))
        self.write("profile/mods/ModA/textures/shared.dds", "from A")
        self.write("profile/mods/ModA/meta.ini", "notes")
        self.write("profile/mods/ModB/ModB.esp", plugin("FalloutNV.esm", "ModA.esm"))
        self.write("profile/mods/ModB/Textures/Shared.DDS", "from B")
        self.write("profile/mods/ModC/ModC.esp", plugin())
        self.write("profile/NVForever/NVForever.ini", "[General]\n")
        self.write("profile/NVForever/codemods.ini", "[CodeMods]\nmine=1\n\n[CodeModPermissions]\nmine=events\n\n[mine]\nspeed=9\n")
        self.write("profile/NVForever/codemods/mine/codemod.toml", 'id = "mine"\n')
        self.write("profile/NVForever/saves/Save 1.nvfsave", "a save")
        self.settings = {
            "engine_dir": "engine", "data_dir": "data", "profile_dir": "profile", "view_dir": "view",
            "artifacts_dir": "artifacts", "tmp_dir": "tmp", "cases_dir": "cases", "golden_dir": "golden",
            "launcher": [sys.executable], "retries": 0,
        }
        os.makedirs(self.path("tmp"))
        self.cfg = self.make_config()

    def make_config(self, **more) -> Config:
        self.settings.update(more)
        return config.load_config(self.write("nvts.json", json.dumps(self.settings)))

    def path(self, *parts: str) -> str:
        return os.path.join(self.root, *(p for part in parts for p in part.split("/")))

    def write(self, name: str, content: str | bytes = "") -> str:
        path = self.path(name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(content if isinstance(content, bytes) else content.encode())
        return path

    def read(self, *parts: str) -> str:
        with open(self.path(*parts), encoding="utf-8") as fh:
            return fh.read()

    def codemod(self, mod_id: str = "extra", permissions=("ui", "events")) -> str:
        self.write(f"src/{mod_id}/codemod.toml", f"id = {json.dumps(mod_id)}\npermissions = {json.dumps(list(permissions))}\n")
        return self.path("src", mod_id)

    def cases(self, *cases: dict) -> None:
        self.write("cases/test.json", json.dumps({"cases": list(cases)}))

    def nvts(self, *argv: str) -> tuple[int, str]:
        """Exit code and output of one command."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cli.main([argv[0], "--config", self.path("nvts.json"), *argv[1:]])
        return code, out.getvalue()
