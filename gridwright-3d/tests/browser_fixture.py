"""The made-up street as the browser gets it, for the tests of the viewer (frontend/src/app/features/scene3d).

Run ``python -m tests.browser_fixture`` after a change of the tile format; test_tiles.py tells when it is needed.
"""

from __future__ import annotations

import base64
import json
import tempfile
from pathlib import Path
from typing import Any

from gridwright_3d.assemble import build_scene
from gridwright_3d.config import PROJECT_DIR
from gridwright_3d.rules import Rules
from gridwright_3d.scene import Scene
from gridwright_3d.terrain import ElevationModel
from gridwright_3d.tiles import TileSet, cut
from tests import riverside

FILE = PROJECT_DIR.parent / "frontend/src/app/features/scene3d/engine/fixtures/riverside.json"


def content(scene: Scene, tiles: TileSet) -> dict[str, Any]:
    names = sorted(n for n in tiles.files if n.endswith(".glb"))
    return {
        "note": "Made by gridwright-3d/tests/browser_fixture.py; do not edit",
        "tileset": json.loads(tiles.files["tileset.json"]),
        "tiles": {n: base64.b64encode(tiles.files[n]).decode() for n in names},
        # longitude, latitude and ground height of the poles, to check where the viewer puts them
        "poles": {s.id: [s.lon, s.lat, round(s.ground, 3)] for s in scene.supports if s.id and s.is_pole},
    }


def main() -> None:
    with tempfile.TemporaryDirectory() as folder:
        riverside.write_elevation(Path(folder))
        rules = Rules(PROJECT_DIR / "defaults" / "construction.yaml")
        scene = build_scene(riverside.scene_request(), rules, ElevationModel(Path(folder)))
    FILE.parent.mkdir(parents=True, exist_ok=True)
    FILE.write_text(json.dumps(content(scene, cut(scene)), indent=1) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
