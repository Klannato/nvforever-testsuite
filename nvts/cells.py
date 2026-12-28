"""Places made for testing: a plugin with a vehicle track and rooms with bodies.

``testcells/layout.json`` says what stands where. This writes it as a plugin
that needs only FalloutNV.esm. It refers to the game's own models and copies
nothing out of the game, so nothing of the game ends up in this repository.

The plugin is made anew for each run and is added to that run only: never to
the player's own mods, load order or saves.
"""
from __future__ import annotations

import json
import math
import os
import shutil
import struct

from .config import REPO_ROOT, Config
from .view import MO2_HEADER

PLUGIN = "NVTS Test Cells.esp"
PROFILE = "NVTS Test Cells"
LAYOUT = os.path.join(REPO_ROOT, "testcells", "layout.json")
PREFIX = "NVTS"
WORLD = "NVTSTrackWorld"
TILE, CELL, METRE = 256, 4096, 70.0
MASTER = "FalloutNV.esm"
OFFICIAL = [
    MASTER, "DeadMoney.esm", "HonestHearts.esm", "OldWorldBlues.esm", "LonesomeRoad.esm",
    "GunRunnersArsenal.esm", "ClassicPack.esm", "MercenaryPack.esm", "TribalPack.esm", "CaravanPack.esm",
]

# Things of FalloutNV.esm that are placed or used.
FLOOR, CEILING, WALL, CORNER = 0x015D78, 0x015D79, 0x0159E0, 0x0159DD
HEADING = 0x000034
BARRICADE, CONE, SLAB = 0x05F342, 0x020564, 0x000A0A
SAND, ASPHALT, GRAVEL = 0x0357B8, 0x0922E4, 0x0BC119
CLEAR_WEATHER, WATER = 0x0FFC88, 0x000018
ITEMS = {"caps": 0x00000F, "ammo_9mm": 0x08ED03, "stimpak": 0x015169, "leather_armor": 0x020423, "pistol_9mm": 0x0E3778}
DOOR_MODEL = "Dungeons\\Office\\Doors\\OffDoorMetalSmL01.NIF"
SIGN_MODEL = "clutter\\SignNV\\NCRCFsigns\\NCRCFsign05.nif"
POST_MODEL = "Architecture\\ParadiseFalls\\ParkingLot\\JerseyBarricade01.NIF"
BOX_MODEL = "Clutter\\Footlocker\\Footlocker01.NIF"
TAG_MODEL = "Clutter\\QuestItems\\Holodogtag01.NIF"
TAG_ICON = "Interface\\Icons\\PipboyImages\\Items\\items_holo_dogtag.dds"

PERSISTENT, QUEST_ITEM = 0x400, 0x400


class LayoutError(ValueError):
    """The layout, or a name given on the command line, does not fit."""


def field(tag: str, data: bytes) -> bytes:
    if len(data) > 0xFFFF:
        raise LayoutError(f"{tag} is too long")
    return tag.encode() + struct.pack("<H", len(data)) + data


def text(tag: str, value: str) -> bytes:
    return field(tag, value.encode("cp1252") + b"\0")


def u32(value: int) -> bytes:
    return struct.pack("<I", value)


def group(label: bytes, kind: int, data: bytes) -> bytes:
    return b"GRUP" + struct.pack("<I4siII", len(data) + 24, label, kind, 0, 0) + data if data else b""


def bounds(*size: int) -> bytes:
    return field("OBND", struct.pack("<6h", *size))


