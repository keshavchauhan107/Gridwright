"""HTTP API and MCP server."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from gridwright_study.api import create_app
from gridwright_study.config import get_settings


@pytest.fixture
def client():
    with TestClient(create_app(get_settings(), inline=True)) as c:
        yield c


def test_study_round_trip(client, small):
    r = client.post("/studies?wait=60", json={**small, "study_type": "powerflow"})
    assert r.status_code == 200, r.text
    res = r.json()
    sid = res["study_id"]
    assert res["status"] == "done"
    assert client.get(f"/studies/{sid}").json()["summary"] == res["summary"]
    ov = client.get(f"/studies/{sid}/overlays/voltage")
    assert ov.status_code == 200 and ov.json()["values"]
    assert (
        client.get(f"/studies/{sid}/overlays/voltage", headers={"If-None-Match": ov.headers["etag"]}).status_code == 304
    )
    assert "New Circuit." in client.get(f"/studies/{sid}/artifacts/feeder.dss").text
    assert client.get(f"/studies?feeder={small['network']['feeder_code']}").json()[0]["study_id"] == sid


def test_what_if_and_idempotency(client, small):
    body = {
        **small,
        "request_id": "abc-1",
        "scenario": {"edits": [{"op": "scale_load", "target": {"feeder": True}, "factor": 1.2}]},
        "studies": ["powerflow"],
    }
    a = client.post("/what-if?wait=60", json=body).json()
    result = client.get(f"/studies/{a['study_id']}").json()
    exported = client.post("/export", json=small).json()
    assert result["feeder"] == exported["feeder"] == small["network"]["feeder_code"]
    assert result["input_revision"] == exported["input_revision"]
    small["network"]["loads"][0]["kva"] += 1
    assert client.post("/export", json=small).json()["input_revision"] != result["input_revision"]
    b = client.post("/what-if?wait=60", json=body).json()
    assert a["study_id"] == b["study_id"] and b["reused"]
    assert client.get(f"/studies/{a['study_id']}/overlays/delta_voltage?level=1").status_code == 200


def test_errors_are_explained(client, small):
    r = client.post("/studies", json={**small})
    assert r.status_code == 422 and r.json()["error"] == "invalid_request"
    r = client.post(
        "/what-if?wait=60",
        json={**small, "scenario": {"edits": [{"op": "add_der", "kind": "pv", "kw": 1, "at": {"node": "NOPE"}}]}},
    )
    assert r.status_code == 200 and r.json()["status"] == "failed" and r.json()["error_code"] == "unknown_id"
    assert client.get("/studies/st_nope").status_code == 404
    assert client.get("/studies/../etc").status_code == 404


def test_catalogue_and_export(client, small):
    cat = client.get("/catalogue").json()
    assert {s["study_type"] for s in cat["studies"] if s["implemented"]} == {
        "powerflow",
        "load_growth",
        "der_impact",
        "hosting_capacity",
        "capacitor_placement",
        "protection_adequacy",
        "bess_siting",
        "losses_energy",
        "contingency_n1",
        "voltage_regulation",
        "unbalance",
        "harmonics",
        "reliability",
        "motor_starting",
        "protection_coordination",
        "arc_flash",
        "yearly_energy",
        "microgrid_island",
    }
    ex = client.post("/export", json=small).json()
    assert ex["check"]["converged"] and ex["counts"]["Transformer"] == 2


def test_api_key(small, monkeypatch):
    monkeypatch.setenv("GRIDWRIGHT_STUDY_API_KEY", "k1")
    get_settings.cache_clear()
    with TestClient(create_app(get_settings(), inline=True)) as c:
        assert c.get("/catalogue").status_code == 401
        assert c.get("/catalogue", headers={"X-API-Key": "k1"}).status_code == 200
        assert c.get("/health").status_code == 200


async def test_mcp_server(small):
    from gridwright_study.mcp_server import build_mcp_server

    server = build_mcp_server(get_settings())
    names = {t.name for t in await server.list_tools()}
    assert {"run_study", "what_if", "rerun_study", "get_study", "get_overlay", "catalogue"} <= names
    out = await server.call_tool(
        "what_if",
        {
            "network": small["network"],
            "equipment": small["equipment"],
            "scenario": {"edits": [{"op": "scale_load", "target": {"feeder": True}, "factor": 1.2}]},
        },
    )
    text = str(out)
    assert "delta" in text and "done" in text
