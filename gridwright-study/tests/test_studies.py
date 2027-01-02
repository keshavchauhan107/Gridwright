"""Studies and what-if scenarios on the synthetic feeder."""

from __future__ import annotations

import pytest

from gridwright_study.digest import digest
from gridwright_study.errors import InvalidRequest, NotSupported, PlaceUnresolved, UnknownId
from gridwright_study.model import StudyRequest
from gridwright_study.studies import run


def req(small: dict, **body) -> StudyRequest:
    return StudyRequest(network=small["network"], equipment=small["equipment"], **body)


def node_lonlat(small: dict, nid: str) -> list[float]:
    return next(n["lonlat"] for n in small["network"]["nodes"] if n["id"] == nid)


def test_powerflow_result_shape(small):
    out = run(req(small, study_type="powerflow"), "st_test")
    r = out.result
    assert r["status"] == "done" and r["engine"]["converged"]
    assert r["summary"]["min_voltage_node"] in {"N2L", "N3L"}
    assert r["primary_overlay"] == "voltage"
    assert set(r["overlays"]) == {"voltage", "loading"}
    assert "feeder.dss" in out.artifacts and "New Circuit." in out.artifacts["feeder.dss"]


def test_scale_load_what_if_lowers_voltage_and_raises_losses(small):
    r = run(
        req(
            small,
            scenario={"name": "+20 %", "edits": [{"op": "scale_load", "target": {"feeder": True}, "factor": 1.2}]},
        ),
        "st_t",
    ).result
    assert r["delta"]["min_voltage_pu"] < 0
    assert r["delta"]["losses_kw"] > 0
    assert r["scenario"]["load_kw"] == pytest.approx(r["base"]["load_kw"] * 1.2, rel=0.01)
    assert r["resolved"][0]["summary"].startswith("4 loads")
    assert {"delta_voltage", "delta_loading"} <= set(r["overlays"])


def test_growth_until_transformer_overloads(small):
    r = run(
        req(small, scenario={"edits": [{"op": "scale_load", "target": {"consumer_class": "Domestic"}, "factor": 1.4}]}),
        "st_t",
    ).result
    rules = {f["rule_id"] for f in r["violations_new"]}
    assert "STUDY-PF-004" in rules  # 20 kVA x 1.4 on the 25 kVA single-phase unit
    assert any(f["element_ids"] == ["transformer:T5"] for f in r["violations_new"])


def test_capacity_and_isolation_are_separate_from_violations(small):
    edit = {"op": "scale_load", "target": {"feeder": True}, "factor": 1.2}
    request = req(small, scenario={"edits": [edit]})
    result = run(request, "st_margin").result
    assert digest(result)["input_revision"] == result["input_revision"]
    assert digest(result)["capacity"] == result["capacity"]
    base, scenario = result["capacity"]["base"], result["capacity"]["scenario"]
    assert result["base"]["violations"] == result["scenario"]["violations"] == 0
    assert base["thermal"][0]["margin_pp"] == 18.42
    assert scenario["thermal"][0] == {
        "kind": "transformer",
        "id": "transformer:T5",
        "limit_pct": 100,
        "loading_pct": 98.20,
        "margin_pp": 1.80,
    }
    assert scenario["thermal"][1]["id"] == "section:S1"
    assert scenario["thermal"][1]["margin_pp"] == 90.12
    assert scenario["voltage"][0]["id"] == "node:N3L"
    assert scenario["voltage"][0]["margin_pu"] == 0.02596
    for case in (base, scenario):
        assert case["isolated_nodes"] == ["N5", "N6"]
        assert case["open_boundaries"] == [{"id": "switch:SW7", "section_id": "S7"}]
        assert case["isolated_loads"] == [{"node": "N6", "kva": 50}]

    request.limits.transformer_loading_max_pct = 95
    changed = run(request, "st_strict").result
    assert changed["capacity"]["scenario"]["thermal"][0]["margin_pp"] == -3.20
    assert changed["scenario"]["violations"] == 1


def test_isolation_follows_solved_switch_state(small):
    edit = {"op": "set_switch", "device": "SW7", "state": "closed"}
    cap = run(req(small, scenario={"edits": [edit]}), "st_close").result["capacity"]
    assert cap["base"]["isolated_nodes"] == ["N5", "N6"]
    assert cap["scenario"]["isolated_nodes"] == []
    assert cap["scenario"]["isolated_loads"] == []
    assert cap["scenario"]["open_boundaries"] == []


def test_load_growth_study_reports_first_binding_factor(small):
    r = run(req(small, study_type="load_growth", options={"factors": [1.0, 1.2, 1.4, 1.6]}), "st_t").result
    g = r["details"]["load_growth"]
    assert g["first_binding_factor"]["STUDY-PF-004"] == 1.4
    assert [c["factor"] for c in g["curve"]] == [1.0, 1.2, 1.4, 1.6]


