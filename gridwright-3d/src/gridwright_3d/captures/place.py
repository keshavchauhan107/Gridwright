"""Puts a capture where it belongs: from points found both in it and in the network, with the error of each."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from gridwright_3d.captures.ground import Grid, filled
from gridwright_3d.errors import InvalidRequest
from gridwright_3d.geo import Frame, metres, radii
from gridwright_3d.store import put

Points = NDArray[np.float64]
Ring = list[tuple[float, float]]

ENOUGH = 4  # points, from which the errors say something about the place in between
NEAREST = 2.0  # metres that the points must be apart
FARTHEST = 20_000.0
JOIN = 30.0  # metres around a capture in which its ground becomes that of the elevation model
PIXEL = 1.0  # metres, of the file with its ground


@dataclass(frozen=True)
class Placement:
    """Where the origin of a capture lies, by how much it is turned (degrees anticlockwise) and enlarged."""

    lon: float
    lat: float
    turn: float = 0.0
    scale: float = 1.0
    height: float = 0.0  # metres, of the origin in the elevation model

    def on_map(self, at: Points) -> tuple[Points, Points]:
        """Longitudes and latitudes of points of the capture (x, y)."""
        x, y = _turned(at, self.turn) * self.scale
        return Frame(self.lon, self.lat).to_lonlat(x, y)

    def in_capture(self, lon: Points, lat: Points) -> Points:
        """The points of the capture at places on the map, one row (x, y) each."""
        x, y = Frame(self.lon, self.lat).to_local(lon, lat)
        return _turned(np.stack([x, y], axis=-1), -self.turn).T / self.scale


def _turned(at: Points, degrees: float) -> Points:
    c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    return np.stack([c * at[..., 0] - s * at[..., 1], s * at[..., 0] + c * at[..., 1]])


# ---------------------------------------------------------------------- from points
def fit(at: Points, lon: Points, lat: Points, scale: float | None = None, turn: float | None = None) -> Placement:
    """The place with the least squares of distances between points of the capture (x, y) and places on the map.
    ``scale`` and ``turn``: if its size or direction is known, only the rest is looked for. One point needs both."""
    if len(at) != 1 or scale is None or turn is None:
        _check(at, lon, lat)
    frame = Frame(float(np.mean(lon)), float(np.mean(lat)))
    there = np.stack(frame.to_local(lon, lat), axis=-1)
    a, b = at - at.mean(axis=0), there - there.mean(axis=0)
    # as complex numbers a turn with a scale is a factor
    p, q = a[:, 0] + 1j * a[:, 1], b[:, 0] + 1j * b[:, 1]
    factor = complex((q * p.conj()).sum()) / (float((abs(p) ** 2).sum()) or 1.0)
    turn = math.degrees(math.atan2(factor.imag, factor.real)) if turn is None else turn
    size = abs(factor) if scale is None else scale
    x, y = there.mean(axis=0) - _turned(at.mean(axis=0), turn) * size
    found = frame.to_lonlat(np.array(x), np.array(y))
    return Placement(float(found[0]), float(found[1]), turn, size)


def _check(at: Points, lon: Points, lat: Points) -> None:
    if len(at) < 2:
        raise InvalidRequest("At least two points are needed to place a capture, and four to see how good the place is")
    places = [(float(x), float(y)) for x, y in zip(lon, lat, strict=True)]
    apart_there = max(metres(places[0], p) for p in places)
    apart_here = float(np.hypot(*(at - at[0]).T).max())
    if apart_there < NEAREST or apart_here < 1e-3 * NEAREST:
        raise InvalidRequest("The points are all at the same place: choose some that are far apart")
    if apart_there > FARTHEST:
        raise InvalidRequest("The points are more than 20 km apart: one of them is wrong")


def errors(
    at: Points, lon: Points, lat: Points, placed: Placement, scale: float | None = None, turn: float | None = None
) -> list[dict[str, Any]]:
    """For each point how far the capture is off there, east and north. ``without_it_m``: how far it would be off if the
    place had been found from the other points, which tells more, above all about a point that was matched wrongly."""
    found = []
    for k in range(len(at)):
        east, north = _off(at[k], lon[k], lat[k], placed)
        entry = {"east_m": round(east, 3), "north_m": round(north, 3), "error_m": round(math.hypot(east, north), 3)}
        if len(at) >= ENOUGH:
            others = np.arange(len(at)) != k
            try:
                other = fit(at[others], lon[others], lat[others], scale, turn)
                entry["without_it_m"] = round(math.hypot(*_off(at[k], lon[k], lat[k], other)), 3)
            except InvalidRequest:  # the others are all at one place
                pass
        found.append(entry)
    return found


def _off(at: Points, lon: float, lat: float, placed: Placement) -> tuple[float, float]:
    here = placed.on_map(at[None])
    kx, ky = radii(placed.lat)
    return math.radians(float(here[0][0]) - lon) * kx, math.radians(float(here[1][0]) - lat) * ky


# ---------------------------------------------------------------------- the ground
def height_of(floor: Grid, outline: Ring, placed: Placement, base: Any | None) -> float:
    """The height of the origin with which the ground of the capture fits the elevation model best. Without a model the
    world is flat, and the edge of the capture lies on it."""
    if base:
        cells = _cells(floor, outline)
        lon, lat = placed.on_map(cells)
        apart = base.at(lon, lat) - floor.at(cells[:, 0], cells[:, 1]) * placed.scale
        if np.isfinite(apart).any():
            return float(np.nanmedian(apart))
    ring = np.array(outline)
    return -float(np.median(floor.at(ring[:, 0], ring[:, 1]))) * placed.scale


def _cells(floor: Grid, outline: Ring, most: int = 20_000) -> Points:
    """Points evenly over the area of a capture."""
    ring = np.array(outline)
    low, high = ring.min(axis=0), ring.max(axis=0)
    step = max(floor.cell, math.sqrt(float(np.prod(high - low)) / most))
    x, y = np.meshgrid(*(np.arange(a + step / 2, b, step) for a, b in zip(low, high, strict=True)))
    points = np.stack([x.ravel(), y.ravel()], axis=-1)
    inside = points[beyond(points, outline) < 0]
    return inside if len(inside) else ring


def beyond(points: Points, outline: Ring) -> Points:
    """The distance of each point from the edge of the area, negative inside."""
    ring = np.array(outline)
    nearest = np.full(len(points), np.inf)
    inside = np.zeros(len(points), dtype=bool)
    for a, b in zip(ring, np.roll(ring, -1, axis=0), strict=True):
        along, apart = b - a, points - a
        t = ((apart @ along) / max(float(along @ along), 1e-12)).clip(0, 1)
        nearest = np.minimum(nearest, np.hypot(apart[:, 0] - t * along[0], apart[:, 1] - t * along[1]))
        if a[1] != b[1]:
            crosses = (a[1] > points[:, 1]) != (b[1] > points[:, 1])
            inside ^= crosses & (points[:, 0] < a[0] + (points[:, 1] - a[1]) / (b[1] - a[1]) * (b[0] - a[0]))
    return np.where(inside, -nearest, nearest)


def write_ground(path: Path, floor: Grid, outline: Ring, placed: Placement, base: Any | None) -> None:
    """The ground of a placed capture as an elevation model (GeoTIFF). Around it the ground goes over into that of the
    model outside, so there is no step; farther away the file has no values."""
    import rasterio
    from rasterio.transform import from_origin

    lon, lat = placed.on_map(np.array(outline))
    kx, ky = radii(placed.lat)
    step = max(PIXEL, floor.cell * placed.scale)
    dx, dy = math.degrees(step / kx), math.degrees(step / ky)
    margin = math.ceil(JOIN / step) + 1
    west, north = float(lon.min()) - margin * dx, float(lat.max()) + margin * dy
    cols, rows = math.ceil(float(np.ptp(lon)) / dx) + 2 * margin, math.ceil(float(np.ptp(lat)) / dy) + 2 * margin
    x, y = np.meshgrid(west + (np.arange(cols) + 0.5) * dx, north - (np.arange(rows) + 0.5) * dy)
    here = placed.in_capture(x.ravel(), y.ravel())
    away = beyond(here, outline).reshape(rows, cols) * placed.scale
    own = floor.at(here[:, 0], here[:, 1]).reshape(rows, cols) * placed.scale + placed.height
    around = base.at(x, y) if base else np.zeros((rows, cols))
    around = np.where(np.isfinite(around), around, 0.0)
    # beyond the edge the capture shows little: there the difference at the edge fades out
    step_at_edge = filled(np.where(away <= 0, own - around, np.nan))
    share = (1 - away / JOIN).clip(0, 1)
    values = np.where(away <= 0, own, around + step_at_edge * share * share * (3 - 2 * share))
    values = np.where(away < JOIN, values, np.nan).astype(np.float32)
    waiting = path.with_suffix(".part")
    with rasterio.open(
        waiting, "w", driver="GTiff", width=cols, height=rows, count=1, dtype="float32", crs="EPSG:4326",
        transform=from_origin(west, north, dx, dy), nodata=math.nan, compress="deflate",
    ) as out:  # fmt: skip
        out.write(values, 1)
    put(waiting, path)
