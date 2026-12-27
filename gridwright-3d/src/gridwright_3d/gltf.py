"""Writes glTF 2.0 binary files (GLB) for 3D Tiles 1.1.

Scenes are built with z up; glTF has y up. :func:`y_up` converts, and viewers of 3D Tiles turn the content back.
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from numpy.typing import NDArray

from gridwright_3d.parts import get_part

BYTE, UBYTE, SHORT, USHORT, FLOAT = 5120, 5121, 5122, 5123, 5126
ARRAY, ELEMENTS = 34962, 34963  # what a buffer view is used for
LINES, TRIANGLES = 1, 4

# A corner of a shape. Normals are signed bytes (KHR_mesh_quantization), colours linear.
CORNER = np.dtype([("position", "<f4", 3), ("normal", "i1", 4), ("colour", "u1", 4)])


def y_up(v: NDArray[Any]) -> NDArray[Any]:
    return np.stack([v[..., 0], v[..., 2], -v[..., 1]], axis=-1)


def normal_bytes(normals: NDArray[Any]) -> NDArray[np.int8]:
    """Unit vectors as signed bytes with one byte of padding."""
    n = np.zeros((*normals.shape[:-1], 4), dtype=np.int8)
    n[..., :3] = np.round(y_up(normals) * 127)
    return n


@dataclass
class Glb:
    """A glTF document that grows with its binary data. ``external`` is the size of the shared buffer of parts."""

    external: int = 0
    json: dict[str, Any] = field(default_factory=dict)
    data: bytearray = field(default_factory=bytearray)

    def add(self, collection: str, item: dict[str, Any]) -> int:
        items = self.json.setdefault(collection, [])
        items.append(item)
        return len(items) - 1

    def view(self, data: bytes, *, stride: int | None = None, target: int | None = None) -> int:
        self.data += b"\0" * (-len(self.data) % 8)
        view: dict[str, Any] = {"buffer": 0, "byteOffset": len(self.data), "byteLength": len(data)}
        if stride:
            view["byteStride"] = stride
        if target:
            view["target"] = target
        self.data += data
        return self.add("bufferViews", view)

    def accessor(self, view: int, component: int, count: int, type_: str, *, offset: int = 0,
                 normalized: bool = False, bounds: NDArray[Any] | None = None) -> int:  # fmt: skip
        a: dict[str, Any] = {"bufferView": view, "componentType": component, "count": count, "type": type_}
        if offset:
            a["byteOffset"] = offset
        if normalized:
            a["normalized"] = True
        if bounds is not None:
            a["min"], a["max"] = bounds.min(axis=0).tolist(), bounds.max(axis=0).tolist()
        return self.add("accessors", a)

    def corners(self, vertices: NDArray[Any]) -> dict[str, int]:
        """Attributes of interleaved vertices with the fields of :data:`CORNER` and, optionally, a feature id."""
        view = self.view(vertices.tobytes(), stride=vertices.dtype.itemsize, target=ARRAY)
        offsets = {name: f[1] for name, f in (vertices.dtype.fields or {}).items()}
        count = len(vertices)
        found = {"POSITION": self.accessor(view, FLOAT, count, "VEC3", bounds=vertices["position"])}
        if "normal" in offsets:
            found["NORMAL"] = self.accessor(view, BYTE, count, "VEC3", offset=offsets["normal"], normalized=True)
        if "colour" in offsets:
            found["COLOR_0"] = self.accessor(view, UBYTE, count, "VEC4", offset=offsets["colour"], normalized=True)
        if "wire" in offsets:
            found["_WIRE"] = self.accessor(view, UBYTE, count, "VEC4", offset=offsets["wire"])
        if "feature" in offsets:
            found["_FEATURE_ID_0"] = self.accessor(view, USHORT, count, "SCALAR", offset=offsets["feature"])
        return found

    def to_bytes(self) -> bytes:
        self.data += b"\0" * (-len(self.data) % 8)
        buffers: list[dict[str, Any]] = [{"byteLength": len(self.data)}]
        if self.external:
            buffers.append({"byteLength": self.external, "uri": "../parts.bin"})
        document = {"asset": {"version": "2.0", "generator": "gridwright-3d"}, **self.json, "buffers": buffers}
        text = json.dumps(document, separators=(",", ":"), ensure_ascii=False).encode()
        text += b" " * ((4 - len(text)) % 8)  # so that the binary data starts at a multiple of 8, as metadata needs
        size = 12 + 8 + len(text) + 8 + len(self.data)
        return b"".join(
            (
                struct.pack("<4sII", b"glTF", 2, size),
                struct.pack("<I4s", len(text), b"JSON"),
                text,
                struct.pack("<I4s", len(self.data), b"BIN\0"),
                bytes(self.data),
            )
        )


class PartLibrary:
    """The shapes a scene uses, once each, in one buffer that all its tiles share: first all corners, then all indices.

    A tile that uses it has two views of it, made by :meth:`open` before anything else is added.
    """

    def __init__(self, parts: list[tuple[Any, ...]]) -> None:
        self.names = [str(part[0]) for part in parts]
        self.low, self.high = np.zeros((len(parts), 3)), np.zeros((len(parts), 3))
        self.accessors: list[list[dict[str, Any]]] = []  # of each part: position, normal, colour, indices
        corners, indices = bytearray(), bytearray()
        for k, part in enumerate(parts):
            mesh = get_part(*part).near
            rows = np.zeros(len(mesh.positions), dtype=CORNER)
            rows["position"] = y_up(mesh.positions)
            rows["normal"], rows["colour"] = normal_bytes(mesh.normals), mesh.colours
            self.low[k], self.high[k] = rows["position"].min(axis=0), rows["position"].max(axis=0)
            found = Glb()
            at, count = len(corners), len(rows)
            found.accessor(0, FLOAT, count, "VEC3", offset=at, bounds=rows["position"])
            found.accessor(0, BYTE, count, "VEC3", offset=at + 12, normalized=True)
            found.accessor(0, UBYTE, count, "VEC4", offset=at + 16, normalized=True)
            found.accessor(1, USHORT, len(mesh.indices), "SCALAR", offset=len(indices))
            self.accessors.append(found.json["accessors"])
            corners += rows.tobytes()
            indices += mesh.indices.astype("<u2").tobytes()
        size = CORNER.itemsize
        self.views = [
            {"buffer": 1, "byteOffset": 0, "byteLength": len(corners), "byteStride": size, "target": ARRAY},
            {"buffer": 1, "byteOffset": len(corners), "byteLength": len(indices), "target": ELEMENTS},
        ]
        self.data = bytes(corners + indices)

    def open(self) -> Glb:
        """A document that can use the shapes."""
        return Glb(external=len(self.data), json={"bufferViews": list(self.views)})

    def mesh(self, glb: Glb, part: int, material: int) -> int:
        """A mesh of ``glb`` that takes its data from the shared buffer (buffer 1)."""
        position, normal, colour, indices = (glb.add("accessors", a) for a in self.accessors[part])
        primitive = {
            "attributes": {"POSITION": position, "NORMAL": normal, "COLOR_0": colour},
            "indices": indices,
            "material": material,
        }
        return glb.add("meshes", {"name": self.names[part], "primitives": [primitive]})


KINDS = [
    "section", "device", "lv_segment", "structure", "support", "hv_segment",
    "power_transformer", "substation_equipment",
]  # fmt: skip
SCHEMA = {
    "id": "gridwright",
    "enums": {"kind": {"values": [{"name": k, "value": i} for i, k in enumerate(KINDS)], "valueType": "UINT8"}},
    "classes": {
        "element": {
            "name": "Element of the network",
            "properties": {
                "id": {"type": "STRING", "semantic": "ID", "required": True},
                "kind": {"type": "ENUM", "enumType": "kind", "required": True},
                "feeder": {"type": "STRING"},  # poles and high voltage have none
            },
        }
    },
}


def add_elements(glb: Glb, elements: list[tuple[str, str, str]]) -> None:
    """The property table: kind, id and feeder of every feature of the tile. Where nothing belongs to a feeder, the
    property is left out: the standard allows no column of empty texts, since a buffer view has at least one byte."""

    def strings(values: list[str]) -> dict[str, int]:
        texts = [v.encode() for v in values]
        offsets = np.concatenate([[0], np.cumsum([len(t) for t in texts])]).astype("<u4")
        return {"values": glb.view(b"".join(texts)), "stringOffsets": glb.view(offsets.tobytes())}

    kinds = np.array([KINDS.index(e[0]) for e in elements], dtype=np.uint8)
    properties = {"id": strings([e[1] for e in elements]), "kind": {"values": glb.view(kinds.tobytes())}}
    if any(e[2] for e in elements):
        properties["feeder"] = strings([e[2] for e in elements])
    table = {"class": "element", "count": len(elements), "properties": properties}
    glb.json.setdefault("extensions", {})["EXT_structural_metadata"] = {"schema": SCHEMA, "propertyTables": [table]}
