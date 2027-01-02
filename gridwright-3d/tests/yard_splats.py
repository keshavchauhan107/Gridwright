"""A made-up place out of Gaussian splats: a sloping lawn, a house, a pole, and dirt far above and below. Metres,
x east, y north, z up. It can be written as the three kinds of files that programs for splats exchange."""

from __future__ import annotations

import gzip
import io
import json
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray
from PIL import Image

from gridwright_3d.captures.splats import C0, Splats

HALF = 30.0  # metres from the middle to the edge
HOUSE = (-12.0, 4.0, 10.0, 8.0, 6.0)  # west, south, width, depth, height
POLE = (12.0, -9.0, 9.0)  # east, north, height
GREEN, GREY, BROWN = (0.30, 0.45, 0.20), (0.60, 0.60, 0.62), (0.40, 0.28, 0.16)


def ground_at(x: Any, y: Any) -> Any:
    return 0.03 * np.asarray(x) - 0.01 * np.asarray(y)


def yard() -> Splats:
    rng = np.random.default_rng(4)
    parts = []

    def put(at: Any, size: tuple[float, float, float], colour: tuple[float, float, float]) -> None:
        at = np.asarray(at, dtype=np.float32)
        n = len(at)
        turn = np.tile(np.array([0, 0, 0, 1], dtype=np.float32), (n, 1))
        parts.append(
            (at, turn, np.tile(np.float32(size), (n, 1)), np.full(n, 0.95), np.tile(np.float32(colour), (n, 1)))
        )

    x, y = (v.ravel() for v in np.meshgrid(*[np.arange(-HALF, HALF, 0.3)] * 2))
    x, y = (v + rng.uniform(-0.1, 0.1, len(v)) for v in (x, y))
    west, south, wide, deep, high = HOUSE
    inside = (x > west) & (x < west + wide) & (y > south) & (y < south + deep)
    x, y = x[~inside], y[~inside]
    put(np.stack([x, y, ground_at(x, y)], axis=-1), (0.2, 0.2, 0.02), GREEN)

    u, v = (w.ravel() for w in np.meshgrid(np.arange(0, wide, 0.25), np.arange(0, deep, 0.25)))
    put(np.stack([west + u, south + v, np.full(len(u), high)], axis=-1), (0.2, 0.2, 0.02), GREY)
    for length, side in ((wide, 0.0), (wide, deep)):
        u, z = (w.ravel() for w in np.meshgrid(np.arange(0, length, 0.25), np.arange(-0.4, high, 0.25)))
        put(np.stack([west + u, np.full(len(u), south + side), z], axis=-1), (0.2, 0.02, 0.2), GREY)
    for side in (0.0, wide):
        u, z = (w.ravel() for w in np.meshgrid(np.arange(0, deep, 0.25), np.arange(-0.4, high, 0.25)))
        put(np.stack([np.full(len(u), west + side), south + u, z], axis=-1), (0.02, 0.2, 0.2), GREY)

    z = np.arange(0, POLE[2], 0.1)
    foot = float(ground_at(*POLE[:2]))
    put(np.stack([np.full(len(z), POLE[0]), np.full(len(z), POLE[1]), foot + z], axis=-1), (0.1, 0.1, 0.1), BROWN)
    put([(3.0, 3.0, 70.0), (-5.0, 8.0, 75.0), (4.0, -8.0, -60.0)], (0.5, 0.5, 0.5), GREY)
    at, turn, size, opacity, colour = (np.concatenate(p).astype(np.float32) for p in zip(*parts, strict=True))
    return Splats(at, turn, size, opacity, colour)


# ---------------------------------------------------------------------- files
def write_ply(path: Path, s: Splats, rest: NDArray[Any] | None = None) -> Path:
    """``rest``: the harmonics of each splat above the first, by colour and then by number (n, 3, k)."""
    names = ["x", "y", "z", "f_dc_0", "f_dc_1", "f_dc_2"]
    columns = [s.at, (s.colour - 0.5) / C0]
    if rest is not None:
        names += [f"f_rest_{k}" for k in range(rest.shape[1] * rest.shape[2])]
        columns.append(rest.reshape(len(s), -1))
    names += ["opacity", "scale_0", "scale_1", "scale_2", "rot_0", "rot_1", "rot_2", "rot_3"]
    opacity = s.opacity.clip(1e-6, 1 - 1e-6)
    columns += [np.log(opacity / (1 - opacity))[:, None], np.log(s.size), s.turn[:, [3, 0, 1, 2]]]
    head = [
        "ply",
        "format binary_little_endian 1.0",
        f"element vertex {len(s)}",
        *(f"property float {n}" for n in names),
    ]
    path.write_bytes("\n".join([*head, "end_header\n"]).encode() + np.hstack(columns).astype("<f4").tobytes())
    return path


