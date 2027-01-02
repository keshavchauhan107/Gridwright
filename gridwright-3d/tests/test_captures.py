"""Captures: from a file with splats to tiles that lie at their place."""

from __future__ import annotations

import json
import math
from collections import namedtuple
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from gridwright_3d.captures import prepare
from gridwright_3d.captures.clean import all_but_the_least, cropped, light
from gridwright_3d.captures.formats import harmonics, read_splats
from gridwright_3d.captures.ground import ground, outline, shown_well
from gridwright_3d.captures.place import Placement, errors, fit
from gridwright_3d.captures.splats import C0, Splats, matrices
from gridwright_3d.captures.tiles import LIMIT, cut
from gridwright_3d.captures.upright import rotation, upright
from gridwright_3d.config import Settings
from gridwright_3d.errors import InvalidRequest
from gridwright_3d.geo import Frame, metres
from tests import glb, riverside
from tests.yard_splats import HALF, HOUSE, POLE, ground_at, write_ply, write_sog, write_spz, yard

HERE = riverside.ORIGIN
TILTED = rotation(np.array([0.5, -0.4, 0.75]))


@pytest.fixture(scope="module")
def place() -> Splats:
    return yard()


@pytest.fixture(scope="module")
def tilted(place: Splats) -> Splats:
    """As a program makes it that knows nothing of up and down: turned anyhow. Its z axis is not up."""
    return place.moved(1.0, TILTED.T, np.array([3.0, 4.0, 5.0]))


@pytest.fixture(scope="module")
def ply(tilted: Splats, tmp_path_factory: pytest.TempPathFactory) -> bytes:
    return write_ply(tmp_path_factory.mktemp("ply") / "yard.ply", tilted).read_bytes()


# ---------------------------------------------------------------------- files
@pytest.mark.parametrize("kind", ["ply", "spz2", "spz3", "sog"])
def test_all_kinds_of_files_hold_the_same(kind: str, tilted: Splats, tmp_path: Path) -> None:
    write = {"ply": write_ply, "sog": write_sog, "spz2": lambda p, s: write_spz(p, s, 2), "spz3": write_spz}[kind]
    found = read_splats(write(tmp_path / "file", tilted)).splats
    assert np.abs(found.at - tilted.at).max() < 0.01
    assert np.abs(found.size / tilted.size - 1).max() < 0.05
    assert np.abs(found.opacity - tilted.opacity).max() < 0.01
    assert np.abs(found.colour - tilted.colour).max() < 0.02
    assert np.abs(matrices(found.turn) - matrices(tilted.turn)).max() < 0.02


def test_the_colour_that_depends_on_the_side_is_folded_in(tmp_path: Path) -> None:
    s = yard().take(np.arange(3))
    rest = np.zeros((3, 3, 3))
    rest[0, 2, 1] = 0.5  # the first splat is bluer seen along +z
    file = read_splats(write_ply(tmp_path / "a.ply", s, rest))
    looks = np.array([[0.0, 0.0, 1.0]])
    seen = file.seen(looks).colour - s.colour
    assert seen[0, 2] == pytest.approx(0.5 * harmonics(looks)[0, 1], abs=1e-4)
    assert np.abs(seen[1:]).max() < 1e-5
    assert np.abs(seen[0, :2]).max() < 1e-5


