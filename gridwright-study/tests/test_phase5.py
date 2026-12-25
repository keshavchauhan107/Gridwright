"""Phase-5: harmonics (THD, resonance) and reliability (SAIFI/SAIDI, extra protection), add_protection scenarios."""

from __future__ import annotations

import pytest

from gridwright_study.model import StudyRequest
from gridwright_study.studies import run


def req(small: dict, **body) -> StudyRequest:
    return StudyRequest(network=small["network"], equipment=small["equipment"], **body)


def test_harmonics_thd_per_node(small):
    r = run(req(small, study_type="harmonics"), "h1").result
    s = r["summary"]
    assert s["highest_order"] == 13 and r["details"]["harmonics"]["orders"] == [3, 5, 7, 9, 11, 13]
    assert 0 < s["max_thd_pct"] < 8  # a modest spectrum stays within IEEE 519 on this feeder
    assert s["nodes_over_thd"] == 0
    d = r["details"]["harmonics"]
    # distortion is worst on the low-voltage side of the transformers
    lv = [n for n, v in d["worst_by_node"].items() if n.endswith("L")]
    mv = [n for n in d["worst_by_node"] if n.startswith("N") and not n.endswith("L")]
    assert lv and mv
    assert max(d["worst_by_node"][n]["thd_pct"] for n in lv) > max(d["worst_by_node"][n]["thd_pct"] for n in mv)
    assert any(a["field"] == "harmonic_spectrum" for a in r["assumptions"])
    assert r["primary_overlay"].startswith("thd")
    assert len(d["capacitors"]) == 1 and d["capacitors"][0]["resonance_order"] > 1


def test_harmonics_limit_and_resonance(small):
    strong = {"spectrum": {"3": 80, "5": 60, "7": 40}, "nonlinear_share": {"default": 1.0}}
    r = run(req(small, study_type="harmonics", options=strong), "h2").result
    assert r["summary"]["max_thd_pct"] > 8
    assert any(f["rule_id"] == "STUDY-PQ-001" for f in r["violations"])
    # a resonance band wide enough to catch the bank flags it
    r = run(req(small, study_type="harmonics", options={"resonance_band": 50}), "h3").result
    assert r["summary"]["resonance_risks"] == 1
    assert any(f["rule_id"] == "STUDY-PQ-003" for f in r["violations"])


def test_harmonics_capacitor_out_of_service(small):
    r = run(
        req(
            small,
            study_type="harmonics",
            scenario={"edits": [{"op": "disable_element", "device": "shunt_capacitor:CAP6"}]},
        ),
        "h4",
    ).result
    assert r["details"]["harmonics"]["capacitors"] == []


def test_reliability_indices(small):
    r = run(req(small, study_type="reliability"), "r1").result
    s = r["summary"]
    assert s["supply_points"] == 3
    assert s["saifi"] > 0 and s["saidi_h"] > s["saifi"]  # repairs take hours
    assert s["caidi_h"] == pytest.approx(s["saidi_h"] / s["saifi"], rel=1e-3)
    assert s["ens_kwh"] > 0 and 0.99 < s["asai"] < 1
    assert any(a["field"] == "failure_rates" for a in r["assumptions"])
    rec = r["recommendations"][0]
    assert rec["effect"]["saidi_h"] < 0
    assert all(e["op"] == "add_protection" for e in rec["scenario"]["edits"])
    assert s["saidi_after_h"] < s["saidi_h"]
    assert r["primary_overlay"].startswith("interruptions")


def test_reliability_with_added_protection(small):
    base = run(req(small, study_type="reliability"), "r2").result
    edits = base["recommendations"][0]["scenario"]["edits"]
    after = run(req(small, study_type="reliability", scenario={"edits": edits}), "r3").result
    # applying the recommendation gives the figure it promised
    assert after["summary"]["saidi_h"] == pytest.approx(base["summary"]["saidi_after_h"], abs=1e-3)
    assert after["resolved"][0]["op"] == "add_protection"


def test_add_protection_needs_a_known_section(small):
    from gridwright_study.errors import UnknownId

    with pytest.raises(UnknownId):
        run(
            req(small, study_type="reliability", scenario={"edits": [{"op": "add_protection", "section": "NOPE"}]}),
            "r4",
        )
    with pytest.raises(ValueError, match="section"):
        req(small, scenario={"edits": [{"op": "add_protection"}]})


def test_harmonics_and_protection_after_adding_pv(small):
    """A what-if with PV feeds the engineering studies too (the fault study needs a solved circuit first)."""
    pv = {"op": "add_der", "kind": "pv", "kw": 2000, "at": {"node": "N4"}}
    r = run(
        req(small, scenario={"edits": [pv]}, studies=["der_impact", "protection_adequacy", "harmonics"]), "m1"
    ).result
    assert "delta" in r and {"protection_adequacy", "harmonics"} <= set(r["details"])
    assert {"fault_margin", "thd", "delta_voltage"} <= set(r["overlays"])
