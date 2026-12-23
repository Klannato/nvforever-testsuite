"""Turn a car model from your own copy of the game into a drivable mod.

    python tools/vehicle/from_nif.py "meshes/vehicles/nv_chp-patrol-car.nif" --list
    python tools/vehicle/from_nif.py "meshes/vehicles/nv_chp-patrol-car.nif" --mod my-mods/patrol-car --name "Patrol Car"

The model may be a path in the game's archives or a .nif file on disk. The game's
cars are wrecks without four good wheels, so the mod gets the Dustrunner's own;
--wheel uses the model's instead, for a model that has them.

The result holds the game's artwork. It is for your own game: do not share it.

fnvtool (it comes with the engine) reads the archives and the .nif; this file reads
textures (.dds) itself. Paths come from nvts.json, or --engine-dir and --data-dir.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path[:0] = [HERE, ROOT]

import build_dustrunner  # noqa: E402
import glb  # noqa: E402
from nvts.config import ConfigError, load_config  # noqa: E402

TEMPLATE = os.path.join(ROOT, "mods", "dustrunner")
NOTICE = "Holds artwork converted from the game. For your own use: do not share or upload it."
FRONT = {  # which way the model faces -> how to turn it to face +y
    "+y": lambda p: p,
    "-y": lambda p: (-p[0], -p[1], p[2]),
    "+x": lambda p: (-p[1], p[0], p[2]),
    "-x": lambda p: (p[1], -p[0], p[2]),
}


class ConvertError(RuntimeError):
    pass


# --- reading the game's files ---------------------------------------------------------
class Game:
    def __init__(self, cfg, tmp: str):
        self.tool, self.schema, self.data, self.tmp = cfg.fnvtool, os.path.join(cfg.schema_dir, "nif"), cfg.data_dir, tmp
        if not os.path.isfile(self.tool):
            raise ConvertError(f"fnvtool not found at {self.tool or '(no engine_dir set)'}")

    def find(self, path: str) -> str | None:
        """A file on disk holding `path`: itself, a loose file in Data, or a copy from an archive."""
        if os.path.isfile(path):
            return path
        inside = path.replace("\\", "/").lstrip("/")
        loose = os.path.join(self.data, inside)
        if os.path.isfile(loose):
            return loose
        kind = inside.split("/")[0].lower()  # meshes or textures
        names = [n for n in os.listdir(self.data) if n.lower().endswith(".bsa")] if os.path.isdir(self.data) else []
        names = [n for n in names if not re.search(r"sound|voice", n, re.IGNORECASE)]
        names.sort(key=lambda n: (kind not in n.lower(), n.lower()))  # "Fallout - Meshes.bsa" first for a mesh
        out = os.path.join(self.tmp, f"{zlib.crc32(inside.lower().encode()):08x}{os.path.splitext(inside)[1]}")
        for name in names:
            cmd = [self.tool, "bsa", "extract", os.path.join(self.data, name), inside, out]
            if subprocess.run(cmd, capture_output=True).returncode == 0 and os.path.isfile(out):
                return out
        return None

    def nif(self, path: str) -> dict:
        source = self.find(path)
        if not source:
            raise ConvertError(f"{path} is neither a file nor in the archives of {self.data}")
        ran = subprocess.run([self.tool, "nif", "decode", "--schema", self.schema, source], capture_output=True)
        if ran.returncode:
            raise ConvertError(f"fnvtool could not read {path}: {ran.stderr.decode('utf-8', 'replace').strip()}")
        return json.loads(ran.stdout)


def _mix(a, b, wa, wb):
    total = wa + wb
    return tuple((x * wa + y * wb) // total for x, y in zip(a, b))


def _bc_colours(block: bytes, at: int, four: bool) -> tuple[list, int]:
    c0, c1, bits = struct.unpack_from("<HHI", block, at)
    a, b = (((c >> 11) * 255 // 31, (c >> 5 & 63) * 255 // 63, (c & 31) * 255 // 31, 255) for c in (c0, c1))
    if four or c0 > c1:
        return [a, b, _mix(a, b, 2, 1), _mix(a, b, 1, 2)], bits
    return [a, b, _mix(a, b, 1, 1), (0, 0, 0, 0)], bits


def _bc3_alpha(block: bytes, at: int) -> list[int]:
    a0, a1 = block[at], block[at + 1]
    if a0 > a1:
        table = [a0, a1] + [((7 - i) * a0 + i * a1) // 7 for i in range(1, 7)]
    else:
        table = [a0, a1] + [((5 - i) * a0 + i * a1) // 5 for i in range(1, 5)] + [0, 255]
    bits = int.from_bytes(block[at + 2 : at + 8], "little")
    return [table[bits >> 3 * i & 7] for i in range(16)]


def read_dds(data: bytes, most: int = 1024) -> tuple[int, int, bytes]:
    """(width, height, RGBA) of the largest level of a DXT1, DXT3 or DXT5 texture within `most`."""
    if data[:4] != b"DDS " or len(data) < 128:
        raise ConvertError("not a .dds texture")
    height, width = struct.unpack_from("<II", data, 12)
    levels = max(1, struct.unpack_from("<I", data, 28)[0])
    fourcc, at = data[84:88], 128
    if fourcc not in (b"DXT1", b"DXT3", b"DXT5"):
        raise ConvertError(f"texture format {fourcc!r} is not supported (only DXT1, DXT3 and DXT5)")
    size = 8 if fourcc == b"DXT1" else 16
    while max(width, height) > most and levels > 1:
        at += ((width + 3) // 4) * ((height + 3) // 4) * size
        width, height, levels = max(1, width // 2), max(1, height // 2), levels - 1
    across, down = (width + 3) // 4, (height + 3) // 4
    if len(data) < at + across * down * size:
        raise ConvertError("the texture is cut short")
    stride = across * 16
    pixels = bytearray(stride * down * 4)
    for by in range(down):
        for bx in range(across):
            colours, bits = _bc_colours(data, at + size - 8, size == 16)
            alpha = None
            if fourcc == b"DXT5":
                alpha = _bc3_alpha(data, at)
            elif fourcc == b"DXT3":
                packed = int.from_bytes(data[at : at + 8], "little")
                alpha = [(packed >> 4 * i & 15) * 17 for i in range(16)]
            for y in range(4):
                row = bytearray()
                for x in range(4):
                    i = y * 4 + x
                    r, g, b, a = colours[bits >> 2 * i & 3]
                    row += bytes((r, g, b, alpha[i] if alpha else a))
                start = (by * 4 + y) * stride + bx * 16
                pixels[start : start + 16] = row
            at += size
    if stride != width * 4 or down * 4 != height:
        pixels = b"".join(pixels[y * stride : y * stride + width * 4] for y in range(height))
    return width, height, bytes(pixels)


def to_png(width: int, height: int, rgba: bytes, keep_alpha: bool) -> bytes:
    if not keep_alpha:  # the game keeps gloss there; glTF would take it for holes
        rgb = bytearray(width * height * 3)
        for i in range(3):
            rgb[i::3] = rgba[i::4]
        rgba = bytes(rgb)
    row = len(rgba) // height
    raw = b"".join(b"\0" + rgba[y * row : (y + 1) * row] for y in range(height))

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    head = struct.pack(">IIBBBBB", width, height, 8, 6 if keep_alpha else 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")


# --- the model ------------------------------------------------------------------------
class Shape:
    """One textured mesh of the model, in the model's space."""

    def __init__(self, name, positions, normals, uvs, colors, triangles, texture, alpha_test):
        self.name, self.positions, self.normals, self.uvs = name, positions, normals, uvs
        self.colors, self.triangles, self.texture, self.alpha_test = colors, triangles, texture, alpha_test


