"""Phase-2 studies on the synthetic feeder: protection adequacy, capacitor placement, hosting capacity."""

from __future__ import annotations

import math

import pytest

from gridwright_study.model import StudyRequest
from gridwright_study.studies import run


def req(small: dict, **body) -> StudyRequest:
    return StudyRequest(network=small["network"], equipment=small["equipment"], **body)


def item(small: dict, eid: str) -> dict:
    return next(e for e in small["equipment"] if e["id"] == eid)


def test_fault_level_at_the_source_matches_hand_calculation(small):
    r = run(req(small, study_type="protection_adequacy"), "s").result
    expected_ka = 11_000 / math.sqrt(3) / abs(complex(0.05, 0.4)) / 1000
    assert r["summary"]["head_fault_3ph_ka"] == pytest.approx(expected_ka, rel=2e-3)
    assert r["primary_overlay"] == "fault_margin"
    assert {"fault_margin", "fault_current"} <= set(r["overlays"])
    rows = {row["ref"]: row["cells"] for row in r["table"]["rows"]}
    assert set(rows) == {"breaker:CB1", "fuse:F3"}
    assert rows["breaker:CB1"][2] == 25.0  # 25000 in the data, read as amps


def test_under_rated_breaker_fails_duty(small):
    item(small, "TEST_CB")["params"]["interrupting_ka"] = 12.0  # below the 15.8 kA at the source
    r = run(req(small, study_type="protection_adequacy"), "s").result
    duty = [f for f in r["violations"] if f["rule_id"] == "STUDY-SC-001"]
    assert len(duty) == 1 and duty[0]["element_ids"] == ["breaker:CB1"] and duty[0]["severity"] == "error"
    assert r["summary"]["devices_failing_duty"] == 1


def test_implausible_rating_is_replaced_and_said(small):
    item(small, "TEST_CB")["params"]["interrupting_ka"] = 600.0  # 0.6 kA: not a real 11 kV breaker
    r = run(req(small, study_type="protection_adequacy"), "s").result
    assert r["summary"]["ratings_implausible"] == 1
    assert any(a["element"] == "breaker:CB1" and "implausible" in a["reason"] for a in r["assumptions"])


def test_high_pickup_fails_reach(small):
    cb = next(d for d in small["network"]["devices"] if d["id"] == "CB1")
    cb["attributes"] = {"pickup_a": 6000.0}  # more than a line-to-line fault at the far end of the zone
    r = run(req(small, study_type="protection_adequacy"), "s").result
    reach = [f for f in r["violations"] if f["rule_id"] == "STUDY-SC-002"]
    assert reach and reach[0]["element_ids"][0] == "breaker:CB1"
    assert r["summary"]["sections_not_cleared"] > 0


def test_capacitor_placement_effect_reproduces_as_a_what_if(small):
    small["network"]["loads"][2]["kva"] = 3000  # a heavy, lagging industrial load on N4
    small["network"]["loads"][2]["power_factor_pct"] = 80
    r = run(req(small, study_type="capacitor_placement", options={"max_banks": 2}), "s").result
    rec = r["recommendations"][0]
    assert r["summary"]["banks"] >= 1 and rec["effect"]["losses_kw"] < 0
    assert r["summary"]["losses_after_kw"] < r["summary"]["losses_before_kw"]
    again = run(req(small, scenario={**rec["scenario"], "load_levels": [1.0]}), "s2").result
    assert again["delta"]["losses_kw"] == pytest.approx(rec["effect"]["losses_kw"], abs=0.02)
    assert "placements" in r["overlays"]


def test_capacitor_placement_explains_when_nothing_helps(small):
    r = run(req(small, study_type="capacitor_placement", options={"min_gain_pct": 50}), "s").result
    assert r["summary"]["banks"] == 0 and r["summary"]["no_bank_reason"]


def test_hosting_capacity_binds_on_the_line_rating(small):
    r = run(req(small, study_type="hosting_capacity", options={"nodes": ["N2"], "step_kw": 50}), "s").result
    node = r["details"]["hosting_capacity"]["nodes"][0]
    assert node["binding"] == "line_loading"
    # 300 A overhead line at about 1.03 pu: roughly 5.5-6.2 MW of export through S2
    assert 5500 <= node["hosting_kw"] <= 6200
    kw = node["hosting_kw"]
    ok = run(
        req(
            small,
            scenario={
                "edits": [{"op": "add_der", "kind": "pv", "kw": kw, "at": {"node": "N2"}}],
                "load_levels": [0.1, 1.0],
            },
        ),
        "s3",
    ).result
    assert not [f for f in ok["violations_new"] if f["rule_id"] in ("STUDY-PF-002", "STUDY-PF-003", "STUDY-PF-004")]
    over = run(
        req(
            small,
            scenario={
                "edits": [{"op": "add_der", "kind": "pv", "kw": kw + 150, "at": {"node": "N2"}}],
                "load_levels": [0.1, 1.0],
            },
        ),
        "s4",
    ).result
    assert any(f["rule_id"] == "STUDY-PF-003" for f in over["violations_new"])
    assert r["primary_overlay"] == "hosting_kw"
