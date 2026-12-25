"""Hand-drawn SLD import through the REST API and through the chat (agent tool)."""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from gridwright.config import Settings
from gridwright.llm.gateway import LLMResponse, ScriptedLLM, tool_call
from gridwright.main import create_app
from gridwright.services.container import Services
from gridwright.sketch.detect import StaticDetector
from gridwright.sketch.service import SketchService
from gridwright.sketch.store import FileSketchStore
from gridwright.sld.document import DiagramFile
from gridwright.store.memory import MemoryStore
from tests.fixtures.sketches import feeder_sketch

from .test_agents import chat_service


@pytest.fixture
def api(test_settings: Settings, seeded_store: MemoryStore) -> Iterator[TestClient]:
    with TestClient(create_app(test_settings, seeded_store, seed=False)) as c:
        sketches: SketchService = c.app.state.services.extras["sketches"]  # type: ignore[attr-defined]
        sketches._detector = StaticDetector(feeder_sketch().detections)
        yield c


def _wait(api: TestClient, job_id: str) -> dict[str, Any]:
    for _ in range(100):
        view = api.get(f"/api/v1/sketches/{job_id}").json()
        if view["job"]["status"] not in ("uploaded", "preprocessing", "recognising"):
            return view
        time.sleep(0.05)
    raise AssertionError("sketch processing did not finish")


def test_upload_review_approve(api: TestClient) -> None:
    catalogue = api.get("/api/v1/sketches/catalogue").json()
    assert {"breaker", "transformer", "busbar"} <= {s["key"] for s in catalogue["symbols"]}

    png = feeder_sketch().png
    r = api.post(
        "/api/v1/sketches",
        files={"file": ("sld.png", png, "image/png")},
        data={"feeder_name": "Sketch API", "voltage_kv": "11"},
    )
    assert r.status_code == 202, r.text
    job = r.json()
    view = _wait(api, job["id"])
    assert view["job"]["status"] == "needs_review" and view["counts"]["error"] > 0
    assert view["preview"]["features"] and view["element_map"]["E6"]
    assert api.get(f"/api/v1/sketches/{job['id']}/files/original").content == png
    assert api.get(f"/api/v1/sketches/{job['id']}/files/processed").headers["content-type"] == "image/png"
    assert (
        api.get(f"/api/v1/sketches/{job['id']}/cim.xml")
        .headers["content-type"]
        .startswith("application/rdf+xml")
    )

    blocked = api.post(f"/api/v1/sketches/{job['id']}/approve", json={})
    assert blocked.status_code == 422 and blocked.json()["details"]["errors"]

    crossing = next(i for i in view["ir"]["issues"] if i["kind"] == "crossing")
    fixed = api.post(
        f"/api/v1/sketches/{job['id']}/corrections",
        json={
            "corrections": [
                {"op": "resolve_issue", "issue_id": crossing["id"], "join": True},
                {"op": "remove_equipment", "equipment_id": "E9"},
                {"op": "set_attribute", "equipment_id": "E6", "key": "kva", "value": 630},
                {"op": "accept_suggestions"},
            ]
        },
    ).json()
    assert fixed["revision"] == 2 and fixed["can_approve"]
    assert len(api.get(f"/api/v1/sketches/{job['id']}/corrections").json()) == 1

    approved = api.post(f"/api/v1/sketches/{job['id']}/approve", json={"accept_warnings": True})
    assert approved.status_code == 200, approved.text
    code = approved.json()["feeder"]["code"]
    assert approved.json()["feeder"]["name"] == "SKETCH API"
    assert api.get(f"/api/v1/feeders/{code}").json()["summary"]["transformers"] == 1
    # in the review the proposed SLD lies over the drawing; the feeder's SLD is a clean automatic layout
    assert (
        fixed["sld"]["meta"]["gridplan"]["underlay"]["href"]
        == f"/api/v1/sketches/{job['id']}/files/processed"
    )
    boxes = {e["id"]: e["bbox"] for e in fixed["ir"]["equipment"] if e["bbox"]}
    proposed = next(e for e in fixed["sld"]["elements"] if e["kind"] == "transformer-2w")
    box = boxes["E6"]
    centre = ((box["x0"] + box["x1"]) / 4, (box["y0"] + box["y1"]) / 4)  # drawn at half scale, over the image
    placed = DiagramFile.model_validate(fixed["sld"])
    t1, t2 = (
        placed.terminal_point(placed.elements[[e.id for e in placed.elements].index(proposed["id"])], p)
        for p in ("t1", "t2")
    )
    assert t1 is not None and t2 is not None
    mid = ((t1[0] + t2[0]) / 2, (t1[1] + t2[1]) / 2)  # midway between its pins, on the drawn symbol
    assert abs(mid[0] - centre[0]) <= 2 and abs(mid[1] - centre[1]) <= 2
    sld = api.get(f"/api/v1/feeders/{code}/sld").json()
    gridwright = sld["diagram"]["meta"]["gridplan"]
    assert gridwright["source"] == "auto" and "underlay" not in gridwright
    for element in sld["diagram"]["elements"]:
        assert element["ref"] and element["name"]
    xml = api.get(f"/api/v1/feeders/{code}/cim.xml")
    assert xml.headers["x-cim-problems"] == "0" and "cim:PowerTransformer" in xml.text
    assert api.get("/api/v1/sketches").json()[0]["feeder_code"] == code

    # the same file again: the existing job, not a second feeder
    again = api.post("/api/v1/sketches", files={"file": ("copy.png", png, "image/png")}).json()
    assert again["id"] == job["id"]