def _turn(m, v):
    return tuple(m[3 * i] * v[0] + m[3 * i + 1] * v[1] + m[3 * i + 2] * v[2] for i in range(3))


def _strip(points) -> list[tuple[int, int, int]]:
    out = []
    for i in range(len(points) - 2):
        a, b, c = points[i : i + 3]
        if a != b and b != c and a != c:
            out.append((a, b, c) if i % 2 == 0 else (a, c, b))
    return out


def _triangles(data: dict) -> list[tuple[int, int, int]]:
    if data.get("points"):
        return [t for strip in data["points"] for t in _strip(strip)]
    return [tuple(t.values()) if isinstance(t, dict) else tuple(t) for t in data.get("triangles") or []]


def read_shapes(doc: dict) -> list[Shape]:
    """Every drawn mesh, with its place in the model worked in."""
    blocks = [{**b.get("fields", {}), "type": b["type"]} for b in doc["blocks"]]
    shapes = []

    def linked(i, *kinds):
        return blocks[i] if isinstance(i, int) and 0 <= i < len(blocks) and blocks[i]["type"] in kinds else None

    def visit(i, place, seen):
        node = blocks[i]
        if i in seen or "translation" not in node or node.get("flags", 0) & 1:  # 1: hidden
            return
        turn, scale = node["rotation"], node["scale"]

        def put(p):
            return place(tuple(scale * c + t for c, t in zip(_turn(turn, p), node["translation"])))

        data = linked(node.get("data"), "NiTriStripsData", "NiTriShapeData")
        if data and data.get("vertices"):
            shapes.append(_shape(node, data, put, linked))
        for child in node.get("children") or []:
            if isinstance(child, int) and child >= 0:
                visit(child, put, seen | {i})

    for root in doc["roots"]:
        visit(root, lambda p: p, frozenset())
    return [s for s in shapes if s.triangles]


