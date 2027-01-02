"""Reads what COLMAP found out about photos (its binary files), and lays it on the map by where they were taken."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from gridwright_3d.errors import InvalidRequest

Points = NDArray[np.float64]
PINHOLE = 1  # the number of the camera model that undistorted photos have
TRIES = 2000  # sets of three photos from which the place is guessed
SURE = 0.02  # metres that positions may always be off, however well the others fit


@dataclass(frozen=True)
class Similarity:
    """there = scale * rotation @ here + shift"""

    scale: float
    rotation: Points
    shift: Points

    def __call__(self, at: Points) -> Points:
        there: Points = self.scale * at @ self.rotation.T + self.shift
        return there

    def text(self) -> str:
        """As COLMAP's ``model_transformer`` reads it: the scale, the rotation as a quaternion (w x y z), the shift."""
        numbers = [self.scale, *quaternion(self.rotation), *self.shift]
        return " ".join(f"{float(v):.17g}" for v in numbers) + "\n"


def centres(model: Path) -> dict[str, Points]:
    """Where each photo of a model was taken, in its own units."""
    data, found = _read(model / "images.bin"), {}
    (count,), at = struct.unpack_from("<Q", data), 8
    for _ in range(count):
        q, t = np.frombuffer(data, "<f8", 4, at + 4), np.frombuffer(data, "<f8", 3, at + 36)
        end = data.index(b"\0", at + 64)
        found[data[at + 64 : end].decode("utf-8")] = -matrix(q).T @ t
        (seen,) = struct.unpack_from("<Q", data, end + 1)
        at = end + 9 + 24 * seen  # x, y and the number of its point
    return found


def points(model: Path) -> Points:
    """The points in space that were found in several photos."""
    data = _read(model / "points3D.bin")
    (count,), at = struct.unpack_from("<Q", data), 8
    found = np.empty((count, 3))
    for k in range(count):
        found[k] = np.frombuffer(data, "<f8", 3, at + 8)
        (track,) = struct.unpack_from("<Q", data, at + 43)
        at += 51 + 8 * track
    return found


def pixel_on_ground(model: Path) -> float | None:
    """How many units of the model a pixel of its undistorted photos covers at a usual distance."""
    _id, kind, _width, _height, focal = struct.unpack_from("<IiQQd", _read(model / "cameras.bin"), 8)
    seen, taken = points(model), np.array(list(centres(model).values()))
    if kind != PINHOLE or not len(seen):
        return None
    some = seen[:: max(1, len(seen) // 2000)]
    # what is sharp in the capture was seen from near: the distance to the nearest photos counts, not to all
    apart = np.sort(np.linalg.norm(some[:, None] - taken[None], axis=2), axis=1)[:, :3]
    return float(np.median(apart)) / float(focal)


def _read(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise InvalidRequest(f"COLMAP left no {path.name}: the photos could not be put together") from exc


# ---------------------------------------------------------------------- the place
def similarity(here: Points, there: Points, seed: int = 0) -> tuple[Similarity, Points] | None:
    """The turn, size and shift that bring one set of points onto the other, and how far each is off then. Positions of
    photos can be wrong by a lot, so it is first guessed from three at a time, taking the guess that suits half of them
    best, and then found from all that agree. None if the points do not tell: they are too few, or lie on one line."""
    if len(here) < 4 or _breadth(here) < 0.02 or _breadth(there) < 0.02:
        return None
    rng, best, least = np.random.default_rng(seed), None, math.inf
    for _ in range(TRIES):
        three = rng.choice(len(here), 3, replace=False)
        if _breadth(here[three]) < 0.05 or _breadth(there[three]) < 0.05:
            continue
        guess = _least_squares(here[three], there[three])
        middle = float(np.median(np.linalg.norm(guess(here) - there, axis=1)))
        if middle < least:
            best, least = guess, middle
    if best is None:
        return None
    for _ in range(5):
        off = np.linalg.norm(best(here) - there, axis=1)
        agree = off <= max(SURE, 4 * float(np.median(off)))
        if agree.sum() < 4 or _breadth(here[agree]) < 0.02:
            return None
        best = _least_squares(here[agree], there[agree])
    return best, np.linalg.norm(best(here) - there, axis=1)


def _breadth(at: Points) -> float:
    """How far points are from lying on one line, as a part of its length: 0 if they do."""
    spread = np.linalg.svd(at - at.mean(axis=0), compute_uv=False)
    return float(spread[1] / spread[0]) if spread[0] > 0 else 0.0


def _least_squares(here: Points, there: Points) -> Similarity:
    """After Umeyama (1991)."""
    a, b = here - here.mean(axis=0), there - there.mean(axis=0)
    u, size, vt = np.linalg.svd(b.T @ a)
    sign = np.array([1.0, 1.0, np.sign(np.linalg.det(u) * np.linalg.det(vt))])
    rotation = u @ np.diag(sign) @ vt
    scale = float((size * sign).sum() / (a**2).sum())
    return Similarity(scale, rotation, there.mean(axis=0) - scale * rotation @ here.mean(axis=0))


def matrix(q: Points) -> Points:
    """The rotation of a quaternion (w x y z)."""
    w, x, y, z = q / np.linalg.norm(q)
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
            [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
            [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
        ]
    )


def quaternion(rotation: Points) -> Points:
    """(w x y z) of a rotation: the eigenvector that belongs to the largest eigenvalue (Bar-Itzhack, 2000)."""
    r: Any = rotation
    lower = np.array(
        [
            [r[0, 0] + r[1, 1] + r[2, 2], 0, 0, 0],
            [r[2, 1] - r[1, 2], r[0, 0] - r[1, 1] - r[2, 2], 0, 0],
            [r[0, 2] - r[2, 0], r[1, 0] + r[0, 1], r[1, 1] - r[0, 0] - r[2, 2], 0],
            [r[1, 0] - r[0, 1], r[0, 2] + r[2, 0], r[2, 1] + r[1, 2], r[2, 2] - r[0, 0] - r[1, 1]],
        ]
    )
    q: Points = np.linalg.eigh(lower)[1][:, -1]  # it reads the lower half
    return q if q[0] >= 0 else -q
