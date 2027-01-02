"""Reads the files that programs for Gaussian splats write.

========  ==========================================================  ==============================================
PLY       Table of 32-bit numbers, as the first program wrote it      Brush, Nerfstudio, Postshot, Scaniverse, …
SPZ       Compact, by Niantic, versions 2 to 4                        Scaniverse, 8th Wall
SOG       Pictures (WebP) in a ZIP file, by PlayCanvas, 2 and 3       SuperSplat, splat-transform
========  ==========================================================  ==============================================

A file is known by its content, not by its name.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
import zlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Any, BinaryIO

import numpy as np
from numpy.typing import NDArray

from gridwright_3d.captures.splats import C0, Floats, Splats
from gridwright_3d.errors import InvalidRequest

MOST = 30_000_000  # splats in a file; a large outdoor capture has 5 million
BLOCK = 500_000  # rows that are read together
PLY_TYPES = {
    "char": "i1", "int8": "i1", "uchar": "u1", "uint8": "u1", "short": "i2", "int16": "i2", "ushort": "u2",
    "uint16": "u2", "int": "i4", "int32": "i4", "uint": "u4", "uint32": "u4", "float": "f4", "float32": "f4",
    "double": "f8", "float64": "f8",
}  # fmt: skip
PLY_NEEDED = ("x", "y", "z", "opacity", *(f"f_dc_{k}" for k in range(3)), *(f"scale_{k}" for k in range(3)),
              *(f"rot_{k}" for k in range(4)))  # fmt: skip
SPZ_HARMONICS = (0, 9, 24, 45, 72)  # bytes per splat after the base colour, by degree
SPZ_COLOUR = 0.15
DAMAGED = (ValueError, KeyError, IndexError, TypeError, OSError, EOFError, zlib.error, zipfile.BadZipFile)


Shading = Callable[[Floats], Floats]  # the weight of each harmonic -> what it adds to the colour of each splat


@dataclass
class SplatFile:
    """What a file holds, in its own axes. ``splats`` have the part of their colour that is the same from all sides."""

    splats: Splats
    shading: Shading | None = None  # the other part

    def seen(self, looks: NDArray[Any]) -> Splats:
        """The splats with the mean of the colours that they show in these directions: unit vectors from the eye."""
        s = self.splats
        if self.shading is None:
            return s
        weights = harmonics(looks).mean(axis=0).astype(np.float32)
        return Splats(s.at, s.turn, s.size, s.opacity, s.colour + self.shading(weights))


def harmonics(looks: NDArray[Any]) -> NDArray[np.float64]:
    """The spherical harmonics of degree 1 to 3, in the order and with the signs of the first program for splats."""
    x, y, z = np.asarray(looks, dtype=np.float64).reshape(-1, 3).T
    xx, yy, zz = x * x, y * y, z * z
    found = [
        -0.4886025119029199 * y,
        0.4886025119029199 * z,
        -0.4886025119029199 * x,
        1.0925484305920792 * x * y,
        -1.0925484305920792 * y * z,
        0.31539156525252005 * (2 * zz - xx - yy),
        -1.0925484305920792 * x * z,
        0.5462742152960396 * (xx - yy),
        -0.5900435899266435 * y * (3 * xx - yy),
        2.890611442640554 * x * y * z,
        -0.4570457994644658 * y * (4 * zz - xx - yy),
        0.3731763325901154 * z * (2 * zz - 3 * xx - 3 * yy),
        -0.4570457994644658 * x * (4 * zz - xx - yy),
        1.445305721320277 * z * (xx - yy),
        -0.5900435899266435 * x * (xx - 3 * yy),
    ]
    return np.stack(found, axis=-1)


def read_splats(path: Path) -> SplatFile:
    """The splats of a file. Rows with broken numbers are left out."""
    try:
        with path.open("rb") as file:
            start = file.read(4)
            file.seek(0)
            if start[:3] == b"ply":
                found = _ply(file, path)
            elif start[:2] == b"\x1f\x8b" or start == b"NGSP":
                found = _spz(file.read())
            elif start == b"PK\x03\x04":
                found = _sog(file)
            else:
                raise InvalidRequest("This is no file with Gaussian splats: PLY, SPZ and SOG can be read")
    except DAMAGED as exc:
        raise InvalidRequest(f"The file with the splats is damaged ({type(exc).__name__}: {exc})") from exc
    s, shading = found.splats, found.shading
    length = np.linalg.norm(s.turn, axis=1)
    good = np.isfinite(s.opacity) & np.isfinite(length) & (length > 1e-6)
    for rows in (s.at, s.size, s.colour):
        good &= np.isfinite(rows).all(axis=1)
    if not good.any():
        raise InvalidRequest("The file has no splats")
    s.turn = (s.turn / np.where(good, length, 1.0)[:, None]).astype(np.float32)
    if good.all():
        return found
    return SplatFile(s.take(good), None if shading is None else lambda weights: shading(weights)[good])


def _checked(count: int) -> int:
    if not 0 < count <= MOST:
        raise InvalidRequest(f"The file has {count:,} splats; between 1 and {MOST:,} can be read")
    return count


# ---------------------------------------------------------------------- PLY
def _ply(file: BinaryIO, path: Path) -> SplatFile:
    lines: list[str] = []
    while not lines or lines[-1] != "end_header":
        text = file.readline(1000)
        if not text or len(lines) > 2000:
            raise ValueError("the header does not end")
        lines.append(text.decode("ascii", "replace").strip())
    if "format binary_little_endian 1.0" not in lines:
        raise InvalidRequest("Only binary PLY files (little endian) can be read")
    elements = [m.groups() for line in lines if (m := re.fullmatch(r"element (\S+) (\d+)", line))]
    if not elements or elements[0][0] != "vertex":
        raise InvalidRequest(
            "This PLY file is packed in a way of its own. Export it as an ordinary PLY, SPZ or SOG file"
        )
    first = next(k for k, line in enumerate(lines) if line.startswith("element vertex")) + 1
    fields = []
    for line in lines[first:]:
        if not (m := re.fullmatch(r"property (\S+) (\S+)", line)):
            break
        fields.append((m[2], "<" + PLY_TYPES[m[1]]))
    names = {name for name, _ in fields}
    if missing := [n for n in PLY_NEEDED if n not in names]:
        raise InvalidRequest(
            f"This PLY file has no Gaussian splats ({', '.join(missing[:4])} missing). Is it a point cloud?"
        )
    offset, count, row = file.tell(), _checked(int(elements[0][1])), np.dtype(fields)
    if path.stat().st_size < offset + count * row.itemsize:
        raise ValueError("it is shorter than its header says")

    def blocks() -> Iterator[tuple[slice, NDArray[Any]]]:
        """The file is not kept in memory: with all harmonics it has 62 columns."""
        rows = np.memmap(path, row, mode="r", offset=offset, shape=(count,))
        for k in range(0, count, BLOCK):
            yield slice(k, k + BLOCK), rows[k : k + BLOCK]

    def columns(*wanted: str) -> Floats:
        out = np.empty((count, len(wanted)), dtype=np.float32)
        for part, block in blocks():
            for k, name in enumerate(wanted):
                out[part, k] = block[name]
        return out

    each = sum(n.startswith("f_rest_") for n in names) // 3

    def shading(weights: Floats) -> Floats:
        out = np.zeros((count, 3), dtype=np.float32)
        for part, block in blocks():
            for c in range(3):  # all of red, then all of green, then all of blue
                for k, weight in enumerate(weights[:each]):
                    out[part, c] += weight * block[f"f_rest_{c * each + k}"]
        return out

    splats = Splats(
        at=columns("x", "y", "z"),
        turn=columns("rot_1", "rot_2", "rot_3", "rot_0"),
        size=np.exp(columns("scale_0", "scale_1", "scale_2")),
        opacity=(1 / (1 + np.exp(-columns("opacity")[:, 0].clip(-50, 50)))).astype(np.float32),
        colour=(0.5 + C0 * columns("f_dc_0", "f_dc_1", "f_dc_2")).astype(np.float32),
    )
    return SplatFile(splats, shading if each else None)


# ---------------------------------------------------------------------- SPZ
def _spz(data: bytes) -> SplatFile:
    if data[:2] == b"\x1f\x8b":
        head = zlib.decompressobj(31).decompress(data, 16)
        most = 16 + _checked(int.from_bytes(head[8:12], "little")) * (20 + SPZ_HARMONICS[-1])
        data = zlib.decompressobj(31).decompress(data, most)  # never more than so many splats can take
    version, count = int.from_bytes(data[4:8], "little"), _checked(int.from_bytes(data[8:12], "little"))
    if data[:4] != b"NGSP" or not 2 <= version <= 4:
        raise InvalidRequest(f"SPZ files of version {version} cannot be read, only 2 to 4")
    degree, fraction, streams = data[12], data[13], data[15]
    harmonic = SPZ_HARMONICS[degree]
    sizes = [count * 9, count, count * 3, count * 3, count * (3 if version == 2 else 4), count * harmonic]
    sizes = sizes if harmonic else sizes[:-1]
    if version < 4:
        ends = [16, *(16 + int(e) for e in np.cumsum(sizes))]
        parts = [data[a:b] for a, b in pairwise(ends)]
    else:
        import zstandard

        table = int.from_bytes(data[16:20], "little")
        at, parts = table + 16 * streams, []
        for k, size in enumerate(sizes):
            packed = int.from_bytes(data[table + 16 * k : table + 16 * k + 8], "little")
            unpack = zstandard.ZstdDecompressor().decompressobj(write_size=size)
            parts.append(unpack.decompress(data[at : at + packed]))
            at += packed
    if any(len(p) != s for p, s in zip(parts, sizes, strict=True)):
        raise ValueError("it is shorter than its header says")
    places, alphas, colours, scales, turns = (np.frombuffer(p, dtype=np.uint8) for p in parts[:5])
    b = places.reshape(-1, 3, 3).astype(np.int32)
    fixed = (b[..., 0] | b[..., 1] << 8 | b[..., 2] << 16) << 8 >> 8  # 24 bits with their sign
    if version == 2:
        xyz = turns.reshape(-1, 3).astype(np.float32) / 127.5 - 1
        turn = np.concatenate([xyz, np.sqrt((1 - (xyz**2).sum(axis=1, keepdims=True)).clip(0))], axis=1)
    else:
        turn = _smallest_three(turns.view("<u4"))
    splats = Splats(
        at=(fixed / 2.0**fraction).astype(np.float32),
        turn=turn.astype(np.float32),
        size=np.exp(scales.reshape(-1, 3).astype(np.float32) / 16 - 10),
        opacity=(alphas / 255).astype(np.float32),
        colour=(0.5 + C0 / SPZ_COLOUR * (colours.reshape(-1, 3).astype(np.float32) / 255 - 0.5)).astype(np.float32),
    )
    if not harmonic:
        return SplatFile(splats)
    rest = np.frombuffer(parts[5], dtype=np.uint8).reshape(count, harmonic // 3, 3)

    def shading(weights: Floats) -> Floats:
        out = np.empty((count, 3), dtype=np.float32)
        used = min(len(weights), harmonic // 3)
        for k in range(0, count, BLOCK):
            values = (rest[k : k + BLOCK, :used].astype(np.float32) - 128) / 128
            out[k : k + BLOCK] = np.einsum("k,nkc->nc", weights[:used], values)
        return out

    return SplatFile(splats, shading)


def _smallest_three(packed: NDArray[np.uint32]) -> NDArray[np.float32]:
    """Quaternions without their largest component: its number in 2 bits, then a sign and 9 bits for each other one."""
    found = np.zeros((len(packed), 4), dtype=np.float32)
    largest, left = packed >> 30, packed.copy()
    for k in (3, 2, 1, 0):
        here = largest != k
        part = left[here]
        found[here, k] = np.where(part >> 9 & 1, -1, 1) * (part & 511) / 511 * np.sqrt(0.5)
        left[here] = part >> 10
    found[np.arange(len(found)), largest] = np.sqrt((1 - (found**2).sum(axis=1)).clip(0))
    return found


# ---------------------------------------------------------------------- SOG
def _sog(file: BinaryIO) -> SplatFile:
    from PIL import Image

    with zipfile.ZipFile(file) as archive:
        inside = {i.filename.rsplit("/", 1)[-1]: i for i in archive.infolist()}
        if "meta.json" not in inside or inside["meta.json"].file_size > 4_000_000:
            raise InvalidRequest("This ZIP file is no SOG file: meta.json is missing")
        meta: dict[str, Any] = json.loads(archive.read(inside["meta.json"]))
        version, count = meta.get("version"), _checked(int(meta.get("count", 0)))
        if version not in (2, 3):
            raise InvalidRequest(f"SOG files of version {version or 1} cannot be read, only 2 and 3")

        def picture(name: str, pixels: int = count) -> NDArray[np.uint8]:
            """The first so many pixels: red, green, blue, alpha."""
            entry = inside[name]
            if entry.file_size > 8 * pixels + 100_000:
                raise ValueError(f"{name} is too large")
            with Image.open(io.BytesIO(archive.read(entry)), formats=("WEBP",)) as image:
                if not pixels <= image.width * image.height <= 4 * pixels + 100_000:
                    raise ValueError(f"{name} has the wrong size")
                return np.asarray(image.convert("RGBA")).reshape(-1, 4)[:pixels]

        low, high = (picture(n)[:, :3].astype(np.uint32) for n in meta["means"]["files"])
        turns = picture(meta["quats"]["files"][0])
        sizes = picture(meta["scales"]["files"][0])[:, :3]
        colours = picture(meta["sh0"]["files"][0])
        shading = None
        rest: dict[str, Any] = meta.get("shN") or {}
        if each := {1: 3, 2: 8, 3: 15}.get(rest.get("bands", 0)):
            # every splat has a row of a palette, whose picture is 64 rows wide
            rows = _checked(int(rest["count"]))
            coded = picture(rest["files"][0], rows * each)[:, :3].reshape(rows, each, 3)
            label = picture(rest["files"][1]).astype(np.int64)
            row = label[:, 0] | label[:, 1] << 8 | (label[:, 2] << 16 if version == 3 else 0)
            shading = _from_palette(np.array(rest["codebook"], dtype=np.float32)[coded], row)
    least, most = (np.array(meta["means"][k], dtype=np.float64) for k in ("mins", "maxs"))
    logs = least + (most - least) * ((low | high << 8) / 65535)
    alpha = colours[:, 3].astype(np.float32)
    splats = Splats(
        at=(np.sign(logs) * np.expm1(np.abs(logs))).astype(np.float32),
        turn=_ball(turns) if version == 3 else _tagged(turns),
        size=np.exp(np.array(meta["scales"]["codebook"], dtype=np.float32))[sizes],
        opacity=np.asarray(((alpha / 204) ** 2).clip(0, 1) if version == 3 else alpha / 255, dtype=np.float32),
        colour=(0.5 + C0 * np.array(meta["sh0"]["codebook"], dtype=np.float32))[colours[:, :3]].astype(np.float32),
    )
    return SplatFile(splats, shading)


def _from_palette(palette: Floats, row: NDArray[np.int64]) -> Shading:
    if row.max() >= len(palette):
        raise ValueError("a splat has a colour that is not in the palette")

    def shading(weights: Floats) -> Floats:
        return np.asarray(np.einsum("k,nkc->nc", weights[: palette.shape[1]], palette)[row], dtype=np.float32)

    return shading


def _ball(pixels: NDArray[np.uint8]) -> NDArray[np.float32]:
    """Version 3: a point in the unit ball, whose direction is the axis and whose length the angle of the rotation."""
    p = (pixels[:, :3].astype(np.float32) - 128) / 127
    length = np.linalg.norm(p, axis=1)
    angle = np.pi / 2 * length
    factor = np.where(length > 1e-9, np.sin(angle) / np.maximum(length, 1e-9), np.pi / 2)
    return np.concatenate([p * factor[:, None], np.cos(angle)[:, None]], axis=1).astype(np.float32)


def _tagged(pixels: NDArray[np.uint8]) -> NDArray[np.float32]:
    """Version 2: three components, and in alpha which one was left out, in the order w, x, y, z."""
    three = (pixels[:, :3].astype(np.float32) / 255 * 2 - 1) / np.sqrt(2)
    left_out = pixels[:, 3].astype(int) - 252
    wxyz = np.zeros((len(pixels), 4), dtype=np.float32)
    for k in range(4):
        here = np.flatnonzero(left_out == k)
        others = [c for c in range(4) if c != k]
        wxyz[here[:, None], others] = three[here]
        wxyz[here, k] = np.sqrt((1 - (three[here] ** 2).sum(axis=1)).clip(0))
    wxyz[left_out < 0] = (1, 0, 0, 0)
    return wxyz[:, [1, 2, 3, 0]]
