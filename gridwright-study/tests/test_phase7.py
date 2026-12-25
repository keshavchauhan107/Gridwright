"""Phase-7: time-current curves, protection coordination and IEEE 1584-2018 arc flash (run() called directly)."""

from __future__ import annotations

import itertools
import json
import math
import os
from pathlib import Path

import pytest

from gridwright_study.core.tcc import FuseLink, RelayCurve, TableCurve, family, fuse_link, points
from gridwright_study.model import StudyRequest
from gridwright_study.studies.arc_flash import run as arc_flash
from gridwright_study.studies.arc_flash.arcflash import iarc_final, iarc_intermediate, ieee1584, ppe_category, var_cf
from gridwright_study.studies.protection_coordination import run as coordination
from gridwright_study.studies.runner import _fresh

ROOT = Path(__file__).resolve().parents[1]
# One of your own feeders, exported with tools/export_platform_feeders.py into var/platform; set
# GRIDWRIGHT_STUDY_TEST_FEEDER to its code to run the tests that need it (skipped otherwise).
RVSD = ROOT / "var" / "platform" / f"{os.environ.get('GRIDWRIGHT_STUDY_TEST_FEEDER', 'RVSD-11KV-013272')}.json"


def fresh(net: dict):
    return _fresh(StudyRequest(network=net["network"], equipment=net["equipment"], study_type="powerflow"))


def ids_of(net: dict) -> set[str]:
    n = net["network"]
    return (
        {f"node:{x['id']}" for x in n["nodes"]}
        | {f"section:{s['id']}" for s in n["sections"]}
        | {f"{d['type']}:{d['id']}" for d in n["devices"]}
    )


def assert_overlay_ids(out: dict, net: dict) -> None:
    known = ids_of(net)
    for ov in out["overlays"].values():
        assert ov["values"]
        assert {v["id"] for v in ov["values"]} <= known
        for m in ov["markers"]:
            assert m["properties"]["ref"] in known


def add_device(net: dict, dev: dict, equipment: dict | None = None) -> None:
    net["network"]["devices"].append({"state": "closed", "location": "from", **dev})
    if equipment:
        net["equipment"].append(equipment)


# ------------------------------------------------------------------------------------------------ curves
def test_relay_formulas():
    si = RelayCurve("iec_si", 100, 1.0, breaker_s=0.0)
    assert si.relay_time(1000) == pytest.approx(0.14 / (10**0.02 - 1), rel=1e-9)  # 2.97 s at 10 x
    assert si.relay_time(1000) == pytest.approx(2.971, abs=1e-3)
    assert si.relay_time(100) == math.inf  # at or below pickup: no trip
    assert si.relay_time(5000) == si.relay_time(2000)  # flat above 20 x
    vi = RelayCurve("ieee_vi", 100, 1.0, breaker_s=0.0)
    assert vi.relay_time(500) == pytest.approx(19.61 / 24 + 0.491, rel=1e-9)
    assert RelayCurve("iec_ei", 100, 0.5, 0.0).relay_time(300) == pytest.approx(0.5 * 80 / 8, rel=1e-9)
    # the breaker adds its interrupting time to the clearing time, not to the relay time
    cb = RelayCurve("iec_si", 100, 0.1, breaker_s=0.05)
    assert cb.time(1000) == pytest.approx(cb.relay_time(1000) + 0.05)
    assert RelayCurve("iec_si", 100, 0.1, instantaneous_a=2000).relay_time(2500) == 0.05
    assert family("IEC SI") == "iec_si" and family("very inverse") == "iec_vi" and family("U3") == "ieee_vi"
    assert family("0") is None and family("DEFAULT") is None


def test_fuse_links():
    link, note = fuse_link(10)
    assert (link.kind, link.rating, note) == ("K", 10, "")
    assert fuse_link(11)[0].rating == 12 and "12K" in fuse_link(11)[1]
    assert fuse_link(40, "T")[0].label == "40T fuse link"
    assert fuse_link(600)[0].rating == 200
    k10 = FuseLink("K", 10)
    assert k10.min_melt(19.5) == pytest.approx(300)
    assert k10.min_melt(22.5) == pytest.approx(10)
    assert k10.min_melt(128) == pytest.approx(0.1)
    assert k10.max_melt(154) == pytest.approx(0.1)
    assert k10.min_melt(19.0) == math.inf
    assert k10.min_melt(1280) == pytest.approx(0.001)  # constant I2t above the 0.1 s point
    for amps in (25, 60, 200, 2000):
        assert k10.min_melt(amps) < k10.max_melt(amps) < k10.total_clear(amps)
    # a T link is slower than the K link of the same rating at high current
    assert FuseLink("T", 10).min_melt(500) > k10.min_melt(500)


