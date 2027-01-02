"""Prepares the splats of a capture: as thick as the trainer saw them, only where the place is shown well, and without
those that nobody would miss."""

from __future__ import annotations

from typing import Any

import numpy as np
from numpy.typing import NDArray

from gridwright_3d.captures.ground import Grid, connected
from gridwright_3d.captures.splats import Floats, Splats, depth

BLUR = 0.3  # square pixels by which programs that train splats widen them when they draw them
CELL = 0.3  # metres; splats in a column this thin are taken to be behind each other
DEEP = 30.0  # metres below the ground: trainers put large splats under thin grass, which give it its colour
ABOVE = 5.0  # metres above the highest thing that stands on the ground, from which on it is dirt in the sky
LOOKS = [(0.0, 90.0), *((45.0 * k, 40.0) for k in range(8)), *((60.0 * k, 8.0) for k in range(6))]  # azimuth, height


def widened(s: Splats, pixel: float) -> Splats:
    """As thick as in training, where a pixel of the photos covered so many metres.

    While a splat is trained, it is never drawn thinner than about half a pixel. The file does not say so, and seen from
    nearer than the photos were taken the thin splats would leave gaps.
    """
    size = np.sqrt(s.size**2 + BLUR * pixel**2, dtype=np.float32)
    return Splats(s.at, s.turn, size, s.opacity, s.colour)


def pixel_size(s: Splats) -> float:
    """What a pixel of the photos covered, if nobody says it: most splats become about as wide as one."""
    strong = s.opacity > 0.5
    sizes = np.sort(s.size[strong if strong.any() else slice(None)], axis=1)
    return 0.85 * float(np.median(sizes[:, 1]))


def cropped(s: Splats, inside: Grid, floor: Grid) -> Splats:
    """What stands where ``inside`` is above a half, or lies there; it fades out towards the edge."""
    x, y = s.at[:, 0], s.at[:, 1]
    up = s.at[:, 2] - floor.at(x, y)
    share = ((inside.at(x, y) - 0.5) / 0.45).clip(0, 1)
    fade = share * share * (3 - 2 * share)
    keep = np.flatnonzero((fade > 0.02) & (up > -DEEP))
    keep = keep[up[keep] < _highest(s.take(keep), up[keep]) + ABOVE]
    found = s.take(keep)
    found.opacity = (found.opacity * fade[keep]).astype(np.float32)
    return found


def _highest(s: Splats, up: NDArray[Any]) -> float:
    """How high the highest thing is that stands on the ground, told by cubes with splats that touch each other."""
    edge = max(1.0, float(np.ptp(s.at[:, :2], axis=0).max()) / 1000)
    cube = np.floor(np.column_stack([s.at[:, :2] - s.at[:, :2].min(axis=0), up + DEEP]) / edge).astype(np.int64)
    key, row = np.unique(
        ((cube[:, 0] << 21 | cube[:, 1]) << 21) | cube[:, 2].clip(0, (1 << 21) - 1), return_inverse=True
    )
    firm = key[np.bincount(row, depth(s) * np.minimum(1, s.size.max(axis=1) ** 2 * 6 / edge**2)) > 0.05]
    if not len(firm):
        return float(up.max(initial=0))
    cells = np.stack([firm >> 42, firm >> 21 & ((1 << 21) - 1), firm & ((1 << 21) - 1)], axis=-1)
    part = connected(cells)
    low = np.full(part.max() + 1, np.inf)
    np.minimum.at(low, part, cells[:, 2] * edge - DEEP)
    return float(cells[low[part] < 1.5 * edge, 2].max(initial=0) + 1) * edge - DEEP


def mass(s: Splats) -> NDArray[np.float64]:
    """How much light a splat holds back altogether: its optical depth times the area it covers (without 2π)."""
    sizes = np.sort(s.size, axis=1).astype(np.float64)
    return np.asarray(depth(s) * sizes[:, 1] * sizes[:, 2] + 1e-12)


def light(s: Splats) -> Floats:
    """The share of light that reaches each splat, the mean of views from above and from all sides. z is up."""
    sizes = np.sort(s.size, axis=1)
    holds = depth(s) * np.minimum(1, 2 * np.pi * sizes[:, 1] * sizes[:, 2] / CELL**2)
    found = np.zeros(len(s), dtype=np.float32)
    for azimuth, height in LOOKS:
        a, h = np.radians(azimuth), np.radians(height)
        way = -np.array([np.cos(a) * np.cos(h), np.sin(a) * np.cos(h), np.sin(h)])
        right = np.array([-np.sin(a), np.cos(a), 0.0])
        u, v, t = (s.at @ np.asarray(w, dtype=np.float32) for w in (right, np.cross(right, way), way))
        across, along = (((w - w.min()) / CELL).astype(np.int64) for w in (u, v))
        steps = ((t - t.min()) / (np.ptp(t) + 1e-3) * ((1 << 22) - 1)).astype(np.int64)
        key = (across << 42) | (along << 22) | steps  # column by column, the nearest first
        order = np.argsort(key)
        column = key[order] >> 22
        held = np.cumsum(holds[order]) - holds[order]
        first = np.concatenate([[True], column[1:] != column[:-1]])
        found[order] += np.exp(np.maximum.accumulate(np.where(first, held, 0)) - held) / len(LOOKS)
    return found


def all_but_the_least(weight: NDArray[Any], share: float) -> NDArray[np.bool_]:
    """All rows except the lightest ones that together weigh this share of everything."""
    order = np.argsort(weight)
    sums = np.cumsum(weight[order], dtype=np.float64)
    keep = np.ones(len(weight), dtype=bool)
    keep[order[: int(np.searchsorted(sums, share * sums[-1]))]] = False
    return keep
