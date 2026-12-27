"""Buildings and ways from vector tiles, and what is close to what."""

from __future__ import annotations

import math
import os
import time
import urllib.error
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from gridwright_3d.geo import Frame
from gridwright_3d.nearby import close, inside
from gridwright_3d.surroundings import Surroundings, TileSource, around
from gridwright_3d.vector_tiles import read_layers
from tests import riverside
from tests.map_tiles import URL, MapServer, box, tile

STREET = Frame(*riverside.ORIGIN)
CLASSES = {"minor": 0, "path": 1}


# ---------------------------------------------------------------------- vector tiles
def test_a_tile_is_read_as_it_was_written() -> None:
    square, hole = [(100, 100), (300, 100), (300, 300), (100, 300)], [(150, 150), (150, 200), (200, 200)]
    properties = {"name": "Riverside café", "height": 5.5, "level": -2, "count": 300, "hide_3d": True}
    data = tile({
        "building": [(3, properties, [square, hole]), (3, {"count": 1}, [[(5000, -30), (5100, -30), (5100, 90)]])],
        "transportation": [(2, {"class": "minor"}, [[(0, 0), (4096, 4096)], [(10, 20), (30, 40), (30, 10)]])],
        "water": [(3, {}, [square])],
    })  # fmt: skip
    layers = read_layers(data, {"building", "transportation", "poi"})
    assert set(layers) == {"building", "transportation"}
    first, second = layers["building"]
    assert first.properties == properties
    assert first.first.tolist() == [0, 4]
    assert (first.points * 4096).tolist() == [list(p) for p in square + hole]
    assert second.properties == {"count": 1}
    assert (second.points[0] * 4096).tolist() == [5000, -30]  # beyond the edge of the tile
    (way,) = layers["transportation"]
    assert way.first.tolist() == [0, 2]
    assert (way.points * 4096).tolist() == [[0, 0], [4096, 4096], [10, 20], [30, 40], [30, 10]]


def test_what_is_not_a_tile_is_refused() -> None:
    assert read_layers(b"", {"building"}) == {}
    with pytest.raises(ValueError, match="Not a vector tile"):
        read_layers(b"<html>", {"building"})


# ---------------------------------------------------------------------- nearness, compared with looking at every pair
def test_points_close_to_lines() -> None:
    random = np.random.default_rng(3)
    points = random.uniform(-200, 200, (300, 2))
    start = random.uniform(-200, 200, (80, 2))
    lines = np.concatenate([start, start + random.uniform(-70, 70, (80, 2))], axis=1)
    lines[0, 2:] = lines[0, :2]  # a line without length is a point
    reach = random.uniform(1, 30, 80)
    p, n, away = close(points, lines, reach)
    found = {(a, b): d for a, b, d in sorted(zip(p.tolist(), n.tolist(), away.tolist(), strict=True), reverse=True)}
    expected = {}
    for i, (x, y) in enumerate(points.tolist()):
        for k, (x1, y1, x2, y2) in enumerate(lines.tolist()):
            length = math.hypot(x2 - x1, y2 - y1) or 1.0
            share = min(1.0, max(0.0, ((x - x1) * (x2 - x1) + (y - y1) * (y2 - y1)) / length**2))
            distance = math.hypot(x - x1 - (x2 - x1) * share, y - y1 - (y2 - y1) * share)
            if distance <= reach[k]:
                expected[i, k] = distance
    assert len(expected) > 100
    assert found == pytest.approx(expected)


def test_points_in_areas() -> None:
    # An L, a square with a courtyard, and a triangle that covers part of the square
    rings = [
        (0, [(0, 0), (60, 0), (60, 20), (20, 20), (20, 50), (0, 50)]),
        (1, [(100, 0), (180, 0), (180, 80), (100, 80)]), (1, [(120, 20), (120, 60), (160, 60), (160, 20)]),
        (2, [(150, -20), (250, -20), (200, 90)]),
    ]  # fmt: skip
    sides = np.array([[*a, *b] for _, r in rings for a, b in zip(r, r[1:] + r[:1], strict=True)], dtype=float)
    owner = np.array([n for n, r in rings for _ in r])
    points = np.array([[10, 40], [30, 40], [50, 10], [110, 40], [140, 40], [179, 40], [200, 0], [300, 0]], dtype=float)
    assert set(zip(*(a.tolist() for a in inside(points, sides, owner)), strict=True)) == {
        (0, 0), (2, 0), (3, 1), (5, 1), (5, 2), (6, 2)
    }  # fmt: skip


def test_nothing_is_close_to_nothing() -> None:
    none, points = np.zeros((0, 4)), np.zeros((3, 2))
    assert [len(a) for a in close(points, none, np.zeros(0))] == [0, 0, 0]
    assert [len(a) for a in close(np.zeros((0, 2)), np.zeros((1, 4)), np.ones(1))] == [0, 0, 0]
    assert [len(a) for a in inside(points, none, np.zeros(0, dtype=int))] == [0, 0]


# ---------------------------------------------------------------------- the map around a line
def look(server: MapServer, folder: Path, points: list[tuple[float, float]] | None = None) -> Surroundings:
    where = np.array(points or [(x, 0.0) for x in range(0, 110, 10)], dtype=float)
    return around(TileSource(URL, folder, server), STREET, where, CLASSES)


