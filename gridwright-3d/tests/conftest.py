from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from gridwright_3d.api import create_app
from gridwright_3d.assemble import build_scene
from gridwright_3d.config import PROJECT_DIR, Settings
from gridwright_3d.rules import Rules
from gridwright_3d.scene import Scene
from gridwright_3d.terrain import ElevationModel
from gridwright_3d.tiles import TileSet, cut
from tests import riverside


@pytest.fixture(scope="session")
def rules() -> Rules:
    return Rules(PROJECT_DIR / "defaults" / "construction.yaml")


@pytest.fixture(scope="session")
def elevation(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Folder with the elevation model of the made-up street."""
    folder = tmp_path_factory.mktemp("dem")
    riverside.write_elevation(folder)
    return folder


@pytest.fixture(scope="session")
def ground(elevation: Path) -> ElevationModel:
    return ElevationModel(elevation)


@pytest.fixture(scope="session")
def scene(rules: Rules, ground: ElevationModel) -> Scene:
    return build_scene(riverside.scene_request(), rules, ground)


@pytest.fixture(scope="session")
def tiles(scene: Scene) -> TileSet:
    return cut(scene)


@pytest.fixture
def settings(tmp_path: Path, elevation: Path) -> Settings:
    caches = {"scenes_dir": tmp_path / "scenes", "tiles_dir": tmp_path / "tiles", "captures_dir": tmp_path / "captures"}
    return Settings(_env_file=None, terrain_dir=elevation, surroundings_url=None, **caches)  # type: ignore[call-arg]


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings, inline=True)) as c:
        yield c