class Plugin:
    """Records by kind, with form ids given out in order (so the same layout gives the same file)."""

    def __init__(self) -> None:
        self.next = 0x800
        self.count = 0
        self.tops: dict[str, bytes] = {}
        self.named: dict[str, int] = {}

    def new_id(self, name: str = "") -> int:
        form = 0x01000000 | self.next
        self.next += 1
        if name:
            if name in self.named:
                raise LayoutError(f"{name} is used twice")
            self.named[name] = form
        return form

    def record(self, tag: str, form: int, data: bytes, flags: int = 0) -> bytes:
        self.count += 1
        return tag.encode() + struct.pack("<IIIIHH", len(data), flags, form, 0, 15, 0) + data

    def base(self, tag: str, name: str, data: bytes, flags: int = 0) -> int:
        form = self.new_id(name)
        self.tops[tag] = self.tops.get(tag, b"") + self.record(tag, form, text("EDID", name) + data, flags)
        return form

    def file(self) -> bytes:
        order = ["MISC", "ACTI", "DOOR", "CONT", "NPC_", "CLMT", "CELL", "WRLD"]
        assert set(self.tops) <= set(order)
        body, groups = b"", 0
        for tag in order:
            if self.tops.get(tag):
                body += group(tag.encode(), 0, self.tops[tag])
        i = 0
        while i < len(body):  # HEDR counts the groups too
            groups += body[i:i + 4] == b"GRUP"
            i += 24 if body[i:i + 4] == b"GRUP" else 24 + struct.unpack_from("<I", body, i + 4)[0]
        head = field("HEDR", struct.pack("<fII", 1.34, self.count + groups, self.next | 0x01000000))
        head += text("CNAM", "nvts") + text("SNAM", "Test places of nvforever-testsuite. Made by a script.")
        head += text("MAST", MASTER) + field("DATA", bytes(8))
        return b"TES4" + struct.pack("<IIIIHH", len(head), 0, 0, 0, 15, 0) + head + body


def placed(p: Plugin, base: int, at, turn: float = 0.0, name: str = "", kind: str = "REFR", extra: bytes = b"",
           form: int | None = None, flags: int = PERSISTENT) -> bytes:
    """A reference; ``turn`` in degrees clockwise from north, as the game counts."""
    form = form or p.new_id(name)
    data = (text("EDID", name) if name else b"") + field("NAME", u32(base)) + extra
    data += field("DATA", struct.pack("<6f", *at, 0.0, 0.0, math.radians(turn % 360)))
    return p.record(kind, form, data, flags)


