"""Ground elevation: the poles and the ground a viewer draws come from the same model."""

from __future__ import annotations

import zlib
from pathlib import Path

import numpy as np
import pytest
import rasterio
from numpy.typing import NDArray
from rasterio.transform import from_origin

from gridwright_3d.geo import tile_x, tile_y
from gridwright_3d.scene import Scene
from gridwright_3d.terrain import MAX_ZOOM, TILE_SIZE, ElevationModel, decode_terrarium, terrarium
from tests import riverside


def read_png(data: bytes) -> NDArray[np.uint8]:
    """RGB pictures as gridwright_3d.png writes them."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    at, chunks = 8, {}
    while at < len(data):
        size, kind = int.from_bytes(data[at : at + 4]), data[at + 4 : at + 8]
        body = data[at + 8 : at + 8 + size]
        assert int.from_bytes(data[at + 8 + size : at + 12 + size]) == zlib.crc32(kind + body)
        chunks[kind] = body
        at += 12 + size
    width, height = (int.from_bytes(chunks[b"IHDR"][k : k + 4]) for k in (0, 4))
    rows = np.frombuffer(zlib.decompress(chunks[b"IDAT"]), dtype=np.uint8).reshape(height, 1 + width * 3)
    assert rows[0, 0] == 0
    assert (rows[1:, 0] == 2).all()
    return np.cumsum(rows[:, 1:].astype(np.uint32), axis=0).astype(np.uint8).reshape(height, width, 3)


def drawn_height(ground: ElevationModel, lon: float, lat: float, zoom: int = MAX_ZOOM) -> float:
    """Height of the ground as MapLibre draws it: between the pixels of a tile, whose first lies at its corner."""
    x, y = float(tile_x(lon, zoom)), float(tile_y(lat, zoom))
    tile = decode_terrarium(read_png(terrarium(ground.tile(zoom, int(x), int(y)))))
    px, py = (x % 1) * TILE_SIZE, (y % 1) * TILE_SIZE
    i, j = min(int(px), TILE_SIZE - 2), min(int(py), TILE_SIZE - 2)
    u, v = px - i, py - j
    top, bottom = (tile[row, i] * (1 - u) + tile[row, i + 1] * u for row in (j, j + 1))
    return float(top * (1 - v) + bottom * v)


def test_poles_stand_on_the_drawn_ground(scene: Scene, ground: ElevationModel) -> None:
    """The plan allows 0.5 m."""
    for s in scene.supports:
        assert drawn_height(ground, s.lon, s.lat) == pytest.approx(s.ground, abs=0.1), s.id


def test_heights_between_the_points_of_the_model(ground: ElevationModel) -> None:
    lon, lat = np.array([-50.0, -49.9991, -50.0204]), np.array([-20.0, -20.0007, -19.9893])
    assert np.allclose(ground.at(lon, lat), riverside.hill(lon, lat), atol=0.1)


def test_outside_the_model(ground: ElevationModel) -> None:
    assert np.isnan(ground.at(np.array([-51.0]), np.array([-20.0]))[0])
    assert ground.covers(10, int(tile_x(-50, 10)), int(tile_y(-20, 10)))
    assert not ground.covers(10, 0, 0)
    assert np.isfinite(ground.tile(10, 0, 0)).all()  # a map needs heights everywhere


def test_two_models_join_without_a_gap(tmp_path: Path) -> None:
    step = 1 / 3600
    west = -50.0 - 60 * step
    riverside.write_elevation(tmp_path, "a.tif", west=west, size=60)
    riverside.write_elevation(tmp_path, "b.tif", west=west + 60 * step, size=60)
    both = ElevationModel(tmp_path)
    lon = np.linspace(-50.0 - 5 * step, -50.0 + 5 * step, 41)
    lat = np.full(41, -20.0)
    assert np.allclose(both.at(lon, lat), riverside.hill(lon, lat), atol=0.1)


def test_far_views_read_a_coarser_copy(ground: ElevationModel) -> None:
    zoom = 9
    tile = ground.tile(zoom, int(tile_x(-50, zoom)), int(tile_y(-20, zoom)))
    assert tile.shape == (TILE_SIZE, TILE_SIZE)
    assert 770 < tile.min() < tile.max() < 1230  # the slope over the 7 km of the model


def test_missing_values_are_sea_level(tmp_path: Path) -> None:
    data = np.full((10, 10), 5.0, dtype=np.float32)
    data[:, 5:] = -9999
    profile = {"driver": "GTiff", "width": 10, "height": 10, "count": 1, "dtype": "float32", "nodata": -9999}
    with rasterio.open(
        tmp_path / "sea.tif", "w", **profile, crs="EPSG:4326", transform=from_origin(0, 1, 0.1, 0.1)
    ) as f:
        f.write(data, 1)
    found = ElevationModel(tmp_path).at(np.array([0.15, 0.85]), np.array([0.55, 0.55]))
    assert found.tolist() == [5.0, 0.0]


def test_models_in_metres_are_not_used(tmp_path: Path) -> None:
    profile = {"driver": "GTiff", "width": 4, "height": 4, "count": 1, "dtype": "float32", "crs": "EPSG:32723"}
    with rasterio.open(tmp_path / "utm.tif", "w", **profile, transform=from_origin(0, 0, 30, 30)) as f:
        f.write(np.zeros((4, 4), dtype=np.float32), 1)
    model = ElevationModel(tmp_path)
    assert not model
    assert model.bounds is None


@pytest.mark.parametrize("height", [-430.0, 0.0, 1171.25, 8848.86])
def test_encoding(height: float) -> None:
    picture = read_png(terrarium(np.full((4, 4), height)))
    assert np.allclose(decode_terrarium(picture), height, atol=1 / 512)
