"""The files of a scene: valid, complete, in the right place, and small."""

from __future__ import annotations

import base64
import json
import math
from typing import Any

import numpy as np
import pytest

from gridwright_3d.assemble import build_scene
from gridwright_3d.geo import Frame
from gridwright_3d.rules import Rules
from gridwright_3d.scene import Scene
from gridwright_3d.tiles import LEAD, LOW_VOLTAGE, POST, POST_UNIT, RADIUS_UNIT, TileSet, cut
from tests import browser_fixture, glb, riverside


@pytest.fixture(scope="module")
def tileset(tiles: TileSet) -> dict[str, Any]:
    found: dict[str, Any] = json.loads(tiles.files["tileset.json"])
    return found


@pytest.fixture(scope="module")
def read(tiles: TileSet) -> dict[str, glb.Tile]:
    parts = tiles.files["parts.bin"]
    return {n: glb.read(d, parts) for n, d in tiles.files.items() if n.endswith(".glb")}


def blocks(tileset: dict[str, Any]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = tileset["root"]["children"]
    return found


def lines(tile: glb.Tile) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Corners (segments x 2 x 3), looks and features of the line segments of a tile."""
    (primitive,) = [p for _, p in tile.nodes() if p.get("mode") == 1]
    a = primitive["attributes"]
    return (
        tile.values(a["POSITION"]).reshape(-1, 2, 3),
        tile.values(a["_WIRE"])[::2],
        tile.values(a["_FEATURE_ID_0"])[::2],
    )


# ---------------------------------------------------------------------- valid and complete
def test_every_file_can_be_read(tiles: TileSet, tileset: dict[str, Any], read: dict[str, glb.Tile]) -> None:
    listed = []
    for block in blocks(tileset):
        listed += [block["content"]["uri"], *(c["content"]["uri"] for c in block["children"])]
    assert sorted(listed) == sorted(read)
    for tile in read.values():
        count = len(tile.elements())
        for node, primitive in tile.nodes():
            values = {k: tile.values(i) for k, i in primitive["attributes"].items()}
            if "indices" in primitive:
                assert tile.values(primitive["indices"]).max() < len(values["POSITION"])
            for ids in primitive.get("extensions", {}).get("EXT_mesh_features", {}).get("featureIds", []):
                numbers = values["_FEATURE_ID_0"]
                assert numbers.max() < count
                assert len(np.unique(numbers)) == ids["featureCount"] or primitive.get("mode") == 4
            instances = node.get("extensions", {}).get("EXT_mesh_gpu_instancing")
            if instances:
                columns = [tile.values(i) for i in instances["attributes"].values()]
                assert len({len(c) for c in columns}) == 1
                turn = tile.values(instances["attributes"]["ROTATION"]) / 32767
                assert np.allclose(np.linalg.norm(turn, axis=1), 1, atol=1e-3)


def test_tiles_in_which_nothing_belongs_to_a_feeder(rules: Rules) -> None:
    """Here a tower stands alone in its tile. A column of empty texts would not be valid."""
    files = cut(build_scene(riverside.high_voltage_request(), rules)).files
    read = [glb.read(d, files["parts.bin"]) for n, d in files.items() if n.endswith(".glb")]
    bare = [t for t in read if not any(feeder for _, _, feeder in t.elements())]
    assert bare
    for tile in bare:
        assert {kind for kind, _, _ in tile.elements()} == {"structure"}
        (table,) = tile.json["extensions"]["EXT_structural_metadata"]["propertyTables"]
        assert set(table["properties"]) == {"id", "kind"}


def test_every_element_is_in_its_tile(scene: Scene, tiles: TileSet, read: dict[str, glb.Tile]) -> None:
    drawn = {x.feature for x in (*scene.parts, *scene.wires, *scene.leads)}
    assert set(tiles.tile_of) == drawn
    for number, name in tiles.tile_of.items():
        assert tuple(scene.features[number]) in read[name].elements()


def test_nothing_is_lost_between_scene_and_tiles(scene: Scene, read: dict[str, glb.Tile]) -> None:
    fine = [t for n, t in read.items() if n.startswith("t/17-")]
    instances = sum(
        len(t.values(node["extensions"]["EXT_mesh_gpu_instancing"]["attributes"]["TRANSLATION"]))
        for t in fine
        for node, _ in t.nodes()
        if "extensions" in node
    )
    assert instances == len(scene.parts)
    coarse = [lines(t) for n, t in read.items() if n.startswith("t/16-")]
    posts = sum(int(((look[:, 3] & POST) > 0).sum()) for _, look, _ in coarse)
    assert posts == sum(s.is_pole for s in scene.supports)


# ---------------------------------------------------------------------- in the right place
def test_poles_are_where_the_data_says(scene: Scene, tileset: dict[str, Any], read: dict[str, glb.Tile]) -> None:
    """Through both ways a viewer can place a tile: the matrix for a globe and the origin for a flat map."""
    found = 0
    by_id = {s.id: s for s in scene.supports if s.id}
    for block in blocks(tileset):
        lon, lat, height = block["extras"]["origin"]
        to_globe = np.array(block["transform"]).reshape(4, 4).T
        for child in block["children"]:
            tile = read[child["content"]["uri"]]
            elements = tile.elements()
            for node, _ in tile.nodes():
                if not tile.json["meshes"][node["mesh"]].get("name", "").startswith("pole_"):
                    continue
                a = node["extensions"]["EXT_mesh_gpu_instancing"]["attributes"]
                places = tile.values(a["TRANSLATION"]).astype(float)
                for (x, up, south), n in zip(places, tile.values(a["_FEATURE_ID_0"]), strict=True):
                    kind, id, _ = elements[n]
                    if kind != "structure":
                        continue
                    s = by_id[id]
                    at = Frame(lon, lat).to_lonlat(np.array([x]), np.array([-south]))
                    assert riverside.metres((s.lon, s.lat), (float(at[0][0]), float(at[1][0]))) < 0.01
                    assert up + height == pytest.approx(s.ground, abs=0.01)
                    globe = to_globe @ [x, -south, up, 1]
                    assert globe[:3] == pytest.approx(Frame(s.lon, s.lat).to_ecef(s.ground)[12:15], abs=0.05)
                    found += 1
    assert found == len(riverside.POLES)


def test_boxes_hold_their_content(tileset: dict[str, Any], read: dict[str, glb.Tile]) -> None:
    def holds(outer: list[float], inner: list[float]) -> bool:
        low = all(o <= i + 1e-12 for o, i in zip(outer[:2], inner[:2], strict=True)) and outer[4] <= inner[4] + 1e-6
        return (
            low
            and all(o >= i - 1e-12 for o, i in zip(outer[2:4], inner[2:4], strict=True))
            and outer[5] >= inner[5] - 1e-6
        )

    root = tileset["root"]["boundingVolume"]["region"]
    for block in blocks(tileset):
        region = block["boundingVolume"]["region"]
        assert holds(root, region)
        lon, lat, height = block["extras"]["origin"]
        for child in [block, *block["children"]]:
            inner = child["boundingVolume"]["region"]
            assert holds(region, inner)
            corners, _, _ = lines(read[child["content"]["uri"]])
            points = corners.reshape(-1, 3)
            east, north = Frame(lon, lat).to_lonlat(points[:, 0].astype(float), -points[:, 2].astype(float))
            assert np.radians(east).min() >= inner[0]
            assert np.radians(east).max() <= inner[2]
            assert np.radians(north).min() >= inner[1]
            assert np.radians(north).max() <= inner[3]
            assert points[:, 1].min() + height >= inner[4]
            assert points[:, 1].max() + height <= inner[5]


# ---------------------------------------------------------------------- lines
def test_what_a_line_segment_says_about_itself(scene: Scene, read: dict[str, glb.Tile]) -> None:
    kinds = {f"{f.kind}/{f.id}" for f in scene.features}
    assert "lv_segment/V1" in kinds
    seen = set()
    for name, tile in read.items():
        corners, looks, features = lines(tile)
        elements = tile.elements()
        for (start, end), (radius, phase, _surface, bits), n in zip(corners, looks, features, strict=True):
            kind, _, _ = elements[n]
            seen.add((name[2:4], kind, int(bits)))
            if bits & POST:
                assert kind in ("structure", "support")
                assert start[0] == end[0]  # upright
                assert 6 < end[1] - start[1] < 11
                assert 0.1 < 2 * radius * POST_UNIT < 0.4
            else:
                assert 0.003 < radius * RADIUS_UNIT < 0.02
                assert phase in range(5)
            if kind == "lv_segment":
                assert bits & LOW_VOLTAGE
            if kind == "section":
                assert not bits & LOW_VOLTAGE
    assert ("17", "device", LEAD) in seen
    assert ("16", "structure", POST) in seen
    assert not {s for s in seen if s[0] == "16" and s[2] & LEAD}  # too small to see from far


def test_a_conductor_is_drawn_close_to_its_curve(
    scene: Scene, tileset: dict[str, Any], read: dict[str, glb.Tile]
) -> None:
    """Between the corners of its segments a wire differs from the parabola by less than 2 cm."""
    number = scene.features.index(("section", "S5", "RVS-01"))
    wire = next(w for w in scene.wires if w.feature == number and w.phase == 2)
    a, b = scene.world(wire.a, wire.from_), scene.world(wire.b, wire.to)
    span = math.hypot(b[0] - a[0], b[1] - a[1])
    checked = 0
    for block in blocks(tileset):
        lon, lat, height = block["extras"]["origin"]
        (x0,), (y0,) = Frame(scene.lon, scene.lat).to_local(np.array([lon]), np.array([lat]))
        for child in block["children"]:
            tile = read[child["content"]["uri"]]
            corners, looks, features = lines(tile)
            elements = tile.elements()
            for segment, look, n in zip(corners, looks, features, strict=True):
                if elements[n] != ("section", "S5", "RVS-01") or look[1] != 2 or look[3] & LEAD:
                    continue
                x, up, south = segment.mean(axis=0)
                t = math.hypot(x + x0 - a[0], -south + y0 - a[1]) / span
                curve = a[2] + (b[2] - a[2]) * t - 4 * wire.sag * t * (1 - t)
                assert up + height == pytest.approx(curve, abs=0.02)
                checked += 1
    assert checked >= 3


# ---------------------------------------------------------------------- small
def test_a_long_street_stays_small(rules: Rules) -> None:
    """Poles share their shapes: a new one costs its places, not its triangles."""
    count = 120
    structures = [
        {"id": f"P{k}", "kind": "pole", "lonlat": riverside.place(35 * k, 0), "height_m": 11, "shape": "circular",
         "strength_dan": 300}
        for k in range(count)
    ]  # fmt: skip
    nodes = [{"id": f"N{k}", "lonlat": s["lonlat"], "structure_id": s["id"]} for k, s in enumerate(structures)]
    sections = [{"id": f"S{k}", "from_node": f"N{k}", "to_node": f"N{k + 1}"} for k in range(count - 1)]
    devices = [
        {"id": f"L{k}", "type": "overhead_line", "section_id": f"S{k}", "equipment_id": "OHL-COVERED"}
        for k in range(count - 1)
    ]
    network = {"feeder_code": "RVS-09", "nodes": nodes, "sections": sections, "devices": devices}
    scene = build_scene(riverside.scene_request(networks=[network], grid={"structures": structures}), rules)
    files = cut(scene).files
    fine = sum(len(d) for n, d in files.items() if n.startswith("t/17-"))
    coarse = sum(len(d) for n, d in files.items() if n.startswith("t/16-"))
    assert fine / count < 3500  # bytes, with four conductors and six spacers per span
    assert coarse / count < 600
    assert len(files["parts.bin"]) < 60_000


def test_the_same_content_gives_the_same_files(tiles: TileSet, rules: Rules, ground: Any) -> None:
    again = cut(build_scene(riverside.scene_request(), rules, ground))
    assert again.files == tiles.files


# ---------------------------------------------------------------------- the viewer
def layout(tile: glb.Tile) -> set[tuple[Any, ...]]:
    """How every column of numbers in a tile is stored."""
    found = set()
    for node, primitive in tile.nodes():
        copies = node.get("extensions", {}).get("EXT_mesh_gpu_instancing", {}).get("attributes", {})
        columns = {**primitive["attributes"], **copies}
        if "indices" in primitive:
            columns["indices"] = primitive["indices"]
        for name, index in columns.items():
            a = tile.json["accessors"][index]
            v = tile.json["bufferViews"][a["bufferView"]]
            inside = a.get("byteOffset", 0) if "byteStride" in v else None
            stored = (a["componentType"], a["type"], a.get("normalized"), v.get("byteStride"), inside, v["buffer"])
            found.add((name, primitive.get("mode", 4), *stored))
    return found


def test_the_viewer_is_tested_with_the_present_format(tiles: TileSet, read: dict[str, glb.Tile]) -> None:
    """If this fails: ``python -m tests.browser_fixture``, then run the tests of the frontend."""
    stored = json.loads(browser_fixture.FILE.read_text(encoding="utf-8"))
    assert sorted(stored["tiles"]) == sorted(read)
    for name, text in stored["tiles"].items():
        old, new = glb.read(base64.b64decode(text)), read[name]
        assert old.json["extensionsUsed"] == new.json["extensionsUsed"]
        assert old.elements() == new.elements()
        assert layout(old) == layout(new)
