"""Writes made-up vector tiles, and serves them like a map server."""

from __future__ import annotations

import json
import struct
from typing import Any

import numpy as np

from gridwright_3d.geo import tile_x, tile_y
from gridwright_3d.surroundings import ZOOM
from tests import riverside

EXTENT = 4096
URL = "https://maps.example/tiles.json"
Path = list[tuple[float, float]]


def varint(value: int) -> bytes:
    out = bytearray()
    value &= (1 << 64) - 1
    while value > 127:
        out.append(value & 127 | 128)
        value >>= 7
    return bytes([*out, value])


def message(number: int, data: bytes) -> bytes:
    return varint(number << 3 | 2) + varint(len(data)) + data


def _value(value: Any) -> bytes:
    if isinstance(value, bool):
        return varint(7 << 3) + varint(value)
    if isinstance(value, str):
        return message(1, value.encode())
    if isinstance(value, float):
        return varint(3 << 3 | 1) + struct.pack("<d", value)
    return varint(4 << 3) + varint(value)


def feature(kind: int, tags: list[int], paths: list[list[tuple[int, int]]]) -> bytes:
    """A line (2) or an area (3) of points in the units of the tile."""
    numbers, here = [], (0, 0)
    for path in paths:
        for k, point in enumerate(path):
            if k < 2:
                numbers.append(1 | 1 << 3 if k == 0 else 2 | (len(path) - 1) << 3)
            numbers += [(d << 1) ^ (d >> 63) for d in (point[0] - here[0], point[1] - here[1])]
            here = point
        if kind == 3:
            numbers.append(7 | 1 << 3)
    packed = b"".join(map(varint, tags)), b"".join(map(varint, numbers))
    return message(2, packed[0]) + varint(3 << 3) + varint(kind) + message(4, packed[1])


def tile(layers: dict[str, list[tuple[int, dict[str, Any], list[list[tuple[int, int]]]]]]) -> bytes:
    """A tile of layers with features: kind, properties and paths."""
    out = b""
    for name, features in layers.items():
        keys = sorted({k for _, properties, _ in features for k in properties})
        values: list[Any] = []
        body = b""
        for kind, properties, paths in features:
            tags = []
            for k, v in properties.items():
                values.append(v)
                tags += [keys.index(k), len(values) - 1]
            body += message(2, feature(kind, tags, paths))
        body += b"".join(message(3, k.encode()) for k in keys) + b"".join(message(4, _value(v)) for v in values)
        out += message(
            3, message(1, name.encode()) + body + varint(5 << 3) + varint(EXTENT) + varint(15 << 3) + b"\x02"
        )
    return out


def in_tile(path: Path, column: int, row: int) -> list[tuple[int, int]]:
    """Points of the made-up street (metres) in the units of a tile."""
    lon, lat = zip(*(riverside.place(*p) for p in path), strict=True)
    x, y = (tile_x(np.array(lon), ZOOM) - column) * EXTENT, (tile_y(np.array(lat), ZOOM) - row) * EXTENT
    return [(round(float(a)), round(float(b))) for a, b in zip(x, y, strict=True)]


class MapServer:
    """Answers for the tiles around the made-up street. Buildings are outlines with their holes, a height and more
    properties; ways are lines with a class."""

    def __init__(self, buildings: list[tuple[list[Path], dict[str, Any]]], ways: list[tuple[Path, dict[str, Any]]]):
        self.buildings, self.ways = buildings, ways
        self.asked: list[str] = []
        self.down = False

    def __call__(self, url: str) -> bytes:
        self.asked.append(url)
        if self.down:
            raise OSError("The network is down")
        if url == URL:
            return json.dumps({"tiles": ["https://maps.example/v1/{z}/{x}/{y}.pbf"], "maxzoom": ZOOM}).encode()
        z, x, y = (int(part) for part in url.removesuffix(".pbf").split("/")[-3:])
        assert z == ZOOM

        def turned(ring: list[tuple[int, int]], hole: bool) -> list[tuple[int, int]]:
            area = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:] + ring[:1], strict=True))
            return ring if (area > 0) is not hole else ring[::-1]

        areas = [
            (3, properties, [turned(in_tile(ring, x, y), k > 0) for k, ring in enumerate(rings)])
            for rings, properties in self.buildings
        ]
        lines = [(2, properties, [in_tile(path, x, y)]) for path, properties in self.ways]
        return tile({"water": [(3, {}, [[(0, 0), (9, 0), (9, 9)]])], "building": areas, "transportation": lines})


def box(west: float, south: float, east: float, north: float) -> Path:
    return [(west, south), (east, south), (east, north), (west, north)]