def _shape(node, data, put, linked) -> Shape:
    positions = [put(tuple(v)) for v in data["vertices"]]
    zero = put((0.0, 0.0, 0.0))
    normals = [glb_unit(tuple(a - b for a, b in zip(put(tuple(n)), zero))) for n in data.get("normals") or []]
    normals = normals or [(0.0, 0.0, 1.0)] * len(positions)
    uvs = [tuple(uv) for uv in (data.get("uv_sets") or [[]])[0]] or [(0.0, 0.0)] * len(positions)
    # The game multiplies these as they are shown; glTF multiplies light, so undo the gamma.
    colors = [tuple(max(0.0, c) ** 2.2 for c in col[:3]) for col in data.get("vertex_colors") or []]
    texture = alpha_test = None
    for p in node.get("properties") or []:
        shader = linked(p, "BSShaderPPLightingProperty", "Lighting30ShaderProperty")
        if shader:
            files = (linked(shader.get("texture_set"), "BSShaderTextureSet") or {}).get("textures") or []
            texture = next((f for f in files[:1] if f), None)
        alpha = linked(p, "NiAlphaProperty")
        if alpha and alpha.get("flags", 0) & 0x201:  # blended or tested
            alpha_test = max(1, alpha.get("threshold", 0) if alpha["flags"] & 0x200 else 128) / 255
    triangles = _triangles(data)
    # A mirrored part would come out inside out: make most faces agree with their normals.
    agree = 0
    for a, b, c in triangles:
        pa, pb, pc = positions[a], positions[b], positions[c]
        u, v = [pb[k] - pa[k] for k in range(3)], [pc[k] - pa[k] for k in range(3)]
        face = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
        agree += 1 if sum(f * n for f, n in zip(face, normals[a])) >= 0 else -1
    if agree < 0:
        triangles = [(a, c, b) for a, b, c in triangles]
    return Shape(node.get("name") or "mesh", positions, normals, uvs, colors, triangles, texture, alpha_test)


