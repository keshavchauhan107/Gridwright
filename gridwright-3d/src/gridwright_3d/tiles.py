"""Cuts a scene into 3D Tiles 1.1.

One coarse tile per Web Mercator tile of zoom 16 (about 600 m) shows devices as boxes, and poles and conductors as
lines, each in one draw call. Up to four fine tiles of zoom 17 replace it near the viewer: every insulator, spacer and
lead, as instances of shapes that all tiles share (``parts.bin``).

A tile and its fine tiles use one flat frame around the centre of the coarse tile. ``transform`` puts it on the
ellipsoid for any viewer; ``extras.origin`` gives longitude, latitude and height for a viewer of a flat map.
"""

from __future__ import annotations

import itertools
import json
import math
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from numpy.typing import NDArray

from gridwright_3d import __version__
from gridwright_3d.geo import Floats, Frame, tile_lat, tile_lon, tile_x, tile_y
from gridwright_3d.gltf import (
    ELEMENTS,
    FLOAT,
    LINES,
    SHORT,
    TRIANGLES,
    USHORT,
    Glb,
    PartLibrary,
    add_elements,
    normal_bytes,
    y_up,
)
from gridwright_3d.parts import Post, get_part
from gridwright_3d.scene import SURFACES, Ints, Lead, PlacedPart, Scene, Wire, columns, points

COARSE, FINE = 16, 17
# A coarse tile is refined when an error of this many metres gets visible: about 250 m from the viewer
COARSE_ERROR, ROOT_ERROR = 3.5, 120.0
UINT = 5125
STEPS = (1, 2, 3, 4, 6, 8, 12)  # segments a sagging conductor can be drawn with
SLACK, COARSE_SLACK = 0.015, 0.3  # metres a drawn conductor may differ from its curve
RADIUS_UNIT, POST_UNIT = 1e-4, 2e-3  # metres that the first value of _WIRE counts in
LEAD, LOW_VOLTAGE, POST = 1, 2, 4

Records = NDArray[Any]
_BAKED = np.dtype([("position", "<f4", 3), ("normal", "i1", 4), ("colour", "u1", 4), ("feature", "<u2"), ("_", "<u2")])
# Two corners make a segment. _WIRE: radius in 0.1 mm (of a post: 2 mm), phase, surface, and LEAD … POST as bits
_WIRE = np.dtype([("position", "<f4", 3), ("feature", "<u2"), ("_", "<u2"), ("wire", "u1", 4)])
# One copy of a shared shape: where it stands, its turn around the vertical as a quaternion, and its element
_COPY = np.dtype([("move", "<f4", 3), ("turn", "<i2", 4), ("feature", "<u2"), ("_", "<u2")])


@dataclass
class TileSet:
    files: dict[str, bytes] = field(default_factory=dict)
    tile_of: dict[int, str] = field(default_factory=dict)  # feature -> fine tile that shows it
    bounds: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)  # west, south, east, north


@dataclass
class _Tile:
    x: int
    y: int
    zoom: int
    supports: Ints

    @property
    def name(self) -> str:
        return f"t/{self.zoom}-{self.x}-{self.y}.glb"


def cut(scene: Scene) -> TileSet:
    return _Cutter(scene).run()


