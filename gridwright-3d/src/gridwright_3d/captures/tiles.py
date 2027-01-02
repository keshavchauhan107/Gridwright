"""Cuts a capture into tiles with several levels of detail: glTF files with KHR_gaussian_splatting (docs/captures.md).

A capture has millions of splats, a laptop draws some hundred thousand. So the splats are put into a tree: its leaves
hold them as they were made, up to 16,384 each, and every tile above holds a coarser copy of all that is below it, in
which the splats of a small cube have become one. A viewer takes coarse tiles for what is far.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass, field, fields
from typing import Any

import numpy as np
from numpy.typing import NDArray

from gridwright_3d.captures.clean import mass
from gridwright_3d.captures.splats import C0, Splats, quaternion
from gridwright_3d.gltf import FLOAT, SHORT, UBYTE, USHORT, Glb

LIMIT = 16_384  # splats of a tile: a viewer can give every tile the same room, 128 by 128 splats
CUT_OFF = 3.0  # standard deviations up to which a splat is drawn, says the standard
WIDER = 1.55  # what a merged splat is enlarged by, so that no gaps open between neighbours
STEP = 1 / 256  # of colours: files with few different numbers pack better
POINTS = 0
PAIRS = ((0, 0), (0, 1), (0, 2), (1, 1), (1, 2), (2, 2))


@dataclass
class Tile:
    name: str  # one more digit per level: "0", then "00" to "03", …
    count: int
    error: float  # metres: size of the cubes that became one splat; 0 where all splats are as they were made
    box: tuple[float, float, float, float, float, float]  # least x, y, z, then greatest, with all that is drawn
    children: list[Tile] = field(default_factory=list)

    def __iter__(self) -> Iterator[Tile]:
        yield self
        for child in self.children:
            yield from child


@dataclass
class Sums:
    """Splats, or what became of several of them: middle, spread and colour are means by weight."""

    at: NDArray[np.float64]
    spread: NDArray[np.float64]  # xx, xy, xz, yy, yz, zz
    colour: NDArray[np.float64]
    weight: NDArray[np.float64]  # what can be seen of them
    mass: NDArray[np.float64]  # the light they hold back


def cut(splats: Splats, light: NDArray[Any] | None = None) -> Iterator[tuple[Tile, bytes]]:
    """Every tile with its file, children before their parent, so the last one is the root. ``light`` tells for each
    splat how much of it can be seen."""
    held = mass(splats)
    seen = held if light is None else held * light
    leaves = max(1, math.ceil(len(splats) / LIMIT))
    for tile, data, _ in _cut(splats, held, seen, np.arange(len(splats)), "0", leaves):
        yield tile, data


def _cut(
    s: Splats, held: NDArray[Any], seen: NDArray[Any], rows: NDArray[np.int64], name: str, leaves: int
) -> Iterator[tuple[Tile, bytes, Sums]]:
    if leaves == 1:
        own = s.take(rows)
        tile, data = _tile(own, name, 0.0)
        wide = (v.astype(np.float64) for v in (own.at, own.covariance(), own.colour, seen[rows], held[rows]))
        yield tile, data, Sums(*wide)
        return
    children: list[Tile] = []
    below: list[Sums] = []
    parts = [p for half in _halve(s.at, rows, leaves) for p in _halve(s.at, *half)]
    for k, (part, count) in enumerate(parts):
        for tile, data, sums in _cut(s, held, seen, part, f"{name}{k}", count):
            yield tile, data, sums
        children.append(tile)
        below.append(sums)
    together = Sums(*(np.concatenate([getattr(b, f.name) for b in below]) for f in fields(Sums)))
    merged, cube = merge(together, LIMIT)
    tile, data = _tile(drawn(merged), name, cube)
    low = np.min([c.box[:3] for c in [tile, *children]], axis=0)
    high = np.max([c.box[3:] for c in [tile, *children]], axis=0)
    tile.box = (*low.tolist(), *high.tolist())
    tile.children = children
    yield tile, data, merged


def _halve(at: NDArray[Any], rows: NDArray[np.int64], leaves: int) -> list[tuple[NDArray[np.int64], int]]:
    """Two parts beside each other, in proportion to the leaves they get: so all leaves are filled alike."""
    if leaves == 1:
        return [(rows, 1)]
    low, high = np.percentile(at[rows[:: max(1, len(rows) // 20_000)]], [2, 98], axis=0)
    axis = int(np.argmax(high - low))
    first = leaves // 2
    k = len(rows) * first // leaves
    order = np.argpartition(at[rows, axis], k)
    return [(rows[order[:k]], first), (rows[order[k:]], leaves - first)]


# ---------------------------------------------------------------------- coarser copies
def merge(s: Sums, most: int) -> tuple[Sums, float]:
    """At most so many, one for all that lie in the same cube, and the size of the cubes."""
    low = s.at.min(axis=0)
    span = float((s.at.max(axis=0) - low).max()) or 1.0

    def cells(cube: float) -> NDArray[np.int64]:
        c = ((s.at - low) / cube).astype(np.int64)
        return np.asarray(((c[:, 0] << 21 | c[:, 1]) << 21) | c[:, 2])

    fits, cube = span * 2, span / 256
    for _ in range(12):  # the number of cubes changes with a power of their size, of about two
        count = len(np.unique(cells(cube)))
        if count <= most:
            fits = min(fits, cube)
            if count > 0.9 * most:
                break
        cube = min(max(cube * (count / (0.95 * most)) ** 0.45, cube / 4), cube * 4)
        if count <= most and cube >= fits:
            break
    _, index = np.unique(cells(fits), return_inverse=True)
    count = int(index.max()) + 1

    weight = np.bincount(index, s.weight, count)

    def mean(values: NDArray[Any]) -> NDArray[np.float64]:
        sums = np.stack([np.bincount(index, v * s.weight, count) for v in values.T], axis=-1)
        return np.asarray(sums / weight[:, None])

    middle = mean(s.at)
    apart = s.at - middle[index]
    spread = mean(s.spread + np.stack([apart[:, i] * apart[:, j] for i, j in PAIRS], axis=-1))
    return Sums(middle, spread, mean(s.colour), weight, np.bincount(index, s.mass, count)), float(fits)


def drawn(s: Sums) -> Splats:
    """Splats that look from afar like what was summed up."""
    values, axes = np.linalg.eigh(s.spread[:, [0, 1, 2, 1, 3, 4, 2, 4, 5]].reshape(-1, 3, 3))
    axes[np.linalg.det(axes) < 0, :, 0] *= -1  # a rotation, not a mirror
    size = np.sqrt(values.clip(1e-8)) * WIDER
    opacity = -np.expm1(-s.mass / (size[:, 1] * size[:, 2]))
    return Splats(*(np.asarray(v, dtype=np.float32) for v in (s.at, quaternion(axes), size, opacity, s.colour)))


# ---------------------------------------------------------------------- files
def _tile(s: Splats, name: str, error: float) -> tuple[Tile, bytes]:
    reach = np.minimum(np.sqrt(s.covariance()[:, [0, 3, 5]]) * CUT_OFF, 25)  # of each splat along x, y and z
    low, high = (s.at - reach).min(axis=0), (s.at + reach).max(axis=0)
    tile = Tile(name, len(s), round(error, 4), (*np.round(low, 3).tolist(), *np.round(high, 3).tolist()))
    return tile, glb(s)


def glb(s: Splats) -> bytes:
    """A tile as glTF: 40 bytes per splat. Places and sizes are whole numbers of a small step, the scale of the node."""
    s = s.take(_near_each_other(s.at))
    low = s.at.min(axis=0).astype(np.float64)
    step = max(float((s.at.max(axis=0) - low).max()), float(s.size.max()), 0.001) / 65535
    n = len(s)
    half = math.sqrt(0.5)
    out = Glb()

    def column(
        values: NDArray[Any], component: int, kind: str, *, normalized: bool = False, bounds: bool = False
    ) -> int:
        view = out.view(values.tobytes(), stride=values.itemsize * values.shape[1], target=34962)
        width = {"SCALAR": 1, "VEC3": 3, "VEC4": 4}[kind]
        return out.accessor(
            view, component, n, kind, normalized=normalized, bounds=values[:, :width] if bounds else None
        )

    def padded(values: NDArray[Any], kind: str, width: int) -> NDArray[Any]:
        found = np.zeros((n, width), dtype=kind)  # rows are multiples of 4 bytes
        found[:, : values.shape[1]] = values
        return found

    # glTF has y up: x east, y up, z south. A quarter turn about x does that to the rotations too
    places = np.round((s.at - low) / step)
    places = np.stack([places[:, 0], places[:, 2], np.round((s.at[:, 1].max() - s.at[:, 1]) / step)], axis=-1)
    x, y, z, w = s.turn.T
    turn = np.stack([x - w, y + z, z - y, w + x], axis=-1) * half
    coefficient = (np.round(s.colour / STEP) * STEP - 0.5) / C0
    name = "KHR_gaussian_splatting"
    attributes = {
        "POSITION": column(padded(places, "<u2", 4), USHORT, "VEC3", bounds=True),
        f"{name}:ROTATION": column(np.round(turn * 32767).astype("<i2"), SHORT, "VEC4", normalized=True),
        f"{name}:SCALE": column(padded(np.round(s.size / step).clip(1, 65535), "<u2", 4), USHORT, "VEC3"),
        f"{name}:OPACITY": column(
            padded(np.round(s.opacity[:, None] * 255), "u1", 4), UBYTE, "SCALAR", normalized=True
        ),
        f"{name}:SH_DEGREE_0_COEF_0": column(coefficient.astype("<f4"), FLOAT, "VEC3"),
    }
    kernel = {"kernel": "ellipse", "colorSpace": "srgb_rec709_display"}
    out.add("meshes", {"primitives": [{"mode": POINTS, "attributes": attributes, "extensions": {name: kernel}}]})
    corner = [float(low[0]), float(low[2]), -float(s.at[:, 1].max())]
    out.add("nodes", {"mesh": 0, "translation": corner, "scale": [step] * 3})
    out.json["scenes"], out.json["scene"] = [{"nodes": [0]}], 0
    out.json["extensionsUsed"] = out.json["extensionsRequired"] = [name, "KHR_mesh_quantization"]
    return out.to_bytes()


def _near_each_other(at: NDArray[Any]) -> NDArray[np.int64]:
    """An order in which neighbours follow each other (Morton): the file packs better, and the graphics card finds
    in its memory what it needs next."""
    low = at.min(axis=0)
    cells = ((at - low) / (float((at.max(axis=0) - low).max()) or 1.0) * 1023).astype(np.uint64)
    key = np.zeros(len(at), dtype=np.uint64)
    for bit in range(10):
        for k in range(3):
            key |= (cells[:, k] >> np.uint64(bit) & np.uint64(1)) << np.uint64(3 * bit + k)
    return np.argsort(key, kind="stable")
