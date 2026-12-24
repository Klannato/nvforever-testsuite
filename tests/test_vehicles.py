"""The vehicle mod and the tools that make its models. No game files are used here."""
import contextlib
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tomllib
import unittest
from unittest import mock

from common import REPO, SuiteTest

# The car has a repository of its own; the suite only tests it when a copy is here.
MOD = os.path.join(REPO, "mods", "dustrunner")
TOOLS = os.path.join(MOD, "vehicle-tools")
if not os.path.isdir(TOOLS):
    why = "skipped: no mods/dustrunner (https://github.com/Klannato/nvforever-dustrunner)"
    if __name__ == "__main__":
        print(f"Ran 0 tests\n{why}")
        raise SystemExit(0)
    raise unittest.SkipTest(why)
sys.path.insert(0, TOOLS)

import from_nif  # noqa: E402
import glb  # noqa: E402

LUAU = os.environ.get("LUAU") or shutil.which("luau")


def box(x, y, z, wide, long, tall, first=0):
    """Corners, outward normals and triangles of a box about (x, y, z)."""
    corners = [(sx, sy, sz) for sx in (-1, 1) for sy in (-1, 1) for sz in (-1, 1)]
    points = [(x + a * wide / 2, y + b * long / 2, z + c * tall / 2) for a, b, c in corners]
    normals = [from_nif.glb_unit(c) for c in corners]
    sides = ((0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3))
    triangles = [t for a, b, c, d in sides for t in ((a, b, c), (a, c, d))]
    return points, normals, [tuple(first + i for i in t) for t in triangles]


def a_car(**moved):
    """Parts of a small model that is right, unless a wheel is moved."""
    parts = {"chassis": glb.Part()}
    points, normals, triangles = box(0, 0, 50, 100, 200, 40)
    parts["chassis"].mesh("m").add(points, normals, [(0, 0)] * 8, triangles)
    for name in glb.WHEELS:
        parts[name] = glb.Part(moved.get(name, (45 if name[-1] == "r" else -45, 70 if name[-2] == "f" else -70, 25)))
        points, normals, triangles = box(0, 0, 0, 15, 50, 50)
        parts[name].mesh("m").add(points, normals, [(0, 0)] * 8, triangles)
    return parts


def nif_doc(*boxes):
    """What `fnvtool nif decode` would say of a model of loose boxes, all in one mesh."""
    points, normals, triangles = [], [], []
    for b in boxes:
        p, n, t = box(*b, first=len(points))
        points, normals, triangles = points + p, normals + n, triangles + t
    place = {"rotation": [1, 0, 0, 0, 1, 0, 0, 0, 1], "scale": 1.0, "flags": 14}
    return {"roots": [0], "blocks": [
        {"type": "BSFadeNode", "fields": {**place, "translation": [500, 0, 0], "children": [1, -1, 3]}},
        {"type": "NiTriShape", "fields": {**place, "translation": [0, 0, 9], "data": 2, "properties": [], "name": "body"}},
        {"type": "NiTriShapeData", "fields": {
            "vertices": points, "normals": normals, "uv_sets": [[[0, 0]] * len(points)],
            "triangles": [dict(zip(("v1", "v2", "v3"), t)) for t in triangles],
        }},
        {"type": "NiTriShape", "fields": {**place, "flags": 15, "translation": [0, 0, 0], "data": 2, "name": "hidden"}},
    ]}