class _Cutter:
    def __init__(self, scene: Scene) -> None:
        self.scene = scene
        self.lon = np.array([s.lon for s in scene.supports])
        self.lat = np.array([s.lat for s in scene.supports])
        self.ground = np.array([s.ground for s in scene.supports])
        self.out = TileSet()

        p = columns(scene.parts, PlacedPart)
        keys: dict[tuple[Any, ...], int] = {}
        self.p_key = np.array([keys.setdefault(part, len(keys)) for part in p["part"]], dtype=int)
        self.keys, self.library = list(keys), PartLibrary(list(keys))
        self.p_support, self.p_feature = (np.array(p[k], dtype=int) for k in ("support", "feature"))
        self.p_at, self.p_yaw = points(p["at"]), np.array(p["yaw"], dtype=float)
        self.parts_at = _by(self.p_support, len(scene.supports))

        w = columns(scene.wires, Wire)
        self.w_a, self.w_b, self.w_feature = (np.array(w[k], dtype=int) for k in ("a", "b", "feature"))
        self.w_from, self.w_to, self.w_sag = points(w["from_"]), points(w["to"]), np.array(w["sag"], dtype=float)
        self.w_range = np.array([w["start"], w["end"]], dtype=float).T
        self.w_far = np.array(w["far"], dtype=bool)
        self.w_look = _look(w, 0)
        self.wires_at = _by(self.w_a, len(scene.supports))

        lead = columns(scene.leads, Lead)
        steps = np.array(lead["steps"], dtype=int)
        piece = np.repeat(np.arange(len(steps)), steps)  # the lead each straight piece belongs to
        first = np.cumsum(steps) - steps
        a, pull, b = (points(lead[k])[piece] for k in ("a", "pull", "b"))

        def along(share: Floats) -> Floats:
            t = share[:, None]
            return np.asarray((1 - t) ** 2 * a + 2 * t * (1 - t) * pull + t * t * b)

        number = np.arange(len(piece)) - first[piece]
        self.l_from, self.l_to = along(number / steps[piece]), along((number + 1) / steps[piece])
        self.l_support, self.l_feature = (np.array(lead[k], dtype=int)[piece] for k in ("support", "feature"))
        self.l_look = _look(lead, LEAD)[piece]
        self.leads_at = _by(self.l_support, len(scene.supports))

    def run(self) -> TileSet:
        (west, east), (south, north) = (np.radians([v.min(), v.max()]) for v in (self.lon, self.lat))
        children = []
        regions = [[west, south, east, north, self.ground.min(), self.ground.max()]]
        shown = np.unique(np.concatenate([self.p_support, self.w_a, self.l_support]))  # not where only cables meet
        for tile in _tiles(self.lon, self.lat, COARSE, shown):
            entry, region = self._tile(tile)
            children.append(entry)
            regions.append(region)
        root = _join(regions)
        self.out.bounds = (*(math.degrees(v) for v in root[:4]),)  # type: ignore[assignment]
        self.out.files["parts.bin"] = self.library.data
        tileset = {
            "asset": {
                "version": "1.1",
                "generator": f"gridwright-3d {__version__}",
                "extras": {"heights": "metres above the geoid (EGM2008)"},
            },
            "geometricError": ROOT_ERROR * 5,
            "root": {
                "boundingVolume": {"region": root},
                "geometricError": ROOT_ERROR,
                "refine": "REPLACE",
                **({"children": children} if children else {}),
            },
        }
        self.out.files["tileset.json"] = json.dumps(tileset, separators=(",", ":")).encode()
        return self.out

    # ------------------------------------------------------------------ one coarse tile and its fine ones
    def _tile(self, tile: _Tile) -> tuple[dict[str, Any], list[float]]:
        lon, lat = float(tile_lon(tile.x + 0.5, COARSE)), float(tile_lat(tile.y + 0.5, COARSE))
        height = float(np.round(self.ground[tile.supports].mean()))
        frame = Frame(lon, lat)
        content, box = self._coarse(tile, frame, height)
        self.out.files[tile.name] = content
        children, regions = [], [_region(box, frame, height)]
        for fine in _tiles(self.lon, self.lat, FINE, tile.supports):
            content, box = self._fine(fine, frame, height)
            self.out.files[fine.name] = content
            regions.append(_region(box, frame, height))
            children.append(
                {"boundingVolume": {"region": regions[-1]}, "geometricError": 0, "content": {"uri": fine.name}}
            )
        region = _join(regions)
        entry = {
            "boundingVolume": {"region": region},
            "geometricError": COARSE_ERROR,
            "refine": "REPLACE",
            "transform": frame.to_ecef(height),
            "content": {"uri": tile.name},
            "extras": {"origin": [lon, lat, height]},
            "children": children,
        }
        return entry, region

    def _places(self, supports: Ints, frame: Frame, height: float) -> Floats:
        x, y = frame.to_local(self.lon[supports], self.lat[supports])
        return np.stack([x, y, self.ground[supports] - height], axis=-1)

    def _wires(self, wires: Ints, frame: Frame, height: float, slack: float) -> Iterator[tuple[Floats, Ints]]:
        """Corners of the drawn segments (n x 2 x 3) and the wire each belongs to."""
        a = self._places(self.w_a[wires], frame, height) + self.w_from[wires]
        b = self._places(self.w_b[wires], frame, height) + self.w_to[wires]
        sag, limits = self.w_sag[wires], self.w_range[wires]
        need = np.sqrt(sag / slack) * (limits[:, 1] - limits[:, 0])
        classes = np.array(STEPS)[np.minimum(np.searchsorted(STEPS, need), len(STEPS) - 1)]
        for n in np.unique(classes):
            here = np.flatnonzero(classes == n)
            t = limits[here, :1] + (limits[here, 1:] - limits[here, :1]) * np.arange(n + 1) / n
            p = a[here, None] + (b[here] - a[here])[:, None] * t[..., None]
            p[..., 2] -= 4 * sag[here, None] * t * (1 - t)
            corners = np.stack([p[:, :-1], p[:, 1:]], axis=2).reshape(-1, 2, 3)
            yield corners, np.repeat(wires[here], n)

    def _fine(self, tile: _Tile, frame: Frame, height: float) -> tuple[bytes, Floats]:
        glb = self.library.open()
        material = _materials(glb)
        parts = _gather(self.parts_at, tile.supports)
        wires, leads = _gather(self.wires_at, tile.supports), _gather(self.leads_at, tile.supports)
        features = np.unique(np.concatenate([self.p_feature[parts], self.w_feature[wires], self.l_feature[leads]]))
        nodes: list[int] = []
        boxes: list[Floats] = []

        if len(parts):
            parts = parts[np.argsort(self.p_key[parts], kind="stable")]
            at = self._places(self.p_support[parts], frame, height) + self.p_at[parts]
            nodes += self._copies(glb, at, parts, features, material)
            low, high = (v[self.p_key[parts]] for v in (self.library.low, self.library.high))  # y is up in them
            reach = np.maximum(np.hypot(low[:, 0], low[:, 2]), np.hypot(high[:, 0], high[:, 2]))
            boxes += [at + np.stack([-reach, -reach, low[:, 1]], -1), at + np.stack([reach, reach, high[:, 1]], -1)]

        corners, looks, owners = [], [], []
        for line, wire in self._wires(wires, frame, height, SLACK):
            corners.append(line)
            looks.append(self.w_look[wire])
            owners.append(self.w_feature[wire])
        if len(leads):
            base = self._places(self.l_support[leads], frame, height)
            corners.append(np.stack([base + self.l_from[leads], base + self.l_to[leads]], axis=1))
            looks.append(self.l_look[leads])
            owners.append(self.l_feature[leads])
        if corners:
            nodes.append(_lines(glb, corners, looks, owners, features))
            boxes += [c.reshape(-1, 3) for c in corners]
        self._finish(glb, nodes, features)
        for f in features:
            self.out.tile_of.setdefault(int(f), tile.name)
        return glb.to_bytes(), np.concatenate(boxes)

    def _coarse(self, tile: _Tile, frame: Frame, height: float) -> tuple[bytes, Floats]:
        glb = Glb()
        material = _materials(glb)
        parts = _gather(self.parts_at, tile.supports)
        wires = _gather(self.wires_at, tile.supports)
        wires = wires[self.w_far[wires]]
        simple = {k: far for k in np.unique(self.p_key[parts]) if (far := get_part(*self.keys[k]).far)}
        parts = parts[np.isin(self.p_key[parts], list(simple))]
        features = np.unique(np.concatenate([self.p_feature[parts], self.w_feature[wires]]))
        at = self._places(self.p_support[parts], frame, height) + self.p_at[parts]
        nodes: list[int] = []
        boxes: list[Floats] = []

        lines = list(self._wires(wires, frame, height, COARSE_SLACK)) if len(wires) else []
        corners = [c for c, _ in lines]
        looks, owners = [self.w_look[w] for _, w in lines], [self.w_feature[w] for _, w in lines]
        shapes, indices, count = [], [], 0
        for key, mesh in simple.items():
            here = np.flatnonzero(self.p_key[parts] == key)
            if isinstance(mesh, Post):
                corners.append(np.stack([at[here], at[here] + [0.0, 0.0, mesh.height]], axis=1))
                radius = min(round(mesh.width / 2 / POST_UNIT), 255)
                look = np.array([radius, 0, SURFACES[mesh.surface], POST], dtype=np.uint8)
                looks.append(np.tile(look, (len(here), 1)))
                owners.append(self.p_feature[parts[here]])
                continue
            turn = _turn(self.p_yaw[parts[here]])
            n = len(mesh.positions)
            shape = np.zeros((len(here), n), dtype=_BAKED)
            position = np.einsum("kij,nj->kni", turn, mesh.positions) + at[here, None]
            shape["position"] = y_up(position)
            shape["normal"] = normal_bytes(np.einsum("kij,nj->kni", turn, mesh.normals))
            shape["colour"] = mesh.colours
            shape["feature"] = np.searchsorted(features, self.p_feature[parts[here]])[:, None]
            shapes.append(shape.reshape(-1))
            offsets = count + np.arange(len(here), dtype=np.int64)[:, None] * n
            indices.append((mesh.indices + offsets).reshape(-1))
            count += n * len(here)
            boxes.append(position.reshape(-1, 3))
        if shapes:
            attributes = glb.corners(np.concatenate(shapes))
            wide = count > 65535
            data = np.concatenate(indices).astype("<u4" if wide else "<u2")
            view = glb.view(data.tobytes(), target=ELEMENTS)
            primitive = {
                "attributes": attributes,
                "indices": glb.accessor(view, UINT if wide else USHORT, len(data), "SCALAR"),
                "mode": TRIANGLES,
                "material": material,
            }
            nodes.append(_mesh_node(glb, primitive, len(features)))
        if corners:
            nodes.append(_lines(glb, corners, looks, owners, features))
            boxes += [c.reshape(-1, 3) for c in corners]
        self._finish(glb, nodes, features)
        return glb.to_bytes(), np.concatenate(boxes) if boxes else np.zeros((1, 3))

    def _copies(self, glb: Glb, at: Floats, parts: Ints, features: Ints, material: int) -> Iterator[int]:
        """Nodes that draw one shape each at many places. ``parts`` are in the order of their shapes."""
        rows = np.zeros(len(parts), dtype=_COPY)
        half = self.p_yaw[parts] / 2
        rows["move"] = y_up(at)
        rows["turn"][:, 1], rows["turn"][:, 3] = np.round(np.sin(half) * 32767), np.round(np.cos(half) * 32767)
        rows["feature"] = np.searchsorted(features, self.p_feature[parts])
        size = _COPY.itemsize
        view = glb.view(rows.tobytes(), stride=size)
        key = self.p_key[parts]
        starts = np.flatnonzero(np.diff(key, prepend=-1))
        for start, stop in itertools.pairwise([*starts.tolist(), len(parts)]):
            here, first, count = rows[start:stop], start * size, stop - start
            attributes = {
                "TRANSLATION": glb.accessor(view, FLOAT, count, "VEC3", offset=first, bounds=here["move"]),
                "ROTATION": glb.accessor(view, SHORT, count, "VEC4", offset=first + 12, normalized=True),
                "_FEATURE_ID_0": glb.accessor(view, USHORT, count, "SCALAR", offset=first + 20),
            }
            ids = {"featureCount": len(set(here["feature"].tolist())), "attribute": 0, "propertyTable": 0}
            yield glb.add(
                "nodes",
                {
                    "mesh": self.library.mesh(glb, int(key[start]), material),
                    "extensions": {
                        "EXT_mesh_gpu_instancing": {"attributes": attributes},
                        "EXT_instance_features": {"featureIds": [ids]},
                    },
                },
            )

    def _finish(self, glb: Glb, nodes: list[int], features: Ints) -> None:
        if len(features):
            add_elements(glb, [(f.kind, f.id, f.feeder) for f in (self.scene.features[i] for i in features)])
        glb.json["scene"] = 0
        glb.json["scenes"] = [{"nodes": nodes}] if nodes else [{}]
        used = {"KHR_mesh_quantization"}
        for node in glb.json.get("nodes", []):
            used |= set(node.get("extensions", {}))
        if len(features):
            used |= {"EXT_structural_metadata"} | ({"EXT_mesh_features"} if "meshes" in glb.json else set())
        glb.json["extensionsUsed"] = sorted(used)
        needed = used & {"KHR_mesh_quantization", "EXT_mesh_gpu_instancing"}
        glb.json["extensionsRequired"] = sorted(needed)