def test_buildings_and_ways_near_a_line(tmp_path: Path) -> None:
    yard = [box(30, 5, 60, 25), box(40, 10, 50, 20)]
    server = MapServer(
        [
            (yard, {"render_height": 7}),
            ([box(70, 6, 80, 12)], {"render_height": 4}),
            ([box(85, 6, 95, 12)], {"render_height": 9, "hide_3d": True}),  # drawn by its parts
            ([box(30, 400, 60, 420)], {"render_height": 5}),  # far away
        ],
        [
            ([(0.0, 8.0), (50.0, 8.0), (100.0, 30.0)], {"class": "minor"}),
            ([(20.0, -5.0), (20.0, 5.0)], {"class": "path", "brunnel": "tunnel"}),
            ([(20.0, -5.0), (20.0, 5.0)], {"class": "ferry"}),
            ([(60.0, -9.0), (60.0, 9.0)], {"class": "path", "brunnel": "bridge"}),
        ],
    )
    near = look(server, tmp_path)
    assert near.missing == 0
    order = np.argsort(near.centre[:, 0])
    assert near.height[order].tolist() == [7, 4]
    assert near.centre[order] == pytest.approx(np.array([(45, 15), (75, 9)]), abs=0.4)  # a unit of the tile is 0.56 m
    assert np.bincount(near.owner)[order].tolist() == [8, 4]  # with the courtyard
    assert np.diff(near.owner).min() >= 0
    points = np.array([(35, 15), (45, 15), (75, 9), (65, 9)], dtype=float)
    p, building = inside(points, near.sides, near.owner)
    assert sorted(zip(p.tolist(), near.height[building].tolist(), strict=True)) == [(0, 7), (2, 4)]
    assert sorted(near.place.tolist()) == [0, 0, 1]
    assert near.ways[near.place == 1][0] == pytest.approx([60, -9, 60, 9], abs=0.4)


def test_tiles_beside_each_other(tmp_path: Path) -> None:
    """A long line crosses the edge between two tiles; every building keeps its own height."""
    places = [0.0, 700.0, 1400.0, 2100.0, 2800.0]
    server = MapServer([([box(x, 3, x + 9, 9)], {"render_height": 3 + k}) for k, x in enumerate(places)], [])
    near = look(server, tmp_path, [(x, 0.0) for x in range(0, 2900, 10)])
    assert near.tiles >= 2
    found = {(round(float(x), -1), float(h)) for (x, _), h in zip(near.centre, near.height, strict=True)}
    assert found == {(round(x, -1), 3.0 + k) for k, x in enumerate(places)}
    for n in range(len(near.height)):
        mine = near.sides[near.owner == n]
        assert np.abs(mine[:, 0] - near.centre[n, 0]).max() < 6


def test_tiles_are_kept(tmp_path: Path) -> None:
    server = MapServer([([box(30, 5, 60, 25)], {"render_height": 7})], [])
    first = look(server, tmp_path)
    asked = len(server.asked)
    assert asked == 1 + first.tiles
    assert look(server, tmp_path).tiles == first.tiles
    assert len(server.asked) == asked
    # Old ones are asked for again; if that fails, they are better than nothing
    for path in tmp_path.rglob("*.pbf"):
        os.utime(path, (time.time() - 40 * 86400,) * 2)
    server.down = True
    again = look(server, tmp_path)
    assert (again.tiles, again.missing, len(again.height)) == (first.tiles, 0, 1)
    assert len(server.asked) > asked


def test_without_network(tmp_path: Path) -> None:
    server = MapServer([], [])
    server.down = True
    near = look(server, tmp_path)
    assert near.tiles == 0
    assert near.missing > 0
    assert len(near.height) == len(near.ways) == 0
    assert server.asked == [URL]
    source = TileSource(URL, tmp_path, server)
    source.tiles([(1, 1)])
    source.tiles([(1, 2)])  # soon after a failure nobody waits for another one
    assert server.asked == [URL, URL]


def test_a_tile_that_does_not_exist_is_empty(tmp_path: Path) -> None:
    def sea(url: str) -> bytes:
        if url == URL:
            return MapServer([], [])(url)
        raise urllib.error.HTTPError(url, 404, "Not Found", None, None)  # type: ignore[arg-type]

    near = around(TileSource(URL, tmp_path, sea), STREET, np.zeros((1, 2)), CLASSES)
    assert (near.tiles, near.missing) == (1, 0)


def test_only_web_addresses_are_opened(tmp_path: Path) -> None:
    (tmp_path / "secret.json").write_text('{"tiles": ["x"]}', encoding="utf-8")
    source = TileSource((tmp_path / "secret.json").as_uri(), tmp_path / "tiles")
    assert source.tiles([(0, 0)]) == {}


def test_kept_tiles_do_not_pile_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("gridwright_3d.surroundings._MOST", 5)
    answers: dict[str, Any] = {}

    def server(url: str) -> bytes:
        answers[url] = True
        return MapServer([], [])(url)

    source = TileSource(URL, tmp_path, server)
    source.tiles([(x, 7) for x in range(9)])
    assert len(list(source.folder.glob("*.pbf"))) == 5