def test_recloser_curves_and_points():
    fast = TableCurve("recloser_a", 100)
    slow = TableCurve("recloser_d", 100, floor=fast)
    assert fast.time(100) == pytest.approx(0.15)
    assert slow.time(250) == pytest.approx(0.7)
    assert slow.time(2000) >= fast.time(2000)  # the delayed curve never runs below the fast one
    assert fast.time(90) == math.inf
    pts = points(RelayCurve("iec_si", 100, 0.1).time, 90, 10000, 30)
    assert 25 <= len(pts) <= 30  # below pickup is left out
    assert all(a[0] < b[0] and a[1] >= b[1] for a, b in itertools.pairwise(pts))


# ----------------------------------------------------------------------------------------- IEEE 1584
def test_ieee1584_annex_example():
    """IEEE 1584-2018 Annex D.1: 4.16 kV, VCB, 15 kA bolted, 104 mm gap."""
    i600, i2700, i14300 = (iarc_intermediate(v, 15, 104) for v in (0.6, 2.7, 14.3))
    assert i600 == pytest.approx(11.117, abs=2e-3)
    assert i2700 == pytest.approx(12.816, abs=2e-3)
    assert iarc_final(4.16, 15, i600, i2700, i14300) == pytest.approx(12.979, abs=2e-3)
    assert 0 < var_cf(4.16) < 0.1
    r1 = ieee1584(4.16, 15, 104, 914.4, [914.4, 914.4], lambda a: 0.1, 2.0)
    r2 = ieee1584(4.16, 15, 104, 914.4, [914.4, 914.4], lambda a: 0.2, 2.0)
    assert r2["e_cal"] == pytest.approx(2 * r1["e_cal"], rel=1e-9)  # energy is proportional to time
    assert r2["afb_mm"] > r1["afb_mm"] > 500
    assert 1 < r2["e_cal"] < 10
    # 2-second rule: a device that never clears is capped at 2 s
    r = ieee1584(11.0, 10, 152, 914.4, [1143, 762], lambda a: math.inf, 2.0)
    assert r["t_s"] == 2.0 and r["two_second"] and r["not_cleared"]
    # a low-voltage bus uses the 600 V model (Eq. 25): arcing current well below the bolted current
    lv = ieee1584(0.415, 20, 32, 609.6, [508, 508], lambda a: 0.1, 2.0)
    assert 5 < lv["iarc_full_ka"] < 20
    assert ieee1584(17.28, 10, 152, 914.4, [1143, 762], lambda a: 0.1, 2.0)["out_of_range"]


def test_ppe_categories():
    assert [ppe_category(x) for x in (1.0, 3.9, 7.9, 20, 39, 41)] == [0, 1, 2, 3, 4, "danger"]


# -------------------------------------------------------------------------------------- coordination
def test_coordination_small(small):
    feeder, engine = fresh(small)
    out = coordination(feeder, engine, {}, {})
    s = out["summary"]
    assert s["devices"] == 2 and s["pairs"] == 1 and s["miscoordinated"] == 0
    p = out["details"]["pairs"][0]
    assert (p["downstream"], p["upstream"], p["kind"]) == ("fuse:F3", "breaker:CB1", "fuse-relay")
    assert p["i_max_a"] >= p["i_min_a"] > 0 and p["margin_s"] >= 0
    assert out["details"]["devices"]["fuse:F3"]["curve"] == "40K fuse link"
    fields = {(a.element, a.field) for a in feeder.assumptions}
    assert {("fuse:F3", "tcc_curve"), ("breaker:CB1", "tcc_curve"), ("breaker:CB1", "phase_pickup_a")} <= fields
    chart = out["details"]["curves"][0]
    assert {c["kind"] for c in chart["series"]} == {"min_melt", "total_clear", "operate"}
    assert all(len(c["points"]) > 10 for c in chart["series"])
    assert out["primary"] == "coordination" and out["table"]["rows"][0]["cells"][-1] == "ok"
    assert_overlay_ids(out, small)
    json.dumps(out, allow_nan=False)


def test_miscoordination_and_grading(small):
    # a fast relay above the fuse: it trips before the fuse clears
    small["network"]["devices"][0]["attributes"] = {"tms": 0.02, "curve": "IEC SI"}
    feeder, engine = fresh(small)
    out = coordination(feeder, engine, {}, {})
    assert out["summary"]["miscoordinated"] == 1
    f = next(v for v in out["violations"] if v["rule_id"] == "STUDY-TCC-001")
    assert f["element_ids"] == ["fuse:F3", "breaker:CB1"] and f["value"] < 0
    assert "time dial of breaker:CB1" in f["suggestion"]
    sugg = out["details"]["suggested_settings"][0]
    assert sugg["device"] == "breaker:CB1" and sugg["dial_suggested"] > 0.02
    assert out["summary"]["miscoordinated_after_grading"] == 0
    assert out["overlays"]["coordination"]["markers"]
    # data settings are not an assumption
    assert not any(a.element == "breaker:CB1" and a.field == "tcc_curve" for a in feeder.assumptions)