def test_auto_complete_endpoint(api: TestClient) -> None:
    r = api.post("/api/v1/sketches", files={"file": ("sld.png", feeder_sketch().png, "image/png")})
    job_id = r.json()["id"]
    assert _wait(api, job_id)["counts"]["error"] > 0
    r = api.post(f"/api/v1/sketches/{job_id}/auto-complete", json={"load_kva": 30})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["approved"]["feeder"]["code"] and body["view"]["job"]["status"] == "approved"
    assert body["remaining"] == []


def test_bad_uploads(api: TestClient) -> None:
    assert (
        api.post("/api/v1/sketches", files={"file": ("x.svg", b"<svg/>", "image/svg+xml")}).status_code == 422
    )
    assert api.get("/api/v1/sketches/" + "0" * 32).status_code == 404
    assert api.get("/api/v1/sketches/../etc/files/original").status_code == 404


def test_from_chat_attachment(api: TestClient) -> None:
    photo = api.post(
        "/api/v1/chat/attachments", files={"file": ("sld.png", feeder_sketch(jitter=1).png, "image/png")}
    ).json()
    r = api.post(
        "/api/v1/sketches/from-attachment", json={"attachment_id": photo["id"], "feeder_name": "From chat"}
    )
    assert r.status_code == 202
    view = _wait(api, r.json()["id"])
    assert view["job"]["attachment_id"] == photo["id"] and view["job"]["status"] == "needs_review"


async def test_chat_tool_reads_the_photo(services: Services, tmp_path: Any) -> None:
    llm = ScriptedLLM(
        [
            tool_call("import_sld_sketch", attachment_id="img-0", feeder_name="Chat sketch"),
            LLMResponse(content="I read the drawing; check the capacitor in the review panel."),
        ]
    )
    chat = chat_service(services, llm, tmp_path)
    services.extras["chat"] = chat
    services.extras["sketches"] = SketchService(
        services, FileSketchStore(None), StaticDetector(feeder_sketch().detections)
    )
    photo = await chat.attachments.put("sld.png", "image/png", feeder_sketch().png)
    reply = await chat.send(None, "Convert this SLD into a network", attachment_ids=[photo.id])
    message = reply["message"]
    step = message["steps"][0]
    assert step["tool"] == "import_sld_sketch" and step["status"] == "done"
    assert "symbols" in step["summary"]
    action = next(a for a in message["actions"] if a["type"] == "open_sketch")
    job = await services.extras["sketches"].store.get_job(action["sketch"])
    assert job.feeder_name == "Chat sketch" and job.actor == "agent" and job.thread_id == reply["thread_id"]
    assert message["ui"] and "Hand-drawn SLD" in message["ui"][0]


async def test_chat_tool_without_a_photo(services: Services, tmp_path: Any) -> None:
    llm = ScriptedLLM([tool_call("import_sld_sketch"), LLMResponse(content="Please attach the drawing.")])
    chat = chat_service(services, llm, tmp_path)
    services.extras["chat"] = chat
    services.extras["sketches"] = SketchService(services, FileSketchStore(None))
    reply = await chat.send(None, "Convert my SLD")
    assert reply["message"]["steps"][0]["status"] == "error"
