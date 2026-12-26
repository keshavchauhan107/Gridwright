"""Data a utility database brings: its own frequency, prices and climate, solar output at the time of the loads,
customer counts, loops with an open point, fuse types without a published curve, and a substation tap changer."""

from __future__ import annotations

import copy

import pytest

from gridwright_study.config import get_settings, load_defaults, region_at
from gridwright_study.core.economics import settings as prices
from gridwright_study.core.engine import TAP_BAND, Engine
from gridwright_study.core.export import export_feeder
from gridwright_study.core.feeder import build_feeder
from gridwright_study.core.multifeeder import merge
from gridwright_study.model import StudyRequest
from gridwright_study.studies.reliability.reliability import _customers, _Tree
from gridwright_study.studies.runner import run

BRASILIA = [-48.0, -15.8]


def _engine(network: dict, equipment: list) -> Engine:
    engine = Engine(export_feeder(build_feeder(network, equipment)))
    engine.compile()
    return engine


def _with_pv(small: dict, **attributes: float) -> dict:
    small["network"]["devices"].append(
        {"id": "PV6", "type": "pv", "section_id": "S6", "location": "to", "state": "closed",
         "attributes": {"kw": 100, **attributes}}
    )  # fmt: skip
    return small


# ---------------------------------------------------------------------------------------------- region, frequency
def test_region_decides_prices_and_climate():
    brazil = region_at((BRASILIA[0], BRASILIA[1]))
    assert brazil["climate"] == "tropical_south"
    assert region_at((77.2, 28.6)) == {} == region_at(None)
    local, assumed = prices({}, (BRASILIA[0], BRASILIA[1]))
    elsewhere, _ = prices({}, (77.2, 28.6))
    assert assumed and local["currency"] == "BRL" != elsewhere["currency"]
    given, _ = prices({"economics": {"currency": "EUR"}}, (BRASILIA[0], BRASILIA[1]))
    assert given["currency"] == "EUR"  # a request's own prices win


def test_network_frequency_is_used_unless_the_request_gives_one(small):
    small["network"]["source"]["frequency_hz"] = 60
    feeder = build_feeder(small["network"], small["equipment"])
    assert export_feeder(feeder).frequency_hz == 60
    assert export_feeder(feeder, 50.0).frequency_hz == 50
    a, b = copy.deepcopy(small["network"]), copy.deepcopy(small["network"])
    a["feeder_code"], b["feeder_code"] = "TEST-A", "TEST-B"
    merged, _ = merge([a, b], small["equipment"])
    assert merged["source"]["frequency_hz"] == 60


# ---------------------------------------------------------------------------------------------- sunlight
def test_stored_pv_follows_the_sun_at_the_time_of_the_loads(small):
    data = _with_pv(small, snapshot_irradiance=0.0)  # the loads are an evening peak
    engine = _engine(data["network"], data["equipment"])
    assert engine.solve(1.0).der_kw == pytest.approx(0, abs=0.5)
    assert engine.solve(0.3).der_kw > 90  # light load is checked at full sun
    assert engine.solve(0.8, hour=12).der_kw > 90
    assert engine.solve(0.8, hour=21).der_kw == pytest.approx(0, abs=0.5)
    assert engine.solve(1.0).der_kw == pytest.approx(0, abs=0.5)  # and back


def test_pv_without_a_time_runs_at_full_sun(small):
    data = _with_pv(small)
    assert _engine(data["network"], data["equipment"]).solve(1.0).der_kw > 90


# ---------------------------------------------------------------------------------------------- topology
def test_open_point_does_not_decide_the_direction_of_power(small):
    """N6 can be reached through the open switch SW7 (two sections) or the closed way round (three)."""
    net = small["network"]
    net["nodes"].append({"id": "N7", "lonlat": [77.235, 28.585], "label": ""})
    net["sections"] += [
        {"id": "S9", "from_node": "N2", "to_node": "N7", "phase": "ABC", "vertices": []},
        {"id": "S10", "from_node": "N7", "to_node": "N6", "phase": "ABC", "vertices": []},
    ]
    net["devices"] += [
        {"id": f"L{n}", "type": "overhead_line", "section_id": f"S{n}", "location": "body", "equipment_id": "OH_100",
         "length_m": 800, "state": "closed"}
        for n in (9, 10)
    ]  # fmt: skip
    feeder = build_feeder(net, small["equipment"])
    assert feeder.sections["S10"].upstream == "N7"
    assert feeder.sections["S8"].upstream == "N6"  # N5 is fed back towards the open point
    snap = _engine(net, small["equipment"]).solve(1.0)
    assert snap.dead_nodes == [] and snap.off_nodes == []


# ---------------------------------------------------------------------------------------------- customers
def test_customers_are_counted_once(small):
    net = small["network"]
    net["loads"] = [ld for ld in net["loads"] if ld["device_id"] != "LD6"] + [
        {"device_id": "LD6", "customer_id": c, "kva": 200, "power_factor_pct": 90, "phase": "ABC", "customers": n}
        for c, n in (("R", 40), ("C", 5))
    ]
    feeder = build_feeder(net, small["equipment"])
    by_node, _ = _customers(feeder, _Tree(feeder), {})
    assert by_node["N4"] == 45  # one count per record
    per_customer = load_defaults()["reliability"]["kva_per_customer"]["domestic"]
    assert by_node["N2L"] == pytest.approx(150 / per_customer, abs=0.5)  # none in the data: estimated
    options = {"customers": {"LD6": 7}}
    assert _customers(feeder, _Tree(feeder), options)[0]["N4"] == 7  # a device total covers all its records


