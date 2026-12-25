"""Operations on WGS84 polylines: measure, interpolate, cut and offset (local planar approximation)."""

from __future__ import annotations

import bisect
import math
from dataclasses import dataclass, field

from gridwright.domain.geometry import haversine_m

Point = tuple[float, float]
M_PER_DEG_LAT = 111_320.0


def offset(point: Point, bearing_deg: float, distance_m: float) -> Point:
    """Move a point by ``distance_m`` towards ``bearing_deg`` (0 = north, clockwise)."""
    lon, lat = point
    rad = math.radians(bearing_deg)
    dlat = distance_m * math.cos(rad) / M_PER_DEG_LAT
    dlon = distance_m * math.sin(rad) / (M_PER_DEG_LAT * math.cos(math.radians(lat)))
    return (round(lon + dlon, 7), round(lat + dlat, 7))


def bearing(a: Point, b: Point) -> float:
    lat1, lat2 = math.radians(a[1]), math.radians(b[1])
    dlon = math.radians(b[0] - a[0])
    x = math.sin(dlon) * math.cos(lat2)
    y = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlon)
    return (math.degrees(math.atan2(x, y)) + 360) % 360


@dataclass
class Polyline:
    points: list[Point]
    cumulative: list[float] = field(init=False)

    def __post_init__(self) -> None:
        if len(self.points) < 2:
            raise ValueError("A polyline needs at least two points")
        self.cumulative = [0.0]
        for i in range(1, len(self.points)):
            self.cumulative.append(self.cumulative[-1] + haversine_m(self.points[i - 1], self.points[i]))

    @property
    def length_m(self) -> float:
        return self.cumulative[-1]

    def _segment(self, distance: float) -> int:
        d = min(max(distance, 0.0), self.length_m)
        return max(0, min(len(self.points) - 2, bisect.bisect_right(self.cumulative, d) - 1))

    def point_at(self, distance: float) -> Point:
        d = min(max(distance, 0.0), self.length_m)
        i = self._segment(d)
        seg = self.cumulative[i + 1] - self.cumulative[i]
        t = 0.0 if seg == 0 else (d - self.cumulative[i]) / seg
        a, b = self.points[i], self.points[i + 1]
        return (round(a[0] + (b[0] - a[0]) * t, 7), round(a[1] + (b[1] - a[1]) * t, 7))

    def bearing_at(self, distance: float) -> float:
        i = self._segment(distance)
        return bearing(self.points[i], self.points[i + 1])

    def vertices_between(self, start: float, end: float) -> list[Point]:
        """Original vertices strictly between two distances (used as section polyline vertices)."""
        return [p for p, c in zip(self.points, self.cumulative, strict=True) if start < c < end]