class ModTests(unittest.TestCase):
    def test_the_model_would_load_and_drive(self):
        errors, facts = glb.check(os.path.join(MOD, "assets", "dustrunner.glb"))
        self.assertEqual(errors, [])
        self.assertIn("nodes: 7 of 256", facts)

    def test_files_agree(self):
        with open(os.path.join(MOD, "codemod.toml"), "rb") as fh:
            toml = tomllib.load(fh)
        with open(os.path.join(MOD, "car.luau"), encoding="utf-8") as fh:
            car = fh.read()
        self.assertIn(f'id = "{toml["id"]}"', car)
        self.assertIn(f'prefix = "{toml["function-prefix"]}"', car)
        for script in toml["scripts"]:
            self.assertTrue(os.path.isfile(os.path.join(MOD, script)), script)
        with open(os.path.join(MOD, "main.luau"), encoding="utf-8") as fh:
            main = fh.read()
        with open(os.path.join(MOD, "config.toml"), "rb") as fh:
            for option in tomllib.load(fh):
                self.assertIn(option.removeprefix("key_"), main, option)

    def test_mods_ask_for_what_they_use(self):
        """`fnvtool codemod check` does not notice; the engine drops the mod at its first call."""
        needs = {
            "config": "config", "events_v02": "events", "input": "input.bind", "storage": "save",
            "vehicles": "vehicles.control", "audio": "audio.play", "vfx": "vfx.draw", "hud_overlay": "ui.overlay",
        }
        for mod in (MOD, os.path.join(REPO, "assets", "nvf-recorder")):
            with open(os.path.join(mod, "codemod.toml"), "rb") as fh:
                toml = tomllib.load(fh)
            with open(os.path.join(mod, "main.luau"), encoding="utf-8") as fh:
                code = re.sub(r"--.*", "", fh.read())
            used = {p for api, p in needs.items() if re.search(rf"(?<![\w.]){api}\.\w+", code)}
            self.assertGreater(len(used), 2)
            self.assertLessEqual(used, set(toml["permissions"]), mod)

    @unittest.skipUnless(LUAU, "needs luau on PATH or in LUAU")
    def test_the_physics(self):
        tool = os.path.join(TOOLS, "simulate.py")
        ran = subprocess.run([sys.executable, tool], capture_output=True, text=True, env={**os.environ, "LUAU": LUAU})
        self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)


class ModelCheckTests(SuiteTest):
    def problems(self, parts):
        path = self.path("x.glb")
        glb.write(path, parts, [glb.Material("m")])
        return " / ".join(glb.check(path)[0])

    def test_common_mistakes(self):
        self.assertEqual(self.problems(a_car()), "")
        parts = a_car()
        del parts["wheel_rl"]
        self.assertIn("no node named wheel_rl", self.problems(parts))
        self.assertIn("wheel_fl is not at the front left", self.problems(a_car(wheel_fl=(45, 70, 25))))
        parts = a_car()  # modelled in place, with the pivot left at the car's origin
        mesh = parts["wheel_fr"].meshes["m"]
        mesh.positions = [(x + 45, y + 70, z + 25) for x, y, z in mesh.positions]
        parts["wheel_fr"].pivot = (0, 0, 0)
        self.assertIn("off its hub", self.problems(parts))
        with self.assertRaises(glb.ModelError):
            glb.check(self.write("y.glb", "not a model"))


