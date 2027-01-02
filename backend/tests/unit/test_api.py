from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from gridwright.config import Settings
from gridwright.formats.nahb import NahbDocument, nahb_bytes
from gridwright.importers.cyme import CymeImportResult
from gridwright.main import create_app
from gridwright.store.memory import MemoryStore

API = "/api/v1"


@pytest.fixture
def client(test_settings: Settings, seeded_store: MemoryStore) -> Iterator[TestClient]:
    with TestClient(create_app(test_settings, seeded_store, seed=False)) as c:
        yield c


def test_health_ready_meta(client: TestClient) -> None:
    r = client.get("/health")
    assert r.json()["status"] == "ok"
    assert len(r.headers["X-Request-ID"]) == 32
    assert client.get("/health", headers={"X-Request-ID": "abc-123"}).headers["X-Request-ID"] == "abc-123"
    assert client.get("/ready").json() == {
        "status": "ok",
        "database": "workspace",
        "llm": "rule-based",
        "feeders": 2,
    }
    meta = client.get(f"{API}/meta").json()
    assert meta["enums"]["device_type"]["transformer"] == 5
    assert len(client.get(f"{API}/rules").json()) >= 24


def test_hierarchy_crud(client: TestClient) -> None:
    assert client.post(f"{API}/hierarchy/region", json={"name": "East"}).status_code == 201
    r = client.post(f"{API}/hierarchy/sub_region", json={"name": "Eastgate", "region_code": "EAST"})
    assert r.json()["code"] == "EASTGATE"
    assert client.post(f"{API}/hierarchy/region", json={"name": "East"}).status_code == 409
    assert (
        client.post(f"{API}/hierarchy/sub_region", json={"name": "X", "region_code": "NOPE"}).status_code
        == 404
    )
    patched = client.patch(f"{API}/hierarchy/sub_region/EASTGATE", json={"name": "EASTGATE DIV"})
    assert patched.json()["name"] == "EASTGATE DIV"
    tree = client.get(f"{API}/hierarchy/tree").json()
    assert {c["code"] for c in tree} == {"UNASSIGNED", "EAST"}
    assert client.get(f"{API}/hierarchy/search", params={"q": "riverside"}).json()[0]["code"] == "RVSD"
    assert client.delete(f"{API}/hierarchy/region/EAST").status_code == 409
    assert client.delete(f"{API}/hierarchy/region/EAST", params={"cascade": True}).status_code == 200


def test_feeder_lifecycle(client: TestClient) -> None:
    spec = {"substation_code": "RVSD", "name": "API feeder", "dt_count": 6, "rmu_count": 2}
    preview = client.post(f"{API}/feeders/preview", json=spec).json()
    assert preview["geojson"]["type"] == "FeatureCollection"
    r = client.post(f"{API}/feeders", json=spec)
    assert r.status_code == 201, r.text
    code = r.json()["feeder"]["code"]
    assert r.json()["validation"]["passed"]
    assert client.get(f"{API}/feeders/{code}").json()["summary"]["transformers"] == 6
    geo = client.get(f"{API}/feeders/{code}/geojson").json()
    assert {f["properties"]["layer"] for f in geo["features"]} == {"section", "device", "node", "source"}
    schematic = client.get(
        f"{API}/feeders/{code}/geojson", params={"view": "schematic", "nodes": False}
    ).json()
    assert "node" not in {f["properties"]["layer"] for f in schematic["features"]}

    sw = next(f["properties"]["id"] for f in geo["features"] if f["properties"].get("type") == "switch")
    change = client.post(
        f"{API}/feeders/{code}/commands",
        json={"commands": [{"op": "update_device", "type": "switch", "id": sw, "state": "open"}]},
    )
    assert change.status_code == 200, change.text
    assert client.post(f"{API}/feeders/{code}/undo").status_code == 200

    dt = next(f["properties"] for f in geo["features"] if f["properties"].get("type") == "transformer")
    detail = client.get(f"{API}/feeders/{code}/devices/transformer/{dt['id']}").json()
    assert detail["device"]["id"] == dt["id"]
    assert detail["section"]["id"] == dt["section_id"]
    assert detail["equipment_type"] == "transformer"
    assert detail["equipment"]["id"] == dt["equipment_id"] and "raw" not in detail["equipment"]
    assert detail["equipment_missing"] is False
    load = next(f["properties"] for f in geo["features"] if f["properties"].get("type") == "spot_load")
    load_detail = client.get(f"{API}/feeders/{code}/devices/spot_load/{load['id']}").json()
    assert load_detail["equipment_type"] is None and load_detail["loads"][0]["kva"] > 0
    assert client.get(f"{API}/feeders/{code}/devices/fuse/NOPE").status_code == 404
    assert client.get(f"{API}/feeders/{code}/devices/bogus/X").status_code == 422
    assert len(client.get(f"{API}/feeders/{code}/history").json()) == 3  # build, edit, undo
    assert (
        client.post(f"{API}/feeders/{code}/validate", json={"rule_ids": ["PROT-001"]}).json()["findings"]
        == []
    )
    assert client.post(f"{API}/feeders/{code}/fix", json={}).json()["applied"] is False
    assert client.post(f"{API}/feeders/{code}/sld/layout").status_code == 200
    assert client.get(f"{API}/feeders/{code}/loadflow", params={"detail": True}).json()["summary"][
        "converged"
    ]
    assert client.get(f"{API}/feeders/{code}/boq").json()["connected_kva"] > 0
    assert client.patch(f"{API}/feeders/{code}", json={"status": "approved"}).json()["status"] == "approved"
    assert client.delete(f"{API}/feeders/{code}").status_code == 200
    assert client.get(f"{API}/feeders/{code}").status_code == 404


