"""Phase-4: voltage regulation and CVR, unbalance and rebalancing, set_control and set_phase scenarios."""

from __future__ import annotations

import pytest

from gridwright_study.model import StudyRequest
from gridwright_study.studies import run


def req(small: dict, **body) -> StudyRequest:
    return StudyRequest(network=small["network"], equipment=small["equipment"], **body)


def with_regulator(small: dict) -> dict:
    """A three-phase line regulator at the start of S2 (N1 -> N2)."""
    small["network"]["devices"].append({"id": "REG2", "type": "regulator", "section_id": "S2", "location": "from",
                                        "equipment_id": "REG_200", "state": "closed",
                                        "attributes": {"vreg": 122, "band": 2}})  # fmt: skip
    small["equipment"].append({"type": "regulator", "id": "REG_200", "rated_current_a": 200, "params": {}})
    return small


def heavy_phase_b(small: dict) -> dict:
    """Phase B carries two single-phase laterals: S4/S5 (60 kW) and a new S10 off N1 (30 kW)."""
    net = small["network"]
    load = next(ld for ld in net["loads"] if ld["customer_id"] == "CUST5")
    load["kva"], load["power_factor_pct"] = 63.2, 95
    next(e for e in small["equipment"] if e["id"] == "1P_6.35/0.24KV_25KVA")["rated_kva"] = 100
    n1 = next(n for n in net["nodes"] if n["id"] == "N1")["lonlat"]
    net["nodes"].append({"id": "N7", "lonlat": [n1[0] + 0.001, n1[1] + 0.001]})
    net["sections"].append({"id": "S10", "from_node": "N1", "to_node": "N7", "phase": "B", "vertices": []})
    net["devices"] += [
        {"id": "L10", "type": "overhead_line", "section_id": "S10", "location": "body", "equipment_id": "OH_100",
         "length_m": 100, "state": "closed"},
        {"id": "LD10", "type": "spot_load", "section_id": "S10", "location": "to", "state": "closed"},
    ]  # fmt: skip
    net["loads"].append(
        {"device_id": "LD10", "customer_id": "CUST10", "kva": 30, "power_factor_pct": 100, "phase": "B"}
    )
    return small


def test_cvr_finds_the_lowest_set_point_within_limits(small):
    r = run(req(small, study_type="voltage_regulation"), "s").result
    s = r["summary"]
    assert s["regulators"] == 0 and s["cvr_setpoint_pu"] < s["cvr_setpoint_today_pu"]
    assert s["cvr_energy_saving_kwh"] > 0 and s["cvr_lowest_voltage_pu"] >= 0.95
    curve = r["details"]["voltage_regulation"]["cvr_curve"]
    assert curve[-1]["min_voltage_pu"] < 0.95 or len(curve) == 13  # stopped at the first set point below the limit
    assert any(a["field"] == "cvr_factors" for a in r["assumptions"])
    assert r["recommendations"][0]["scenario"]["edits"][0] == {"op": "set_source", "pu": s["cvr_setpoint_pu"]}


def test_regulator_is_listed_and_set_control_changes_its_effect(small):
    with_regulator(small)
    r = run(req(small, study_type="voltage_regulation"), "s").result
    assert r["summary"]["regulators"] == 3  # one RegControl per phase
    assert len(r["table"]["rows"]) == 1 and r["table"]["rows"][0]["cells"][0] == "regulator:REG2"
    up = run(req(small, scenario={"edits": [{"op": "set_control", "device": "REG2", "params": {"vreg": 126}}]}),
             "s2").result  # fmt: skip
    assert up["delta"]["min_voltage_pu"] > 0.005  # a higher set point lifts the voltage downstream


def test_capacitor_can_be_switched_off(small):
    r = run(req(small, scenario={"edits": [{"op": "set_control", "device": "CAP6", "params": {"state": "off"}}]}),
            "s").result  # fmt: skip
    assert r["delta"]["source_kvar"] == pytest.approx(150 * (r["base"]["min_voltage_pu"]) ** 2, rel=0.1)


def test_set_phase_moves_a_lateral_and_balances_the_head(small):
    heavy_phase_b(small)
    r = run(req(small, study_type="unbalance"), "s").result
    s = r["summary"]
    assert s["moves"] == 1 and s["head_current_unbalance_after_pct"] < s["head_current_unbalance_pct"] * 0.75
    edit = r["recommendations"][0]["scenario"]["edits"][0]
    assert edit["op"] == "set_phase" and edit["section"] in ("S4", "S10") and edit["phases"] in ("A", "C")  # equal gain
    again = run(req(small, scenario={"edits": [edit]}), "s2").result
    assert "sections moved from phase B" in again["resolved"][0]["summary"]
    assert again["scenario"]["converged"]


def test_set_phase_errors(small):
    from gridwright_study.errors import InvalidRequest

    with pytest.raises(InvalidRequest, match="not the start"):
        run(req(small, scenario={"edits": [{"op": "set_phase", "section": "S2", "phases": "A"}]}), "s")
    with pytest.raises(InvalidRequest, match="phase"):
        run(req(small, scenario={"edits": [{"op": "set_phase", "section": "S4", "phases": "AB"}]}), "s")
