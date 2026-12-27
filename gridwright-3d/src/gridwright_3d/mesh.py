"""Shapes from simple solids: boxes, turned parts, pipes. Metres, z up, triangles counter-clockwise from outside."""

from __future__ import annotations

import itertools
import math
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from numpy.typing import NDArray

Vec = tuple[float, float, float]
Array = NDArray[np.float64]


@dataclass(frozen=True)
class Mesh:
    positions: NDArray[np.float32]
    normals: NDArray[np.float32]
    colours: NDArray[np.uint8]  # linear RGBA, as glTF wants
    indices: NDArray[np.uint16]

    @property
    def triangles(self) -> int:
        return len(self.indices) // 3


def linear(colour: str) -> tuple[int, int, int, int]:
    """A web colour (``#rrggbb``, sRGB) as linear 8-bit values."""

    def channel(text: str) -> int:
        v = int(text, 16) / 255
        return round(255 * (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4))

    return channel(colour[1:3]), channel(colour[3:5]), channel(colour[5:7]), 255


def rotation(yaw: float = 0.0, pitch: float = 0.0) -> Array:
    """Turns x to the direction ``yaw`` (from x towards y) and lifts it by ``pitch``."""
    cy, sy, cp, sp = math.cos(yaw), math.sin(yaw), math.cos(pitch), math.sin(pitch)
    return np.array([[cy * cp, -sy, -cy * sp], [sy * cp, cy, -sy * sp], [sp, 0.0, cp]])