def test_bad_commands_are_rejected_atomically(client: TestClient) -> None:
    r = client.post(
        f"{API}/feeders/RVSD-11KV-000001/commands",
        json={"commands": [{"op": "add_node", "node": {"id": "Z"}}, {"op": "remove_node", "id": "nope"}]},
    )
    assert r.status_code == 422
    net = client.get(f"{API}/feeders/RVSD-11KV-000001/network").json()
    assert "Z" not in {n["id"] for n in net["nodes"]}


def test_equipment(client: TestClient) -> None:
    items = client.get(f"{API}/equipment", params={"type": "transformer"}).json()
    assert {i["id"] for i in items} == {"1P_6.35/0.24KV_25KVA", "3P_11/0.415KV_630KVA"}  # placeholder hidden
    assert "raw" not in items[0]
    one = client.get(f"{API}/equipment/transformer/1P_6.35/0.24KV_25KVA").json()
    assert one["rated_kva"] == 25
    assert client.get(f"{API}/equipment/fuse/NOPE").status_code == 404
    rec = client.get(f"{API}/equipment/recommend", params={"type": "transformer", "load_kva": 400}).json()
    assert rec[0]["equipment"]["id"] == "3P_11/0.415KV_630KVA"


def test_nahb_files(client: TestClient, cyme_result: CymeImportResult) -> None:
    data = nahb_bytes(
        NahbDocument(
            hierarchy=cyme_result.hierarchy, networks=cyme_result.networks, equipment=cyme_result.library
        )
    )
    files = {"file": ("x.nahb", data, "application/vnd.nahb+zip")}
    assert client.post(f"{API}/files/nahb/validate", files=files).json()["manifest"]["stats"]["feeders"] == 2
    assert client.post(f"{API}/files/nahb/import", files=files).status_code == 400  # feeders exist
    assert (
        client.post(f"{API}/files/nahb/import", files=files, params={"overwrite": True}).json()["feeders"]
        == 2
    )
    export = client.get(f"{API}/files/nahb/export", params={"substation": "RVSD"})
    assert export.status_code == 200
    assert export.headers["content-disposition"].endswith('RVSD.nahb"')
    assert client.post(f"{API}/files/nahb/validate", files={"file": ("x", b"no", "x")}).status_code == 400
    assert client.post(f"{API}/files/nahb/validate").status_code == 422


def test_api_key_and_rate_limit(test_settings: Settings, seeded_store: MemoryStore) -> None:
    settings = test_settings.model_copy(update={"api_keys": [SecretStr("k1")], "rate_limit_per_minute": 3})
    with TestClient(create_app(settings, seeded_store, seed=False)) as c:
        assert c.get(f"{API}/meta").status_code == 401
        assert c.get("/health").status_code == 200
        codes = [c.get(f"{API}/meta", headers={"X-API-Key": "k1"}).status_code for _ in range(4)]
        assert codes == [200, 200, 200, 429]


def test_overview_is_not_sent_again_until_something_changes(client: TestClient) -> None:
    url = "/api/v1/feeders/overview/geojson"
    first = client.get(url)
    etag = first.headers["etag"]
    assert first.json()["features"]
    again = client.get(url, headers={"If-None-Match": etag})
    assert (again.status_code, again.content) == (304, b"")
    code = first.json()["features"][0]["properties"]["feeder"]
    assert client.patch(f"/api/v1/feeders/{code}", json={"mode": "schematic"}).status_code == 200
    changed = client.get(url, headers={"If-None-Match": etag})
    assert changed.status_code == 200 and changed.headers["etag"] != etag
    assert code not in {f["properties"]["feeder"] for f in changed.json()["features"]}


def test_feeder_rename(client: TestClient) -> None:
    """A feeder (e.g. one imported from a drawing and named by its import time) can be renamed; its code stays."""
    spec = {"substation_code": "RVSD", "name": "SLD 2026-11-13 14:05", "dt_count": 2, "mode": "schematic"}
    created = client.post("/api/v1/feeders", json=spec)
    assert created.status_code == 201, created.text
    code = created.json()["feeder"]["code"]
    r = client.patch(f"/api/v1/feeders/{code}", json={"name": "  Riverside 2  "})
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Riverside 2" and r.json()["code"] == code
    assert client.patch(f"/api/v1/feeders/{code}", json={"name": ""}).status_code == 422
