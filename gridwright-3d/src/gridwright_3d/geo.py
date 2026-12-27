"""Places on the earth: local metres, Web Mercator tiles and the earth-centred frame of 3D Tiles.

Local frames are flat: x east, y north, z up, with the radii of the WGS84 ellipsoid at their origin. Over the 600 m of
a tile this differs from the ellipsoid by less than 6 cm.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

Floats = NDArray[np.float64]

A = 6378137.0  # WGS84 semi-major axis
E2 = 6.69437999014e-3  # first eccentricity squared


def radii(lat: float) -> tuple[float, float]:
    """Metres per radian of longitude and of latitude."""
    s = math.sin(math.radians(lat))
    w = 1.0 - E2 * s * s
    return A / math.sqrt(w) * math.cos(math.radians(lat)), A * (1.0 - E2) / w**1.5


def metres(a: tuple[float, float], b: tuple[float, float]) -> float:
    """From a place (longitude, latitude) to another one close to it."""
    kx, ky = radii(a[1])
    return math.hypot(math.radians(b[0] - a[0]) * kx, math.radians(b[1] - a[1]) * ky)


@dataclass(frozen=True)
class Frame:
    """A flat local frame at a place."""

    lon: float
    lat: float

    def to_local(self, lon: Floats, lat: Floats) -> tuple[Floats, Floats]:
        kx, ky = radii(self.lat)
        return np.radians(lon - self.lon) * kx, np.radians(lat - self.lat) * ky

    def to_lonlat(self, x: Floats, y: Floats) -> tuple[Floats, Floats]:
        kx, ky = radii(self.lat)
        return self.lon + np.degrees(x / kx), self.lat + np.degrees(y / ky)

    def to_ecef(self, height: float = 0.0) -> list[float]:
        """Column-major matrix from this frame (origin at ``height``) to the earth-centred frame (EPSG:4978)."""
        lon, lat = math.radians(self.lon), math.radians(self.lat)
        sl, cl, sp, cp = math.sin(lon), math.cos(lon), math.sin(lat), math.cos(lat)
        n = A / math.sqrt(1.0 - E2 * sp * sp)
        east, north, up = (-sl, cl, 0.0), (-sp * cl, -sp * sl, cp), (cp * cl, cp * sl, sp)
        at = ((n + height) * cp * cl, (n + height) * cp * sl, (n * (1.0 - E2) + height) * sp)
        return [*east, 0.0, *north, 0.0, *up, 0.0, *at, 1.0]


# ---------------------------------------------------------------------- Web Mercator tiles
def tile_x(lon: Floats | float, zoom: float) -> Floats:
    return np.asarray((np.asarray(lon) + 180.0) / 360.0 * 2.0**zoom)


def tile_y(lat: Floats | float, zoom: float) -> Floats:
    s = np.sin(np.radians(np.asarray(lat, dtype=float)))
    return np.asarray((0.5 - np.log((1 + s) / (1 - s)) / (4 * math.pi)) * 2.0**zoom)


def tile_lon(x: Floats | float, zoom: float) -> Floats:
    return np.asarray(np.asarray(x) / 2.0**zoom * 360.0 - 180.0)


def tile_lat(y: Floats | float, zoom: float) -> Floats:
    n = math.pi * (1 - 2 * np.asarray(y, dtype=float) / 2.0**zoom)
    return np.asarray(np.degrees(np.arctan(np.sinh(n))))


def tile_bounds(zoom: int, x: int, y: int) -> tuple[float, float, float, float]:
    """West, south, east, north."""
    return (
        float(tile_lon(x, zoom)),
        float(tile_lat(y + 1, zoom)),
        float(tile_lon(x + 1, zoom)),
        float(tile_lat(y, zoom)),
    )