def glb_unit(v):
    n = math.sqrt(sum(c * c for c in v)) or 1.0
    return tuple(c / n for c in v)


class Piece:
    """Triangles that hang together: a door, a wheel, the body."""

    def __init__(self, faces, shapes):
        self.faces = faces  # (shape number, triangle)
        points = [shapes[s].positions[v] for s, t in faces for v in t]
        self.lo = tuple(min(p[k] for p in points) for k in range(3))
        self.hi = tuple(max(p[k] for p in points) for k in range(3))
        self.centre = tuple((a + b) / 2 for a, b in zip(self.lo, self.hi))
        self.size = tuple(b - a for a, b in zip(self.lo, self.hi))

    def round(self, height: float) -> bool:
        """Whether it could be a wheel: a thin upright disc near the ground."""
        wide, long, tall = self.size
        return min(long, tall) > 0.8 * max(long, tall) and wide < 0.7 * tall and tall > 0.2 * height and self.lo[2] < 0.2 * height


def split(shapes: list[Shape]) -> list[Piece]:
    parent: dict = {}

    def find(a):
        while parent.setdefault(a, a) != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def corner(s, v):
        return tuple(round(c * 20) for c in shapes[s].positions[v])

    for s, shape in enumerate(shapes):
        for a, b, c in shape.triangles:
            parent[find(corner(s, a))] = find(corner(s, b))
            parent[find(corner(s, b))] = find(corner(s, c))
    groups: dict = {}
    for s, shape in enumerate(shapes):
        for t in shape.triangles:
            groups.setdefault(find(corner(s, t[0])), []).append((s, t))
    return sorted((Piece(faces, shapes) for faces in groups.values()), key=lambda p: (-len(p.faces), p.centre))


def place_model(shapes: list[Shape], front: str, scale: float) -> None:
    """Face the model forward, over the middle and on the ground."""
    turn = FRONT[front]
    for s in shapes:
        s.positions = [tuple(scale * c for c in turn(p)) for p in s.positions]
        s.normals = [turn(n) for n in s.normals]
    points = [p for s in shapes for p in s.positions]
    lo, hi = ([f(p[k] for p in points) for k in range(3)] for f in (min, max))
    shift = (-(lo[0] + hi[0]) / 2, -(lo[1] + hi[1]) / 2, -lo[2])
    for s in shapes:
        s.positions = [tuple(c + d for c, d in zip(p, shift)) for p in s.positions]


def find_axles(shapes: list[Shape], pieces: list[Piece]) -> tuple[float, float]:
    """How far ahead of and behind the middle the wheels belong."""
    half_width, half_length = (max(p.hi[k] for p in pieces) for k in (0, 1))
    axles = []
    for end, usual in ((1, 0.55 * half_length), (-1, -0.55 * half_length)):
        axle = _by_hubs(pieces, end, half_width, half_length)
        if axle is None:
            axle = _by_arch(shapes, pieces[0], end, half_width, half_length)
        axles.append(usual if axle is None else axle)
    return axles[0], axles[1]


def _by_hubs(pieces, end, half_width, half_length) -> float | None:
    """From what is left of the running gear: small, low pieces that come in pairs."""
    height = max(p.hi[2] for p in pieces)
    scraps = [
        p for p in pieces
        if p.lo[2] < 0.2 * height and p.hi[2] < 0.5 * height and p.size[1] < 0.5 * half_length
        and 0.35 * half_width < abs(p.centre[0]) and 0.2 * half_length < p.centre[1] * end < 0.8 * half_length
    ]
    pairs = [
        (len(l.faces) + len(r.faces), (l.centre[1] + r.centre[1]) / 2)
        for l in scraps for r in scraps
        if l.centre[0] < 0 < r.centre[0] and abs(l.centre[1] - r.centre[1]) < 0.05 * half_length
    ]
    return max(pairs)[1] if pairs else None


