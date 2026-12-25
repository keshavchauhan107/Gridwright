from __future__ import annotations

import cv2
import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from gridwright_vision import api  # noqa: E402
from gridwright_vision.synth import make_sld, oracle  # noqa: E402
from gridwright_vision.vlm.client import ScriptedClient  # noqa: E402


def test_convert_endpoint(monkeypatch):
    img, gold = make_sld(0, 3)
    monkeypatch.setattr(api, "make_client", lambda s: ScriptedClient(oracle(gold)))
    monkeypatch.setenv("SLDV_CACHE_DIR", "off")
    client = TestClient(api.app)
    png = cv2.imencode(".png", img)[1].tobytes()
    r = client.post("/convert", files={"file": ("a.png", png, "image/png")},
                    data={"feeder_code": "API1", "votes": "1", "verify_rounds": "0"})  # fmt: skip
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["network"]["feeder_code"] == "API1"
    assert body["report"]["schema_errors"] == []
    assert client.post("/validate", json=body["network"]).json() == {"errors": []}
    assert client.get("/schema").json()["title"] == "FeederNetwork"
