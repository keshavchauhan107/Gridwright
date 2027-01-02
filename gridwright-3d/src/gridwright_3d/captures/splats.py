"""Gaussian splats: coloured, half-transparent ellipsoids that together look like a photograph from every side."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from numpy.typing import NDArray

Floats = NDArray[np.float32]
C0 = 0.28209479177387814  # of the first spherical harmonic: colour = 0.5 + C0 * coefficient


@dataclass
class Splats:
    """One row per splat. In files the axes are the capture's own; after :meth:`moved` metres, x east, y north, z up."""

    at: Floats  # n by 3
    turn: Floats  # n by 4, unit quaternions x, y, z, w
    size: Floats  # n by 3, standard deviation along the axes of the ellipsoid
    opacity: Floats  # n, 0 to 1
    colour: Floats  # n by 3, sRGB as displayed

    def __len__(self) -> int:
        return len(self.at)

    def take(self, chosen: NDArray[Any]) -> Splats:
        """The splats of a mask or of a list of row numbers."""
        return Splats(*(v[chosen] for v in (self.at, self.turn, self.size, self.opacity, self.colour)))

    def moved(self, scale: float, rotation: NDArray[Any], shift: NDArray[Any]) -> Splats:
        """Each place p becomes ``scale * rotation @ p + shift``."""
        at = (self.at.astype(np.float64) @ np.asarray(rotation, dtype=np.float64).T) * scale + shift
        turn = times(quaternion(rotation), self.turn)
        return Splats(at.astype(np.float32), turn, (self.size * scale).astype(np.float32), self.opacity, self.colour)

    def covariance(self) -> Floats:
        """Upper triangles xx, xy, xz, yy, yz, zz."""
        axes = matrices(self.turn) * self.size[:, None, :]
        rows = [(axes[:, i] * axes[:, j]).sum(axis=-1) for i, j in ((0, 0), (0, 1), (0, 2), (1, 1), (1, 2), (2, 2))]
        return np.stack(rows, axis=-1).astype(np.float32)


def depth(s: Splats) -> NDArray[np.float64]:
    """The optical depth in the middle of each splat."""
    return np.asarray(-np.log1p(-s.opacity.clip(0, 0.995).astype(np.float64)))


def matrices(turn: Floats) -> Floats:
    """Rotation matrices of unit quaternions; their columns are the axes of the ellipsoids."""
    x, y, z, w = turn.T
    rows = [
        [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
        [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
        [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
    ]
    return np.stack([np.stack(r, axis=-1) for r in rows], axis=1).astype(np.float32)


def quaternion(rotation: NDArray[Any]) -> Floats:
    """The unit quaternion (x, y, z, w) of a rotation matrix, or one per matrix."""
    m = np.asarray(rotation, dtype=np.float64)
    single = m.ndim == 2
    m = m.reshape(-1, 3, 3)
    d = m[:, 0, 0], m[:, 1, 1], m[:, 2, 2]
    squares = np.stack([1 + d[0] - d[1] - d[2], 1 - d[0] + d[1] - d[2], 1 - d[0] - d[1] + d[2], 1 + sum(d)], axis=-1)
    # from the largest component, so nothing is divided by a small number
    signed = np.empty((len(m), 4, 4))
    signed[:, 0] = np.stack(
        [squares[:, 0], m[:, 0, 1] + m[:, 1, 0], m[:, 0, 2] + m[:, 2, 0], m[:, 2, 1] - m[:, 1, 2]], -1
    )
    signed[:, 1] = np.stack(
        [m[:, 0, 1] + m[:, 1, 0], squares[:, 1], m[:, 1, 2] + m[:, 2, 1], m[:, 0, 2] - m[:, 2, 0]], -1
    )
    signed[:, 2] = np.stack(
        [m[:, 0, 2] + m[:, 2, 0], m[:, 1, 2] + m[:, 2, 1], squares[:, 2], m[:, 1, 0] - m[:, 0, 1]], -1
    )
    signed[:, 3] = np.stack(
        [m[:, 2, 1] - m[:, 1, 2], m[:, 0, 2] - m[:, 2, 0], m[:, 1, 0] - m[:, 0, 1], squares[:, 3]], -1
    )
    q = signed[np.arange(len(m)), squares.argmax(axis=1)]
    q /= np.linalg.norm(q, axis=1, keepdims=True)
    return (q[0] if single else q).astype(np.float32)


def times(a: Floats, b: Floats) -> Floats:
    """The rotation that turns by ``b`` first and then by the single quaternion ``a``."""
    ax, ay, az, aw = (float(v) for v in a)
    x, y, z, w = b.T
    found = np.stack(
        [
            aw * x + ax * w + ay * z - az * y,
            aw * y - ax * z + ay * w + az * x,
            aw * z + ax * y - ay * x + az * w,
            aw * w - ax * x - ay * y - az * z,
        ],
        axis=-1,
    )
    return np.asarray(found / np.linalg.norm(found, axis=1, keepdims=True), dtype=np.float32)