def write_spz(path: Path, s: Splats, version: int = 3) -> Path:
    fraction = 10
    fixed = np.round(s.at * 2.0**fraction).astype("<i4")
    places = fixed.view(np.uint8).reshape(len(s), 3, 4)[:, :, :3]
    colour = ((s.colour - 0.5) / C0 * 0.15 + 0.5) * 255
    size = (np.log(s.size) + 10) * 16
    if version == 2:
        q = s.turn * np.where(s.turn[:, 3:] < 0, -1, 1)
        turn = np.round((q[:, :3] + 1) * 127.5).clip(0, 255).astype(np.uint8).tobytes()
    else:
        largest = np.abs(s.turn).argmax(axis=1)
        q = s.turn * np.where(np.take_along_axis(s.turn, largest[:, None], 1) < 0, -1, 1)
        packed = largest.astype(np.uint32)
        for k in range(4):
            part = np.round(np.abs(q[:, k]) / np.sqrt(0.5) * 511).clip(0, 511).astype(np.uint32)
            packed = np.where(largest == k, packed, packed << 10 | (q[:, k] < 0).astype(np.uint32) << 9 | part)
        turn = packed.astype("<u4").tobytes()
    head = b"NGSP" + version.to_bytes(4, "little") + len(s).to_bytes(4, "little") + bytes([0, fraction, 0, 0])
    small = [np.round(v).clip(0, 255).astype(np.uint8).tobytes() for v in (s.opacity * 255, colour, size)]
    path.write_bytes(gzip.compress(head + places.tobytes() + b"".join(small) + turn))
    return path


def write_sog(path: Path, s: Splats) -> Path:
    """Version 2, without the harmonics above the first."""
    side = int(np.ceil(np.sqrt(len(s))))

    def picture(values: NDArray[Any]) -> bytes:
        pixels = np.full((side * side, 4), 255, dtype=np.uint8)
        pixels[: len(s), : values.shape[1]] = values
        out = io.BytesIO()
        Image.fromarray(pixels.reshape(side, side, 4)).save(out, "WEBP", lossless=True, exact=True)
        return out.getvalue()

    def coded(values: NDArray[Any]) -> tuple[list[float], NDArray[np.uint8]]:
        book = np.linspace(values.min(), values.max() + 1e-6, 256)
        step = (values - book[0]) / (book[1] - book[0])
        return book.tolist(), np.round(step).clip(0, 255).astype(np.uint8)

    logs = np.sign(s.at) * np.log1p(np.abs(s.at))
    low, high = logs.min(axis=0).astype(np.float64), logs.max(axis=0).astype(np.float64)
    whole = np.round((logs - low) / (high - low) * 65535).astype(np.uint32)
    sizes, size = coded(np.log(s.size))
    colours, colour = coded((s.colour - 0.5) / C0)
    wxyz = s.turn[:, [3, 0, 1, 2]]
    largest = np.abs(wxyz).argmax(axis=1)
    wxyz = wxyz * np.where(np.take_along_axis(wxyz, largest[:, None], 1) < 0, -1, 1)
    others = np.array([[c for c in range(4) if c != k] for k in largest])
    three = np.round((np.take_along_axis(wxyz, others, 1) * np.sqrt(2) + 1) / 2 * 255)
    meta = {
        "version": 2,
        "count": len(s),
        "means": {"mins": low.tolist(), "maxs": high.tolist(), "files": ["means_l.webp", "means_u.webp"]},
        "scales": {"codebook": sizes, "files": ["scales.webp"]},
        "quats": {"files": ["quats.webp"]},
        "sh0": {"codebook": colours, "files": ["sh0.webp"]},
    }
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("meta.json", json.dumps(meta))
        archive.writestr("means_l.webp", picture(whole & 255))
        archive.writestr("means_u.webp", picture(whole >> 8))
        archive.writestr("scales.webp", picture(size))
        archive.writestr("quats.webp", picture(np.column_stack([three, 252 + largest])))
        archive.writestr("sh0.webp", picture(np.column_stack([colour, np.round(s.opacity * 255)])))
    return path