# ---------------------------------------------------------------------------------------------- fuses
def test_fuse_type_without_a_published_curve_is_named(small):
    net, equipment = small["network"], small["equipment"]
    fuse = next(e for e in equipment if e["type"] == "fuse")
    fuse["params"] = {**(fuse.get("params") or {}), "fuse_type": "H"}
    fuse["rated_current_a"] = 5
    result = run(StudyRequest(network=net, equipment=equipment, study_type="protection_coordination"), "x").result
    reasons = [a["reason"] for a in result["assumptions"] if a["element"].startswith("fuse:")]
    assert any("no published table for type H links" in r for r in reasons), reasons


# ---------------------------------------------------------------------------------------------- tap changer
TX = {"kva": 2500, "z_pct": 9, "hv_kv": 66, "x_r": 20}


def _substation(small: dict, pu: float | None = 1.03, **tx: object) -> tuple[dict, dict]:
    a, b = copy.deepcopy(small["network"]), copy.deepcopy(small["network"])
    a["feeder_code"], b["feeder_code"] = "TEST-A", "TEST-B"
    for n in b["nodes"]:
        n["lonlat"] = [round(n["lonlat"][0] + 0.05, 7), n["lonlat"][1]]
    if pu:
        for n in (a, b):
            n["source"]["operating_kv_ln"] = [11 / 3**0.5 * pu] * 3
    return merge([a, b], small["equipment"], {"name": "SUB X", "mva_sc": 1500, "transformer": {**TX, **tx}})


def test_tap_changer_holds_the_bus_at_the_operating_voltage(small):
    net, idm = _substation(small)
    note = next(a for a in idm["assumptions"] if a["field"] == "tap_changer")
    assert note["value"]["set_point_pu"] == 1.03 and "1.030 pu" in note["reason"]
    engine = _engine(net, idm["equipment"])
    for level in (1.0, 0.3, 1.2):
        snap = engine.solve(level)
        assert snap.node_vmin_pu["SUB X"] == pytest.approx(1.03, abs=0.002)
    again = engine.solve(1.0)
    first = _engine(net, idm["equipment"]).solve(1.0)
    assert again.node_vmin_pu["SUB X"] == pytest.approx(first.node_vmin_pu["SUB X"], abs=2 * TAP_BAND)
    assert first.metrics()["substation_transformer_loading_pct"] == pytest.approx(
        (first.source_kw**2 + first.source_kvar**2) ** 0.5 / 2500 * 100, rel=1e-3
    )


def test_fixed_tap_sags_and_a_set_point_edit_moves_the_bus(small):
    net, idm = _substation(small, tap_changer=False)
    assert _engine(net, idm["equipment"]).solve(1.0).node_vmin_pu["SUB X"] < 1.02
    net, idm = _substation(small)
    result = run(
        StudyRequest(
            network=net,
            equipment=idm["equipment"],
            study_type="powerflow",
            scenario={"edits": [{"op": "set_source", "pu": 1.0}]},
        ),
        "x",
    ).result
    assert "at the substation bus" in str(result["resolved"])
    assert result["base"]["max_voltage_pu"] == pytest.approx(1.03, abs=0.002)
    assert result["summary"]["max_voltage_pu"] == pytest.approx(1.0, abs=0.002)


def test_tap_changer_stops_at_the_end_of_its_range(small):
    net, idm = _substation(small, tap_range_pct=1)
    engine = _engine(net, idm["equipment"])
    assert engine.solve(1.0).node_vmin_pu["SUB X"] < 1.01  # 1.03 needs more than +1 %


def test_overloaded_substation_transformer_is_a_finding(small):
    net, idm = _substation(small, kva=1000)
    result = run(StudyRequest(network=net, equipment=idm["equipment"], study_type="powerflow"), "x").result
    hits = [f for f in result["violations"] if f["title"] == "Substation transformer overloaded"]
    assert hits and hits[0]["element_ids"] == ["node:SUB X"]
    assert get_settings().limits()["transformer_loading_max_pct"] == hits[0]["limit"]


def test_day_and_voltage_studies_keep_the_set_point(small):
    net, idm = _substation(small)
    for study, key in (("voltage_regulation", "cvr_setpoint_today_pu"), ("yearly_energy", None)):
        result = run(StudyRequest(network=net, equipment=idm["equipment"], study_type=study), "x").result
        if key:
            assert result["summary"][key] == pytest.approx(1.03, abs=1e-3)
        else:
            assert result["summary"]["lowest_voltage_pu"] > 0.98


def test_the_defaults_are_read_once() -> None:
    # Studies ask for them per device; parsing the file each time made a protection study take minutes.
    assert load_defaults() is load_defaults()
