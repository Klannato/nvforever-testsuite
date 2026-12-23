"""Screenshot comparison without third-party packages.

ImageMagick's ``compare`` is used when it is installed (it is much faster);
otherwise PNG files are read here. The engine writes 8-bit RGB(A) PNGs.
"""
from __future__ import annotations

import math
import re
import shutil
import struct
import subprocess
import zlib
from array import array

CHANNELS = {0: 1, 2: 3, 4: 2, 6: 4}


class ImageError(ValueError):
    pass


def png_size(path: str) -> tuple[int, int]:
    with open(path, "rb") as fh:
        head = fh.read(24)
    if head[:8] != b"\x89PNG\r\n\x1a\n" or head[12:16] != b"IHDR":
        raise ImageError(f"{path}: not a PNG file")
    return struct.unpack(">II", head[16:24])


def read_png(path: str) -> tuple[int, int, int, bytes]:
    """(width, height, channels, samples) of an 8-bit, non-interlaced PNG."""
    with open(path, "rb") as fh:
        data = fh.read()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ImageError(f"{path}: not a PNG file")
    at, packed, head = 8, [], None
    while at + 8 <= len(data):
        size, tag = struct.unpack_from(">I4s", data, at)
        chunk = data[at + 8 : at + 8 + size]
        if tag == b"IHDR":
            head = struct.unpack(">IIBBBBB", chunk)
        elif tag == b"IDAT":
            packed.append(chunk)
        elif tag == b"IEND":
            break
        at += 12 + size
    if head is None:
        raise ImageError(f"{path}: no image header")
    width, height, depth, colour, _comp, _filt, interlace = head
    if depth != 8 or colour not in CHANNELS or interlace:
        raise ImageError(f"{path}: only 8-bit, non-interlaced grey/RGB PNGs are supported")
    channels = CHANNELS[colour]
    try:
        raw = zlib.decompress(b"".join(packed))
    except zlib.error as exc:
        raise ImageError(f"{path}: damaged image data ({exc})") from exc
    stride = width * channels
    if len(raw) < (stride + 1) * height:
        raise ImageError(f"{path}: image data is cut short")
    out = bytearray()
    before = bytearray(stride)
    for y in range(height):
        start = y * (stride + 1)
        row = bytearray(raw[start + 1 : start + 1 + stride])
        _unfilter(raw[start], row, before, channels, path)
        out += row
        before = row
    return width, height, channels, bytes(out)


def _unfilter(kind: int, row: bytearray, up: bytearray, bpp: int, path: str) -> None:
    if kind == 0:
        return
    if kind == 1:
        for i in range(bpp, len(row)):
            row[i] = (row[i] + row[i - bpp]) & 255
    elif kind == 2:
        row[:] = bytes([(a + b) & 255 for a, b in zip(row, up)])
    elif kind == 3:
        for i in range(len(row)):
            left = row[i - bpp] if i >= bpp else 0
            row[i] = (row[i] + ((left + up[i]) >> 1)) & 255
    elif kind == 4:
        for i in range(len(row)):
            a, b, c = (row[i - bpp], up[i], up[i - bpp]) if i >= bpp else (0, up[i], 0)
            pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
            row[i] = (row[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
    else:
        raise ImageError(f"{path}: unknown PNG row filter {kind}")


def _colour_planes(path: str) -> tuple[int, int, list[bytes]]:
    width, height, channels, data = read_png(path)
    colours = channels - 1 if channels in (2, 4) else channels  # leave alpha out
    return width, height, [data[c::channels] for c in range(colours)]


def rmse(a: str, b: str) -> float:
    """Root-mean-square difference of two images, 0 (same) to 1; ImageError if they cannot be compared."""
    size_a, size_b = png_size(a), png_size(b)
    if size_a != size_b:
        raise ImageError(f"sizes differ: {size_a[0]}x{size_a[1]} and {size_b[0]}x{size_b[1]}")
    value = _magick_rmse(a, b)
    if value is not None:
        return value
    _w, _h, planes_a = _colour_planes(a)
    _w, _h, planes_b = _colour_planes(b)
    if len(planes_a) != len(planes_b):
        raise ImageError("one image is grey and the other is in colour")
    total = 0
    for one, two in zip(planes_a, planes_b):
        if one != two:
            total += sum(d * d for d in map(int.__sub__, array("B", one), array("B", two)))
    return math.sqrt(total / (len(planes_a) * len(planes_a[0]))) / 255


def _magick_rmse(a: str, b: str) -> float | None:
    """The same figure from ImageMagick, or None when it is absent or gives none."""
    if shutil.which("magick"):
        cmd = ["magick", "compare"]
    elif shutil.which("compare"):
        cmd = ["compare"]
    else:
        return None
    try:
        out = subprocess.run(
            [*cmd, "-metric", "RMSE", a, b, "null:"], capture_output=True, text=True, timeout=120
        )
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"\(([0-9.eE+-]+)\)", out.stderr + out.stdout)
    return float(m.group(1)) if m and out.returncode in (0, 1) else None


def one_colour_share(path: str) -> float:
    """Per cent of the view that is one colour: 100 for a black or empty frame.

    The same measure as the engine's NVF_PLAY_TEST_SHOT_FLATNESS aid: every
    fourth pixel each way of the top four fifths (the HUD is below that),
    colours rounded to 8 levels.
    """
    width, height, planes = _colour_planes(path)
    counts: dict[tuple[int, ...], int] = {}
    for y in range(0, max(1, height * 4 // 5), 4):
        for pixel in zip(*(p[y * width : (y + 1) * width : 4] for p in planes)):
            key = tuple(v >> 3 for v in pixel)
            counts[key] = counts.get(key, 0) + 1
    return 100 * max(counts.values()) / sum(counts.values())