def test_pv_at_a_place_resolves_to_nearest_mv_node_and_checks_light_load(small):
    point = node_lonlat(small, "N4")
    r = run(
        req(
            small,
            scenario={
                "name": "PV",
                "edits": [
                    {
                        "op": "add_der",
                        "kind": "pv",
                        "kw": 500,
                        "at": {"place": {"lonlat": [point[0] + 0.0002, point[1]], "label": "Meadow View"}},
                    }
                ],
            },
            studies=["der_impact"],
        ),
        "st_t",
    ).result
    res = r["resolved"][0]
    assert res["nodes"] == ["N4"] and res["place"] == "Meadow View" and 15 < res["distance_m"] < 30
    assert r["levels"] == [1.0, 0.1]
    assert r["by_level"]["0.1"]["scenario"]["reverse_flow_kw"] > 0
    assert any(f["rule_id"] == "STUDY-DER-002" for f in r["violations_new"])
    assert r["delta"]["losses_kw"] < 0  # local generation relieves the cable at peak


def test_large_pv_gets_verified_export_limit(small):
    r = run(
        req(
            small,
            scenario={"edits": [{"op": "add_der", "kind": "pv", "kw": 12000, "at": {"node": "N2"}}]},
            studies=["der_impact"],
        ),
        "st_t",
    ).result
    assert any(f["rule_id"] == "STUDY-PF-002" for f in r["violations_new"])
    recs = r["recommendations"]
    assert recs, "an overvoltage must come with a recommendation"
    limit = next(x for x in recs if x["title"].startswith("Limit PV export"))
    assert 9000 < limit["effect"]["kw"] < 12000
    assert limit["effect"]["max_voltage_pu"] <= 1.05
    # re-running the recommendation reproduces its effect
    again = run(req(small, scenario=limit["scenario"] | {"load_levels": [1.0, 0.1]}), "st_t2").result
    worst = max(v["scenario"]["max_voltage_pu"] for v in again["by_level"].values())
    assert worst == pytest.approx(limit["effect"]["max_voltage_pu"], abs=1e-4)


def test_close_tie_energises_and_disable_loses_load(small):
    r = run(req(small, scenario={"edits": [{"op": "set_switch", "device": "SW7", "state": "closed"}]}), "st").result
    assert r["scenario"]["load_kw"] > r["base"]["load_kw"]  # N6 load now supplied
    r = run(req(small, scenario={"edits": [{"op": "disable_element", "section": "S6"}]}), "st").result
    lost = [f for f in r["violations_new"] if f["rule_id"] == "STUDY-REL-001"]
    assert lost and "node:N4" in lost[0]["element_ids"]


def test_capacitor_and_reconductor(small):
    r = run(req(small, scenario={"edits": [{"op": "add_capacitor", "at": {"node": "N2"}, "kvar": 300}]}), "s").result
    assert r["delta"]["min_voltage_pu"] > 0
    r = run(
        req(
            small,
            scenario={"edits": [{"op": "replace_conductor", "target": {"section": "S1"}, "equipment_id": "CBL_630"}]},
        ),
        "s",
    ).result
    assert r["delta"]["losses_kw"] < 0


def test_replace_transformer_clears_overload(small):
    edits = [{"op": "scale_load", "target": {"feeder": True}, "factor": 1.8}]
    hot = run(req(small, scenario={"edits": edits}), "s").result
    assert any(f["element_ids"] == ["transformer:T3"] for f in hot["violations"])
    cool = run(
        req(
            small,
            scenario={
                "edits": [*edits, {"op": "replace_transformer", "device": "T3", "equipment_id": "3P_11/0.433KV_400KVA"}]
            },
        ),
        "s",
    ).result
    assert not any(f["element_ids"] == ["transformer:T3"] for f in cool["violations"])


def test_errors(small):
    with pytest.raises(UnknownId):
        run(req(small, scenario={"edits": [{"op": "add_der", "kind": "pv", "kw": 10, "at": {"node": "NOPE"}}]}), "s")
    with pytest.raises(PlaceUnresolved):
        run(
            req(
                small,
                scenario={
                    "edits": [{"op": "add_der", "kind": "pv", "kw": 10, "at": {"place": {"label": "Meadow View"}}}]
                },
            ),
            "s",
        )
    with pytest.raises(NotSupported):
        run(
            req(small, scenario={"edits": [{"op": "set_control", "device": "transformer:T3", "params": {"tap": 1}}]}),
            "s",
        )
    with pytest.raises(InvalidRequest):
        run(req(small, study_type="der_impact"), "s")
    with pytest.raises(ValueError, match="exactly one"):
        StudyRequest(
            network=small["network"],
            scenario={"edits": [{"op": "scale_load", "factor": 2, "target": {"node": "N1", "feeder": True}}]},
        )
