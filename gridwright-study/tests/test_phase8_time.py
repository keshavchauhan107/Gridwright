"""Phase 8 (time and islands): yearly energy (representative days / 8760 h), microgrid islanding, and the islanding
helper for the reliability study. Studies are called directly (runner and overlay vocabulary are wired separately)."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from gridwright_study.config import get_settings
from gridwright_study.core.feeder import build_feeder
from gridwright_study.core.yearly import calendar_days, year_profile
from gridwright_study.errors import InvalidRequest, UnknownId
from gridwright_study.model import StudyRequest
from gridwright_study.studies.microgrid_island import island
from gridwright_study.studies.microgrid_island.islanding import (
    Island,
    der_by_node,
    find_islands,
    relieved_islands,
    served_by_island,
)
from gridwright_study.studies.reliability.reliability import ISOLATING, _Tree
from gridwright_study.studies.runner import _apply, _fresh
from gridwright_study.studies.yearly_energy import yearly

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = ROOT / "docs" / "contracts"
PV = {"op": "add_der", "kind": "pv", "kw": 300, "at": {"node": "N4"}}
BESS = {"op": "add_der", "kind": "bess", "kw": 100, "kwh": 400, "at": {"node": "N2L"}}
ISLAND_DER = [
    {"op": "add_der", "kind": "pv", "kw": 100, "at": {"node": "N2L"}},
    {"op": "add_der", "kind": "bess", "kw": 200, "kwh": 800, "at": {"node": "N2L"}},
]


def setup(small: dict, edits: list[dict] | None = None, **body):
    req = StudyRequest(
        network=small["network"],
        equipment=small["equipment"],
        study_type="powerflow",
        scenario={"edits": edits} if edits else None,
        **body,
    )
    feeder, engine = _fresh(req)
    if req.scenario is not None:
        _apply(engine, req, req.scenario)
    return req, feeder, engine


def run_yearly(small: dict, options: dict | None = None, edits: list[dict] | None = None, **body) -> dict:
    req, feeder, engine = setup(small, edits, **body)
    part = yearly.run(feeder, engine, options or {}, get_settings().limits(), req.profiles)
    part["assumptions"] = [a.field for a in feeder.assumptions]
    return part


def run_island(small: dict, options: dict, edits: list[dict] | None = None) -> dict:
    req, feeder, engine = setup(small, edits)
    part = island.run(feeder, engine, options, get_settings().limits(), req.profiles)
    part["assumptions"] = [a.field for a in feeder.assumptions]
    return part


def validator(ref: str) -> Draft202012Validator:
    reg = Registry()
    for f in CONTRACTS.glob("*.json"):
        reg = reg.with_resource(
            "https://gridplan.local/gridwright_study/" + f.name,
            Resource.from_contents(json.loads(f.read_text("utf-8"))),
        )
    return Draft202012Validator({"$ref": "https://gridplan.local/gridwright_study/" + ref}, registry=reg)


def check_contract(part: dict, name: str, legend: dict, small: dict) -> None:
    """Summary, table and recommendations fit study-result; the overlay fits overlay.schema and joins the network."""
    for ref, doc in (
        ("study-result.schema.json#/$defs/Metrics", part["summary"]),
        ("study-result.schema.json#/properties/table", part["table"]),
        ("study-result.schema.json#/properties/recommendations", part["recommendations"]),
    ):
        errs = [e.message[:200] for e in validator(ref).iter_errors(doc)]
        assert not errs, (ref, errs[:3])
    ov = part["overlays"][name]
    doc = {
        "study_id": "t",
        "name": name,
        "feeder": small["network"]["feeder_code"],
        "level": 1.0,
        "legend": legend,
        "values": ov["values"],
        "markers": {"type": "FeatureCollection", "features": ov["markers"]},
    }
    # the overlay name enum in docs/contracts is extended when the study is wired into the runner
    errs = [e.message[:200] for e in validator("overlay.schema.json").iter_errors(doc) if list(e.path) != ["name"]]
    assert not errs, errs[:3]
    ids = {f"section:{s['id']}" for s in small["network"]["sections"]} | {
        f"node:{n['id']}" for n in small["network"]["nodes"]
    }
    assert ov["values"] and all(v["id"] in ids for v in ov["values"])


# ---------------------------------------------------------------------------------------------- profiles
def test_calendar_and_synthesised_year(small):
    days = calendar_days(2024, [6])  # a leap year still has 365 days (29 February dropped)
    assert len(days) == 365 and sum(1 for m, _ in days if m == 2) == 28
    assert sum(w for _, w in calendar_days(2026, [6])) == 52  # Sundays in 2026
    feeder = build_feeder(small["network"], small["equipment"])
    prof = year_profile(feeder, {}, None)
    hourly = prof.hourly()
    assert prof.source == "synthesised" and len(hourly) == 8760
    assert max(hourly) == pytest.approx(1.0)  # the connected load is the yearly peak
    reps = prof.rep_days()
    assert len(reps) == 24 and sum(r.days for r in reps) == 365
    # representative days carry the year exactly
    assert sum(r.days * sum(r.load) for r in reps) == pytest.approx(sum(hourly))
    fields = {a.field for a in feeder.assumptions}
    assert {"load_profile", "load_monthly_factors", "weekend_factor"} <= fields
    temperate = year_profile(feeder, {"climate": "temperate"}, None)
    assert temperate.monthly[0] > temperate.monthly[6]  # winter peak
    with pytest.raises(InvalidRequest):
        year_profile(feeder, {"climate": "martian"}, None)
    with pytest.raises(InvalidRequest):
        year_profile(feeder, {"monthly_factors": [1, 2]}, None)


# ---------------------------------------------------------------------------------------------- yearly energy
def test_yearly_energy_representative_days(small):
    part = run_yearly(small)
    s = part["summary"]
    assert s["method"] == "representative_days" and s["solves"] == 576
    assert s["energy_load_mwh"] > 0 and 0 < s["losses_pct"] < 5
    assert s["energy_source_mwh"] == pytest.approx(s["energy_load_mwh"] + s["energy_losses_mwh"], rel=1e-3)
    assert s["peak_month"] in ("May", "Jun") and 17 <= s["peak_hour"] <= 19  # summer evening peak (India)
    assert 0.4 < s["load_factor"] < 0.9
    assert s["hours_undervoltage"] == 0 and s["hours_overload"] == 0
    assert 0 < s["transformer_max_aging_factor"] < 1  # lightly loaded units age slower than normal
    monthly = part["details"]["monthly"]
    assert len(monthly) == 12 and len(part["table"]["rows"]) == 12
    assert sum(m["load_mwh"] for m in monthly) == pytest.approx(s["energy_load_mwh"], abs=0.1)
    assert len(part["details"]["hourly_average"]) == 24
    assert "der_energy_mwh" not in s
    assert {"load_monthly_factors", "ambient_temperature_c"} <= set(part["assumptions"])
    check_contract(part, "yearly_losses", yearly.LEGEND, small)


def test_yearly_energy_hourly_matches_representative_days(small):
    """A given 8760 profile is solved hour by hour; for a year built from representative days both agree."""
    feeder = build_feeder(small["network"], small["equipment"])
    prof = year_profile(feeder, {}, None).hourly()
    rep = run_yearly(small)["summary"]
    hourly = run_yearly(small, profiles={"yearly": prof})["summary"]
    assert hourly["method"] == "hourly" and hourly["solves"] == 8760
    assert hourly["profile_source"] == "given"
    for k in ("energy_load_mwh", "energy_losses_mwh", "peak_kw", "transformer_max_aging_factor"):
        assert hourly[k] == pytest.approx(rep[k], rel=1e-3), k
    assert hourly["peak_when"].startswith("2026-05") or hourly["peak_when"].startswith("2026-06")
    forced = run_yearly(small, {"profile": prof, "method": "representative_days"})["summary"]
    assert forced["method"] == "representative_days"
    assert forced["energy_load_mwh"] == pytest.approx(rep["energy_load_mwh"], rel=1e-3)
    with pytest.raises(InvalidRequest):
        run_yearly(small, {"method": "weekly"})


def test_yearly_energy_with_pv_and_battery(small):
    base = run_yearly(small)["summary"]
    part = run_yearly(small, edits=[PV, BESS])
    s = part["summary"]
    assert s["energy_load_mwh"] == pytest.approx(base["energy_load_mwh"], rel=1e-3)  # batteries are not load
    assert 1400 < s["pv_energy_mwh"] * 1000 / 300 < 1800  # kWh/kWp in India
    assert s["energy_source_mwh"] < base["energy_source_mwh"] - s["pv_energy_mwh"] * 0.9
    assert s["peak_kw"] < base["peak_kw"]  # the battery shaves the evening peak
    usable = 400 * (0.9 - 0.1)
    assert s["battery_discharged_mwh"] == pytest.approx(usable * 365 / 1000, rel=0.02)
    assert s["battery_charged_mwh"] > s["battery_discharged_mwh"]  # round-trip losses
    assert "pv_yearly_profile" in part["assumptions"]
    assert part["details"]["der"]["pv_kw"] == 300


# ---------------------------------------------------------------------------------------------- microgrid island
def test_island_with_battery_rides_short_outage_not_a_day(small):
    short = run_island(small, {"boundary": "S2", "duration_h": 4}, ISLAND_DER)
    s = short["summary"]
    assert s["holds"] is True and s["unserved_kwh"] == 0
    assert s["island_nodes"] == 4 and s["island_loads"] == 2
    assert s["grid_forming"].startswith("storage.")
    assert 0.95 < s["island_min_voltage_pu"] <= s["island_max_voltage_pu"] < 1.05
    assert 0 < s["grid_former_loading_pct"] < 100
    # the battery sees the island's load plus its losses at the worst hour
    flow = short["details"]["island_flow"]
    assert flow["grounding_bank_at"] == "N2" and flow["dead_nodes"] == []
    assert flow["grid_former_kw"] == pytest.approx(flow["load_kw"] + flow["losses_kw"] - flow["other_der_kw"])
    assert "island_grounding" in short["assumptions"]
    check_contract(short, "island", island.LEGEND, small)

    day = run_island(small, {"boundary": "S2"}, ISLAND_DER)
    d = day["summary"]
    assert d["holds"] is False and d["unserved_kwh"] > 0 and d["battery_kwh_needed"] > 800
    rec = day["recommendations"][0]["scenario"]["edits"][0]
    assert rec["op"] == "add_der" and rec["kind"] == "bess"
    fixed = run_island(small, {"boundary": "S2"}, [*ISLAND_DER, rec])["summary"]
    assert fixed["holds"] is True, fixed["reason"]


def test_island_needs_a_grid_forming_source(small):
    pv_only = run_island(small, {"boundary": "S2"}, ISLAND_DER[:1])
    s = pv_only["summary"]
    assert s["holds"] is False and s["grid_forming"] == "" and "grid-forming" in s["reason"]
    assert s["hours_supplied"] == 0
    assert pv_only["recommendations"][0]["scenario"]["edits"][0]["kind"] == "bess"
    # a generator big enough for the island carries it indefinitely
    gen = {"op": "add_der", "kind": "generator", "kw": 250, "at": {"node": "N2L"}}
    g = run_island(small, {"boundary": "S2", "duration_h": 48}, [gen])["summary"]
    assert g["holds"] is True and g["grid_forming"].startswith("generator.") and g["battery_kwh_needed"] == 0


def test_island_boundary_forms(small):
    by_fuse = run_island(small, {"boundary": "fuse:F3", "duration_h": 2}, ISLAND_DER)
    assert by_fuse["summary"]["island_nodes"] == 1 and by_fuse["details"]["boundary"]["opened"] == ["line.sw_f3"]
    by_node = run_island(small, {"boundary": "node:N2", "duration_h": 2}, ISLAND_DER)
    assert by_node["summary"]["boundary_section"] == "S2"
    with pytest.raises(UnknownId):
        run_island(small, {"boundary": "NOPE"})
    with pytest.raises(InvalidRequest):
        run_island(small, {"boundary": "switch:SW7"})  # open: nothing energised below it
    with pytest.raises(InvalidRequest):
        run_island(small, {})


# ---------------------------------------------------------------------------------------------- islanding helper
def test_islanding_helper_for_reliability(small):
    feeder = build_feeder(small["network"], small["equipment"])
    tree = _Tree(feeder)
    isolating = {s.id for s in feeder.sections.values() if any(d["type"] in ISOLATING for d in s.devices)}
    assert isolating == {"S1", "S3", "S7"}
    node_kw = {"N2L": 100.0, "N3L": 15.0, "N4": 300.0}
    der = der_by_node([{"node": "N2L", "kind": "bess", "kw": 150, "kwh": 800}, {"node": "N2L", "kind": "pv", "kw": 50}])
    assert der["N2L"]["battery_kwh"] == pytest.approx(640)
    islands = find_islands(tree, isolating, node_kw, der)
    assert [i.root for i in islands] == ["N2L"]
    isl = islands[0]
    assert isl.load_kw == 100 and isl.ride_through_h() == pytest.approx(6.4)
    assert served_by_island(tree, islands) == {"N2L": "N2L"}
    # a fault upstream (S2 lies in the zone of the breaker on S1; nothing isolates below N1): N2L islands
    assert [i.root for i in relieved_islands(tree, islands, "S2", "N1", 4.0)] == ["N2L"]
    assert relieved_islands(tree, islands, "S2", "N1", 8.0) == []  # the battery runs out before the repair
    assert relieved_islands(tree, islands, "S3", "N2L", 4.0) == []  # the fault is inside the island
    assert relieved_islands(tree, islands, "S6", "N1", 4.0) == [isl]  # sibling branch of the same zone
    # nested islands: only the outermost one is credited
    big = Island(root="N2", section="S2", load_kw=115.0, generator_kw=200.0)
    both = [*islands, big]
    assert [i.root for i in relieved_islands(tree, both, "S6", "N1", 4.0)] == ["N2"]
    assert [i.root for i in relieved_islands(tree, both, "S4", "N1", 4.0)] == ["N2L"]  # fault inside the big one
    assert served_by_island(tree, both)["N2L"] == "N2"
    assert big.ride_through_h() == math.inf
    assert Island(root="x", section="y", load_kw=50, pv_kw=500).ride_through_h() == 0  # PV cannot form an island


def test_reliability_with_islanding_through_the_runner(small):
    """A battery behind a fuse keeps its area supplied during upstream repairs when islanding is on."""
    from gridwright_study.model import StudyRequest
    from gridwright_study.studies import run as run_study

    bat = {"op": "add_der", "kind": "bess", "kw": 200, "kwh": 2000, "at": {"node": "N2L"}}
    fuse = {"op": "add_protection", "section": "S3", "protection": "fuse"}
    body = {"network": small["network"], "equipment": small["equipment"], "study_type": "reliability",
            "scenario": {"edits": [bat, fuse]}}  # fmt: skip
    off = run_study(StudyRequest(**body), "i0").result["summary"]
    on = run_study(StudyRequest(**body, options={"islanding": True}), "i1").result["summary"]
    assert on["islands"] >= 1 and off["islands"] == 0
    assert on["saidi_h"] < off["saidi_h"] and on["saifi"] == off["saifi"]
