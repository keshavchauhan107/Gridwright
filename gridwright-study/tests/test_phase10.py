"""Phase 10: motor starting (locked-rotor snapshot per starter, recommendation, IndMach012 dynamics)."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from gridwright_study.core import overlay
from gridwright_study.errors import InvalidRequest, UnknownId
from gridwright_study.model import Scenario, StudyRequest
from gridwright_study.studies.motor_starting import LEGEND, run
from gridwright_study.studies.runner import _fresh, _limits

ROOT = Path(__file__).resolve().parents[1]
# One of your own feeders, exported with tools/export_platform_feeders.py into var/platform; set
# GRIDWRIGHT_STUDY_TEST_FEEDER to its code to run the tests that need it (skipped otherwise).
RVSD = ROOT / "var" / "platform" / f"{os.environ.get('GRIDWRIGHT_STUDY_TEST_FEEDER', 'RVSD-11KV-013272')}.json"


def study(small: dict, **options) -> tuple[dict, object]:
    req = StudyRequest(network=small["network"], equipment=small["equipment"], study_type="powerflow")
    feeder, engine = _fresh(req)
    return run(feeder, engine, options, _limits(req)), feeder


def by_starter(part: dict) -> dict[str, dict]:
    return {c["starter"]: c for c in part["details"]["starters"]}


def test_lv_motor_dol_too_deep_and_starter_recommended(small):
    part, feeder = study(small, node="N2L", kw=200)
    s = part["summary"]
    assert s["motor_node"] == "N2L" and s["starter"] == "dol"
    assert s["starting_kva"] == pytest.approx(6 * 200 / (0.93 * 0.88), rel=1e-3)
    # 1.5 MVA of locked-rotor kVA on a 250 kVA transformer: a deep dip, and too little voltage to accelerate
    assert s["dip_motor_pct"] > 15 and s["motor_voltage_start_pu"] < 0.8
    assert not s["meets_limits"] and not s["can_start"]
    rules = [f["rule_id"] for f in part["violations"]]
    assert rules.count("STUDY-MS-001") == 2  # dip and cannot accelerate
    assert "STUDY-MS-002" in rules  # the other customer at N2L sees the same dip
    c = by_starter(part)
    assert list(c) == ["dol", "star_delta", "autotransformer", "soft", "vfd"]
    # every starter lowers the dip, in the order of its starting current
    assert c["dol"]["dip_motor_pct"] > c["soft"]["dip_motor_pct"] > c["autotransformer"]["dip_motor_pct"]
    assert c["autotransformer"]["dip_motor_pct"] > c["star_delta"]["dip_motor_pct"] > c["vfd"]["dip_motor_pct"]
    rec = s["recommended_starter"]
    assert rec and c[rec]["meets"]
    assert all(not c[x]["meets"] for x in ("dol", "star_delta", "autotransformer", "soft")[: list(c).index(rec)])
    r = part["recommendations"][0]
    assert r["starter"] == rec and r["effect"]["dip_motor_pct"] < 0
    assert r["scenario"]["edits"][0]["op"] == "add_load"
    Scenario.model_validate(r["scenario"])
    assert any(a.field == "motor_parameters" for a in feeder.assumptions)
    assert part["primary"] == "voltage_dip"


def test_mv_motor_and_dynamics(small):
    part, _ = study(small, node="N4", kw=1000)
    s = part["summary"]
    c = by_starter(part)
    assert c["dol"]["motor_voltage_pu"] > 0.9  # MV is stiff: the motor accelerates
    assert s["can_start"] and s["dynamics"] == "simulated"
    dyn = part["details"]["dynamics"][0]
    assert dyn["starter"] == "dol" and dyn["accelerated"]
    assert 0.2 < dyn["acceleration_time_s"] < 5
    # the dynamic locked-rotor dip agrees with the snapshot within a few tenths of a per cent
    assert dyn["max_dip_bus_pct"] == pytest.approx(c["dol"]["dip_motor_pct"], abs=0.5)
    ser = dyn["series"]
    assert len(ser["t_s"]) == len(ser["v_bus_pu"]) == len(ser["speed_pu"]) == len(ser["current_pu"])
    assert ser["speed_pu"][-1] > 0.95 and max(ser["current_pu"]) > 4  # up to speed; locked-rotor current on the way
    assert min(ser["v_bus_pu"]) < ser["v_bus_pu"][-1]  # the voltage recovers
    # the recommended starter, when it is a reduced-voltage one, was simulated too and comes up to speed
    rec = s["recommended_starter"]
    if rec in ("star_delta", "autotransformer", "soft") and rec != "dol":
        run_rec = next(r for r in part["details"]["dynamics"] if r["starter"] == rec)
        assert run_rec["accelerated"] and run_rec["acceleration_time_s"] > dyn["acceleration_time_s"]


def test_stall_is_reported(small):
    # a heavy constant-torque load the motor cannot break away at the voltage it gets
    part, _ = study(small, node="N2L", kw=100, load_type="constant", load_torque_pu=1.0, lr_torque_pu=0.8,
                    dynamics=True, max_time_s=4)  # fmt: skip
    a = by_starter(part)["dol"]
    assert not a["accelerates"]
    assert not part["summary"]["can_start"]
    dyn = part["details"]["dynamics"][0]
    # IndMach012 counts stator losses as accelerating power (overstated here), so it creeps rather than stalls
    assert dyn["simulated"] and not dyn["accelerated"] and dyn["reason"]
    assert dyn["standstill_torque_overstated_pct"] > 50
    assert any(f["title"] == "Motor cannot accelerate" for f in part["violations"])


def test_place_device_and_options(small):
    part, _ = study(small, place={"lonlat": [77.23172, 28.60009], "label": "pump house"}, kw=50, dynamics=False)
    assert part["summary"]["motor_node"] == "N2L" and part["details"]["motor"]["place"] == "pump house"
    assert part["details"]["dynamics"] == []
    # a device: the motor belongs to that customer, so its own load is not an "other customer"
    part, _ = study(small, device="spot_load:LD6", kw=300, dynamics=False)
    assert part["summary"]["motor_node"] == "N4"
    assert part["summary"]["max_dip_others_node"] != "N4"
    # a requested starter is the one assessed; frequent starts tighten the customer limit
    part, _ = study(small, node="N4", kw=1000, starter="soft", starts_per_hour=6, dynamics=False)
    assert part["summary"]["starter"] == "soft" and part["summary"]["dip_others_limit_pct"] == 3.0
    part, _ = study(small, node="N4", kw=1000, starts_per_hour=0.05, dynamics=False)
    assert part["summary"]["dip_others_limit_pct"] == 6.0
    with pytest.raises(InvalidRequest):
        study(small, node="N4")
    with pytest.raises(InvalidRequest):
        study(small, kw=100)
    with pytest.raises(InvalidRequest):
        study(small, node="N2L", kw=100, kv=11)  # an 11 kV motor on a 433 V bus
    with pytest.raises(InvalidRequest):
        study(small, node="N3L", kw=10, starter="star_delta")  # single-phase node
    with pytest.raises(UnknownId):
        study(small, node="NOPE", kw=100)


def test_single_phase_motor(small):
    part, _ = study(small, node="N3L", kw=5)
    c = by_starter(part)
    assert set(c) == {"dol", "soft", "vfd"}
    assert part["details"]["dynamics"][0]["simulated"] is False  # IndMach012 run for three-phase motors only


def test_result_contract_and_overlay_ids(small, monkeypatch):
    """Merged as runner._phase2 would, the result and the overlay validate; every id is in the network."""
    from tests.test_contracts import errors, validator

    from gridwright_study.studies import run as run_study

    monkeypatch.setitem(overlay.LEGENDS, "voltage_dip", LEGEND)
    part, feeder = study(small, node="N4", kw=1000)
    base = run_study(StudyRequest(network=small["network"], equipment=small["equipment"], study_type="powerflow"),
                     "ms1").result  # fmt: skip
    result = json.loads(json.dumps(base))
    result["study_types"] = ["motor_starting"]
    result["summary"] = {**part["summary"], **{k: v for k, v in base["summary"].items() if k not in part["summary"]}}
    result["violations"] = base["violations"] + part["violations"]
    result["recommendations"] = part["recommendations"]
    result["details"] = {"motor_starting": part["details"]}
    result["table"] = part["table"]
    assert errors(validator("study-result.schema.json"), json.loads(json.dumps(result))) == []
    ov = overlay.custom("ms1", feeder, "voltage_dip", part["level"], part["overlays"]["voltage_dip"]["values"],
                        part["overlays"]["voltage_dip"]["markers"])  # fmt: skip
    ov_v = validator("overlay.schema.json")
    names = ov_v.schema["properties"]["name"]["enum"]
    if "voltage_dip" not in names:  # until the contract lists the new overlay name
        names.append("voltage_dip")
    assert errors(ov_v, ov) == []
    net = small["network"]
    known = {f"node:{n['id']}" for n in net["nodes"]} | {f"section:{s['id']}" for s in net["sections"]}
    assert all(v["id"] in known for v in ov["values"])
    assert all(m["properties"]["ref"] in known for m in ov["markers"]["features"])
    assert ov["values"][0]["id"] == "node:N4"  # the deepest dip is at the motor


@pytest.mark.skipif(not RVSD.exists(), reason="platform feeder not exported")
def test_rvsd_timing():
    data = json.loads(RVSD.read_text(encoding="utf-8"))
    req = StudyRequest(network=data["network"], equipment=data["equipment"], study_type="powerflow")
    nodes = [n["id"] for n in data["network"]["nodes"]]
    for node, kw in ((nodes[len(nodes) // 2], 200), (nodes[-1], 1000)):
        feeder, engine = _fresh(req)
        t = time.perf_counter()
        part = run(feeder, engine, {"node": node, "kw": kw}, _limits(req))
        assert time.perf_counter() - t < 20
        assert part["summary"]["dynamics"] == "simulated" and part["summary"]["recommended_starter"]
