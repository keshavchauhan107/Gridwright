"""End-to-end tests on synthetic drawings. A ScriptedClient stands in for the vision model, so the CV, fusion,
voting, critic and build stages are tested exactly and offline."""

from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from gridwright_vision.config import Settings
from gridwright_vision.evaluate import compare
from gridwright_vision.pipeline import convert
from gridwright_vision.synth import make_sld, oracle
from gridwright_vision.validate import schema, validate
from gridwright_vision.vlm.client import Request, ScriptedClient

REPO_SCHEMA = Path(__file__).resolve().parents[2] / "docs" / "nahb-schema" / "network.schema.json"


def _png(img: np.ndarray) -> bytes:
    return cv2.imencode(".png", img)[1].tobytes()


def _settings(**kw) -> Settings:
    base = {"models": ["m1"], "votes": 1, "verify_rounds": 0, "cache_dir": None}
    return Settings(**{**base, **kw})


def test_vendored_schema_matches_platform():
    if not REPO_SCHEMA.is_file():
        pytest.skip("not inside the Gridwright repository")
    assert schema() == json.loads(REPO_SCHEMA.read_text(encoding="utf-8"))


@pytest.mark.parametrize(("seed", "bays", "hand"), [(0, 3, False), (1, 5, False), (2, 4, True), (5, 6, True), (7, 7, False)])
def test_synthetic_drawing_is_reconstructed_exactly(seed, bays, hand):
    img, gold = make_sld(seed, bays, hand=hand)
    r = convert(_png(img), settings=_settings(), client=ScriptedClient(oracle(gold)), feeder_code="T")
    assert r.report["schema_errors"] == []
    c = compare(r.network, gold.network())
    assert c["isomorphic"], c


def test_output_conventions():
    img, gold = make_sld(1, 4)
    r = convert(_png(img), settings=_settings(), client=ScriptedClient(oracle(gold)), feeder_code="F1")
    net = r.network
    assert net["source"]["kvll"] == 33.0  # GRID 33/11 kV -> highest written voltage
    assert net["head_node_id"] == net["source"]["node_id"]
    by_type = {}
    for d in net["devices"]:
        by_type.setdefault(d["type"], []).append(d)
    assert all(d["location"] == "to" for d in by_type["transformer"])
    assert all(d["location"] == "from" for d in by_type["breaker"])
    tie = [d for d in by_type["switch"] if d["label"] == "NOP"]
    assert tie and tie[0]["state"] == "open" and tie[0]["phase"] == "NONE"
    assert {d["attributes"]["kva"] for d in by_type["transformer"]} <= {100.0, 250.0, 400.0, 630.0}
    assert by_type["shunt_capacitor"][0]["attributes"]["kvar"] == 300.0
    # every section is oriented away from the head: the head is never a to_node
    assert all(s["to_node"] != net["head_node_id"] for s in net["sections"])
    assert len(net["loads"]) == 4 and all(ld["device_id"].startswith("F1:LD") for ld in net["loads"])


def test_crossing_without_dot_stays_apart():
    img, gold = make_sld(3, 4, tie=False)
    r = convert(_png(img), settings=_settings(), client=ScriptedClient(oracle(gold)))
    cap = next(c for c in r.diagram.components if c.cls == "capacitor")
    dts = [c for c in r.diagram.components if c.cls == "transformer"]
    dts.sort(key=lambda c: c.box[0])
    # the spur leaves the last bay and crosses the one before it without a dot
    assert cap.terminals[0] == dts[-1].terminals[0]
    assert cap.terminals[0] != dts[-2].terminals[0]


def test_photo_with_perspective_is_flattened():
    img, gold = make_sld(3, 4, hand=True)
    h, w = img.shape[:2]
    canvas = np.full((1500, 2000, 3), (60, 70, 80), np.uint8)
    m = cv2.getPerspectiveTransform(
        np.float32([[0, 0], [w, 0], [w, h], [0, h]]), np.float32([[230, 160], [1790, 110], [1840, 1330], [170, 1380]])
    )
    photo = cv2.warpPerspective(img, m, (2000, 1500), dst=canvas, borderMode=cv2.BORDER_TRANSPARENT)
    data = cv2.imencode(".jpg", photo)[1].tobytes()
    probe = convert(data, settings=_settings(), client=ScriptedClient(oracle(gold)))
    assert "paper perspective" in probe.report["preprocess"]
    sx, sy = probe.report["image_size"][0] / w, probe.report["image_size"][1] / h
    r = convert(data, settings=_settings(), client=ScriptedClient(oracle(gold, scale=(sx, sy))))
    assert compare(r.network, gold.network())["isomorphic"]


