"""Finds out where up is in a capture: programs that train splats leave the axes as they come."""

from __future__ import annotations

from typing import Any

import numpy as np
from numpy.typing import NDArray

from gridwright_3d.captures.splats import Splats

LOOK_AT = 1_000_000  # splats, picked at random
LEAST = 12  # splats in a cube from which the direction of a surface is taken
FLAT = 0.35  # a cube whose splats are this much less thick than wide shows a surface
SLOPE = 15.0  # degrees that the ground may be inclined, where an axis of the file is so near
WALL = 2.5  # degrees by which a wall may lean

Vector = NDArray[np.float64]


def upright(s: Splats) -> Vector:
    """The rotation after which z is up. x stays as near to the file's x axis as it can.

    Most surfaces of a place outside look up: ground, streets, roofs. Single splats do not lie well enough on them to
    tell, but the middles of a dozen neighbours do.
    """
    some = s.take(np.sort(np.random.default_rng(0).permutation(len(s))[:LOOK_AT]))
    at, weight = some.at.astype(np.float64), some.opacity.astype(np.float64) + 1e-3
    edge = float(np.ptp(np.percentile(at, [2, 98], axis=0), axis=0).max()) / 32 or 1.0
    normals, flat = _surfaces(at, weight, edge)
    while True:  # the smaller the cubes, the more there are, until too few splats are left in each
        finer = _surfaces(at, weight, edge / 2)
        if len(finer[0]) <= len(normals):
            break
        edge, (normals, flat) = edge / 2, finer
    if flat.sum() <= 0:  # nothing flat: it stays as it is
        return np.eye(3)
    up = _most_common(normals, flat)
    if not _is_up(at @ rotation(up).T, edge):
        up = -up
    # many programs do put an axis upright, and then it is exact. On a slope the ground says something else, walls don't
    axis = np.zeros(3)
    axis[np.argmax(np.abs(up))] = np.sign(up[np.argmax(np.abs(up))])
    away = np.degrees(np.arccos(min(1.0, float(axis @ up))))
    leaning = _walls(normals, flat, up) > 1.2 * _walls(normals, flat, axis)
    return rotation(axis if away < WALL or (away < SLOPE and not leaning) else up)


def rotation(up: Vector) -> Vector:
    """The rotation that brings this direction to z and keeps x as near to where it was as it can."""
    z = np.asarray(up, dtype=np.float64) / np.linalg.norm(up)
    start = np.array([1.0, 0, 0]) if abs(z[0]) < 0.9 else np.array([0, 1.0, 0])
    x = start - (start @ z) * z
    x /= np.linalg.norm(x)
    return np.stack([x, np.cross(z, x), z])


def _surfaces(at: Vector, weight: Vector, edge: float) -> tuple[Vector, Vector]:
    """The direction in which the surface in each small cube looks, and how flat it is, from 0 to 1."""
    c = np.floor((at - at.min(axis=0)) / edge).astype(np.int64)
    _, cube, count = np.unique(((c[:, 0] << 21 | c[:, 1]) << 21) | c[:, 2], return_inverse=True, return_counts=True)
    total = np.bincount(cube, weight)
    middle = np.stack([np.bincount(cube, at[:, k] * weight) for k in range(3)], axis=-1) / total[:, None]
    apart = at - middle[cube]
    spread = np.empty((len(count), 3, 3))
    for i, j in ((0, 0), (0, 1), (0, 2), (1, 1), (1, 2), (2, 2)):
        spread[:, i, j] = spread[:, j, i] = np.bincount(cube, apart[:, i] * apart[:, j] * weight) / total
    values, axes = np.linalg.eigh(spread[count >= LEAST])
    thick, wide = np.sqrt(values[:, 0].clip(0)), np.sqrt(values[:, 1].clip(0))
    flat = np.where(wide > 0.15 * edge, 1 - thick / np.maximum(FLAT * wide, 1e-12), 0).clip(0)
    return axes[:, :, 0], flat


def _most_common(normals: Vector, weight: Vector) -> Vector:
    """The direction in which most surfaces look."""
    k = np.arange(1000) + 0.5  # evenly over half a sphere
    h, a = k / 1000, k * np.pi * (3 - np.sqrt(5))
    tries = np.stack([np.sqrt(1 - h * h) * np.cos(a), np.sqrt(1 - h * h) * np.sin(a), h], axis=-1)
    least = np.cos(np.radians(20))
    score = np.zeros(len(tries))
    for part in range(0, len(normals), 20_000):
        near = np.abs(normals[part : part + 20_000] @ tries.T)
        score += weight[part : part + 20_000] @ np.maximum(near - least, 0)
    up = tries[np.argmax(score)]
    for degrees in (20, 12, 8, 8):
        along = normals @ up
        here = np.abs(along) > np.cos(np.radians(degrees))
        up = (weight[here] * np.sign(along[here])) @ normals[here]
        up /= np.linalg.norm(up)
    return np.asarray(up)


def _walls(normals: Vector, flat: Vector, up: Vector) -> float:
    """How much is square to the ground, if this is up."""
    return float(flat[np.abs(normals @ up) < np.sin(np.radians(WALL))].sum())


def _is_up(at: Vector, edge: float) -> bool:
    """Whether z is up and not down: the ground is smoother than the tops of what stands on it."""
    lean = 0.0
    for cell in (8 * edge, 16 * edge):
        c = np.floor((at[:, :2] - at[:, :2].min(axis=0)) / cell).astype(np.int64)
        key = c[:, 0] << 32 | c[:, 1]
        order = np.lexsort((at[:, 2], key))
        cells, first, count = np.unique(key[order], return_index=True, return_counts=True)
        enough = count >= 2 * LEAST
        cells, first, count = cells[enough], first[enough], count[enough]
        rough = []
        for share in (0.05, 0.95):
            surface = at[order[first + (count * share).astype(int)], 2]
            steps = [np.zeros(1)]
            for beside in (1, 1 << 32):
                k = np.searchsorted(cells, cells + beside).clip(max=max(0, len(cells) - 1))
                there = cells[k] == cells + beside
                steps.append(np.abs(surface[k[there]] - surface[there]))
            every = np.concatenate(steps)
            rough.append(np.log([np.median(every) + 1e-3 * edge, every.mean() + 1e-3 * edge]).sum())
        lean += float(rough[1] - rough[0])
    return lean >= 0


def looks_down(azimuths: int = 72, height: float = 45.0) -> NDArray[Any]:
    """Directions from which a planner sees a place: from all sides, half from above. From the eye, z up."""
    a, h = np.radians(np.arange(azimuths) * 360 / azimuths), np.radians(height)
    return np.stack([np.cos(a) * np.cos(h), np.sin(a) * np.cos(h), np.full(azimuths, -np.sin(h))], axis=-1)
