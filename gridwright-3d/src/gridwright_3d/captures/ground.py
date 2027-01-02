"""What a capture shows well, and the ground in it: seen from above, on a grid of squares."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from numpy.typing import NDArray

from gridwright_3d.captures.splats import Splats, depth

CELL = 0.5  # metres, of the ground
BLOCK = 8  # cells along the side of a block, by which the area that is shown well is told
SOFT = 4  # parts of a block, in which its edge fades
MOST = 2048  # cells along a side; the cells of a place wider than a kilometre are larger
FIRM = 0.3  # optical depth: a square that holds back so much light shows something
SHOWN = 0.4  # part of the squares of a block that show something, where the capture is good
WIDEST = 40.0  # metres; what is wider is ground and not a house
STEEPEST = 0.3  # rise per metre up to which a slope is ground
STEP = 0.25  # metres by which ground may differ from the ground next to it
ROOF = 2500.0  # square metres; a smaller plateau that all its surroundings lie below is a roof
PIT = 3.0  # metres; what lies deep below everything within this distance is an error of the capture
LAYER = 1.0  # metres; the splats of the ground lie within this height above the lowest ones
NEAR = 0.35  # metres from the first estimate of the ground, within which a square is ground after all

Heights = NDArray[np.float64]


@dataclass
class Grid:
    """Values at the middles of squares. Row 0 is the south, column 0 the west."""

    west: float
    south: float
    cell: float
    values: Heights

    def index(self, x: NDArray[Any], y: NDArray[Any]) -> tuple[NDArray[np.int64], NDArray[np.int64], NDArray[np.bool_]]:
        """Row and column of each point, and whether it lies on the grid."""
        c, r = (np.floor((v - s) / self.cell).astype(np.int64) for v, s in ((x, self.west), (y, self.south)))
        rows, cols = self.values.shape
        return r.clip(0, rows - 1), c.clip(0, cols - 1), (r >= 0) & (r < rows) & (c >= 0) & (c < cols)

    def at(self, x: NDArray[Any], y: NDArray[Any]) -> Heights:
        """Between the middles of the squares; beyond the grid as at its edge."""
        rows, cols = self.values.shape
        c = ((np.asarray(x, dtype=float) - self.west) / self.cell - 0.5).clip(0, cols - 1)
        r = ((np.asarray(y, dtype=float) - self.south) / self.cell - 0.5).clip(0, rows - 1)
        c0, r0 = np.floor(c).astype(int).clip(max=max(0, cols - 2)), np.floor(r).astype(int).clip(max=max(0, rows - 2))
        c1, r1 = np.minimum(c0 + 1, cols - 1), np.minimum(r0 + 1, rows - 1)
        fc, fr, v = c - c0, r - r0, self.values
        low, high = v[r0, c0] * (1 - fc) + v[r0, c1] * fc, v[r1, c0] * (1 - fc) + v[r1, c1] * fc
        return np.asarray(low * (1 - fr) + high * fr)


def _grid(s: Splats, cell: float) -> Grid:
    """An empty grid over all splats but the few that are far away from the others."""
    low, high = np.percentile(s.at[:, :2].astype(np.float64), [0.5, 99.5], axis=0)
    margin = 0.25 * float((high - low).max()) + cell
    low, high = low - margin, high + margin
    cell = max(cell, float((high - low).max()) / MOST)
    cols, rows = np.ceil((high - low) / cell).astype(int)
    return Grid(float(low[0]), float(low[1]), cell, np.zeros((rows, cols)))


# ---------------------------------------------------------------------- the area
def shown_well(s: Splats) -> Grid:
    """1 where the capture shows the place from near, 0 elsewhere, with a soft edge that has its middle at a half. One
    piece without holes: a pond may be missing."""
    fine = _grid(s, CELL)
    row, col, on = fine.index(s.at[:, 0], s.at[:, 1])
    rows, cols = fine.values.shape
    held = np.bincount((row * cols + col)[on], _holds(s, fine.cell)[on], rows * cols).reshape(rows, cols)
    high, wide = -(-rows // BLOCK), -(-cols // BLOCK)
    firm = np.zeros((high * BLOCK, wide * BLOCK))
    firm[:rows, :cols] = held > FIRM
    parts: Heights = firm.reshape(high, BLOCK, wide, BLOCK).sum(axis=(1, 3))
    share = _box(np.asarray(parts / BLOCK**2, dtype=np.float64), 1)
    good = _grown(_shrunk(share > min(SHOWN, 0.5 * share.max()), 1), 1)  # without single blocks and narrow links
    good = _largest(good) if good.any() else share > 0
    good = ~_largest(np.pad(~good, 1, constant_values=True), corner=True)[1:-1, 1:-1]
    fine_grid = np.pad(good, 1).repeat(SOFT, axis=0).repeat(SOFT, axis=1)
    soft = _box(fine_grid.astype(np.float64), SOFT)
    edge = fine.cell * BLOCK
    return Grid(fine.west - edge, fine.south - edge, edge / SOFT, soft)


def _holds(s: Splats, cell: float) -> Heights:
    """The optical depth of each splat, spread over a square if it is smaller."""
    size = np.sort(s.size, axis=1).astype(np.float64)
    return np.asarray(depth(s) * np.minimum(1, 2 * np.pi * size[:, 1] * size[:, 2] / cell**2))


def _box(v: Heights, reach: int) -> Heights:
    """Means of squares of 2·reach + 1 cells."""
    for axis in (0, 1):
        width = [(reach + 1, reach) if a == axis else (0, 0) for a in (0, 1)]
        sums = np.cumsum(np.pad(v, width), axis=axis)
        n = 2 * reach + 1
        v = (np.take(sums, range(n, sums.shape[axis]), axis) - np.take(sums, range(sums.shape[axis] - n), axis)) / n
    return v


def _grown(m: NDArray[np.bool_], reach: int) -> NDArray[np.bool_]:
    return _extreme(m.astype(np.float64), reach, np.maximum) > 0.5


def _shrunk(m: NDArray[np.bool_], reach: int) -> NDArray[np.bool_]:
    return _extreme(m.astype(np.float64), reach, np.minimum) > 0.5


def _extreme(v: Heights, reach: int, pick: Any) -> Heights:
    """The least or the greatest value of the square of 2·reach + 1 cells around each cell."""
    for axis in (0, 1):
        width = [(reach, reach) if a == axis else (0, 0) for a in (0, 1)]
        v = np.moveaxis(np.pad(v, width, mode="edge"), axis, 0)
        left, done = 2 * reach + 1, 1  # v[k] covers the cells k to k + done - 1
        while done < left:
            by = min(done, left - done)
            v = pick(v[:-by], v[by:])
            done += by
        v = np.moveaxis(v, 0, axis)
    return v


def _largest(m: NDArray[np.bool_], *, corner: bool = False) -> NDArray[np.bool_]:
    """The largest connected part, or the one with the first cell."""
    cells = np.argwhere(m)
    part = connected(cells)
    chosen = part[0] if corner else np.bincount(part).argmax()
    found = np.zeros_like(m)
    found[tuple(cells[part == chosen].T)] = True
    return found


def connected(cells: NDArray[np.int64], heights: Heights | None = None) -> NDArray[np.int64]:
    """The number of the connected part of each cell: those that share a side, in two or in three dimensions, and whose
    heights, if given, differ by no more than a step."""
    low = cells.min(axis=0)
    size = [int(n) for n in cells.max(axis=0) - low + 2]
    steps = np.cumprod([1, *size[:0:-1]])[::-1].astype(np.int64)
    key = (cells - low) @ steps
    order = np.argsort(key)
    key = key[order]
    pairs = []
    for step in steps:
        k = np.searchsorted(key, key + step).clip(max=len(key) - 1)
        there = np.flatnonzero(key[k] == key + step)
        pair = np.stack([there, k[there]], axis=-1)
        if heights is not None:
            pair = pair[np.abs(np.diff(heights[order][pair], axis=1)[:, 0]) <= STEP]
        pairs.append(pair)
    a, b = np.concatenate(pairs).T
    part = np.arange(len(key))
    while len(a):  # both ends take the smaller number, and every cell that of the cell its number names
        least = np.minimum(part[a], part[b])
        for end in (a, b):
            np.minimum.at(part, part[end], least)
        while (part != part[part]).any():
            part = part[part]
        apart = part[a] != part[b]
        a, b = a[apart], b[apart]
    found = np.empty(len(key), dtype=np.int64)
    found[order] = np.unique(part, return_inverse=True)[1]
    return found


def outline(area: Grid, most: int = 24) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    """The edge of the area, and the smallest shape without dents around it that has at most so many corners. Both
    anticlockwise."""
    from rasterio.features import shapes
    from rasterio.transform import Affine

    grid = Affine(area.cell, 0, area.west, 0, area.cell, area.south)
    found = shapes((area.values > 0.5).astype(np.uint8), mask=area.values > 0.5, transform=grid)
    rings = [np.array(shape["coordinates"][0])[:-1] for shape, _ in found]
    ring = max(rings, key=lambda r: abs(_twice_the_area(r)))
    ring = ring if _twice_the_area(ring) > 0 else ring[::-1]
    return [(x, y) for x, y in _simple(ring, area.cell * 1.5).tolist()], _hull(ring, most)


def _twice_the_area(ring: NDArray[Any]) -> float:
    x, y = ring.T
    return float(x @ np.roll(y, -1) - y @ np.roll(x, -1))


def _simple(ring: NDArray[Any], away: float) -> NDArray[Any]:
    """Without the corners that lie less than so far from a straight line between others (Douglas and Peucker)."""
    far = int(np.argmax(((ring - ring[0]) ** 2).sum(axis=1)))
    keep = {0, far}
    closed = np.concatenate([ring, ring[:1]])
    waiting = [(0, far), (far, len(ring))]
    while waiting:
        a, b = waiting.pop()
        if b - a < 2:
            continue
        along = closed[b] - closed[a]
        length = float(np.hypot(*along)) or 1.0
        apart = closed[a + 1 : b] - closed[a]
        off = np.abs(apart[:, 0] * along[1] - apart[:, 1] * along[0]) / length
        k = int(np.argmax(off))
        if off[k] > away:
            keep.add(a + 1 + k)
            waiting += [(a, a + 1 + k), (a + 1 + k, b)]
    return ring[sorted(keep)]


def _hull(points: NDArray[Any], most: int) -> list[tuple[float, float]]:
    """The corners of the shape without dents around the points. Corners that change least are left out."""

    def left(a: Any, b: Any, c: Any) -> float:
        return float((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]))

    ordered = sorted({(float(x), float(y)) for x, y in points})
    halves = []
    for row in (ordered, ordered[::-1]):
        half: list[tuple[float, float]] = []
        for p in row:
            while len(half) > 1 and left(half[-2], half[-1], p) <= 0:
                half.pop()
            half.append(p)
        halves.append(half[:-1])
    hull = halves[0] + halves[1]
    while len(hull) > most:
        n = len(hull)
        hull.pop(min(range(n), key=lambda k: left(hull[k - 1], hull[k], hull[(k + 1) % n])))
    return hull


# ---------------------------------------------------------------------- the ground
def ground(s: Splats) -> Grid:
    """The height of the ground: the lowest surface, without what stands on it. Gaps are filled from their edges."""
    grid = _grid(s, CELL)
    lowest = _lowest(s, grid)
    reach = round(PIT / grid.cell)
    around = _extreme(_extreme(lowest, reach, np.fmax), reach, np.fmin)
    firm = np.where(lowest < around - LAYER, np.nan, lowest)
    first = filled(np.where(_without_roofs(firm, _is_ground(firm, grid.cell), grid.cell), firm, np.nan))
    # between houses that stand close together the ground was taken for a pit
    near = np.where(np.abs(lowest - first) < NEAR, lowest, np.nan)
    grid.values = filled(_median3(_median3(near)))
    return grid


def _lowest(s: Splats, grid: Grid) -> Heights:
    """The height of the lowest thing in every square that holds back light; NaN where there is nothing.

    Some faint splats always lie under a surface, and the surface that the photos show is near the top of its splats.
    """
    row, col, on = grid.index(s.at[:, 0], s.at[:, 1])
    rows, cols = grid.values.shape
    key, holds, z = (row * cols + col)[on], _holds(s, grid.cell)[on], s.at[on, 2].astype(np.float64)
    order = np.lexsort((z, key))
    key, holds, z = key[order], holds[order], z[order]
    cells, first = np.unique(key, return_index=True)
    sums = np.cumsum(holds)
    before, total = (sums - holds)[first], np.add.reduceat(holds, first)
    bottom = np.searchsorted(sums, before + np.minimum(FIRM, 0.3 * total)).clip(max=len(z) - 1)
    # the last splat of the square within a layer above the bottom
    places = key + (z - z.min()) / (np.ptp(z) + 2 * LAYER)
    top = np.searchsorted(places, cells + (z[bottom] + LAYER - z.min()) / (np.ptp(z) + 2 * LAYER)) - 1
    under = np.where(bottom > first, sums[bottom] - holds[bottom], before)
    surface = np.searchsorted(sums, under + 0.75 * (sums[top] - under)).clip(max=len(z) - 1)
    found = np.full(rows * cols, np.nan)
    enough = total > FIRM / 6
    found[cells[enough]] = z[surface[enough]]
    return found.reshape(rows, cols)


def _is_ground(lowest: Heights, cell: float) -> NDArray[np.bool_]:
    """Leaves out what stands on the ground: growing windows open the surface, and what falls out of it stood on it."""
    keep, surface = np.isfinite(lowest), lowest
    before, reach, widest = 0, 1, round(WIDEST / cell / 2)
    while before < widest:
        opened = _extreme(_extreme(surface, reach, np.fmin), reach, np.fmax)
        keep &= ~(surface - opened > STEP + STEEPEST * (reach - before) * cell)
        surface = np.fmin(surface, opened)
        before, reach = reach, min(max(reach + 1, reach * 3 // 2), widest)
    return keep


def _without_roofs(surface: Heights, keep: NDArray[np.bool_], cell: float) -> NDArray[np.bool_]:
    """Leaves out wide roofs: plateaus without a ramp, from which it goes down on all sides."""
    cells = np.argwhere(keep)
    if not len(cells):
        return keep
    part = connected(cells, surface[keep])
    of = np.full(surface.shape, -1)
    of[keep] = part
    count = int(part.max()) + 1
    down, up = np.zeros(count), np.zeros(count)
    for axis in (0, 1):
        for apart in (1, 2, 3):  # squares on an edge are often unknown
            a, b = np.moveaxis(surface, axis, 0), np.moveaxis(of, axis, 0)
            step = np.where((b[apart:] >= 0) & (b[:-apart] >= 0), a[apart:] - a[:-apart], 0)
            for sign, high, low in ((1, b[apart:], b[:-apart]), (-1, b[:-apart], b[apart:])):
                edge = sign * step > LAYER
                down += np.bincount(high[edge], minlength=count)
                up += np.bincount(low[edge], minlength=count)
    size = np.bincount(part) * cell**2
    roof = (size < ROOF) & (down > 2 * up) & (down > 0)
    found = keep.copy()
    found[keep] = ~roof[part]
    return found


def _median3(v: Heights) -> Heights:
    """Of each cell and its neighbours, where the cell has a value."""
    p = np.pad(v, 1, constant_values=np.nan)
    rows, cols = v.shape
    near = np.stack([p[1 + i : 1 + i + rows, 1 + j : 1 + j + cols] for i in (-1, 0, 1) for j in (-1, 0, 1)])
    near.sort(axis=0)  # NaN last
    middle = (np.isfinite(near).sum(axis=0).clip(1) - 1) // 2
    return np.where(np.isfinite(v), np.take_along_axis(near, middle[None], 0)[0], np.nan)


def filled(v: Heights) -> Heights:
    """Without gaps: every gap gets a smooth surface from what surrounds it."""
    known = np.isfinite(v)
    if known.all() or not known.any():
        return np.where(known, v, 0.0)
    rows, cols = v.shape
    p = np.pad(np.where(known, v, 0.0), ((0, rows % 2), (0, cols % 2)))
    w = np.pad(known.astype(np.float64), ((0, rows % 2), (0, cols % 2)))
    sums, weight = (a[::2, ::2] + a[::2, 1::2] + a[1::2, ::2] + a[1::2, 1::2] for a in (p, w))
    if weight.shape == v.shape:  # a single cell
        return np.where(known, v, 0.0)
    coarse = filled(np.where(weight > 0, sums / np.maximum(weight, 1), np.nan))
    fine = Grid(0.0, 0.0, 2.0, coarse)
    y, x = np.meshgrid(np.arange(rows) + 0.5, np.arange(cols) + 0.5, indexing="ij")
    return np.where(known, v, fine.at(x, y))
