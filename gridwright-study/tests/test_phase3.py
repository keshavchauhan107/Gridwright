"""Phase-3 studies on the synthetic feeder: daily energy losses, N-1 contingencies, BESS siting."""

from __future__ import annotations

import itertools

import pytest

from gridwright_study.model import StudyRequest
from gridwright_study.studies import run
from gridwright_study.studies.bess_siting import bess


def req(small: dict, **body) -> StudyRequest:
    return StudyRequest(network=small["network"], equipment=small["equipment"], **body)


def test_daily_losses_balance_and_sections(small):
    r = run(req(small, study_type="losses_energy"), "s").result
    d = r["details"]["losses_energy"]
    s = r["summary"]
    source_kwh = sum(h["source_kw"] for h in d["hourly"])
    assert source_kwh == pytest.approx(s["energy_load_kwh"] + s["energy_losses_kwh"], rel=5e-3)
    assert sum(d["sections_kwh"].values()) == pytest.approx(s["energy_losses_kwh"], rel=0.02)
    assert s["peak_hour"] == max(range(24), key=lambda h: d["shape"][h])
    assert any(a["field"] == "load_profile" for a in r["assumptions"])
    assert r["primary_overlay"] == "losses"


def test_given_profile_is_used_without_assumption(small):
    flat = [0.5] * 24
    r = run(req(small, study_type="losses_energy", profiles={"load": flat}), "s").result
    assert not any(a["field"] == "load_profile" for a in r["assumptions"])
    assert r["summary"]["load_factor"] == pytest.approx(1.0, abs=1e-3)


def with_tie(small: dict) -> dict:
    """Adds a normally open tie N4 - N2 (three-phase) so an outage of S6 can be backfed."""
    net = small["network"]
    net["sections"].append({"id": "S9", "from_node": "N4", "to_node": "N2", "phase": "ABC", "vertices": []})
    net["devices"].append({"id": "SW9", "type": "switch", "section_id": "S9", "location": "body",
                           "equipment_id": "SW_400", "state": "open"})  # fmt: skip
    return small


def test_n1_finds_the_tie_that_restores_an_outage(small):
    r = run(req(with_tie(small), study_type="contingency_n1", options={"elements": ["S6", "S1"]}), "s").result
    by = {c["section"]: c for c in r["details"]["contingency_n1"]["contingencies"]}
    s6 = by["S6"]
    assert s6["lost_kw"] == pytest.approx(340, abs=1)  # the 400 kVA x 0.85 load on N4
    assert s6["tie"] == "SW9" and s6["unserved_kw"] == pytest.approx(0, abs=0.5)
    head = by["S1"]
    assert head["tie"] is None and head["unserved_kw"] == pytest.approx(head["lost_kw"])
    assert any(f["rule_id"] == "STUDY-REL-001" and f["element_ids"] == ["section:S1"] for f in r["violations"])
    assert r["summary"]["restorable"] >= 1 and r["primary_overlay"] == "n1_unserved"


def test_bess_reduces_the_peak_within_battery_limits(small):
    r = run(req(small, study_type="bess_siting"), "s").result
    s, d = r["summary"], r["details"]["bess_siting"]
    assert s["solver"] == "highs-milp"
    assert s["peak_after_kw"] < s["peak_before_kw"] * 0.85
    c = d["container"]
    for site in d["sites"]:
        cap = site["containers"] * c["kwh"]
        assert min(site["soc_kwh"]) >= c["soc_min"] * cap - 1e-3
        assert max(site["soc_kwh"]) <= c["soc_max"] * cap + 1e-3
        assert site["soc_kwh"][0] == pytest.approx(site["soc_kwh"][24], abs=1e-2)
        assert max(abs(x) for x in site["net_kw"]) <= site["containers"] * c["kw"] + 1e-3
    peaks = [p["peak_after_kw"] for p in d["per_count"]]
    assert all(b <= a + 1e-6 for a, b in itertools.pairwise(peaks))  # more containers never hurt
    # the verified peak matches the optimiser's within 1 %
    chosen = next(p for p in d["per_count"] if p["containers"] == s["containers"])
    assert s["peak_after_kw"] == pytest.approx(chosen["peak_after_kw"], rel=0.01)
    edit = r["recommendations"][0]["scenario"]["edits"][0]
    assert edit["kind"] == "bess" and len(edit["schedule"]) == 24


def test_bess_minimum_containers_for_a_target(small):
    r = run(req(small, study_type="bess_siting", options={"target_peak_reduction_pct": 26}), "s").result
    per = r["details"]["bess_siting"]["per_count"]
    first = next(p["containers"] for p in per if p["reduction_pct"] >= 26)
    assert r["summary"]["containers"] == first and r["summary"]["target_met"]


def test_bess_without_the_solver_uses_the_greedy_schedule(small, monkeypatch):
    monkeypatch.setattr(bess, "_milp", lambda *a, **k: None)
    r = run(req(small, study_type="bess_siting", options={"max_containers": 2}), "s").result
    assert r["summary"]["solver"] == "greedy"
    assert r["summary"]["peak_after_kw"] < r["summary"]["peak_before_kw"]


def test_minimum_fault_ignores_nodes_behind_an_open_switch(small):
    net = small["network"]
    net["nodes"].append({**net["nodes"][-1], "id": "N9"})
    net["sections"].append({"id": "S9", "from_node": "N4", "to_node": "N9", "phase": "ABC", "vertices": []})
    net["devices"].append({"id": "SW9", "type": "switch", "section_id": "S9", "location": "body",
                           "equipment_id": "SW_400", "state": "open"})  # fmt: skip
    s = run(req(small, study_type="protection_adequacy"), "s").result["summary"]
    assert s["min_fault_a"] > 0  # N9 has no source: 0 A there is not a fault level
