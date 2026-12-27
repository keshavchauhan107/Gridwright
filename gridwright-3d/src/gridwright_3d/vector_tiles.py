"""Reads vector tiles (Mapbox Vector Tile 2.1, protocol buffers): the properties and geometry of chosen layers."""

from __future__ import annotations

import struct
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import numpy as np

from gridwright_3d.geo import Floats
from gridwright_3d.scene import Ints

LINE, POLYGON = 2, 3
_MOVE, _CLOSE = 1, 7


@dataclass(frozen=True)
class TileFeature:
    kind: int  # 1: points, LINE or POLYGON
    properties: dict[str, Any]
    points: Floats  # of all its paths, as shares of the tile: x to the east, y to the south
    first: Ints  # where each path begins: a line, or a ring without its first point again at the end


def read_layers(tile: bytes, wanted: set[str]) -> dict[str, list[TileFeature]]:
    """The features of those wanted layers that the tile has."""
    found = {}
    for number, layer in _fields(memoryview(tile)):
        if number == 3:
            parts = list(_fields(layer))
            name = next(bytes(v).decode() for n, v in parts if n == 1)
            if name in wanted:
                found[name] = _features(parts)
    return found


def _features(layer: list[tuple[int, Any]]) -> list[TileFeature]:
    keys = [bytes(v).decode() for n, v in layer if n == 3]
    values = [_value(v) for n, v in layer if n == 4]
    extent = next((v for n, v in layer if n == 5), 4096)
    found = []
    for number, feature in layer:
        if number == 2:
            parts = dict(_fields(feature))
            tags = _varints(parts.get(2, b"")).tolist()
            properties = {keys[k]: values[v] for k, v in zip(tags[::2], tags[1::2], strict=True)}
            points, first = _geometry(_varints(parts.get(4, b"")))
            found.append(TileFeature(parts.get(3, 0), properties, points / extent, first))
    return found


def _geometry(numbers: Ints) -> tuple[Floats, Ints]:
    """Points and beginnings of the paths. Written are commands, each followed by the steps from point to point."""
    commands: list[int] = []
    first: list[int] = []
    at = points = 0
    while at < len(numbers):
        code = int(numbers[at])
        command, count = code & 7, code >> 3
        commands.append(at)
        if command == _MOVE:
            first += range(points, points + count)
        steps = 0 if command == _CLOSE else count
        points += steps
        at += 1 + 2 * steps
    is_step = np.ones(len(numbers), dtype=bool)
    is_step[commands] = False
    coded = numbers[is_step]
    way = ((coded >> 1) ^ -(coded & 1)).reshape(-1, 2)
    return np.cumsum(way, axis=0).astype(float), np.array(first, dtype=int)


# ---------------------------------------------------------------------- protocol buffers
def _fields(data: memoryview) -> Iterator[tuple[int, Any]]:
    """Number and value of every field of a message."""
    at, end = 0, len(data)
    while at < end:
        tag, at = _varint(data, at)
        kind = tag & 7
        if kind == 0:
            value, at = _varint(data, at)
            yield tag >> 3, value
            continue
        if kind == 2:
            size, at = _varint(data, at)
        elif kind in (1, 5):
            size = 8 if kind == 1 else 4
        else:
            raise ValueError(f"Not a vector tile: a field of type {kind}")
        yield tag >> 3, data[at : at + size]
        at += size


def _varint(data: memoryview, at: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        byte = data[at]
        at += 1
        value |= (byte & 127) << shift
        if byte < 128:
            return value, at
        shift += 7


def _varints(data: bytes | memoryview) -> Ints:
    """All numbers of a packed list at once. Those of a tile have 32 bits."""
    b = np.frombuffer(data, dtype=np.uint8).astype(np.int64)
    last = np.flatnonzero(b < 128)
    if not len(last):
        return np.zeros(0, dtype=np.int64)
    first = np.concatenate([[0], last[:-1] + 1])
    place = np.arange(last[-1] + 1) - np.repeat(first, last - first + 1)
    return np.add.reduceat((b[: last[-1] + 1] & 127) << (7 * place), first)


def _value(data: memoryview) -> Any:
    for number, v in _fields(data):
        if number == 1:
            return bytes(v).decode()
        if number == 2:
            return struct.unpack("<f", v)[0]
        if number == 3:
            return struct.unpack("<d", v)[0]
        if number == 6:
            return (v >> 1) ^ -(v & 1)
        if number == 7:
            return bool(v)
        return v - (1 << 64) if v >> 63 else v  # a negative whole number is written as 64 bits
    return None