class ConverterTests(SuiteTest):
    def convert(self, doc, *argv):
        class Game(from_nif.Game):
            def __init__(self, cfg, tmp):
                pass

            def nif(self, path):
                return doc

        out = io.StringIO()
        with mock.patch.object(from_nif, "Game", Game), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = from_nif.main(["car.nif", *argv])
        return code, out.getvalue()

    BODY = (0, 0, 60, 120, 260, 60)
    HUBS = [(x, y, 20, 10, 20, 20) for x in (-45, 45) for y in (80, -90)]

    def test_a_wreck_gets_wheels_where_its_hubs_were(self):
        folder = self.path("mods/town-car")
        code, text = self.convert(nif_doc(self.BODY, *self.HUBS), "--mod", folder, "--name", "Town car")
        self.assertEqual(code, 0, text)
        self.assertIn("--axles 80 -90", text)
        self.assertEqual(glb.check(os.path.join(folder, "assets", "car.glb"))[0], [])
        with open(os.path.join(folder, "codemod.toml"), "rb") as fh:
            toml = tomllib.load(fh)
        self.assertEqual((toml["id"], toml["name"], toml["function-prefix"]), ("town-car", "Town car", "TownCar_"))
        self.assertIn("do not share", toml["description"])
        car = self.read("mods/town-car/car.luau")
        self.assertIn('id = "town-car"', car)
        self.assertEqual(self.convert(nif_doc(self.BODY, *self.HUBS), "--mod", folder)[0], 0)  # its own may be redone

    def test_its_own_wheels(self):
        wheels = [(x, y, 25, 15, 50, 50) for x in (-60, 60) for y in (80, -90)]
        doc = nif_doc((0, 0, 60, 100, 260, 60), *wheels)
        code, text = self.convert(doc, "--list")
        self.assertEqual((code, text.count("round, perhaps a wheel")), (0, 4), text)
        rows = [line.split() for line in text.splitlines() if "wheel" in line]
        where = {(row[2].strip("(,"), row[3].strip(",")): row[0] for row in rows}
        numbers = [f"fl={where['-60', '80']}", f"fr={where['60', '80']}", f"rl={where['-60', '-90']}", f"rr={where['60', '-90']}"]
        folder = self.path("mods/van")
        code, text = self.convert(doc, "--mod", folder, *(a for n in numbers for a in ("--wheel", n)))
        self.assertEqual(code, 0, text)
        self.assertIn('name = "wheel_rr", x = 60.00, y = -90.00, z = 25.00, radius = 25.00', self.read("mods/van/car.luau"))
        self.assertEqual(self.convert(doc, "--mod", folder, "--wheel", numbers[0])[0], 2)

    def test_it_never_writes_over_something_else(self):
        doc = nif_doc(self.BODY)
        self.write("mods/a-folder/notes.txt", "mine")
        self.codemod("other")
        for folder in ("mods/a-folder", "src/other", "mods/dustrunner", "mods/3"):
            self.assertEqual(self.convert(doc, "--mod", self.path(folder))[0], 2, folder)
        self.assertEqual(os.listdir(self.path("mods/a-folder")), ["notes.txt"])

    def test_reading_shapes(self):
        shapes = from_nif.read_shapes(nif_doc((0, 0, 0, 2, 2, 2)))
        self.assertEqual([s.name for s in shapes], ["body"])  # the hidden one is left out
        self.assertEqual(shapes[0].positions[0], (499, -1, 8))
        # A mirrored node must not come out inside out.
        doc = nif_doc((0, 0, 0, 2, 2, 2))
        doc["blocks"][1]["fields"]["rotation"] = [-1, 0, 0, 0, 1, 0, 0, 0, 1]
        shape = from_nif.read_shapes(doc)[0]
        a, b, c = (shape.positions[i] for i in shape.triangles[0])
        u, v = ([q[k] - a[k] for k in range(3)] for q in (b, c))
        out = u[1] * v[2] - u[2] * v[1]
        self.assertGreater(out * (a[0] - 500), 0)

    def test_triangle_strips(self):
        self.assertEqual(from_nif._strip([0, 1, 2, 3, 3, 4]), [(0, 1, 2), (1, 3, 2)])

    def test_textures(self):
        def dds(fourcc, width, height, blocks, levels=1):
            head = bytearray(128)
            head[:4], head[84:88] = b"DDS ", fourcc
            struct.pack_into("<II", head, 12, height, width)
            struct.pack_into("<I", head, 28, levels)
            return bytes(head) + blocks

        red, blue = 0xF800, 0x001F
        first = struct.pack("<HHI", red, blue, 0b11_10_01_00)  # one of each colour, then red
        width, height, rgba = from_nif.read_dds(dds(b"DXT1", 4, 4, first))
        self.assertEqual((width, height, len(rgba)), (4, 4, 64))
        self.assertEqual([tuple(rgba[i : i + 4]) for i in range(0, 20, 4)],
                         [(255, 0, 0, 255), (0, 0, 255, 255), (170, 0, 85, 255), (85, 0, 170, 255), (255, 0, 0, 255)])
        holes = from_nif.read_dds(dds(b"DXT1", 4, 4, struct.pack("<HHI", blue, red, 0b11)))[2]
        self.assertEqual(tuple(holes[:4]), (0, 0, 0, 0))
        alpha = bytes((200, 100)) + (0b001_000).to_bytes(6, "little")
        rgba = from_nif.read_dds(dds(b"DXT5", 2, 2, alpha + first))[2]
        self.assertEqual((len(rgba), rgba[3], rgba[7]), (16, 200, 100))
        # Too large: the next level down is used.
        small = from_nif.read_dds(dds(b"DXT1", 8, 8, bytes(32) + first, levels=2), most=4)
        self.assertEqual((small[:2], tuple(small[2][:4])), ((4, 4), (255, 0, 0, 255)))
        for bad in (b"", dds(b"DXT1", 8, 8, first), dds(b"ATI2", 4, 4, bytes(16))):
            with self.assertRaises(from_nif.ConvertError):
                from_nif.read_dds(bad)


if __name__ == "__main__":
    unittest.main()
