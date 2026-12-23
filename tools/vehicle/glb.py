"""Write and check the .glb models that NVForever's vehicle API loads.

Everything here is in game units and game axes (x right, y forward, z up, z = 0
at the ground, 70 units to a metre). glTF's axes (y up, forward -z) are only met
inside :func:`write`.

A drivable model is one node named ``car`` that holds ``chassis``, the four
wheels and, if it has one, ``steering_wheel``. Each part's pivot is the point it
turns about: a wheel's pivot is its hub. The mod moves ``car`` as a whole and
turns the parts by name.
"""

from __future__ import annotations

import json
import math
import struct
import sys
from dataclasses import dataclass, field

WHEELS = ("wheel_fl", "wheel_fr", "wheel_rl", "wheel_rr")
STEERING = "steering_wheel"

# What NVForever 0.10.1 accepts in one model (engine/nvforever codemod_gltf.rs).
MAX_BYTES = 16 * 1024 * 1024
MAX_NODES = 256
MAX_PRIMITIVES = 256
MAX_VERTICES = 200_000
MAX_INDICES = 600_000
MAX_TEXTURES = 32
MAX_TEXTURE_SIZE = 2048

Vec = tuple[float, float, float]


class ModelError(ValueError):
    pass


@dataclass
class Material:
    name: str
    color: Vec = (1.0, 1.0, 1.0)
    metallic: float = 0.0
    roughness: float = 0.8
    emissive: Vec = (0.0, 0.0, 0.0)
    texture: bytes | None = None  # PNG
    alpha_test: float | None = None
    double_sided: bool = False


@dataclass
class Mesh:
    """Triangles of one material: parallel lists, three indices to a triangle."""

    positions: list[Vec] = field(default_factory=list)
    normals: list[Vec] = field(default_factory=list)
    uvs: list[tuple[float, float]] = field(default_factory=list)
    colors: list[Vec] = field(default_factory=list)
    indices: list[int] = field(default_factory=list)

    def add(self, positions, normals, uvs, triangles, colors=None) -> None:
        base = len(self.positions)
        self.positions += positions
        self.normals += normals
        self.uvs += uvs
        self.colors += colors or [(1.0, 1.0, 1.0)] * len(positions)
        self.indices += [base + i for tri in triangles for i in tri]

    def triangles(self) -> list[tuple[int, int, int]]:
        it = iter(self.indices)
        return list(zip(it, it, it))


@dataclass
class Part:
    """One node: its pivot in the car's space and its meshes about that pivot."""

    pivot: Vec = (0.0, 0.0, 0.0)
    meshes: dict[str, Mesh] = field(default_factory=dict)  # by material name

    def mesh(self, material: str) -> Mesh:
        return self.meshes.setdefault(material, Mesh())

    def bounds(self) -> tuple[Vec, Vec]:
        pts = [p for m in self.meshes.values() for p in m.positions]
        if not pts:
            raise ModelError("a part has no triangles")
        lo = tuple(min(p[i] for p in pts) + self.pivot[i] for i in range(3))
        hi = tuple(max(p[i] for p in pts) + self.pivot[i] for i in range(3))
        return lo, hi


def _axes(p) -> Vec:
    return (p[0], p[2], -p[1])


