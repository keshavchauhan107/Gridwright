"""Phase-6: load profiles (EV), cost / benefit, momentary interruptions and fuse-saving, customer-weighted
reliability, harmonic spectra per consumer class and per load."""

from __future__ import annotations

import pytest

from gridwright_study.core.economics import evaluate, settings
from gridwright_study.errors import InvalidRequest
from gridwright_study.model import StudyRequest
from gridwright_study.studies import run

EV = {"op": "add_load", "at": {"node": "N4"}, "kva": 300, "pf": 0.95, "consumer_class": "EV", "profile": "ev_home"}


def req(small: dict, **body) -> StudyRequest:
    return StudyRequest(network=small["network"], equipment=small["equipment"], **body)


def test_ev_profile_moves_the_daily_peak(small):
    base = run(req(small, study_type="losses_energy"), "p0").result["summary"]
    r = run(req(small, scenario={"edits": [EV]}, studies=["powerflow", "losses_energy"]), "p1").result
    s = r["summary"]
    assert base["peak_hour"] == 18 and s["peak_hour"] == 20  # evening EV charging on top of the evening peak
    # 285 kW of chargers following ev_home add sum(ev_home) x 285 kWh over the day
    assert s["energy_load_kwh"] - base["energy_load_kwh"] == pytest.approx(285 * 7.52, rel=0.02)
    assert "ev_home" in r["resolved"][0]["summary"]


def test_set_profile_on_a_class_and_unknown_profile(small):
    r = run(req(small, scenario={"edits": [{"op": "set_profile", "target": {"feeder": True}, "profile": "commercial"}]},
                studies=["losses_energy"]), "p2").result  # fmt: skip
    assert r["summary"]["peak_hour"] in (10, 11, 14, 15)  # the commercial shape peaks mid-day
    flat = [1.0] * 24
    r = run(req(small, scenario={"edits": [{"op": "set_profile", "target": {"node": "N3L"}, "profile": flat}]},
                studies=["losses_energy"]), "p3").result  # fmt: skip
    assert r["summary"]["energy_load_kwh"] > 0
    with pytest.raises(InvalidRequest, match="Unknown profile"):
        run(req(small, scenario={"edits": [{"op": "set_profile", "target": {"feeder": True}, "profile": "nope"}]},
                studies=["losses_energy"]), "p4")  # fmt: skip


def test_request_profiles_by_name(small):
    night = [1.0] * 6 + [0.1] * 18
    r = run(req(small, profiles={"night_pumps": night},
                scenario={"edits": [{"op": "set_profile", "target": {"feeder": True}, "profile": "night_pumps"}]},
                studies=["losses_energy"]), "p5").result  # fmt: skip
    assert r["summary"]["peak_hour"] < 6


def test_economics_of_each_kind_of_effect():
    prices, assumed = settings({})
    assert assumed and prices["currency"]
    cap = evaluate(
        {"effect": {"losses_kw": -1.0}, "scenario": {"edits": [{"op": "add_capacitor", "kvar": 300}]}}, prices
    )
    assert cap["annual_benefit"] == round(1.0 * prices["loss_load_factor"] * 8760 * prices["energy_price_per_kwh"])
    assert cap["capex"] == 300 * prices["costs"]["capacitor_per_kvar"]
    assert cap["simple_payback_years"] == pytest.approx(cap["capex"] / cap["annual_benefit"], abs=0.1)
    rel = evaluate({"effect": {"ens_kwh": -100}, "scenario": {"edits": [{"op": "add_protection", "protection": "fuse"}]}},
                   prices)  # fmt: skip
    assert rel["benefit_by_kind"] == {"reliability": 100 * prices["voll_per_kwh"]}
    assert evaluate({"effect": {"max_voltage_pu": 1.04}, "scenario": {"edits": []}}, prices) is None
    _, assumed = settings({"economics": dict(prices)})
    assert not assumed


def test_recommendations_carry_economics(small):
    r = run(req(small, study_type="reliability", options={"economics": {"voll_per_kwh": 200, "currency": "USD"}}),
            "e1").result  # fmt: skip
    rec = r["recommendations"][0]
    assert rec["study_type"] == "reliability" and rec["economics"]["currency"] == "USD"
    assert rec["economics"]["benefit_by_kind"]["reliability"] == round(-rec["effect"]["ens_kwh"] * 200)


def test_momentary_interruptions_and_fuse_saving(small):
    """A recloser at the head turns temporary faults on overhead lines into momentary interruptions."""
    plain = run(req(small, study_type="reliability"), "m0").result["summary"]
    assert plain["maifi"] == 0  # no reclosing device: temporary faults are short sustained outages
    head = {"op": "add_protection", "section": "S1", "protection": "recloser"}
    rec = run(req(small, study_type="reliability", scenario={"edits": [head]}), "m1").result["summary"]
    assert rec["maifi"] > 0 and rec["saifi"] < plain["saifi"]
    # fuse-saving off: faults beyond a fuse blow it instead of a momentary for everyone
    fuse = {"op": "add_protection", "section": "S4", "protection": "fuse"}
    on = run(req(small, study_type="reliability", scenario={"edits": [head, fuse]}), "m2").result["summary"]
    off = run(req(small, study_type="reliability", scenario={"edits": [head, fuse]}, options={"fuse_saving": False}),
              "m3").result["summary"]  # fmt: skip
    assert on["fuse_saving"] and not off["fuse_saving"]
    assert off["maifi"] < on["maifi"] and off["saifi"] >= on["saifi"]


def test_customer_weighting(small):
    est = run(req(small, study_type="reliability"), "c0").result
    assert est["summary"]["basis"].startswith("customers") and est["summary"]["customers"] >= 3
    assert any(a["field"] == "customers" for a in est["assumptions"])
    sp = run(req(small, study_type="reliability", options={"basis": "supply_points"}), "c1").result["summary"]
    assert sp["customers"] == sp["supply_points"] == 3
    given = {ld["device_id"]: 10 for ld in small["network"]["loads"]}
    gv = run(req(small, study_type="reliability", options={"customers": given}), "c2").result["summary"]
    assert gv["customers"] == 30 and gv["basis"] == "customers"
    assert gv["saidi_h"] == pytest.approx(sp["saidi_h"], rel=1e-6)  # equal weights give the supply-point figure


def test_spectrum_per_class_and_per_load(small):
    base = run(req(small, study_type="harmonics"), "h0").result
    src = base["details"]["harmonics"]["spectrum_source"]
    assert src["class"] >= 3 and src["load"] == 0
    dev = small["network"]["loads"][0]["device_id"]
    own = run(req(small, study_type="harmonics", options={"spectrum_by_load": {dev: {"5": 60, "7": 40}}}),
              "h1").result  # fmt: skip
    assert own["details"]["harmonics"]["spectrum_source"] == {"load": 1, "class": src["class"] - 1}
    assert own["summary"]["max_thd_pct"] > base["summary"]["max_thd_pct"]
    ind = run(req(small, study_type="harmonics", options={"spectrum_by_class": {"default": {"5": 50},
              "domestic": {"5": 50}, "commercial": {"5": 50}}, "nonlinear_share": {"default": 1.0}}), "h2").result  # fmt: skip
    worst = ind["details"]["harmonics"]["worst_by_node"]
    assert {v["worst_order"] for v in worst.values() if v["thd_pct"] > 0.5} == {5}
