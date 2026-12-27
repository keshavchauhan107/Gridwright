"""Read layers of a GIS file, or plain rows held in memory (tests, small samples).

A layer is a list of dictionaries with the column names of the source. The geometry, when there is one, is under
``geometry`` as a list of (longitude, latitude) points: one for a point, the vertices of a line, or the outer ring
of a polygon. Positions are in WGS84 whatever the file uses, as everywhere in the platform.
"""

from __future__ import annotations

import struct
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, Protocol

import pyogrio
import pyogrio.errors
import pyogrio.raw
from gridwright.core.errors import FileFormatError
from gridwright.geo.crs import CoordinateTransformer

Row = dict[str, Any]
Point = tuple[float, float]
#: Coordinate systems that agree with WGS84 to within centimetres: SIRGAS 2000 is used as it is.
SAME_AS_WGS84 = frozenset({"EPSG:4326", "OGC:CRS84", "EPSG:4674"})


class RowSource(Protocol):
    """Where an adapter reads its rows."""

    name: str

    def rows(
        self,
        layer: str,
        *,
        columns: Iterable[str] | None = None,
        where: str | None = None,
        geometry: bool = True,
    ) -> list[Row]:
        """Rows of a layer, optionally only some columns and rows (``COLUMN = 'value'``)."""
        ...


def parse_wkb(data: bytes) -> list[Point]:
    """Points of a WKB point, line, multi-line (parts joined in order) or polygon (largest outer ring)."""
    points, _ = _read(data, 0)
    return points


def _read(data: bytes, at: int) -> tuple[list[Point], int]:
    order = "<" if data[at] == 1 else ">"
    kind = struct.unpack_from(order + "I", data, at + 1)[0]
    at += 5
    if kind & 0x20000000:  # EWKB with an SRID
        at += 4
    dims = 2 + bool(kind & 0x80000000) + bool(kind & 0x40000000)
    base = kind & 0xFFFF
    dims += {0: 0, 1: 1, 2: 1, 3: 2}[base // 1000]
    base %= 1000

    def ring(at: int) -> tuple[list[Point], int]:
        n = struct.unpack_from(order + "I", data, at)[0]
        values = struct.unpack_from(f"{order}{n * dims}d", data, at + 4)
        return [(values[i], values[i + 1]) for i in range(0, n * dims, dims)], at + 4 + 8 * n * dims

    if base == 1:
        values = struct.unpack_from(f"{order}{dims}d", data, at)
        return [(values[0], values[1])], at + 8 * dims
    if base == 2:
        return ring(at)
    count = struct.unpack_from(order + "I", data, at)[0]
    at += 4
    parts: list[list[Point]] = []
    for _ in range(count):
        part, at = ring(at) if base == 3 else _read(data, at)
        parts.append(part)
    if not parts:
        return [], at
    if base == 3:
        return parts[0], at  # the outer ring comes first
    if base == 6:
        return max(parts, key=len), at
    joined: list[Point] = []
    for part in parts:
        joined += part[1:] if joined and part and joined[-1] == part[0] else part
    return joined, at


class VectorSource:
    """A file GDAL can read: an Esri ``.gdb`` folder (or a ZIP that holds one), GeoPackage, Shapefile, GeoJSON..."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.name = path.name

    def layers(self) -> list[str]:
        try:
            return [str(name) for name, _kind in pyogrio.list_layers(self.path)]
        except pyogrio.errors.DataSourceError as exc:
            raise FileFormatError(f"Cannot open {self.name}: {exc}") from exc

    def rows(
        self,
        layer: str,
        *,
        columns: Iterable[str] | None = None,
        where: str | None = None,
        geometry: bool = True,
    ) -> list[Row]:
        wanted = list(columns) if columns is not None else None
        if wanted is not None and where:  # the filter only sees columns that are read
            wanted = list(dict.fromkeys([*wanted, where.partition("=")[0].strip()]))
        try:
            meta, _, shapes, fields = pyogrio.raw.read(
                str(self.path), layer=layer, columns=wanted, where=where, read_geometry=geometry
            )
        except (pyogrio.errors.DataSourceError, pyogrio.errors.DataLayerError) as exc:
            raise FileFormatError(f"Cannot read layer {layer} of {self.name}: {exc}") from exc
        names = [str(f) for f in meta["fields"]]
        rows: list[Row] = (
            [dict(zip(names, values, strict=True)) for values in zip(*fields, strict=True)] if names else []
        )
        if geometry and shapes is not None:
            rows = rows or [{} for _ in shapes]  # a layer without columns
            crs = str(meta.get("crs") or "")
            moved = None if not crs or crs in SAME_AS_WGS84 else CoordinateTransformer(crs, precision=8)
            for row, shape in zip(rows, shapes, strict=True):
                points = parse_wkb(shape) if shape is not None else []
                row["geometry"] = moved.many_to_lonlat(points) if moved and points else points
        return rows


class TableSource:
    """Rows held in memory: tests and small samples."""

    def __init__(self, layers: Mapping[str, list[Row]], name: str = "tables") -> None:
        self.layers = layers
        self.name = name

    def rows(
        self,
        layer: str,
        *,
        columns: Iterable[str] | None = None,
        where: str | None = None,
        geometry: bool = True,
    ) -> list[Row]:
        rows = self.layers.get(layer, [])
        if where:
            column, _, value = where.partition("=")
            key, expected = column.strip(), value.strip().strip("'")
            rows = [r for r in rows if str(r.get(key)) == expected]
        return [dict(r) for r in rows]


def number(value: Any, default: float = 0.0) -> float:
    """A finite float, else ``default``."""
    try:
        f = float(value)
    except (TypeError, ValueError):
        return default
    return f if f == f and abs(f) != float("inf") else default
