"""Reads the tiles back, and checks the rules of glTF that a viewer relies on."""

from __future__ import annotations

import itertools
import json
from dataclasses import dataclass
from typing import Any

import numpy as np
from numpy.typing import NDArray

TYPES = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
WIDTH = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}


@dataclass
class Tile:
    json: dict[str, Any]
    buffers: list[bytes]

    def view(self, index: int) -> bytes:
        v = self.json["bufferViews"][index]
        start = v.get("byteOffset", 0)
        assert (
            start + v["byteLength"] <= self.json["buffers"][v["buffer"]]["byteLength"] == len(self.buffers[v["buffer"]])
        )
        return self.buffers[v["buffer"]][start : start + v["byteLength"]]

    def values(self, index: int) -> NDArray[Any]:
        a = self.json["accessors"][index]
        v = self.json["bufferViews"][a["bufferView"]]
        kind, width = np.dtype(TYPES[a["componentType"]]), WIDTH[a["type"]]
        size = kind.itemsize * width
        stride, offset = v.get("byteStride", size), a.get("byteOffset", 0)
        assert (v.get("byteOffset", 0) + offset) % kind.itemsize == 0
        assert stride >= size
        if v.get("target") == 34962:  # attributes of corners start at multiples of 4
            assert stride % 4 == 0
            assert offset % 4 == 0
        data = self.view(a["bufferView"])
        assert offset + stride * (a["count"] - 1) + size <= len(data)
        rows = np.ndarray((a["count"], width), dtype=kind, buffer=data, offset=offset, strides=(stride, kind.itemsize))
        if "min" in a:
            assert np.allclose(rows.min(axis=0), a["min"])
            assert np.allclose(rows.max(axis=0), a["max"])
        return rows[:, 0] if width == 1 else rows

    def elements(self) -> list[tuple[str, str, str]]:
        """Kind, id and feeder from the property table."""
        found = self.json.get("extensions", {}).get("EXT_structural_metadata")
        if not found:
            return []
        (table,) = found["propertyTables"]
        names = {v["value"]: v["name"] for v in found["schema"]["enums"]["kind"]["values"]}

        def strings(column: dict[str, int]) -> list[str]:
            ends = np.frombuffer(self.view(column["stringOffsets"]), dtype=np.uint32)
            assert len(ends) == table["count"] + 1
            data = self.view(column["values"])
            assert len(data) == ends[-1]  # not a byte more, says the standard, so a column of empty texts cannot be
            return [data[a:b].decode() for a, b in itertools.pairwise(ends)]

        p = table["properties"]
        kinds = [names[k] for k in self.view(p["kind"]["values"])[: table["count"]]]
        feeders = strings(p["feeder"]) if "feeder" in p else [""] * table["count"]
        return list(zip(kinds, strings(p["id"]), feeders, strict=True))

    def nodes(self) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        """Every node with its only primitive."""
        listed = self.json["scenes"][0].get("nodes", [])
        assert sorted(listed) == list(range(len(self.json.get("nodes", []))))
        found = []
        for node in self.json.get("nodes", []):
            (primitive,) = self.json["meshes"][node["mesh"]]["primitives"]
            found.append((node, primitive))
        return found


def read(data: bytes, parts: bytes = b"") -> Tile:
    assert data[:4] == b"glTF"
    version, length, size = (int.from_bytes(data[k : k + 4], "little") for k in (4, 8, 12))
    assert (version, length, length % 4, size % 4) == (2, len(data), 0, 0)
    assert data[16:20] == b"JSON"
    document = json.loads(data[20 : 20 + size])
    at = 20 + size
    binary = int.from_bytes(data[at : at + 4], "little")
    assert data[at + 4 : at + 8] == b"BIN\0"
    assert (at + 8) % 8 == 0  # columns of the property table start at multiples of 8 in the file
    assert at + 8 + binary == len(data)
    buffers = [data[at + 8 :]]
    if len(document["buffers"]) > 1:
        assert document["buffers"][1]["uri"] == "../parts.bin"
        buffers.append(parts)
    assert set(document.get("extensionsRequired", [])) <= set(document["extensionsUsed"])
    return Tile(document, buffers)