@dataclass
class Builder:
    _p: list[Array] = field(default_factory=list)
    _n: list[Array] = field(default_factory=list)
    _c: list[NDArray[Any]] = field(default_factory=list)
    _i: list[NDArray[Any]] = field(default_factory=list)
    _count: int = 0
    _r: Array = field(default_factory=lambda: np.eye(3))
    _t: Array = field(default_factory=lambda: np.zeros(3))

    @contextmanager
    def at(self, origin: Vec, yaw: float = 0.0, pitch: float = 0.0) -> Iterator[Builder]:
        """Everything added inside is moved to ``origin`` and turned."""
        r, t = self._r, self._t
        self._t = t + r @ np.array(origin)
        self._r = r @ rotation(yaw, pitch)
        try:
            yield self
        finally:
            self._r, self._t = r, t

    def add(self, positions: Any, normals: Any, triangles: Any, colour: str) -> None:
        p, n = np.asarray(positions, dtype=float), np.asarray(normals, dtype=float)
        self._p.append(p @ self._r.T + self._t)
        self._n.append(n @ self._r.T)
        self._c.append(np.tile(np.array(linear(colour), dtype=np.uint8), (len(p), 1)))
        self._i.append(np.asarray(triangles, dtype=int).reshape(-1) + self._count)
        self._count += len(p)

    # ------------------------------------------------------------------ solids
    def quad(self, corners: Sequence[Vec], colour: str) -> None:
        """A flat face, corners counter-clockwise from the visible side."""
        c = np.array(corners, dtype=float)
        n = np.cross(c[1] - c[0], c[2] - c[0])
        self.add(c, np.tile(n / np.linalg.norm(n), (4, 1)), [0, 1, 2, 0, 2, 3], colour)

    def box(self, centre: Vec, size: Vec, colour: str) -> None:
        h = np.array(size) / 2
        self._box(np.array(centre, dtype=float), np.diag(h), colour)

    def beam(self, a: Vec, b: Vec, width: float, height: float, colour: str) -> None:
        """A bar from ``a`` to ``b``; ``height`` is measured upwards (for an upright bar along x)."""
        start, end = np.array(a, dtype=float), np.array(b, dtype=float)
        d = end - start
        length = float(np.linalg.norm(d))
        d = d / length
        up = np.array([0.0, 0.0, 1.0]) if abs(d[2]) < 0.95 else np.array([1.0, 0.0, 0.0])
        side = np.cross(up, d)
        side /= np.linalg.norm(side)
        half = np.stack([d * length / 2, side * width / 2, np.cross(d, side) * height / 2])
        self._box((start + end) / 2, half, colour)

    def _box(self, centre: Array, half: Array, colour: str) -> None:
        p: list[Array] = []
        n: list[Array] = []
        for axis in range(3):
            u, v = half[(axis + 1) % 3], half[(axis + 2) % 3]
            for sign in (1.0, -1.0):
                w = half[axis] * sign
                a, b = (u, v) if sign > 0 else (v, u)
                p += [centre + w - a - b, centre + w + a - b, centre + w + a + b, centre + w - a + b]
                n += [w / np.linalg.norm(w)] * 4
        t = [k * 4 + i for k in range(6) for i in (0, 1, 2, 0, 2, 3)]
        self.add(p, n, t, colour)

    def lathe(self, profile: Sequence[tuple[float, float]], colour: str, sides: int = 10, *,
              soft: bool = False) -> None:  # fmt: skip
        """A turned part around z: ``profile`` is (radius, height), going up. ``soft`` rounds the edges."""
        a = np.arange(sides + 1) * 2 * math.pi / sides
        ring = np.stack([np.cos(a), np.sin(a), np.zeros(sides + 1)], axis=1)
        steps = [(p, q) for p, q in itertools.pairwise(profile) if p != q]
        slopes = [np.array([z1 - z0, r0 - r1]) / math.hypot(z1 - z0, r0 - r1) for (r0, z0), (r1, z1) in steps]
        quads = [(k, k + 1, k + sides + 2, k, k + sides + 2, k + sides + 1) for k in range(sides)]
        for i, ((r0, z0), (r1, z1)) in enumerate(steps):
            low, high = slopes[i], slopes[i]
            if soft:
                low = low + slopes[i - 1] if i else low
                high = high + slopes[i + 1] if i + 1 < len(slopes) else high
            p, n = [], []
            for r, z, s in ((r0, z0, low), (r1, z1, high)):
                s = s / (np.linalg.norm(s) or 1.0)
                p.append(ring * r + [0, 0, z])
                n.append(ring * s[0] + [0, 0, s[1]])
            t: list[tuple[int, ...]] = list(quads)
            if r0 == 0:
                t = [q[3:] for q in t]
            elif r1 == 0:
                t = [q[:3] for q in t]
            self.add(np.concatenate(p), np.concatenate(n), [i for q in t for i in q], colour)

    def tube(self, path: Sequence[Vec], radius: float, colour: str, sides: int = 6, *, capped: bool = False) -> None:
        """A round pipe or wire along a path."""
        pts = np.array(path, dtype=float)
        d = np.gradient(pts, axis=0)
        d /= np.linalg.norm(d, axis=1, keepdims=True)
        side = np.cross(d[0], [0, 0, 1] if abs(d[0][2]) < 0.9 else [1, 0, 0])
        a = np.arange(sides + 1) * 2 * math.pi / sides
        p, n, t = [], [], []
        for k, (at, along) in enumerate(zip(pts, d, strict=True)):
            side = side - along * (side @ along)
            side /= np.linalg.norm(side)
            other = np.cross(along, side)
            ring = np.outer(np.cos(a), side) + np.outer(np.sin(a), other)
            p.append(at + ring * radius)
            n.append(ring)
            if k:
                o = (k - 1) * (sides + 1)
                t += [i + o for s in range(sides) for i in (s, s + 1, s + sides + 2, s, s + sides + 2, s + sides + 1)]
        self.add(np.concatenate(p), np.concatenate(n), t, colour)
        if capped:
            for k, sign in ((0, -1.0), (-1, 1.0)):
                fan = [(0, s + 1, s + 2) if sign > 0 else (0, s + 2, s + 1) for s in range(sides)]
                self.add([pts[k], *p[k]], [d[k] * sign] * (sides + 2), fan, colour)

    def loft(self, low: Sequence[tuple[float, float]], z0: float, high: Sequence[tuple[float, float]], z1: float,
             colour: str, *, cap: bool = False) -> None:  # fmt: skip
        """Flat faces between two outlines (counter-clockwise from above, same number of corners)."""
        k = len(low)
        for i in range(k):
            j = (i + 1) % k
            self.quad([(*low[i], z0), (*low[j], z0), (*high[j], z1), (*high[i], z1)], colour)
        if cap:
            self.add([(*c, z1) for c in high], [(0, 0, 1)] * k, [(0, i, i + 1) for i in range(1, k - 1)], colour)

    # ------------------------------------------------------------------ result
    def build(self) -> Mesh:
        if self._count > 65535:
            raise ValueError("A part may have at most 65535 corners")
        return Mesh(
            np.concatenate(self._p).astype(np.float32),
            np.concatenate(self._n).astype(np.float32),
            np.concatenate(self._c),
            np.concatenate(self._i).astype(np.uint16),
        )