# ---------------------------------------------------------------------- pieces of a document
def _materials(glb: Glb) -> int:
    rough = {"baseColorFactor": [1, 1, 1, 1], "metallicFactor": 0.0, "roughnessFactor": 0.85}
    return glb.add("materials", {"name": "painted", "pbrMetallicRoughness": rough})


def _mesh_node(glb: Glb, primitive: dict[str, Any], count: int) -> int:
    ids = {"featureCount": count, "attribute": 0, "propertyTable": 0}
    primitive["extensions"] = {"EXT_mesh_features": {"featureIds": [ids]}}
    return glb.add("nodes", {"mesh": glb.add("meshes", {"primitives": [primitive]})})


def _lines(glb: Glb, corners: list[Floats], looks: list[Records], owners: list[Ints], features: Ints) -> int:
    """Conductors as pairs of corners."""
    points = np.concatenate(corners)
    v = np.zeros((len(points), 2), dtype=_WIRE)
    v["position"] = y_up(points)
    v["feature"] = np.searchsorted(features, np.concatenate(owners))[:, None]
    v["wire"] = np.concatenate(looks)[:, None]
    dark = glb.add(
        "materials",
        {"name": "wire", "pbrMetallicRoughness": {"baseColorFactor": [0.07, 0.075, 0.08, 1], "metallicFactor": 0.0}},
    )
    primitive = {"attributes": glb.corners(v.reshape(-1)), "mode": LINES, "material": dark}
    return _mesh_node(glb, primitive, len(np.unique(v["feature"])))


