"""The HTTP API: scenes from request to tile, what is known about an element, terrain, and who may ask."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from threading import Event
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from gridwright_3d.api import create_app
from gridwright_3d.assemble import build_scene
from gridwright_3d.config import Settings
from gridwright_3d.geo import tile_x, tile_y
from gridwright_3d.log import configure_logging
from gridwright_3d.store import SceneStore
from gridwright_3d.terrain import decode_terrarium
from tests import riverside
from tests.test_terrain import read_png


@pytest.fixture
def scene(client: TestClient) -> dict[str, Any]:
    answer = client.post("/v1/scenes?wait=60", json=riverside.request())
    assert answer.status_code == 200, answer.text
    found: dict[str, Any] = answer.json()
    assert found["status"] == "done", found
    return found


# ---------------------------------------------------------------------- scenes
def test_what_a_scene_says_about_itself(scene: dict[str, Any]) -> None:
    assert scene["name"] == "Riverside"
    assert scene["feeders"] == ["RVS-01", "RVS-02"]
    assert scene["terrain"] is True
    assert scene["counts"]["structure"] == 8
    assert scene["counts"]["assumed_poles"] == 2
    assert scene["not_drawn"] == {"loads": 1}
    west, south, east, north = scene["bounds"]
    assert west < riverside.ORIGIN[0] < east
    assert south < riverside.ORIGIN[1] < north
    assert "reused" in scene
    assert not scene["reused"]


def test_the_same_content_is_built_once(client: TestClient, scene: dict[str, Any]) -> None:
    body = riverside.request() | {"name": "Another name"}
    body["networks"][0]["something_new"] = 1  # unknown fields do not matter
    again = client.post("/v1/scenes?wait=60", json=body).json()
    assert again["id"] == scene["id"]
    assert again["reused"]
    body["networks"][0]["devices"][-2]["state"] = "closed"
    other = client.post("/v1/scenes?wait=60", json=body).json()
    assert other["id"] != scene["id"]
    assert not other["reused"]


def test_a_client_finds_its_scene_without_sending_the_data(
    client: TestClient, settings: Settings, tmp_path: Path
) -> None:
    assert client.get("/v1/scenes?key=revision-1").status_code == 404
    scene = client.post("/v1/scenes?wait=60&key=revision-1", json=riverside.request()).json()
    found = client.get("/v1/scenes?key=revision-1").json()
    assert (found["id"], found["status"]) == (scene["id"], "done")
    assert "keys" not in found
    # The same data under another name: both lead to the one scene
    again = client.post("/v1/scenes?key=revision-2", json=riverside.request()).json()
    assert (again["id"], again["reused"]) == (scene["id"], True)
    assert {client.get(f"/v1/scenes?key=revision-{k}").json()["id"] for k in (1, 2)} == {scene["id"]}
    # With other rules the order would give another scene
    rules = tmp_path / "construction.yaml"
    rules.write_text(settings.rules_file.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
    with TestClient(create_app(settings.model_copy(update={"rules_file": rules}), inline=True)) as other:
        assert other.get("/v1/scenes?key=revision-1").status_code == 404
    client.delete(f"/v1/scenes/{scene['id']}")
    assert client.get("/v1/scenes?key=revision-1").status_code == 404


def test_the_last_scene_of_the_same_feeders_is_shown_while_a_new_one_is_built(
    client: TestClient, scene: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "previous" not in scene
    go = Event()

    def wait(*given: Any) -> Any:
        go.wait(30)
        return build_scene(*given)

    monkeypatch.setattr("gridwright_3d.jobs.build_scene", wait)
    body = riverside.request()
    body["networks"][0]["devices"][-2]["state"] = "closed"
    new = client.post("/v1/scenes", json=body).json()
    assert new["status"] in ("queued", "building")
    assert new["previous"] == scene["id"]
    go.set()
    done = client.get(f"/v1/scenes/{new['id']}?wait=60").json()
    assert done["status"] == "done"
    assert "previous" not in done
    # Other feeders are another place
    alone = client.post("/v1/scenes?wait=60", json=body | {"networks": body["networks"][:1]}).json()
    assert "previous" not in alone


def test_files_of_a_scene(client: TestClient, scene: dict[str, Any]) -> None:
    base = f"/v1/scenes/{scene['id']}"
    tileset = client.get(f"{base}/tileset.json")
    assert tileset.json()["asset"]["version"] == "1.1"
    assert "immutable" in tileset.headers["cache-control"]
    uri = tileset.json()["root"]["children"][0]["content"]["uri"]
    tile = client.get(f"{base}/{uri}")
    assert tile.headers["content-type"] == "model/gltf-binary"
    assert tile.content[:4] == b"glTF"
    assert len(client.get(f"{base}/parts.bin").content) > 1000


@pytest.mark.parametrize(
    "path",
    [
        "/v1/scenes/{id}/t/17-1-1.glb",
        "/v1/scenes/{id}/t/scene.json",
        "/v1/scenes/{id}/t/..%2Fscene.json",
        "/v1/scenes/{id}/t/..%2F..%2F..%2Fsecret.glb",
        "/v1/scenes/{id}/elements.sqlite",
        "/v1/scenes/..%2F..%2Fsecret/tileset.json",
        "/v1/scenes/0123456789abcdef0123",
        "/v1/scenes/0123456789abcdef0123/tileset.json",
        "/v1/scenes/{id}/elements/device/fuse:NONE",
        "/v1/scenes/{id}/elements/device/fuse:F1?feeder=RVS-02",
    ],
)
def test_nothing_else_can_be_read(client: TestClient, scene: dict[str, Any], path: str) -> None:
    answer = client.get(path.replace("{id}", scene["id"]))
    assert answer.status_code == 404
    assert "secret" not in answer.text


def test_an_element(client: TestClient, scene: dict[str, Any]) -> None:
    found = client.get(f"/v1/scenes/{scene['id']}/elements/section/S5?feeder=RVS-01").json()
    assert found["facts"]["arrangement"] == "triangular"
    assert found["facts"]["span_m"] == pytest.approx(35, abs=0.1)
    assert riverside.metres(tuple(found["lonlat"]), tuple(riverside.place(87.5, 0))) < 2
    assert 7 < found["height_m"] < 10
    rules = {d["rule"]: d for d in found["derived"]}
    assert rules["line.sag"]["source"]["url"].startswith("https://")
    assert client.get(f"/v1/scenes/{scene['id']}/{found['tile']}").status_code == 200
    # Structures belong to no feeder, whoever asks
    assert client.get(f"/v1/scenes/{scene['id']}/elements/structure/P2?feeder=RVS-02").json()["feeder"] == ""


def test_every_assumption_is_listed_with_its_elements(client: TestClient, scene: dict[str, Any]) -> None:
    listed = client.get(f"/v1/scenes/{scene['id']}/assumptions").json()
    assert {"pole.height", "pole.depth", "line.sag", "pole.assumed", "transformer.size"} <= {a["rule"] for a in listed}
    depth = next(a for a in listed if a["rule"] == "pole.depth")
    assert depth["by_kind"] == {"structure": 7, "support": 2}
    assert depth["elements"] == 9
    page = client.get(f"/v1/scenes/{scene['id']}/assumptions/pole.depth?offset=5&limit=3").json()
    assert (page["total"], len(page["elements"])) == (9, 3)


def test_delete(client: TestClient, scene: dict[str, Any]) -> None:
    assert client.delete(f"/v1/scenes/{scene['id']}").status_code == 204
    assert client.get(f"/v1/scenes/{scene['id']}").status_code == 404
    assert client.delete(f"/v1/scenes/{scene['id']}").status_code == 404


def test_a_scene_that_would_be_different_now_says_so(
    client: TestClient, scene: dict[str, Any], settings: Settings, tmp_path: Path
) -> None:
    assert client.get(f"/v1/scenes/{scene['id']}").json()["outdated"] is False
    rules = tmp_path / "construction.yaml"
    rules.write_text(settings.rules_file.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
    with TestClient(create_app(settings.model_copy(update={"rules_file": rules}), inline=True)) as other:
        found = other.get(f"/v1/scenes/{scene['id']}").json()
        assert (found["status"], found["outdated"]) == ("done", True)
        assert other.post("/v1/scenes?wait=60", json=riverside.request()).json()["id"] != scene["id"]


def test_opening_a_scene_keeps_it(client: TestClient, scene: dict[str, Any], settings: Settings) -> None:
    folder = settings.scenes_dir / scene["id"]
    os.utime(folder, (1000, 1000))
    client.get(f"/v1/scenes/{scene['id']}/tileset.json")
    assert folder.stat().st_mtime > 1000


# ---------------------------------------------------------------------- what can go wrong
@pytest.mark.parametrize(
    "body",
    ["", "{", "[]", '{"networks": []}', '{"networks": [{"feeder_code": "X", "nodes": [{"id": "N", "lonlat": 5}]}]}'],
)
def test_invalid_requests(client: TestClient, body: str) -> None:
    answer = client.post("/v1/scenes", content=body)
    assert answer.status_code == 422
    assert answer.json()["details"]["errors"]


def test_a_feeder_without_places_is_refused_with_a_reason(client: TestClient) -> None:
    network = {"feeder_code": "RVS-03", "nodes": [{"id": "A"}, {"id": "B"}],
               "sections": [{"id": "S", "from_node": "A", "to_node": "B"}]}  # fmt: skip
    found = client.post("/v1/scenes?wait=60", json={"networks": [network]}).json()
    assert found["status"] == "failed"
    assert found["error"] == {
        "error": "nothing_to_show",
        "message": "Nothing in this network has a position on the map",
    }


@pytest.mark.parametrize("line", [False, True])
def test_where_only_cables_meet_there_is_nothing_to_draw(client: TestClient, line: bool) -> None:
    """Such a place has no tile, also if there is nothing else. The scene reaches as far, for the lines on the map."""
    places = {"A": riverside.place(0, 0), "B": riverside.place(900, 0), "C": riverside.place(935, 0)}
    network = {
        "feeder_code": "RVS-03",
        "nodes": [{"id": n, "lonlat": at} for n, at in places.items() if line or n != "C"],
        "sections": [{"id": "S1", "from_node": "A", "to_node": "B"},
                     {"id": "S2", "from_node": "B", "to_node": "C"}][: 1 + line],
        "devices": [{"id": "D1", "type": "cable", "section_id": "S1"},
                    {"id": "D2", "type": "overhead_line", "section_id": "S2"}][: 1 + line],
    }  # fmt: skip
    scene = client.post("/v1/scenes?wait=60", json={"networks": [network]}).json()
    assert scene["status"] == "done", scene["error"]
    (west, south), (east, north) = places["A"], places["C" if line else "B"]
    assert scene["bounds"] == pytest.approx([west, south, east, north], abs=5e-5)
    root = client.get(f"/v1/scenes/{scene['id']}/tileset.json").json()["root"]
    assert ("children" in root) == line == bool(scene["counts"]["tiles"])
    for block in root.get("children", []):
        assert math.degrees(block["boundingVolume"]["region"][0]) == pytest.approx(places["B"][0], abs=5e-5)
    assert bool(client.get(f"/v1/scenes/{scene['id']}/parts.bin").content) == line
    report = client.get(f"/v1/scenes/{scene['id']}/clearances?online=false").json()
    assert sum(report["checked"].values()) == line


def test_a_failure_does_not_put_the_network_into_the_log(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(*_: object) -> None:
        raise ValueError("broken")

    monkeypatch.setattr("gridwright_3d.jobs.build_scene", fail)
    configure_logging()  # again, so that it writes where this test reads
    found = client.post("/v1/scenes?wait=60", json=riverside.request()).json()
    assert found["error"] == {"error": "internal", "message": "The scene could not be built (ValueError)"}
    log = capsys.readouterr().err
    assert "ValueError: broken" in log
    assert "RVS-01" not in log
    monkeypatch.undo()
    again = client.post("/v1/scenes?wait=60", json=riverside.request()).json()
    assert (again["id"], again["status"], again["error"]) == (found["id"], "done", None)


def test_an_interrupted_scene_does_not_build_forever(client: TestClient, settings: Settings) -> None:
    store = SceneStore(settings.scenes_dir)
    store.set_status("0" * 20, status="building")
    found = client.get(f"/v1/scenes/{'0' * 20}").json()
    assert found["status"] == "failed"
    assert found["error"]["error"] == "interrupted"
    assert client.get(f"/v1/scenes/{'0' * 20}/tileset.json").status_code == 409


def test_only_the_newest_scenes_are_kept(tmp_path: Path) -> None:
    store = SceneStore(tmp_path, keep=2)
    for k in range(4):
        store.set_status(f"{k:020d}", status="done")
        os.utime(tmp_path / f"{k:020d}", (1000 + k, 1000 + k))
    (tmp_path / "something else").mkdir()
    store.prune()
    assert sorted(p.name for p in tmp_path.iterdir()) == [f"{2:020d}", f"{3:020d}", "something else"]


def test_key(settings: Settings) -> None:
    with TestClient(create_app(settings.model_copy(update={"api_key": "right"}), inline=True)) as c:
        assert c.get("/health").status_code == 200
        for path in ("/v1/terrain", "/v1/credits", "/v1/assets", "/v1/scenes/x", "/v1/terrain/0/0/0.png"):
            assert c.get(path).status_code == 401
            assert c.get(path, headers={"X-API-Key": "wrong"}).status_code == 401
        assert c.get("/v1/credits", headers={"X-API-Key": "right"}).status_code == 200


# ---------------------------------------------------------------------- ground
def test_terrain(client: TestClient) -> None:
    info = client.get("/v1/terrain").json()
    assert info["encoding"] == "terrarium"
    assert "Copernicus" in info["attribution"]
    x, y = int(tile_x(-50.0, 15)), int(tile_y(-20.0, 15))
    answer = client.get(f"/v1/terrain/15/{x}/{y}.png")
    heights = decode_terrarium(read_png(answer.content))
    assert 930 < heights.min() < heights.max() < 1070
    assert np.ptp(heights) > 5
    again = client.get(f"/v1/terrain/15/{x}/{y}.png", headers={"If-None-Match": answer.headers["etag"]})
    assert (again.status_code, again.content) == (304, b"")
    for wrong in ("16/0/0", "3/8/0", "3/0/-1"):
        assert client.get(f"/v1/terrain/{wrong}.png").status_code == 404


def test_without_an_elevation_model(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, scenes_dir=tmp_path, captures_dir=tmp_path / "captures")  # type: ignore[call-arg]
    with TestClient(create_app(settings, inline=True)) as c:
        assert c.get("/health").json()["terrain"] is False
        assert c.get("/v1/terrain").status_code == 404
        assert c.get("/v1/terrain/3/1/1.png").status_code == 404
        scene = c.post("/v1/scenes?wait=60", json=riverside.request()).json()
        assert scene["terrain"] is False
        rules = {a["rule"] for a in c.get(f"/v1/scenes/{scene['id']}/assumptions").json()}
        assert "ground.flat" in rules
        assert "ground.elevation" not in rules


# ---------------------------------------------------------------------- about
def test_credits_and_parts(client: TestClient) -> None:
    credits = client.get("/v1/credits").json()
    assert credits[0]["what"] == "Ground elevation"
    assert all(c["text"] for c in credits)
    assets = {a["name"]: a for a in client.get("/v1/assets").json()}
    assert assets["transformer"]["triangles"] > assets["transformer"]["triangles_far"] > 0
    assert assets["pole_round"]["triangles_far"] is None  # an upright line


def test_command_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: Settings) -> None:
    from typer.testing import CliRunner

    from gridwright_3d import config
    from gridwright_3d.cli import app

    monkeypatch.setattr(config, "get_settings", lambda: settings)
    (tmp_path / "request.json").write_text(json.dumps(riverside.request()), encoding="utf-8")
    done = CliRunner().invoke(app, ["build", str(tmp_path / "request.json"), str(tmp_path / "out")])
    assert done.exit_code == 0, done.output
    assert json.loads(done.stdout)["counts"]["structure"] == 8
    assert (tmp_path / "out" / "tileset.json").is_file()
    (tmp_path / "request.json").write_text("{}", encoding="utf-8")
    failed = CliRunner().invoke(app, ["build", str(tmp_path / "request.json"), str(tmp_path / "out")])
    assert failed.exit_code == 2
    listed = CliRunner().invoke(app, ["parts"])
    assert listed.exit_code == 0, listed.output
    assert "transformer" in listed.stdout