def write(path: str, parts: dict[str, Part], materials: list[Material]) -> None:
    """Write the parts as one .glb, wrapped in a ``car`` node."""
    blob = bytearray()
    views, accessors, meshes, images, textures = [], [], [], [], []

    def view(data: bytes, target: int | None = None) -> int:
        blob.extend(b"\0" * (-len(blob) % 4))
        entry = {"buffer": 0, "byteOffset": len(blob), "byteLength": len(data)}
        if target:
            entry["target"] = target
        blob.extend(data)
        views.append(entry)
        return len(views) - 1

    def accessor(rows, kind: str, bounds: bool = False) -> int:
        flat = [v for row in rows for v in row]
        entry = {
            "bufferView": view(struct.pack(f"<{len(flat)}f", *flat), 34962),
            "componentType": 5126,
            "count": len(rows),
            "type": kind,
        }
        if bounds:
            entry["min"] = [min(r[i] for r in rows) for i in range(3)]
            entry["max"] = [max(r[i] for r in rows) for i in range(3)]
        accessors.append(entry)
        return len(accessors) - 1

    gltf_materials = []
    for m in materials:
        pbr = {"baseColorFactor": [*m.color, 1.0], "metallicFactor": m.metallic, "roughnessFactor": m.roughness}
        if m.texture:
            images.append({"bufferView": view(m.texture), "mimeType": "image/png"})
            textures.append({"source": len(images) - 1, "sampler": 0})
            pbr["baseColorTexture"] = {"index": len(textures) - 1}
        entry = {"name": m.name, "pbrMetallicRoughness": pbr, "emissiveFactor": list(m.emissive)}
        if m.alpha_test is not None:
            entry |= {"alphaMode": "MASK", "alphaCutoff": m.alpha_test}
        if m.double_sided:
            entry["doubleSided"] = True
        gltf_materials.append(entry)
    index_of = {m.name: i for i, m in enumerate(materials)}

    nodes = [{"name": "car", "children": list(range(1, len(parts) + 1))}]
    for name, part in parts.items():
        primitives = []
        for material, mesh in part.meshes.items():
            if not mesh.indices:
                continue
            attributes = {
                "POSITION": accessor([_axes(p) for p in mesh.positions], "VEC3", bounds=True),
                "NORMAL": accessor([_axes(n) for n in mesh.normals], "VEC3"),
                "TEXCOORD_0": accessor(mesh.uvs, "VEC2"),
            }
            if any(c != (1.0, 1.0, 1.0) for c in mesh.colors):
                attributes["COLOR_0"] = accessor(mesh.colors, "VEC3")
            wide = len(mesh.positions) > 65535
            packed = struct.pack(f"<{len(mesh.indices)}{'I' if wide else 'H'}", *mesh.indices)
            accessors.append({
                "bufferView": view(packed, 34963),
                "componentType": 5125 if wide else 5123,
                "count": len(mesh.indices),
                "type": "SCALAR",
            })
            primitives.append({"attributes": attributes, "indices": len(accessors) - 1, "material": index_of[material]})
        meshes.append({"name": name, "primitives": primitives})
        nodes.append({"name": name, "mesh": len(meshes) - 1, "translation": list(_axes(part.pivot))})

    doc = {
        "asset": {"version": "2.0", "generator": "nvforever-testsuite tools/vehicle"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": nodes,
        "meshes": meshes,
        "materials": gltf_materials,
        "accessors": accessors,
        "bufferViews": views,
        "buffers": [{"byteLength": len(blob) + -len(blob) % 4}],
    }
    if images:
        doc |= {"images": images, "textures": textures, "samplers": [{"wrapS": 10497, "wrapT": 10497}]}
    text = json.dumps(doc, separators=(",", ":")).encode()
    text += b" " * (-len(text) % 4)
    blob.extend(b"\0" * (-len(blob) % 4))
    with open(path, "wb") as fh:
        fh.write(struct.pack("<4sII", b"glTF", 2, 28 + len(text) + len(blob)))
        fh.write(struct.pack("<I4s", len(text), b"JSON") + text)
        fh.write(struct.pack("<I4s", len(blob), b"BIN\0") + blob)


def _read(path: str) -> tuple[dict, bytes]:
    with open(path, "rb") as fh:
        data = fh.read()
    if data[:4] != b"glTF" or len(data) < 28:
        raise ModelError(f"{path} is not a .glb file")
    size = struct.unpack_from("<I", data, 12)[0]
    return json.loads(data[20 : 20 + size]), data[28 + size :]


def _check_wheels(doc: dict) -> tuple[list[str], list[str]]:
    errors, facts = [], []
    nodes, accessors = doc.get("nodes", []), doc.get("accessors", [])
    parent = {c: i for i, n in enumerate(nodes) for c in n.get("children", [])}
    by_name = {n.get("name"): i for i, n in enumerate(nodes)}
    for name in WHEELS:
        i = by_name.get(name)
        if i is None:
            errors.append(f"no node named {name}")
            continue
        if parent.get(i) != by_name.get("car"):
            errors.append(f"{name} must be a direct child of 'car'")
        if nodes[i].get("rotation", [0, 0, 0, 1]) != [0, 0, 0, 1]:
            errors.append(f"{name} is turned; apply its rotation, or it will spin about the wrong axis")
        if "mesh" not in nodes[i]:
            errors.append(f"{name} has no mesh of its own")
            continue
        boxes = [accessors[p["attributes"]["POSITION"]] for p in doc["meshes"][nodes[i]["mesh"]]["primitives"]]
        lo = [min(b["min"][k] for b in boxes) for k in range(3)]
        hi = [max(b["max"][k] for b in boxes) for k in range(3)]
        off = max(abs(lo[1] + hi[1]), abs(lo[2] + hi[2])) / 2
        if off > 0.05 * (hi[1] - lo[1]):
            errors.append(f"{name}'s pivot is {off:.1f} units off its hub, so it would wobble")
        x, up, back = nodes[i].get("translation", [0, 0, 0])
        facts.append(f"{name}: hub ({x:.1f}, {-back:.1f}, {up:.1f}), radius {(hi[1] - lo[1]) / 2:.1f}")
        side, end = (-1 if name[-1] == "l" else 1), (1 if name[-2] == "f" else -1)
        if x * side <= 0 or -back * end <= 0:
            errors.append(f"{name} is not at the {'front' if end > 0 else 'rear'} {'left' if side < 0 else 'right'}")
    return errors, facts


def check(path: str) -> tuple[list[str], list[str]]:
    """(errors, facts) of a model somebody made: would it load, and would it drive?"""
    doc, blob = _read(path)
    errors, facts = [], []
    nodes, accessors = doc.get("nodes", []), doc.get("accessors", [])
    primitives = [p for m in doc.get("meshes", []) for p in m["primitives"]]
    counts = {
        "nodes": (len(nodes), MAX_NODES),
        "mesh parts": (len(primitives), MAX_PRIMITIVES),
        "vertices": (sum(accessors[p["attributes"]["POSITION"]]["count"] for p in primitives), MAX_VERTICES),
        "indices": (sum(accessors[p["indices"]]["count"] for p in primitives if "indices" in p), MAX_INDICES),
        "textures": (len(doc.get("textures", [])), MAX_TEXTURES),
        "bytes": (len(blob), MAX_BYTES),
    }
    for what, (n, most) in counts.items():
        facts.append(f"{what}: {n} of {most}")
        if n > most:
            errors.append(f"{n} {what}; the engine takes {most}")
    extensions = [e for e in doc.get("extensionsRequired", []) if e != "KHR_texture_transform"]
    if extensions:
        errors.append(f"needs {', '.join(extensions)}, which the engine does not read (export without compression)")
    for i, image in enumerate(doc.get("images", [])):
        if "bufferView" not in image:
            errors.append(f"image {i} is outside the file; export with images embedded")
            continue
        at = doc["bufferViews"][image["bufferView"]].get("byteOffset", 0)
        if blob[at : at + 4] == b"\x89PNG":
            w, h = struct.unpack_from(">II", blob, at + 16)
            if max(w, h) > MAX_TEXTURE_SIZE:
                errors.append(f"image {i} is {w}x{h}; the engine takes {MAX_TEXTURE_SIZE}")

    top = doc.get("scenes", [{}])[doc.get("scene", 0)].get("nodes", [])
    if [nodes[i].get("name") for i in top] != ["car"]:
        errors.append("the scene's only top node must be named 'car' and hold every part")
    elif any(nodes[top[0]].get(k) for k in ("rotation", "scale", "translation", "matrix")):
        errors.append("'car' must sit at the origin, unturned and at scale 1 (apply its transform)")
    wheel_errors, wheel_facts = _check_wheels(doc)
    if STEERING not in {n.get("name") for n in nodes}:
        wheel_facts.append("no steering_wheel node (allowed: nothing turns in the cab)")
    return errors + wheel_errors, facts + wheel_facts


def write_measurements(
    path: str, mod_id: str, prefix: str, name: str, asset: str, parts: dict[str, Part], steering_axis: Vec | None
) -> None:
    """The Luau file that tells the mod the model's size, so both always agree."""
    lo, hi = parts["chassis"].bounds()
    lines = [
        "-- Written by tools/vehicle: the measurements of the model in assets/. Game units",
        "-- (70 to a metre), x right, y forward, z up from the ground. Build the model again",
        "-- instead of editing this file.",
        "CAR = {",
        f"    id = {json.dumps(mod_id)}, -- as in codemod.toml, like the prefix",
        f"    prefix = {json.dumps(prefix)},",
        f"    name = {json.dumps(name)},",
        f"    asset = {json.dumps(asset)},",
        "    wheels = {",
    ]
    for wheel in WHEELS:
        w_lo, w_hi = parts[wheel].bounds()
        x, y, z = parts[wheel].pivot
        radius = (w_hi[2] - w_lo[2]) / 2
        lines.append(f'        {{ name = "{wheel}", x = {x:.2f}, y = {y:.2f}, z = {z:.2f}, radius = {radius:.2f} }},')
    lines += [
        "    },",
        f"    hull_min = {{ x = {lo[0]:.2f}, y = {lo[1]:.2f}, z = {lo[2]:.2f} }},",
        f"    hull_max = {{ x = {hi[0]:.2f}, y = {hi[1]:.2f}, z = {hi[2]:.2f} }},",
    ]
    if steering_axis:
        n = math.sqrt(sum(a * a for a in steering_axis))
        x, y, z = (a / n for a in steering_axis)
        lines.append(f"    steering_axis = {{ x = {x:.4f}, y = {y:.4f}, z = {z:.4f} }},")
    lines.append("}")
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: python tools/vehicle/glb.py MODEL.glb   (checks a model for the vehicle mod)", file=sys.stderr)
        return 2
    try:
        errors, facts = check(sys.argv[1])
    except (OSError, ValueError, KeyError, IndexError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for fact in facts:
        print(f"      {fact}")
    for error in errors:
        print(f"FAIL  {error}")
    print("this model is ready to drive" if not errors else f"{len(errors)} problem(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
