"""Finds what lies close to many points at once, seen from above: a grid tells which pairs are worth a closer look."""

from __future__ import annotations

from collections.abc import Iterator

import numpy as np
from numpy.typing import NDArray

from gridwright_3d.geo import Floats
from gridwright_3d.scene import Ints

CELL = 16.0  # metres
_PAIRS = 1_000_000  # looked at together


def close(points: Floats, lines: Floats, reach: Floats) -> tuple[Ints, Ints, Floats]:
    """Pairs of a point and a straight line (x1, y1, x2, y2) that are at most the line's ``reach`` apart, and how far.
    A pair can be there twice, where two pieces of a long line are close to the same point."""
    start, way = lines[:, :2], lines[:, 2:] - lines[:, :2]
    count = np.maximum(1, np.ceil(np.hypot(way[:, 0], way[:, 1]) / CELL)).astype(int)
    line = np.repeat(np.arange(len(lines)), count)  # short pieces have small boxes
    step = way[line] / count[line, None]
    a = start[line] + step * counted(count)[:, None]
    margin = reach[line, None]
    boxes = np.concatenate([np.minimum(a, a + step) - margin, np.maximum(a, a + step) + margin], axis=1)
    found = [(_NONE, _NONE, np.zeros(0))]
    for p, piece in _in_boxes(points, boxes):
        d, along = points[p] - a[piece], step[piece]
        share = np.clip((d * along).sum(axis=1) / np.maximum((along**2).sum(axis=1), 1e-12), 0.0, 1.0)
        away = np.hypot(*(d - along * share[:, None]).T)
        near = away <= reach[line[piece]]
        found.append((p[near], line[piece[near]], away[near]))
    p, n, away = (np.concatenate(column) for column in zip(*found, strict=True))
    return p, n, away


def inside(points: Floats, sides: Floats, owner: Ints) -> tuple[Ints, Ints]:
    """Pairs of a point and an area it lies in. ``sides``: of all areas, holes included; ``owner``: the area of each
    side, numbered from 0 and in order."""
    if not len(sides):
        return _NONE, _NONE
    first = np.flatnonzero(np.r_[True, owner[1:] != owner[:-1]])
    count = np.diff(np.r_[first, len(owner)])
    low, high = np.minimum(sides[:, :2], sides[:, 2:]), np.maximum(sides[:, :2], sides[:, 2:])
    boxes = np.concatenate([np.minimum.reduceat(low, first), np.maximum.reduceat(high, first)], axis=1)
    found = [(_NONE, _NONE)]
    for p, area in _in_boxes(points, boxes):
        pair = np.repeat(np.arange(len(p)), count[area])
        side = np.repeat(first[area], count[area]) + counted(count[area])
        (x1, y1, x2, y2), (x, y) = sides[side].T, points[p[pair]].T
        crossed = (y1 > y) != (y2 > y)  # by a ray from the point to the east
        with np.errstate(divide="ignore", invalid="ignore"):
            crossed &= x < (x2 - x1) * (y - y1) / (y2 - y1) + x1
        odd = np.bincount(pair[crossed], minlength=len(p)) % 2 == 1
        found.append((p[odd], area[odd]))
    p, n = (np.concatenate(column) for column in zip(*found, strict=True))
    return p, n


def boxes_with(points: Floats, boxes: Floats) -> NDArray[np.bool_]:
    """Which boxes (west, south, east, north) have a point in them."""
    found = np.zeros(len(boxes), dtype=bool)
    for _, box in _in_boxes(points, boxes):
        found[box] = True
    return found


_NONE: Ints = np.zeros(0, dtype=int)


def _in_boxes(points: Floats, boxes: Floats) -> Iterator[tuple[Ints, Ints]]:
    """Pairs of a point and a box (west, south, east, north) around it, many at a time."""
    if not len(points) or not len(boxes):
        return
    origin = points.min(axis=0)
    cells = np.floor((points - origin) / CELL).astype(int)
    limit = cells.max(axis=0)
    width = int(limit[1]) + 1
    key = cells[:, 0] * width + cells[:, 1]
    order = np.argsort(key, kind="stable")
    key = key[order]
    low = np.clip(np.floor((boxes[:, :2] - origin) / CELL), 0, limit + 1).astype(int)
    high = np.clip(np.floor((boxes[:, 2:] - origin) / CELL), -1, limit).astype(int)
    size = np.maximum(high - low + 1, 0)
    count = size[:, 0] * size[:, 1]
    box, place = np.repeat(np.arange(len(boxes)), count), counted(count)
    column, row = np.divmod(place, size[box, 1])
    cell = (low[box, 0] + column) * width + low[box, 1] + row
    first, last = np.searchsorted(key, cell), np.searchsorted(key, cell, side="right")
    there = last > first
    box, first, number = box[there], first[there], (last - first)[there]
    ends = np.cumsum(number)
    begin = 0
    while begin < len(box):
        done = int(ends[begin - 1]) if begin else 0
        end = max(begin + 1, int(np.searchsorted(ends, done + _PAIRS, side="right")))
        n = number[begin:end]
        p, b = order[np.repeat(first[begin:end], n) + counted(n)], np.repeat(box[begin:end], n)
        within = (points[p] >= boxes[b, :2]).all(axis=1) & (points[p] <= boxes[b, 2:]).all(axis=1)
        yield p[within], b[within]
        begin = end


def counted(counts: Ints) -> Ints:
    """0, 1, 2 ... for each count, one after the other."""
    total = np.cumsum(counts)
    return np.arange(int(total[-1]) if len(total) else 0) - np.repeat(total - counts, counts)