def test_recloser_and_fuse_fuse_pairs(small):
    add_device(small, {"id": "R2", "type": "recloser", "section_id": "S2"})
    add_device(
        small,
        {"id": "F6", "type": "fuse", "section_id": "S6", "equipment_id": "FUSE_200"},
        {"type": "fuse", "id": "FUSE_200", "rated_current_a": 200, "params": {}},
    )
    add_device(small, {"id": "F8", "type": "fuse", "section_id": "S8", "equipment_id": "FUSE_40"})
    small["network"]["devices"] = [d for d in small["network"]["devices"] if d["id"] != "SW7"]  # close the path
    feeder, engine = fresh(small)
    out = coordination(feeder, engine, {"settings": {"fuse:F6": {"link": "T"}}}, {})
    kinds = {(p["downstream"], p["upstream"]): p["kind"] for p in out["details"]["pairs"]}
    assert kinds[("fuse:F3", "recloser:R2")] == "fuse-recloser"
    assert kinds[("recloser:R2", "breaker:CB1")] == "recloser-relay"
    assert kinds[("fuse:F8", "fuse:F6")] == "fuse-fuse"
    ff = next(p for p in out["details"]["pairs"] if p["kind"] == "fuse-fuse")
    assert ff["needs"].startswith("<= 75%") and ff["status"] == "ok"  # 40K under 200T
    assert out["details"]["devices"]["fuse:F6"]["curve"] == "200T fuse link"
    assert out["details"]["devices"]["recloser:R2"]["fast_curve"].startswith("recloser fast")
    assert_overlay_ids(out, small)
    # a link too small upstream: the downstream fuse no longer coordinates and a larger one is suggested
    out = coordination(*fresh(small), {"settings": {"fuse:F6": {"rated_current_a": 40}}}, {})
    f = next(v for v in out["violations"] if v["element_ids"] == ["fuse:F8", "fuse:F6"])
    assert "upstream" in f["suggestion"]


def test_slow_clearing(small):
    small["network"]["devices"][0]["attributes"] = {"tms": 1.0, "curve": "iec_si", "pickup_a": 2000}
    out = coordination(*fresh(small), {}, {})
    assert any(v["rule_id"] == "STUDY-TCC-002" and v["element_ids"][0] == "breaker:CB1" for v in out["violations"])


# ------------------------------------------------------------------------------------------- arc flash
def test_arc_flash_small(small):
    feeder, engine = fresh(small)
    out = arc_flash(feeder, engine, {}, {})
    s = out["summary"]
    assert s["locations"] >= 6 and s["max_incident_energy_cal_cm2"] > 0
    locs = {r["node"]: r for r in out["details"]["locations"]}
    assert locs["N1"]["cleared_by"] == "breaker:CB1" and locs["N2L"]["cleared_by"] == "fuse:F3"
    assert locs["N1"]["class"] == "mv15" and locs["N2L"]["class"] == "lv"
    assert locs["N2L"]["kv_ll"] == pytest.approx(0.433, abs=1e-3)
    for r in locs.values():
        assert r["iarc_ka"] < r["ibf_ka"] and r["clearing_s"] <= 2.0
    # the low-voltage side behind a 40 A fuse clears slowly: the 2-second rule
    assert locs["N2L"]["two_second_rule"] and s["two_second_rule"] >= 1
    assert s["locations_over_8"] == sum(
        1 for v in out["violations"] if v["rule_id"] in ("STUDY-AF-001", "STUDY-AF-002")
    )
    assert any(a.element == "arc_flash" and a.field == "mv15.equipment" for a in feeder.assumptions)
    assert out["primary"] == "arc_flash" and out["table"]["rows"]
    assert_overlay_ids(out, small)
    json.dumps(out, allow_nan=False)
    # faster clearing lowers the energy
    fast = arc_flash(*fresh(small), {"settings": {"breaker:CB1": {"tms": 0.05, "curve": "iec_si"}}}, {})
    n1 = next(r for r in fast["details"]["locations"] if r["node"] == "N1")
    assert n1["incident_energy_cal_cm2"] < locs["N1"]["incident_energy_cal_cm2"]
    no_lv = arc_flash(*fresh(small), {"include_lv": False}, {})
    assert all(r["kv_ll"] > 1 for r in no_lv["details"]["locations"])


@pytest.mark.skipif(not RVSD.exists(), reason="platform feeder not exported")
def test_platform_feeder():
    net = json.loads(RVSD.read_text(encoding="utf-8"))
    out = coordination(*fresh(net), {}, {})
    s = out["summary"]
    assert s["pairs"] > 0 and s["curves_assumed"] == s["devices"]
    assert s["miscoordinated_after_grading"] == 0
    assert {p["kind"] for p in out["details"]["pairs"]} <= {"fuse-relay", "relay-relay"}
    assert_overlay_ids(out, net)
    af = arc_flash(*fresh(net), {}, {})
    assert af["summary"]["locations"] > 0 and af["summary"]["out_of_model_range"] == 0
    assert_overlay_ids(af, net)