# ---------------------------------------------------------------------- helpers
def _look(wires: dict[str, tuple[Any, ...]], bits: int) -> NDArray[np.uint8]:
    """The last column of :data:`_WIRE` for wires or leads."""
    radius = np.clip(np.round(np.array(wires["radius"], dtype=float) / RADIUS_UNIT), 1, 255)
    low = np.array(wires["low_voltage"], dtype=int) * LOW_VOLTAGE | bits
    return np.stack([radius, wires["phase"], wires["surface"], low], axis=-1).astype(np.uint8)


def _by(owner: Ints, count: int) -> tuple[Ints, Ints]:
    """Items sorted by owner, and where the items of each owner start."""
    order = np.argsort(owner, kind="stable")
    return order, np.searchsorted(owner[order], np.arange(count + 1))


def _gather(index: tuple[Ints, Ints], owners: Ints) -> Ints:
    order, starts = index
    found = [order[starts[o] : starts[o + 1]] for o in owners]
    return np.concatenate(found) if found else np.zeros(0, dtype=int)


def _tiles(lon: Floats, lat: Floats, zoom: int, supports: Ints) -> list[_Tile]:
    x = np.floor(tile_x(lon[supports], zoom)).astype(int)
    y = np.floor(tile_y(lat[supports], zoom)).astype(int)
    groups: dict[tuple[int, int], list[int]] = defaultdict(list)
    for s, tx, ty in zip(supports.tolist(), x.tolist(), y.tolist(), strict=True):
        groups[tx, ty].append(s)
    return [_Tile(tx, ty, zoom, np.array(group)) for (tx, ty), group in sorted(groups.items())]


def _turn(yaw: Floats) -> Floats:
    c, s, o, i = np.cos(yaw), np.sin(yaw), np.zeros_like(yaw), np.ones_like(yaw)
    return np.stack([np.stack([c, -s, o], -1), np.stack([s, c, o], -1), np.stack([o, o, i], -1)], axis=-2)


def _region(points: Floats, frame: Frame, height: float) -> list[float]:
    """Bounding volume of 3D Tiles: west, south, east, north in radians, least and greatest height."""
    low, high = points.min(axis=0) - 0.5, points.max(axis=0) + 0.5
    lon, lat = frame.to_lonlat(np.array([low[0], high[0]]), np.array([low[1], high[1]]))
    west, east, south, north = (math.radians(float(v)) for v in (*lon, *lat))
    return [west, south, east, north, float(low[2] + height), float(high[2] + height)]


def _join(regions: list[list[float]]) -> list[float]:
    r = np.array(regions)
    return [*r[:, :2].min(axis=0).tolist(), *r[:, 2:4].max(axis=0).tolist(), float(r[:, 4].min()), float(r[:, 5].max())]