class Builder:
    def __init__(self, layout: dict) -> None:
        self.layout = layout
        self.p = Plugin()
        self.tokens: dict[str, int] = {}
        self.doors: dict[str, tuple[int, tuple, float]] = {}  # end -> (ref, where one arrives, facing)
        self.other: dict[str, str] = {}
        for a, b in layout["links"]:
            for x, y in ((a, b), (b, a)):
                if x in self.other:
                    raise LayoutError(f"door {x} is linked twice")
                self.other[x] = y

    # --- things -------------------------------------------------------------

    def token(self, name: str, quest: bool) -> int:
        if name in self.tokens:
            raise LayoutError(f"token {name!r} is used twice; each needs a name of its own")
        self.tokens[name] = self.p.base(
            "MISC", f"NVTSToken{len(self.tokens) + 1:02}",
            bounds(-7, -6, 0, 19, 26, 0) + text("FULL", name) + text("MODL", TAG_MODEL) + text("ICON", TAG_ICON)
            + field("DATA", struct.pack("<if", 0, 0.0)), QUEST_ITEM if quest else 0)
        return self.tokens[name]

    def contents(self, items: dict, suffix: str = "") -> bytes:
        out = b""
        for key, value in items.items():
            if key in ("token", "quest_token"):
                form, count = self.token(value + suffix, key == "quest_token"), 1
            elif key in ITEMS and isinstance(value, int) and value > 0:
                form, count = ITEMS[key], value
            else:
                raise LayoutError(f"unknown item {key!r}: {value!r}; known: token, quest_token, {', '.join(ITEMS)}")
            out += field("CNTO", struct.pack("<Ii", form, count))
        return out

    def body(self, name: str, items: dict, suffix: str = "") -> int:
        """Somebody whose base health is 0: the game lays them out dead."""
        n = sum(1 for k in self.p.named if k.startswith("NVTSBody")) + 1
        data = bounds(-23, -17, 0, 23, 17, 132) + text("FULL", name) + text("MODL", "Characters\\_Male\\Skeleton.NIF")
        data += field("ACBS", bytes.fromhex("100200003200000001000100000064000000000023000000"))
        data += field("VTCK", u32(0x2D)) + field("RNAM", u32(0x19)) + field("EAMT", b"\xff\0")
        data += self.contents(items, suffix)
        data += field("AIDT", bytes.fromhex("0000003200000000000000000000000000000000"))
        data += field("CNAM", u32(0x01945E)) + field("DATA", struct.pack("<i7B", 0, 5, 5, 5, 5, 5, 5, 5))
        data += field("DNAM", bytes([15] * 14 + [0] * 14)) + field("HNAM", u32(0x02BFDC)) + field("LNAM", struct.pack("<f", 0.5))
        data += field("ENAM", u32(0x4256)) + field("HCLR", bytes.fromhex("452e1600"))
        data += field("NAM4", u32(6)) + field("NAM5", b"\xff\0") + field("NAM6", struct.pack("<f", 0)) + field("NAM7", struct.pack("<f", 0))
        return self.p.base("NPC_", f"NVTSBody{n:02}", data)

    def sign(self, words: str, model: str = SIGN_MODEL) -> int:
        n = sum(1 for k in self.p.named if k.startswith("NVTSSign")) + 1
        return self.p.base("ACTI", f"NVTSSign{n:02}", bounds(-26, -7, 0, 28, 4, 141) + text("FULL", words) + text("MODL", model))

    def door(self, end: str, words: str, at, facing: float, arrive) -> None:
        """Reserve a door. ``facing`` is the way one looks when coming out of it."""
        base = self.p.base(
            "DOOR", "NVTSDoor" + "".join(c for c in end if c.isalnum()),
            bounds(-10, -64, 0, 8, 64, 176) + text("FULL", words) + text("MODL", DOOR_MODEL) + field("FNAM", b"\0"))
        self.doors[end] = (self.p.new_id(), arrive, facing)
        self.placed_doors.append((end, base, at, facing))

    def door_refs(self, wanted: list) -> bytes:
        out = b""
        for end, base, at, facing in wanted:
            there = self.other.get(end)
            if there not in self.doors:
                raise LayoutError(f"door {end} leads nowhere; add it to links")
            ref, arrive, way = self.doors[there]
            link = struct.pack("<I6fI", ref, *arrive, 0.0, 0.0, math.radians(way % 360), 0)
            # The model's face looks along x, so it is turned a quarter from the way out.
            out += placed(self.p, base, at, facing + 90, extra=field("XTEL", link), form=self.doors[end][0])
        return out

    # --- rooms --------------------------------------------------------------

    def room_box(self, cell: str, key: str, box: dict) -> bytes:
        p, out = self.p, b""
        wide, long = box["tiles"]
        ox, oy, oz = box.get("offset_units", [0, 0, 0])
        if min(wide, long) < 2:
            raise LayoutError(f"{cell}.{key}: a room needs at least 2 by 2 tiles")

        def where(at, z=0.0):
            x, y = at[0] * METRE, at[1] * METRE
            if not (40 <= x <= wide * TILE - 40 and 40 <= y <= long * TILE - 40):
                raise LayoutError(f"{cell}.{key}: {at} is outside the room ({wide * TILE / METRE:.1f} by {long * TILE / METRE:.1f} m)")
            return ox + x, oy + y, oz + z

        for i in range(wide):
            for j in range(long):
                at = (ox + (i + 0.5) * TILE, oy + (j + 0.5) * TILE, oz)
                west, east, south, north = i == 0, i == wide - 1, j == 0, j == long - 1
                if (west or east) and (south or north):
                    out += placed(p, CORNER, at, CORNER_TURN[(east, north)])
                elif west or east or south or north:
                    out += placed(p, WALL, at, WALL_TURN["n" if north else "e" if east else "s" if south else "w"])
                else:
                    out += placed(p, FLOOR, at) + placed(p, CEILING, (at[0], at[1], oz + TILE))
        for slot, (x, words) in (box.get("doors") or {}).items():
            px = ox + x * METRE
            y = oy + long * TILE - DOOR_INSET
            self.door(f"{cell}.{key}.{slot}", words, (px, y, oz), 180, (px, y - 110, oz + 4))
        for sign in box.get("signs") or []:
            out += placed(p, self.sign(sign["text"]), where(sign["at"]))
        for one in box.get("bodies") or []:
            out += placed(p, self.body(one["name"], one["items"]), where(one["at"]), 90, kind="ACHR")
        if pile := box.get("pile"):
            side = math.ceil(math.sqrt(pile["count"]))
            for n in range(pile["count"]):
                dx, dy = (n % side - (side - 1) / 2) * pile["spacing"], (n // side - (side - 1) / 2) * pile["spacing"]
                at = where([pile["at"][0] + dx, pile["at"][1] + dy])
                out += placed(p, self.body(f"{pile['name']} {n + 1}", pile["items"], f" {n + 1}"), at, 90 * n, kind="ACHR")
        for one in box.get("containers") or []:
            n = sum(1 for k in p.named if k.startswith("NVTSBox")) + 1
            base = p.base("CONT", f"NVTSBox{n:02}", bounds(-11, -33, 0, 11, 33, 23) + text("FULL", one["name"])
                          + text("MODL", BOX_MODEL) + self.contents(one["items"]) + field("DATA", bytes(5)))
            out += placed(p, base, where(one["at"]), 90)
        if "start" in box:
            out += placed(p, HEADING, where(box["start"], 4), 0, name=f"{cell}Start")
        return out

    def rooms(self) -> list[tuple[int, bytes, bytes, list]]:
        out = []
        for name, room in self.layout["rooms"].items():
            if not name.startswith(PREFIX):
                raise LayoutError(f"room {name}: names begin with {PREFIX}")
            self.placed_doors: list = []
            form = self.p.new_id(name)
            refs = b"".join(self.room_box(name, key, box) for key, box in room["boxes"].items())
            light = struct.pack("<12Bffiifff", *[255, 255, 250, 0], *[110, 110, 105, 0], *[0, 0, 0, 0],
                                64.0, 20000.0, 0, 0, 1.0, 20000.0, 1.0)
            data = text("EDID", name) + text("FULL", room["name"]) + field("DATA", b"\x01") + field("XCLL", light)
            data += field("LTMP", u32(0)) + field("LNAM", u32(0x9F)) + field("XNAM", b"\0")
            out.append((form, data, refs, self.placed_doors))
        return out

    # --- the track ----------------------------------------------------------

    def heights(self, t: dict):
        """The ground as a function of the grid point (128 units apart), in units."""
        w, l = t["cells"][0] * 32, t["cells"][1] * 32
        ground = [[t["ground"]] * (w + 1) for _ in range(l + 1)]

        def raise_to(x0, y0, wide, long, f):
            for name, v in (("x", x0), ("y", y0), ("width", wide), ("length", long)):
                if v % 128:
                    raise LayoutError(f"track: {name} {v} is not on the grid of 128")
            if not (0 < x0 and x0 + wide < w * 128 and 0 < y0 and y0 + long < l * 128):
                raise LayoutError(f"track: something at {x0},{y0} reaches past the edge")
            for j in range(y0 // 128, (y0 + long) // 128 + 1):
                for i in range(x0 // 128, (x0 + wide) // 128 + 1):
                    ground[j][i] = t["ground"] + int(f(i * 128 - x0, j * 128 - y0)) // 8 * 8

        rim = t["rim"]
        for j in range(l + 1):
            for i in range(w + 1):
                # One step up, so steep (83 degrees) that a car cannot climb out of the world.
                if min(i, j, w - i, l - j) * 128 < rim["width"]:
                    ground[j][i] = t["ground"] + rim["height"]
        r = t["ramps"]
        for one in r["list"]:
            run = math.ceil(r["height"] / one["rise"]) * 128
            total = 2 * run + r["top"]
            raise_to(one["x"], r["from_y"], r["width"], total,
                     lambda x, y, o=one, n=total: min(r["height"], min(y, n - y) // 128 * o["rise"]))
        b = t["bank"]
        raise_to(b["x"], b["y"], b["width"], b["length"], lambda x, y: x // 128 * b["rise"]
                 * min(1.0, min(y, b["length"] - y) / b["ramp_in"]))
        for one in t["washboards"]:
            raise_to(one["x"], one["y"], one["width"], one["length"],
                     lambda x, y, o=one: o["height"] * (y // 128 % 2))
        for one in t["jumps"]:
            run = one["height"] // 32 * 128
            raise_to(one["x"], one["y"], one["width"], run + 512, lambda x, y, o=one: min(o["height"], y // 128 * 32))
        return ground

    def land(self, ground, cx: int, cy: int, texture: int) -> bytes:
        def h(i, j):
            j, i = min(max(j, 0), len(ground) - 1), min(max(i, 0), len(ground[0]) - 1)
            return ground[j][i]

        x0, y0 = cx * 32, cy * 32
        normals, steps = bytearray(), bytearray()
        before = h(x0, y0)
        first = before
        for j in range(33):
            for i in range(33):
                now = h(x0 + i, y0 + j)
                last = (h(x0, y0 + j - 1) if j else first) if i == 0 else h(x0 + i - 1, y0 + j)
                step = (now - last) // 8
                if not -127 <= step <= 127:
                    raise LayoutError(f"track: too steep at {(x0 + i) * 128},{(y0 + j) * 128}")
                steps += struct.pack("<b", step)
                nx, ny, nz = h(x0 + i - 1, y0 + j) - h(x0 + i + 1, y0 + j), h(x0 + i, y0 + j - 1) - h(x0 + i, y0 + j + 1), 256
                size = math.sqrt(nx * nx + ny * ny + nz * nz)
                normals += struct.pack("<3b", *(round(127 * n / size) for n in (nx, ny, nz)))
        data = field("DATA", u32(0x1F)) + field("VNML", bytes(normals))
        data += field("VHGT", struct.pack("<f", first / 8) + bytes(steps) + bytes(3)) + field("VCLR", b"\xff" * 3267)
        for quarter in range(4):
            data += field("BTXT", struct.pack("<IBBh", texture, quarter, 0, -1))
        return data

    def track(self) -> bytes:
        t, p = self.layout["track"], self.p
        ground = self.heights(t)
        wide, long = t["cells"]
        refs: dict[tuple[int, int], bytes] = {}

        def z(x, y):
            i, j, fx, fy = int(x // 128), int(y // 128), x % 128 / 128, y % 128 / 128
            a, b, c, d = ground[j][i], ground[j][i + 1], ground[j + 1][i], ground[j + 1][i + 1]
            return a * (1 - fx) * (1 - fy) + b * fx * (1 - fy) + c * (1 - fx) * fy + d * fx * fy

        def put(base, x, y, turn=0.0, up=0.0):
            cell = int(x // CELL), int(y // CELL)
            refs[cell] = refs.get(cell, b"") + placed(p, base, (x, y, z(x, y) + up), turn, flags=0)

        def post(words, x, y, turn=0.0):
            put(self.sign(words, POST_MODEL), x, y, turn)

        # Markers stand beside the lanes, outside the way of a car.
        s = t["strip"]
        low, high = s["row"] * CELL, (s["row"] + 1) * CELL
        post("Strip: 0 m", s["from"], low + 512)
        put(CONE, s["from"], high - 512)
        for n in range(1, s["count"] + 1):
            x = s["from"] + n * s["every_m"] * METRE
            post(f"Strip: {n * s['every_m']} m", x, low + 512)
            put(CONE, x, high - 512)
        r = t["ramps"]
        for one in r["list"]:
            post(f"Ramp: {one['name']}", one["x"] - 160, r["from_y"] - 256, 90)
        for one in [t["bank"], *t["washboards"], *t["jumps"]]:
            post(one["name"], one["x"] - 160, one["y"] - 256, 90)
        a = t["slabs"]
        post(a["name"], a["x"] - 160, a["y"] - 256, 90)
        for row in range(a["rows"]):
            for n in range(a["across"]):
                put(SLAB, a["x"] + 102 + n * 204, a["y"] + row * a["row_gap"], up=5)
        a = t["wall"]
        post(a["name"], a["x"] - 160, a["y"] - 768, 90)
        for n in range(a["count"]):
            for level in range(a["high"]):
                put(BARRICADE, a["x"] + 67 + n * 134, a["y"], 90, up=57 * level)
        a = t["circle"]
        post(a["name"] + ": cones at " + ", ".join(str(m) for m in a["radii_m"]) + " m", *a["at"])
        for m in a["radii_m"]:
            for n in range(12):
                angle = math.radians(30 * n)
                put(CONE, a["at"][0] + math.sin(angle) * m * METRE, a["at"][1] + math.cos(angle) * m * METRE)

        d = t["door"]
        dx, dy = d["at"]
        way = math.radians(d["facing"])
        self.placed_doors = []
        self.door(t["cell"], d["name"], (dx, dy, z(dx, dy)), d["facing"],
                  (dx + math.sin(way) * 130, dy + math.cos(way) * 130, z(dx, dy) + 8))
        doors = self.placed_doors

        world = p.new_id(WORLD)
        climate = p.base("CLMT", "NVTSClimate", field("WLST", struct.pack("<IiI", CLEAR_WEATHER, 100, 0))
                         + text("FNAM", "sky\\Sun.dds") + text("GNAM", "sky\\NV_Sunglare.dds") + text("MODL", "Sky\\Stars.nif")
                         + field("TNAM", bytes.fromhex("24306c780083")))
        data = text("EDID", WORLD) + text("FULL", t["name"]) + field("CNAM", u32(climate))
        data += field("NAM2", u32(WATER)) + field("NAM3", u32(WATER)) + field("NAM4", struct.pack("<f", 0))
        data += field("DNAM", struct.pack("<ff", 0.0, -8192.0)) + field("MNAM", bytes(16)) + field("ONAM", struct.pack("<3f", 1, 0, 0))
        data += field("DATA", b"\x13")  # small, no fast travel, no water in the distance
        data += field("NAM0", struct.pack("<ff", 0, 0)) + field("NAM9", struct.pack("<ff", wide * CELL, long * CELL))
        data += field("NNAM", b"\0") + field("XNAM", b"\0")
        out = p.record("WRLD", world, data)

        lasting = p.new_id()
        inner = p.record("CELL", lasting, field("DATA", b"\x02") + field("XCLC", bytes(12)), PERSISTENT)
        inner += group(u32(lasting), 6, group(u32(lasting), 8, self.door_refs(doors)))
        blocks: dict[tuple[int, int], dict[tuple[int, int], bytes]] = {}
        for cy in range(long):
            for cx in range(wide):
                here = [cx, cy] == t["start_cell"]
                form = p.new_id(t["cell"] if here else "")
                cell = (text("EDID", t["cell"]) if here else b"") + field("DATA", b"\x02")
                cell += field("XCLC", struct.pack("<iiI", cx, cy, 0)) + field("LTMP", u32(0)) + field("LNAM", u32(0x9F))
                cell += field("XCLW", bytes.fromhex("ffff7f7f")) + field("XNAM", b"\0")
                texture = ASPHALT if cy == s["row"] else GRAVEL if cy in (2, 3) else SAND
                land = p.record("LAND", p.new_id(), self.land(ground, cx, cy, texture))
                rec = p.record("CELL", form, cell)
                rec += group(u32(form), 6, group(u32(form), 9, land + refs.get((cx, cy), b"")))
                sub = blocks.setdefault((cy // 32, cx // 32), {})
                sub[cy // 8, cx // 8] = sub.get((cy // 8, cx // 8), b"") + rec
        for (by, bx), subs in sorted(blocks.items()):
            inner += group(struct.pack("<hh", by, bx), 4, b"".join(
                group(struct.pack("<hh", sy, sx), 5, d) for (sy, sx), d in sorted(subs.items())))
        return out + group(u32(world), 1, inner)

    # --- all of it ----------------------------------------------------------

    def build(self) -> bytes:
        rooms = self.rooms()
        self.p.tops["WRLD"] = self.track()
        blocks: dict[int, dict[int, bytes]] = {}
        for form, data, refs, doors in rooms:
            cell = self.p.record("CELL", form, data)
            cell += group(u32(form), 6, group(u32(form), 8, self.door_refs(doors) + refs))
            number = form & 0xFFFFFF
            sub = blocks.setdefault(number % 10, {})
            sub[number // 10 % 10] = sub.get(number // 10 % 10, b"") + cell
        self.p.tops["CELL"] = b"".join(
            group(u32(b), 2, b"".join(group(u32(s), 3, d) for s, d in sorted(subs.items())))
            for b, subs in sorted(blocks.items()))
        unused = set(self.other) - set(self.doors)
        if unused:
            raise LayoutError(f"links name doors that do not exist: {', '.join(sorted(unused))}")
        return self.p.file()


WALL_TURN = {"n": 0, "e": 90, "s": 180, "w": 270}
CORNER_TURN = {(False, True): 0, (True, True): 90, (True, False): 180, (False, False): 270}
DOOR_INSET = 20
EYES = 120  # --pos is where the eyes are


def load_layout(path: str = LAYOUT) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError) as exc:
        raise LayoutError(f"{path}: {exc}") from exc


def build(layout: dict) -> bytes:
    try:
        return Builder(layout).build()
    except KeyError as exc:
        raise LayoutError(f"the layout lacks {exc}") from exc
    except (TypeError, AttributeError) as exc:
        raise LayoutError(f"the layout has something of the wrong kind: {exc}") from exc


def places(layout: dict) -> dict[str, str]:
    """Every place one can start in: cell name -> title."""
    return {**{name: room["name"] for name, room in layout["rooms"].items()},
            layout["track"]["cell"]: layout["track"]["name"]}


# --- into a run ------------------------------------------------------------


def wanted(case: dict) -> bool:
    """Whether a case starts in, or goes to, one of these places."""
    return PREFIX in json.dumps([case.get("args"), case.get("console")])


def find(name: str, layout: dict) -> str:
    """``track``, ``loot-range`` or ``NVTSLootRange`` as the cell's own name."""
    known = places(layout)
    key = "".join(c for c in name.lower() if c.isalnum()).removeprefix(PREFIX.lower())
    for cell in known:
        if cell.lower().removeprefix(PREFIX.lower()) == key:
            return cell
    raise LayoutError(f"no test place {name!r}; there are: {', '.join(short(c) for c in known)}")


def short(cell: str) -> str:
    """``NVTSLootRange`` -> ``loot-range``."""
    out = "".join("-" + c.lower() if c.isupper() else c for c in cell.removeprefix(PREFIX))
    return out.strip("-")


def start(cell: str, layout: dict, placed: bool = False) -> list[str]:
    """Arguments that put the player on the marked spot of a place, looking north.

    Without them the engine starts at whichever door it finds first. It looks
    for an outdoor cell in the Mojave unless the world is named, and then
    starts there without a word. ``placed``: the run says where to stand.
    """
    world = ["--world", WORLD] if cell == layout["track"]["cell"] else []
    if placed:
        return world
    if world:
        x, y = layout["track"]["start"]
        z = layout["track"]["ground"]
    else:
        box = next((b for b in layout["rooms"].get(cell, {"boxes": {}})["boxes"].values() if "start" in b), None)
        if not box:
            return []
        x, y, z = (n + o for n, o in zip([box["start"][0] * METRE, box["start"][1] * METRE, 0], box.get("offset_units", [0, 0, 0])))
    return [*world, f"--pos={x:g},{y:g},{z + EYES:g}", "--heading=0"]


def attach(cfg: Config, view: str | None, folder: str, args: list[str], profile: str | None = None,
           mods: list[str] | None = None) -> tuple[str | None, list[str]]:
    """Add the plugin to one run: (profile to start with, further arguments).

    ``args`` are those the run has already; one that starts in a test place
    without saying where gets that place's start.

    With a view it goes into a second profile of that view, so the view itself
    and the player's mods stay as they are. Without one it is a mod layer over
    the bare game, and ``mods`` are mod folders to put there too.
    """
    layout = load_layout()
    data = build(layout)
    first = []
    if "--cell" in args[:-1]:
        first = start(args[args.index("--cell") + 1], layout, any(a.startswith("--pos") for a in args))
    if view:
        profile = profile or cfg.view_profile_name
        mod, new = os.path.join(view, "mods", PROFILE), os.path.join(view, "profiles", PROFILE)
        shutil.rmtree(new, ignore_errors=True)
        shutil.copytree(os.path.join(view, "profiles", profile), new)
        _write(os.path.join(mod, PLUGIN), data)
        with open(os.path.join(new, "modlist.txt"), encoding="utf-8") as fh:
            lines = [l for l in fh.read().splitlines() if l != MO2_HEADER]
        _write(os.path.join(new, "modlist.txt"), "\n".join([MO2_HEADER, f"+{PROFILE}", *lines, ""]).encode())
        with open(os.path.join(new, "plugins.txt"), encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        _write(os.path.join(new, "plugins.txt"), "\n".join([*lines, PLUGIN, ""]).encode())
        return PROFILE, first
    layer = os.path.join(folder, "testcells")
    _write(os.path.join(layer, PLUGIN), data)
    plugins = [n for n in OFFICIAL if os.path.isfile(os.path.join(cfg.data_dir, n))]
    layers = []
    for mod in mods or []:
        if not os.path.isdir(mod):
            raise LayoutError(f"no mod folder {mod}")
        layers += ["--mod-layer", os.path.abspath(mod)]
        plugins += sorted(n for n in os.listdir(mod) if n.lower().endswith((".esp", ".esm")))
    return None, [*first, *layers, "--mod-layer", layer, "--plugins", *plugins, PLUGIN]


def _write(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