def _by_arch(shapes, shell: Piece, end, half_width, half_length) -> float | None:
    """From the shell's lower edge: the stretch of either side with the most room below it."""
    count = 60
    step = 2 * half_length / count
    best = (0.06 * shell.size[2], None)
    for side in (-1, 1):
        low: list = [None] * count
        for s, t in shell.faces:
            corners = [shapes[s].positions[v] for v in t]
            for a, b in zip(corners, corners[1:] + corners[:1]):
                n = int(abs(b[1] - a[1]) / step) + 1
                for i in range(n + 1):
                    x, y, z = (a[k] + (b[k] - a[k]) * i / n for k in range(3))
                    if x * side > 0.8 * half_width:
                        cell = min(count - 1, max(0, int((y + half_length) / step)))
                        low[cell] = z if low[cell] is None else min(low[cell], z)
        for i in range(9, count - 9):
            y = (i + 0.5) * step - half_length
            inside, beside = low[i - 3 : i + 4], [z for z in low[i - 9 : i - 5] + low[i + 6 : i + 10] if z is not None]
            if y * end > 0.2 * half_length and None not in inside and len(beside) > 3:
                best = max(best, (min(inside) - sorted(beside)[len(beside) // 2], y), key=lambda b: b[0])
    return best[1]


# --- the mod --------------------------------------------------------------------------
def gather(part: glb.Part, faces, shapes, names, lift: float) -> None:
    """Copy triangles into a part, about its pivot."""
    by_shape: dict = {}
    for s, t in faces:
        by_shape.setdefault(s, []).append(t)
    x, y, z = part.pivot
    for s, triangles in by_shape.items():
        shape = shapes[s]
        used = sorted({v for t in triangles for v in t})
        new = {v: i for i, v in enumerate(used)}
        part.mesh(names[s]).add(
            [(shape.positions[v][0] - x, shape.positions[v][1] - y, shape.positions[v][2] + lift - z) for v in used],
            [shape.normals[v] for v in used],
            [shape.uvs[v] for v in used],
            [tuple(new[v] for v in t) for t in triangles],
            [shape.colors[v] for v in used] if shape.colors else None,
        )


def new_wheel(radius: float, width: float) -> glb.Part:
    part = build_dustrunner.wheel()
    across, out = width / build_dustrunner.TYRE_WIDTH, radius / build_dustrunner.RADIUS
    for mesh in part.meshes.values():
        mesh.positions = [(p[0] * across, p[1] * out, p[2] * out) for p in mesh.positions]
        mesh.normals = [glb_unit((n[0] / across, n[1] / out, n[2] / out)) for n in mesh.normals]
    build_dustrunner.shade(part)
    return part


def write_mod(folder: str, name: str, parts: dict, materials: list, source: str) -> str:
    """A copy of the Dustrunner that drives this model instead. Returns the model's path."""
    mod_id = re.sub(r"[^a-z0-9]+", "-", os.path.basename(os.path.abspath(folder)).lower()).strip("-")
    if not mod_id or not mod_id[0].isalpha() or mod_id == "dustrunner":
        raise ConvertError(f"the folder's name becomes the mod's id: {mod_id or folder!r} will not do, pick another")
    prefix = "".join(w.capitalize() for w in mod_id.split("-")) + "_"
    toml_path = os.path.join(folder, "codemod.toml")
    if os.path.exists(toml_path):
        with open(toml_path, encoding="utf-8") as fh:
            if NOTICE not in fh.read():
                raise ConvertError(f"{folder} holds a mod that this tool did not make")
    elif os.path.isdir(folder) and os.listdir(folder):
        raise ConvertError(f"{folder} is not empty")
    os.makedirs(os.path.join(folder, "assets", "audio"), exist_ok=True)
    for file in ("physics.luau", "main.luau", "config.toml", "assets/audio/engine.wav"):
        shutil.copyfile(os.path.join(TEMPLATE, file), os.path.join(folder, file))
    with open(os.path.join(TEMPLATE, "codemod.toml"), encoding="utf-8") as fh:
        toml = fh.read()
    for key, value in {
        "id": mod_id,
        "name": name,
        "license": "LicenseRef-personal-use",
        "description": f"{NOTICE} Made from {source}.",
        "function-prefix": prefix,
    }.items():
        toml, n = re.subn(rf"(?m)^{key} = .*$", lambda _: f"{key} = {json.dumps(value)}", toml)
        if n != 1:
            raise ConvertError(f"{TEMPLATE}/codemod.toml has no single {key!r} line")
    with open(toml_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(toml)
    model = os.path.join(folder, "assets", "car.glb")
    glb.write(model, parts, materials)
    glb.write_measurements(os.path.join(folder, "car.luau"), mod_id, prefix, name, "assets/car.glb", parts, None)
    return model


def read_materials(game: Game, shapes: list[Shape], most: int) -> tuple[list[glb.Material], list[str]]:
    """(materials, the material's name for each shape)"""
    materials, names, made = [], [], {}
    for shape in shapes:
        key = (shape.texture, shape.alpha_test)
        if key not in made:
            picture = None
            if shape.texture:
                source = game.find(shape.texture)
                if source:
                    with open(source, "rb") as fh:
                        picture = to_png(*read_dds(fh.read(), most), keep_alpha=shape.alpha_test is not None)
                else:
                    print(f"note: {shape.texture} was not found; that part will be plain grey", file=sys.stderr)
            made[key] = f"body{len(made)}"
            grey = (1.0, 1.0, 1.0) if picture else (0.4, 0.4, 0.4)
            materials.append(glb.Material(made[key], grey, 0.0, 0.65, texture=picture, alpha_test=shape.alpha_test, double_sided=True))
        names.append(made[key])
    return materials, names


def print_pieces(pieces: list[Piece]) -> None:
    height = max(p.hi[2] for p in pieces)
    print("piece  triangles  middle (right, ahead, up)  size (wide, long, tall)")
    for i, p in enumerate(pieces):
        middle, size = ("(" + ", ".join(f"{c:.0f}" for c in v) + ")" for v in (p.centre, p.size))
        print(f"{i:5}  {len(p.faces):9}  {middle:25}  {size}{'  round, perhaps a wheel' if p.round(height) else ''}")


def own_wheels(pieces: list[Piece], asked: list[str]) -> dict[str, list[int]]:
    chosen = {}
    for text in asked:
        found = re.fullmatch(r"(fl|fr|rl|rr)=(\d+(?:,\d+)*)", text)
        if not found:
            raise ConvertError(f"--wheel {text}: write it as fl=12 or fl=12,30 (numbers from --list)")
        chosen["wheel_" + found[1]] = [int(n) for n in found[2].split(",")]
    if chosen and set(chosen) != set(glb.WHEELS):
        raise ConvertError("--wheel is needed for all of fl, fr, rl and rr, or for none")
    for n in (n for ns in chosen.values() for n in ns):
        if n >= len(pieces):
            raise ConvertError(f"there is no piece {n}")
    return chosen


def build(args, game: Game) -> int:
    shapes = read_shapes(game.nif(args.model))
    if not shapes:
        raise ConvertError(f"{args.model} has nothing to draw")
    points = [p for s in shapes for p in s.positions]
    long_x = max(p[0] for p in points) - min(p[0] for p in points)
    long_y = max(p[1] for p in points) - min(p[1] for p in points)
    front = args.front or ("+x" if long_x > long_y else "+y")
    place_model(shapes, front, args.scale)
    pieces = split(shapes)
    if args.list:
        print_pieces(pieces)
        return 0

    points = [p for s in shapes for p in s.positions]
    half_width, half_length = max(p[0] for p in points), max(p[1] for p in points)
    chosen = own_wheels(pieces, args.wheel)
    dropped = {n for n in args.drop if n < len(pieces)} | {n for ns in chosen.values() for n in ns}
    parts, lift = {}, 0.0
    materials, names = read_materials(game, shapes, args.texture_size)
    if chosen:
        for wheel, numbers in chosen.items():
            whole = Piece([f for n in numbers for f in pieces[n].faces], shapes)
            parts[wheel] = glb.Part(whole.centre)
            gather(parts[wheel], whole.faces, shapes, names, 0.0)
    else:
        radius = args.radius or min(40.0, max(20.0, 0.095 * 2 * half_length))
        width = 0.72 * radius
        track = args.track or half_width - width / 2 - 1
        ahead, behind = args.axles or find_axles(shapes, pieces)
        lift = args.lift if args.lift is not None else 0.45 * radius
        for wheel in glb.WHEELS:
            parts[wheel] = new_wheel(radius, width)
            parts[wheel].pivot = (track * (-1 if wheel[-1] == "l" else 1), ahead if wheel[-2] == "f" else behind, radius)
        steel = build_dustrunner.worn(23, (0.34, 0.33, 0.31), (0.30, 0.17, 0.10), (0.45, 0.37, 0.27), 0.62)
        materials += [glb.Material("steel", metallic=0.6, roughness=0.5, texture=steel), glb.Material("rubber", (0.055, 0.052, 0.05), 0.0, 0.92)]
        print(f"wheels: --axles {ahead:.0f} {behind:.0f} --track {track:.0f} --radius {radius:.0f}, body --lift {lift:.0f}")
    body = glb.Part()
    gather(body, [f for i, p in enumerate(pieces) if i not in dropped for f in p.faces], shapes, names, lift)
    parts = {"chassis": body, **{w: parts[w] for w in glb.WHEELS}}

    model = write_mod(args.mod, args.name or os.path.basename(os.path.abspath(args.mod)), parts, materials, args.model)
    errors, _ = glb.check(model)
    for error in errors:
        print(f"FAIL  {error}")
    if errors:
        return 1
    if not args.front:
        print(f"guessed that the model faces {front}; if it drives backwards, add --front {'-' if front[0] == '+' else '+'}{front[1]}")
    print(f"wrote {args.mod}. {NOTICE}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("model", help="path in the game's archives, or a .nif file")
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--list", action="store_true", help="list the model's loose pieces and stop")
    what.add_argument("--mod", metavar="FOLDER", help="write a mod here; the folder's name becomes its id")
    parser.add_argument("--name", help="the car's name in the game")
    parser.add_argument("--front", choices=list(FRONT), help="which way the model faces (default: along its longer side)")
    parser.add_argument("--scale", type=float, default=1.0)
    parser.add_argument("--drop", type=int, nargs="+", default=[], metavar="N", help="leave out these pieces")
    parser.add_argument("--wheel", action="append", default=[], metavar="fl=N[,N]", help="use these pieces as the wheel (four times: fl fr rl rr)")
    parser.add_argument("--axles", type=float, nargs=2, metavar=("AHEAD", "BEHIND"), help="where the new wheels go, from the middle")
    parser.add_argument("--track", type=float, help="new wheels: from the middle to each hub")
    parser.add_argument("--radius", type=float, help="new wheels: size")
    parser.add_argument("--lift", type=float, help="new wheels: how far to raise the body")
    parser.add_argument("--texture-size", type=int, default=1024, choices=(256, 512, 1024, 2048))
    parser.add_argument("--config", help="an nvts.json")
    parser.add_argument("--engine-dir")
    parser.add_argument("--data-dir")
    args = parser.parse_args(argv)
    try:
        overrides = {k: v for k, v in {"engine_dir": args.engine_dir, "data_dir": args.data_dir}.items() if v}
        cfg = load_config(args.config, overrides)
        with tempfile.TemporaryDirectory() as tmp:
            return build(args, Game(cfg, tmp))
    except (ConvertError, ConfigError, glb.ModelError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
