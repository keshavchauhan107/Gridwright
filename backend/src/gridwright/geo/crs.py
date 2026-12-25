"""Coordinate reference systems and transforms.

CYME data for this utility uses "Lambert Conformal Conic Projection for India, Meter" on the WGS84
datum (see ``CYMDBPARAMETERS.CoordinateSystem``). Gridwright stores everything in WGS84 (EPSG:4326).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache

from pyproj import CRS, Transformer

WGS84 = "EPSG:4326"

#: Default CRS of the CYME source data (parameters copied from NET.mdb CYMDBPARAMETERS).
CYME_INDIA_LCC_PROJ = (
    "+proj=lcc +lat_1=31.84 +lat_2=11.16 +lat_0=0 +lon_0=82.5 +x_0=0 +y_0=0 +datum=WGS84 +units=m +no_defs"
)

_WKT_START = re.compile(r"(PROJCS|GEOGCS|PROJCRS|GEOGCRS)\[")


def crs_from_cyme_parameter(value: str | None) -> str:
    """Extract a CRS definition from the CYME ``CoordinateSystem`` parameter, or fall back to the default."""
    if not value:
        return CYME_INDIA_LCC_PROJ
    match = _WKT_START.search(value)
    if not match:
        return CYME_INDIA_LCC_PROJ
    wkt = value[match.start() :]
    # The WKT is followed by "CoordinateSystemName1=..." lines; keep the balanced bracket expression.
    depth, end = 0, None
    for i, ch in enumerate(wkt):
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    if end is None:
        return CYME_INDIA_LCC_PROJ
    candidate = re.sub(r"\s+", " ", wkt[:end])
    try:
        CRS.from_wkt(candidate)
    except Exception:  # pyproj raises CRSError, but older builds raise others
        return CYME_INDIA_LCC_PROJ
    return candidate


class CoordinateTransformer:
    """Transforms source projected coordinates (metres) to WGS84 lon/lat and back."""

    def __init__(self, source_crs: str = CYME_INDIA_LCC_PROJ, precision: int = 7) -> None:
        self.source_crs = source_crs
        self.precision = precision
        self._forward = _transformer(source_crs, WGS84)
        self._inverse = _transformer(WGS84, source_crs)

    def to_lonlat(self, x: float, y: float) -> tuple[float, float]:
        lon, lat = self._forward.transform(x, y)
        return (round(lon, self.precision), round(lat, self.precision))

    def to_source(self, lon: float, lat: float) -> tuple[float, float]:
        x, y = self._inverse.transform(lon, lat)
        return (round(x, 3), round(y, 3))

    def many_to_lonlat(self, points: Iterable[tuple[float, float]]) -> list[tuple[float, float]]:
        pts = list(points)
        if not pts:
            return []
        xs, ys = zip(*pts, strict=True)
        lons, lats = self._forward.transform(xs, ys)
        return [
            (round(lo, self.precision), round(la, self.precision)) for lo, la in zip(lons, lats, strict=True)
        ]


@lru_cache(maxsize=16)
def _transformer(src: str, dst: str) -> Transformer:
    return Transformer.from_crs(CRS.from_user_input(src), CRS.from_user_input(dst), always_xy=True)