def test_files_that_are_something_else_or_broken(tmp_path: Path) -> None:
    path, few = tmp_path / "x", yard().take(np.arange(50))
    path.write_bytes(b"hello, this is a letter")
    with pytest.raises(InvalidRequest, match="no file with Gaussian splats"):
        read_splats(path)
    path.write_bytes(b"ply\nformat binary_little_endian 1.0\nelement vertex 1\nproperty float x\nend_header\n\0\0\0\0")
    with pytest.raises(InvalidRequest, match="point cloud"):
        read_splats(path)
    for write in (write_ply, write_spz, write_sog):
        whole = write(path, few).read_bytes()
        path.write_bytes(whole[: len(whole) * 2 // 3])
        with pytest.raises(InvalidRequest, match="damaged"):
            read_splats(path)


def test_rows_with_broken_numbers_are_left_out(tmp_path: Path) -> None:
    s = yard().take(np.arange(10))
    s.at[3, 1] = np.nan
    s.turn[5] = 0
    assert len(read_splats(write_ply(tmp_path / "a.ply", s)).splats) == 8


# ---------------------------------------------------------------------- the place
def test_up_is_found(tilted: Splats) -> None:
    up = upright(tilted).T @ np.array([0, 0, 1.0])  # in the axes of the file
    real = TILTED.T @ np.array([0, 0, 1.0])
    # the lawn itself slopes by almost 2 degrees; the walls and the roof say what is upright
    assert math.degrees(math.acos(min(1.0, float(up @ real)))) < 2.0


def test_the_ground_goes_on_below_the_house_and_the_dirt(place: Splats) -> None:
    floor = ground(place)
    x, y = (v.ravel() for v in np.meshgrid(*[np.arange(-25, 25, 1.0)] * 2))
    assert np.abs(floor.at(x, y) - ground_at(x, y)).max() < 0.3
    lawn = y < 0
    assert np.abs(floor.at(x[lawn], y[lawn]) - ground_at(x[lawn], y[lawn])).max() < 0.08


def test_the_edge_goes_around_what_is_shown_well(place: Splats) -> None:
    ring, hull = outline(shown_well(place))
    for corners in (np.array(ring), np.array(hull)):
        assert np.abs(np.abs(corners).max(axis=0) - HALF).max() < 5
    assert len(hull) <= 24


def test_dirt_in_the_sky_and_deep_below_goes(place: Splats) -> None:
    left = cropped(place, shown_well(place), ground(place))
    assert left.at[:, 2].max() < POLE[2] + 1
    assert left.at[:, 2].min() > -2
    pole = np.hypot(left.at[:, 0] - POLE[0], left.at[:, 1] - POLE[1]) < 0.05
    assert left.at[pole, 2].max() > POLE[2] - 0.5


def test_what_nobody_sees_has_no_light(place: Splats) -> None:
    west, south, wide, deep, high = HOUSE
    s = place.take(np.arange(len(place)))
    x, y, z = s.at.T
    roof = (z == high) & (abs(x - west - wide / 2) < 3) & (abs(y - south - deep / 2) < 3)
    s.at[:5] = [[west + wide / 2 + k, south + deep / 2, high / 2] for k in range(5)]  # five of the lawn, in the house
    lit = light(s)
    assert lit[:5].max() < 0.1 * lit[roof].mean()


def test_the_least_go_first() -> None:
    keep = all_but_the_least(np.array([50.0, 1.0, 48.0, 1.0]), 0.025)
    assert keep.tolist() == [True, False, True, False]


# ---------------------------------------------------------------------- tiles
def test_every_splat_is_in_one_leaf_and_the_rest_are_coarse(place: Splats) -> None:
    files = {}
    for tile, data in cut(place):
        files[tile.name] = data
    leaves = [t for t in tile if not t.children]
    assert sum(t.count for t in leaves) == len(place)
    assert len(leaves) > 1
    assert tile.name == "0"
    assert set(files) == {t.name for t in tile}
    for t in tile:
        assert t.count <= LIMIT
        for c in t.children:
            assert c.error < t.error
            assert all(a >= b for a, b in zip(c.box[:3], t.box[:3], strict=True))
            assert all(a <= b for a, b in zip(c.box[3:], t.box[3:], strict=True))


def test_a_tile_says_where_its_splats_are() -> None:
    s = yard().moved(1.0, TILTED, np.zeros(3)).take(np.arange(0, 4000, 7))
    ((_, data),) = cut(s)
    tile = glb.read(data)
    (node,), (mesh,) = tile.json["nodes"], tile.json["meshes"]
    names = mesh["primitives"][0]["attributes"]
    x, y, z = (tile.values(names["POSITION"]) * node["scale"] + node["translation"]).T
    at = np.stack([x, -z, y], axis=-1)  # glTF has y up
    assert np.abs(np.sort(at, axis=0) - np.sort(s.at, axis=0)).max() < 0.002
    size = tile.values(names["KHR_gaussian_splatting:SCALE"]) * node["scale"][0]
    assert np.sort(size.ravel()) == pytest.approx(np.sort(s.size.ravel()), abs=0.002)
    colour = 0.5 + C0 * tile.values(names["KHR_gaussian_splatting:SH_DEGREE_0_COEF_0"])
    assert np.abs(np.sort(colour, axis=0) - np.sort(s.colour, axis=0)).max() < 0.005
    assert "KHR_gaussian_splatting" in tile.json["extensionsRequired"]


# ---------------------------------------------------------------------- placing
def _points() -> tuple[Any, Any, Any, Placement]:
    real = Placement(*HERE, turn=33.0, scale=0.8)
    at = np.array([[-20.0, -15.0], [18.0, -22.0], [22.0, 17.0], [-16.0, 21.0], [2.0, 3.0]])
    return at, *real.on_map(at), real


def test_points_give_place_turn_and_size() -> None:
    at, lon, lat, real = _points()
    found = fit(at, lon, lat)
    assert (found.turn, found.scale) == pytest.approx((real.turn, real.scale), abs=1e-6)
    assert max(e["error_m"] for e in errors(at, lon, lat, found)) < 0.002


def test_a_wrong_point_is_told_by_the_others() -> None:
    at, lon, lat, _ = _points()
    x, y = Frame(*HERE).to_local(lon, lat)
    lon, lat = Frame(*HERE).to_lonlat(x + np.array([0, 0, 0.6, 0, 0]), y)
    found = errors(at, lon, lat, fit(at, lon, lat))
    off = [e["without_it_m"] for e in found]
    assert off.index(max(off)) == 2
    assert found[2]["without_it_m"] == pytest.approx(0.6, abs=0.01)
    assert found[2]["error_m"] < 0.5  # it pulls the place towards itself, so this alone would make it look better


def test_points_that_say_nothing() -> None:
    at = np.array([[0.0, 0.0], [0.5, 0.5]])
    lon, lat = Placement(*HERE).on_map(at)
    with pytest.raises(InvalidRequest, match="same place"):
        fit(at, lon, lat)
    with pytest.raises(InvalidRequest, match="At least two"):
        fit(at[:1], lon[:1], lat[:1])
    moved = fit(at[:1], lon[:1], lat[:1], 2.0, 45.0)
    assert (moved.scale, moved.turn) == (2.0, 45.0)


# ---------------------------------------------------------------------- the API
def _add(client: TestClient, body: bytes, **about: Any) -> dict[str, Any]:
    answer = client.post("/v1/captures", params={"wait": 120, "name": "Yard", "credit": "Nobody"} | about, content=body)
    assert answer.status_code == 200, answer.text
    found: dict[str, Any] = answer.json()
    assert found["status"] == "done", found
    return found


def test_a_capture_from_file_to_map(client: TestClient, ply: bytes) -> None:
    found = _add(client, ply)
    assert found["placement"] is None
    assert not found["reused"]
    assert found["counts"]["in_file"] > found["counts"]["splats"] > 20_000
    assert "options" not in found
    url = f"/v1/captures/{found['id']}"

    # what was at (x, y) of the yard is now at the middle of the capture's area plus that
    turned, shift = np.array(found["axes"]["rotation"]), np.array(found["axes"]["shift"])
    yard_at = np.array([[-20, -20, 0], [20, -18, 0], [22, 17, 0], [-18, -2, 0], [12, -9, 0]], dtype=float)
    yard_at[:, 2] = ground_at(yard_at[:, 0], yard_at[:, 1])
    at = (yard_at @ TILTED + [3.0, 4.0, 5.0]) @ turned.T + shift
    lon, lat = Frame(*HERE).to_lonlat(yard_at[:, 0], yard_at[:, 1])
    points = [{"at": a.tolist(), "lon": x, "lat": y, "name": "P"} for a, x, y in zip(at, lon, lat, strict=True)]

    tried = client.put(f"{url}/placement?save=false", json={"points": points}).json()
    assert tried["placement"]["enough_points"]
    assert client.get(url).json()["placement"] is None

    placed = client.put(f"{url}/placement", json={"points": points}).json()
    p = placed["placement"]
    assert p["worst_m"] < 0.1
    assert max(q["without_it_m"] for q in p["points"]) < 0.15
    assert p["scale"] == pytest.approx(1, abs=0.005)
    assert max(abs(q["above_ground_m"]) for q in p["points"]) < 0.25
    west, south, east, north = placed["bounds"]
    assert west < HERE[0] < east
    assert south < HERE[1] < north
    assert metres((west, HERE[1]), (east, HERE[1])) == pytest.approx(2 * HALF, abs=8)

    tileset = client.get(f"{url}/tileset.json").json()
    assert tileset["asset"]["copyright"] == "Nobody"
    assert tileset["root"]["transform"] != [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
    tile = client.get(f"{url}/{tileset['root']['content']['uri']}")
    assert tile.headers["content-type"] == "model/gltf-binary"
    assert "immutable" in tile.headers["cache-control"]
    assert client.get("/v1/captures").json()[0]["id"] == found["id"]
    assert any("Nobody" in json.dumps(c) for c in client.get("/v1/credits").json())


def test_the_ground_of_a_placed_capture_is_that_of_the_map(client: TestClient, ply: bytes) -> None:
    before = client.get("/v1/terrain").json()
    found = _add(client, ply, lon=HERE[0], lat=HERE[1])
    assert found["placement"]["by"] == "hand"
    after = client.get("/v1/terrain").json()
    assert after != before
    assert client.delete(f"/v1/captures/{found['id']}").status_code == 204
    assert client.get("/v1/captures").json() == []
    assert client.get(f"/v1/captures/{found['id']}").status_code == 404
    assert client.get("/v1/terrain").json() == before


def test_the_same_file_is_prepared_once(client: TestClient, ply: bytes) -> None:
    found = _add(client, ply)
    assert _add(client, ply, name="Again")["reused"]
    changed = client.patch(f"/v1/captures/{found['id']}", json={"name": "Garden"}).json()
    assert changed["name"] == "Garden"
    assert client.patch(f"/v1/captures/{found['id']}", json={"id": "x"}).status_code == 422


def test_what_cannot_be_taken(client: TestClient, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    assert client.post("/v1/captures", content=b"").status_code == 422
    assert client.post("/v1/captures?lon=5", content=b"x").status_code == 422
    assert client.post("/v1/captures?georeferenced=true", content=b"x").status_code == 422
    failed = client.post("/v1/captures?wait=60", content=b"no splats at all").json()
    assert failed["status"] == "failed"
    assert "PLY, SPZ and SOG" in failed["error"]["message"]
    assert client.put(f"/v1/captures/{failed['id']}/placement", json={"lon": 1, "lat": 1}).status_code == 409
    assert client.get(f"/v1/captures/{failed['id']}/t/..%2Fcapture.json").status_code == 404

    limit = settings.capture_mb * 1_000_000
    assert client.get(f"/v1/captures/room?bytes={limit + 1}").status_code == 413
    assert client.get("/v1/captures/room?bytes=1000").json()["largest"] == limit
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(prepare.shutil, "disk_usage", lambda _: usage(1, 1, 400_000_000))
    assert client.get("/v1/captures/room?bytes=1000").status_code == 507
    assert client.post("/v1/captures", content=b"x").status_code == 507
    assert not any((settings.captures_dir / "incoming").glob("*"))


def test_one_point_moves_a_capture_without_turning_it(client: TestClient, ply: bytes) -> None:
    found = _add(client, ply, lon=HERE[0], lat=HERE[1])
    url = f"/v1/captures/{found['id']}/placement"
    turned = client.put(url, json={"lon": HERE[0], "lat": HERE[1], "turn": 20, "scale": 1.5}).json()["placement"]
    assert (turned["turn"], turned["scale"]) == (20, 1.5)
    point = {"at": [1, 2, 0], "lon": HERE[0], "lat": HERE[1]}
    moved = client.put(url, json={"points": [point]}).json()["placement"]
    assert (moved["turn"], moved["scale"]) == (20, 1.5)
    assert not moved["enough_points"]
    assert moved["points"][0]["error_m"] < 0.001