def test_broken_wires_are_repaired_by_model_majority():
    img, gold = make_sld(4, 4)
    img[420:452, 255:266] = 255  # pen lift between CB-1 and DT-1
    img[580:615, 520:540] = 255  # smudge below DT-2, through the tie junction
    r = convert(_png(img), settings=_settings(), client=ScriptedClient(oracle(gold)))
    assert compare(r.network, gold.network())["isomorphic"]
    proposed = [i for i in r.report["issues"] if i["kind"] == "proposed_connection"]
    assert len(proposed) == 2


def test_ensemble_vote_outvotes_a_wrong_reader():
    img, gold = make_sld(2, 4)
    good = oracle(gold)

    def responder(req: Request):
        out = good(req)
        if req.model == "bad":  # one model calls every breaker a fuse and opens everything
            for m in out.get("marks", []):
                for s in m["symbols"]:
                    if s["class"] == "breaker":
                        s["class"] = "fuse"
                    s["normally_open"] = True
        return out

    s = _settings(models=["good1", "bad", "good2"], votes=3)
    r = convert(_png(img), settings=s, client=ScriptedClient(responder))
    assert compare(r.network, gold.network())["isomorphic"]
    breakers = [c for c in r.diagram.components if c.cls == "breaker"]
    assert breakers and all(c.confidence == pytest.approx(0.667, abs=0.01) for c in breakers)


def _critic_case(critics_agree: int):
    img, gold = make_sld(1, 3, tie=False, spur=False)
    good = oracle(gold)
    dt_mark: dict[str, str] = {}

    def responder(req: Request):
        if req.name == "classify":
            out = good(req)
            for m in out["marks"]:
                for s in m["symbols"]:
                    if s["class"] == "transformer" and s["name"] == "DT-2":
                        s["class"] = "fuse"  # every reader gets DT-2 wrong
                        dt_mark["id"] = m["id"]
            return out
        idx = int(req.tag.split("c")[1])
        if idx < critics_agree:
            return {"patches": [{"op": "set_class", "mark": dt_mark["id"], "index": 0, "class": "transformer",
                                 "reason": "two circles"}]}  # fmt: skip
        return {"patches": []}

    s = _settings(verify_rounds=1, critic_votes=2)
    return convert(_png(img), settings=s, client=ScriptedClient(responder)), gold


def test_critic_fix_applied_when_critics_agree():
    r, gold = _critic_case(critics_agree=2)
    assert r.report["critic_patches"]
    assert compare(r.network, gold.network())["isomorphic"]


def test_critic_fix_ignored_without_agreement():
    r, gold = _critic_case(critics_agree=1)
    assert r.report["critic_patches"] == []
    assert not compare(r.network, gold.network())["isomorphic"]
    assert any(i["kind"] == "critic_doubt" for i in r.report["issues"])


def test_direct_mode():
    img, _ = make_sld(0, 3)

    def responder(req: Request):
        assert req.name == "direct"
        return {
            "title": "X",
            "voltages_kv": [11],
            "components": [
                {"id": "S", "class": "source", "text": "GRID 11 kV", "normally_open": False, "box": [480, 40, 520, 110]},
                {"id": "CB", "class": "breaker", "text": "CB1", "normally_open": False, "box": [490, 160, 510, 200]},
                {"id": "T", "class": "transformer", "text": "250 kVA", "normally_open": False, "box": [480, 400, 520, 500]},
                {"id": "L", "class": "load", "text": "L1 200 kVA", "normally_open": False, "box": [490, 580, 510, 620]},
            ],
            "nodes": [
                {"id": "a", "terminals": ["S.0", "CB.0"]},
                {"id": "b", "terminals": ["CB.1", "T.0"], "label": "11 kV BUS", "is_busbar": True},
                {"id": "c", "terminals": ["T.1", "L.0"]},
            ],
        }

    r = convert(_png(img), settings=_settings(), client=ScriptedClient(responder), mode="direct")
    assert r.report["schema_errors"] == []
    assert r.report["mode"] == "direct"
    assert sorted(d["type"] for d in r.network["devices"]) == ["breaker", "spot_load", "transformer"]
    assert r.network["loads"][0]["kva"] == 200.0


def test_validate_reports_dangling_references():
    net = {"feeder_code": "X", "head_node_id": "n0", "nodes": [{"id": "n1"}],
           "sections": [{"id": "s1", "from_node": "n1", "to_node": "n9"}],
           "devices": [{"id": "d1", "type": "breaker", "section_id": "s2"}],
           "loads": [{"device_id": "d9", "customer_id": "c", "kva": 1}]}  # fmt: skip
    errs = validate(net)
    assert any("n9" in e for e in errs)
    assert any("head node" in e for e in errs)
    assert any("s2" in e for e in errs)
    assert any("d9" in e for e in errs)
