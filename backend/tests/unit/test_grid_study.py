"""Study tools (Gridwright Study service client): place lookup, UI actions, cards, rule-planner intents.

The service itself is tested in gridwright-study/tests; here its HTTP answers are canned.
"""

from __future__ import annotations

from typing import Any

import pytest

from gridwright.agents.prompts import SPECIALISTS
from gridwright.agents.rules_planner import _study_intent
from gridwright.agents.threads import Thread
from gridwright.agents.tools import TOOLS, ToolContext, execute
from gridwright.geo.osm import GeoService, Place
from gridwright.knowledge.service import KnowledgeService
from gridwright.services.container import Services
from gridwright.services.gridwright_study_client import GridStudyClient, study_digest


def canned(feeder: str, sid: str = "st_20261212_000000_abc123") -> dict[str, Any]:
    base = {"min_voltage_pu": 0.971, "max_voltage_pu": 0.997, "max_line_loading_pct": 74.0, "losses_kw": 68.6,
            "load_kw": 4624.0, "violations": 0}  # fmt: skip
    scen = dict(base, max_voltage_pu=0.999, losses_kw=65.4, reverse_flow_kw=0.0, violations=1)
    return {
        "study_id": sid, "feeder": feeder, "status": "done", "study_types": ["der_impact"], "levels": [1.0, 0.1],
        "limits": {"vmin_pu": 0.95, "vmax_pu": 1.05, "line_loading_max_pct": 100},
        "scenario_name": "1000 kW PV at Meadow View", "summary": scen, "base": base, "scenario": scen,
        "delta": {"max_voltage_pu": 0.002, "losses_kw": -3.2},
        "by_level": {"1": {"base": base, "scenario": scen}, "0.1": {"base": base, "scenario": dict(
            scen, max_voltage_pu=1.004, reverse_flow_kw=512.0)}},
        "resolved": [{"index": 0, "op": "add_der", "summary": "1000 kW PV at N47", "nodes": ["N47"],
                      "distance_m": 35.0, "place": "Meadow View"}],
        "violations": [], "violations_cleared": [],
        "violations_new": [{"rule_id": "STUDY-DER-002", "severity": "warning", "title": "Reverse power flow",
                            "message": "512 kW flows back into the source at 0.1x load", "feeder_code": feeder,
                            "element_ids": ["node:HEAD"]}],
        "recommendations": [], "overlays": {"voltage": "/x", "delta_voltage": "/y"}, "primary_overlay": "delta_voltage",
        "worst": [{"metric": "min_voltage_pu", "id": "node:N9", "value": 0.97, "lonlat": [77.28, 28.71]}],
        "assumptions": [], "engine": {"converged": True},
    }  # fmt: skip


@pytest.fixture
def ctx(services: Services) -> ToolContext:
    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    services.settings.study_url = "http://study.test"
    c = ToolContext(services=services, geo=GeoService(services.settings), knowledge=KnowledgeService(services),
                    thread=Thread(), emit=emit)  # fmt: skip
    c.events = events  # type: ignore[attr-defined]
    return c


async def test_what_if_locates_the_place_and_shows_the_overlay(ctx: ToolContext, monkeypatch) -> None:
    feeder = (await ctx.services.hierarchy.get()).feeders[0].code
    sent: dict[str, Any] = {}

    async def submit(self: GridStudyClient, body: dict[str, Any], what_if: bool) -> dict[str, Any]:
        sent.update(body, what_if=what_if)
        return canned(feeder)

    async def geocode(self: GeoService, query: str, **_: Any) -> list[Place]:
        return [Place(name="Meadow View, Metro City", lonlat=(77.29, 28.70))]

    monkeypatch.setattr(GridStudyClient, "submit", submit)
    monkeypatch.setattr(GeoService, "geocode", geocode)
    ctx.thread.entities["active_feeder"] = feeder
    r = await execute(ctx, "what_if", {"scenario": {"edits": [
        {"op": "add_der", "kind": "pv", "kw": 1000, "at": {"place": "Meadow View"}}]}})  # fmt: skip
    assert r["status"] == "done" and r["primary_overlay"] == "delta_voltage"
    edit = sent["scenario"]["edits"][0]
    assert edit["at"]["place"] == {"label": "Meadow View", "lonlat": [77.29, 28.70]}
    assert sent["studies"] == ["der_impact"] and sent["what_if"]
    assert sent["network"]["feeder_code"] == feeder and sent["equipment"]
    show = [a for a in ctx.actions if a["type"] == "show_overlay"]
    assert show and show[0]["overlay"] == "delta_voltage" and show[0]["lonlat"] == [77.28, 28.71]
    assert any(e["type"] == "action" for e in ctx.events)  # type: ignore[attr-defined]
    program = ctx.ui.program() or ""
    assert "What-if" in program and "Meadow View" in program and "Reverse power flow" in program


async def test_a_study_and_a_feeder_can_be_shown_in_3d(ctx: ToolContext, monkeypatch) -> None:
    from gridwright.agents.rules_planner import RulePlanner

    feeder = (await ctx.services.hierarchy.get()).feeders[0].code
    sid = canned(feeder)["study_id"]

    async def get(self: GridStudyClient, study_id: str) -> dict[str, Any]:
        return canned(feeder, study_id)

    monkeypatch.setattr(GridStudyClient, "get", get)
    question = f"Show the delta_voltage overlay of study {sid} in 3D"  # the card's button
    ctx.services.settings.scene_url = None
    await execute(ctx, "study_status", {"study_id": sid})
    assert "See in 3D" not in (ctx.ui.program() or "")
    assert "Gridwright 3D is not connected" in (await RulePlanner().reply(ctx, question)).text
    r = await execute(ctx, "change_view", {"feeder": feeder, "view": "3d"})
    assert "Gridwright 3D is not connected" in r["error"]

    ctx.services.settings.scene_url = "http://scene.test"
    await execute(ctx, "study_status", {"study_id": sid})
    assert question in (ctx.ui.program() or "")
    for text, view in (
        (question, "3d"),
        (question.removesuffix(" in 3D"), None),
        (f"/overlay {sid} delta_voltage 3d", "3d"),
        (f"/overlay {sid} 3d", "3d"),
        (f"/overlay {sid} voltage", None),
    ):
        reply = await RulePlanner().reply(ctx, text)
        assert ctx.actions[-1]["type"] == "show_overlay" and ctx.actions[-1].get("view") == view, text
        assert reply.text.endswith("in 3D." if view else "on the map."), reply.text
    reply = await RulePlanner().reply(ctx, f"Show {feeder} in 3D")
    assert ctx.actions[-1] == {"type": "focus_feeder", "feeder": feeder, "view": "3d"}
    assert reply.text == f"Showing **{feeder}** in 3D."


async def test_tools_explain_a_missing_service(ctx: ToolContext) -> None:
    ctx.services.settings.study_url = None
    r = await execute(ctx, "run_study", {"feeder": (await ctx.services.hierarchy.get()).feeders[0].code,
                                         "study_type": "powerflow"})  # fmt: skip
    assert "GRIDWRIGHT_STUDY_URL" in r["error"]


def test_digest_keeps_what_the_model_needs() -> None:
    d = study_digest(canned("F1"))
    assert d["delta"]["losses_kw"] == -3.2 and d["violations_new"][0]["rule_id"] == "STUDY-DER-002"
    assert d["by_level"]["0.1"]["reverse_flow_kw"] == 512.0
    assert "nodes" not in d["resolved"][0]


def test_engineer_specialist_and_intents() -> None:
    _, tools = SPECIALISTS["engineer"]
    assert {"run_study", "what_if", "show_study_overlay"} <= set(tools) <= set(TOOLS)
    name, args = _study_intent("What if I will add PV Generation 1 MW on Meadow View",
                               "what if i will add pv generation 1 mw on meadow view")  # fmt: skip
    assert name == "what_if"
    assert args["scenario"]["edits"][0] == {"op": "add_der", "kind": "pv", "kw": 1000.0,
                                            "at": {"place": {"label": "Meadow View"}}}  # fmt: skip
    _, args = _study_intent("increase load to 20%", "increase load to 20%")
    assert args["scenario"]["edits"][0]["factor"] == 1.2
    assert _study_intent("validate the feeder", "validate the feeder") is None


@pytest.mark.parametrize(
    ("question", "factor"),
    [
        ("What if the load decreases by 10% on feeder X", 0.9),  # voice's study.what_if_load_drop chat text
        ("What if load reduces by 20 percent?", 0.8),
        ("What if the load drops by 5%?", 0.95),
        ("What if the load falls by 30%?", 0.7),
        ("What if load goes down by 10%?", 0.9),
        ("What if the load is lowered by 10%?", 0.9),
        ("What if the load grows by 10% on feeder X", 1.1),
        ("What if the load increases by 10%?", 1.1),
    ],
)
def test_load_decrease_scales_the_load_down(question: str, factor: float) -> None:
    """C5 (2026-12-20): "decreases", "reduces", "drops" were read as growth (the stem did not match)."""
    name, args = _study_intent(question, question.lower())
    assert name == "what_if"
    assert args["scenario"]["edits"][0]["factor"] == factor


async def test_phase2_intents_and_protection_card(ctx: ToolContext, monkeypatch) -> None:
    q = ("Are our protective devices adequately rated for fault conditions, and are there any locations where a "
         "breaker could fail to safely clear a short circuit?")  # fmt: skip
    assert _study_intent(q, q.lower()) == ("run_study", {"study_type": "protection_adequacy"})
    q = "Where are the best locations to install capacitor banks on this feeder?"
    assert _study_intent(q, q.lower()) == ("run_study", {"study_type": "capacitor_placement"})
    q = "How much solar can this feeder take?"
    assert _study_intent(q, q.lower()) == ("run_study", {"study_type": "hosting_capacity"})
    q = "Run a power flow on FDR-11KV-000001"
    assert _study_intent(q, q.lower()) == ("run_study", {"study_type": "powerflow"})
    q = "What is a power flow?"
    assert _study_intent(q, q.lower()) is None

    async def submit(self: GridStudyClient, body: dict[str, Any], what_if: bool) -> dict[str, Any]:
        assert body["study_type"] == "protection_adequacy" and not what_if
        return {
            "study_id": "st_x", "feeder": body["network"]["feeder_code"], "status": "done",
            "study_types": ["protection_adequacy"], "summary": {"devices": 330, "devices_failing_duty": 3,
            "devices_failing_reach": 0, "ratings_assumed": 322, "ratings_implausible": 200, "max_fault_ka": 26.3,
            "sections_not_cleared": 0, "violations": 3},
            "violations": [{"rule_id": "STUDY-SC-001", "message": "fuse:F1 must interrupt up to 18.8 kA"}],
            "table": {"title": "Protective devices", "columns": ["Device", "Max fault (kA)", "Rating (kA)", "Margin (%)",
                      "Pickup (A)", "Smallest zone fault (A)", "Problem"],
                      "rows": [{"cells": ["fuse:F1", 18.8, 8.0, -58, 20, 16310, "duty"], "ref": "fuse:F1", "lonlat": None}]},
            "recommendations": [], "overlays": {"fault_margin": "/a", "fault_current": "/b"},
            "primary_overlay": "fault_margin", "worst": [], "engine": {"converged": True},
        }  # fmt: skip

    monkeypatch.setattr(GridStudyClient, "submit", submit)
    feeder = (await ctx.services.hierarchy.get()).feeders[0].code
    r = await execute(ctx, "run_study", {"feeder": feeder, "study_type": "protection_adequacy"})
    assert r["summary"]["ratings_assumed"] == 322 and r["table"]["rows"][0][0] == "fuse:F1"
    program = ctx.ui.program() or ""
    assert "Protection adequacy" in program and "322 of 330 interrupting ratings are defaults" in program
    assert any(a["type"] == "show_overlay" and a["overlay"] == "fault_margin" for a in ctx.actions)


def test_phase3_intents() -> None:
    q = ("Analyze the Meadow View network to identify the optimal BESS locations and minimum number of containers, "
         "optimizing battery sizing and charging/discharging schedules to maximize peak-load reduction")  # fmt: skip
    assert _study_intent(q, q.lower()) == ("run_study", {"study_type": "bess_siting"})
    q = "Find battery sites that cut the peak by 15%"
    assert _study_intent(q, q.lower())[1]["options"] == {"target_peak_reduction_pct": 15.0}
    q = "What are the energy losses over the day?"
    assert _study_intent(q, q.lower()) == ("run_study", {"study_type": "losses_energy"})
    q = "What happens if section S4 trips?"
    assert _study_intent(q, q.lower()) == (
        "run_study",
        {"study_type": "contingency_n1", "options": {"elements": ["S4"]}},
    )
    q = "Add a 2 MW battery at Riverside"  # a sized battery at a place stays a what-if
    assert _study_intent(q, q.lower())[0] == "what_if"


def test_battery_card_has_the_schedule_chart() -> None:
    from gridwright.agents.genui import UiBuilder

    hourly = [
        {"hour": h, "head_before_kw": 400 + h, "head_after_kw": 380, "battery_kw": 0, "soc_pct": 50}
        for h in range(24)
    ]
    ui = UiBuilder()
    ui.from_tool("study_result", {
        "study_id": "st_b", "feeder": "F1", "status": "done", "study_types": ["bess_siting"],
        "summary": {"containers": 2, "sites": 1, "peak_before_kw": 423, "peak_after_kw": 380, "peak_reduction_pct": 10.2,
                    "container_kw": 500, "container_kwh": 1000},
        "details": {"bess_siting": {"hourly": hourly, "per_count": [{"containers": 1, "reduction_pct": 6.0},
                                                                    {"containers": 2, "reduction_pct": 10.2}]}},
        "table": {"title": "Battery sites", "columns": ["Node", "Containers", "kW", "kWh", "Discharge", "Charge"],
                  "rows": [{"cells": ["N4", 2, 1000, 2000, "17-21", "01-06"], "ref": "node:N4", "lonlat": None}]},
        "recommendations": [], "overlays": {"placements": "/p"}, "engine": {"converged": True},
    })  # fmt: skip
    program = ui.program() or ""
    assert "Battery siting" in program and "LineChart(" in program and "with batteries" in program


async def test_recommendation_is_applied_only_after_approval_and_can_be_undone(
    ctx: ToolContext, monkeypatch
) -> None:
    from gridwright.domain.enums import DeviceType
    from gridwright.services.study_apply import commands_for

    h = await ctx.services.hierarchy.get()
    code, net = "", None
    for f in h.feeders:
        net = await ctx.services.networks.get(f.code)
        if any(d.type.value in ("switch", "breaker") for d in net.devices):
            code = f.code
            break
    assert net is not None and code
    sw = next(d for d in net.devices if d.type in (DeviceType.SWITCH, DeviceType.BREAKER))
    node = next(n.id for n in net.nodes if n.id != net.head_node_id)
    new_state = "open" if sw.state.value == "closed" else "closed"
    edits = [
        {"op": "set_switch", "device": sw.id, "state": new_state},
        {
            "op": "add_capacitor",
            "at": {"node": node},
            "kvar": 300,
            "switched": {"on_pu": 0.98, "off_pu": 1.03},
        },
        {"op": "scale_load", "target": {"feeder": True}, "factor": 1.2},
    ]
    library = await ctx.services.store.library()
    cmds, done, skipped = commands_for(net, edits, library)
    assert [c["op"] for c in cmds] == ["update_device", "add_node", "add_section", "add_device"]
    assert len(done) == 2 and skipped and skipped[0].startswith("scale_load")

    canned = {"study_id": "st_c", "feeder": code, "status": "done", "study_types": ["capacitor_placement"],
              "recommendations": [{"title": "Install a bank", "effect": {"losses_kw": -1.0},
                                   "scenario": {"name": "x", "edits": edits}}]}  # fmt: skip

    async def get(self: GridStudyClient, study_id: str) -> dict[str, Any]:
        return canned

    async def submit(self: GridStudyClient, body: dict[str, Any], what_if: bool) -> dict[str, Any]:
        assert any(
            d["type"] == "shunt_capacitor" and d["id"].startswith("CAP-") for d in body["network"]["devices"]
        )
        return {
            "study_id": "st_pf",
            "feeder": code,
            "status": "done",
            "summary": {"min_voltage_pu": 0.99, "violations": 0},
        }

    monkeypatch.setattr(GridStudyClient, "get", get)
    monkeypatch.setattr(GridStudyClient, "submit", submit)
    before = len((await ctx.services.networks.get(code)).devices)
    r = await execute(ctx, "apply_study_recommendation", {"study_id": "st_c", "index": 0})
    assert r["status"] == "awaiting_approval" and ctx.thread.pending  # nothing changed yet
    assert len((await ctx.services.networks.get(code)).devices) == before

    ctx.approved = True
    r = await execute(ctx, "apply_study_recommendation", {"study_id": "st_c", "index": 0})
    assert r["applied"] and r["skipped"] and r["power_flow_after"]["min_voltage_pu"] == 0.99
    after = await ctx.services.networks.get(code)
    assert len(after.devices) == before + 1
    assert next(d for d in after.devices if d.id == sw.id).state.value == new_state

    await ctx.services.networks.undo(code)
    restored = await ctx.services.networks.get(code)
    assert len(restored.devices) == before
    assert next(d for d in restored.devices if d.id == sw.id).state.value == sw.state.value


def test_phase4_intents() -> None:
    for q, kind in (("Can we use CVR to save energy?", "voltage_regulation"),
                    ("How often do the regulators change taps?", "voltage_regulation"),
                    ("Is the feeder unbalanced?", "unbalance"), ("balance the phases", "unbalance")):  # fmt: skip
        assert _study_intent(q, q.lower()) == ("run_study", {"study_type": kind}), q
    q = "Apply recommendation 2 of study st_20261212_120000_abc123"
    assert _study_intent(q, q.lower()) == ("apply_study_recommendation",
                                           {"study_id": "st_20261212_120000_abc123", "index": 1})  # fmt: skip
    q = "compare st_a1 and st_b2"
    assert _study_intent(q, q.lower()) == ("compare_studies", {"study_ids": ["st_a1", "st_b2"]})


def test_phase5_intents_cards_and_apply() -> None:
    from gridwright.agents.genui import UiBuilder
    from gridwright.domain.equipment import EquipmentLibrary
    from gridwright.domain.network import FeederNetwork
    from gridwright.services.study_apply import commands_for

    for q, kind in (("What is the THD on this feeder?", "harmonics"), ("any harmonic resonance with the capacitors?", "harmonics"),
                    ("Check power quality", "harmonics"), ("What are SAIFI and SAIDI here?", "reliability"),
                    ("How many outages per year do customers see?", "reliability"),
                    ("Where should we add fuses to improve reliability?", "reliability")):  # fmt: skip
        assert _study_intent(q, q.lower()) == ("run_study", {"study_type": kind}), q
    q = "what if section S4 trips, any outage?"
    assert _study_intent(q, q.lower())[1]["study_type"] == "contingency_n1"  # one outage at a time stays N-1

    net = FeederNetwork.model_validate({
        "feeder_code": "F1", "head_node_id": "A",
        "nodes": [{"id": "A"}, {"id": "B"}], "sections": [{"id": "S1", "from_node": "A", "to_node": "B", "phase": "ABC"}],
        "devices": [{"id": "L1", "type": "overhead_line", "section_id": "S1", "length_m": 100}], "loads": [],
    })  # fmt: skip
    cmds, done, skipped = commands_for(net, [{"op": "add_protection", "section": "S1", "protection": "recloser"},
                                             {"op": "add_protection", "section": "NOPE"}], EquipmentLibrary(items=[]))  # fmt: skip
    assert cmds == [{"op": "add_device", "device": {"id": "RECLOSER-S1", "type": "recloser", "section_id": "S1",
                                                    "location": "from", "state": "closed", "equipment_id": None,
                                                    "attributes": {"added_by": "gridwright-study"}}}]  # fmt: skip
    assert len(done) == 1 and skipped == ["add_protection: no section 'NOPE'"]

    ui = UiBuilder()
    ui.from_tool("study_result", {
        "study_id": "st_r", "feeder": "F1", "status": "done", "study_types": ["reliability"],
        "summary": {"saifi": 0.44, "saidi_h": 2.6, "caidi_h": 5.9, "ens_kwh": 6005, "saidi_after_h": 2.1, "saifi_after": 0.4},
        "recommendations": [{"title": "Add a fuse at the start of S1", "effect": {"saidi_h": -0.5},
                             "scenario": {"edits": [{"op": "add_protection", "section": "S1", "protection": "fuse"}]}}],
        "overlays": {"interruptions": "/o"}, "engine": {"converged": True},
    })  # fmt: skip
    program = ui.program() or ""
    assert "Reliability" in program and "SAIDI" in program and "Apply 1 to the network" in program
    assert "Map: interruptions" in program


def test_mixed_what_if_runs_the_named_study_too() -> None:
    from gridwright.agents.genui import UiBuilder
    from gridwright.agents.tools import WhatIfArgs

    q = "Add 1 MW PV at Meadow View - are the breakers still adequate?"
    tool, args = _study_intent(q, q.lower())
    assert tool == "what_if" and args["studies"] == ["der_impact", "protection_adequacy"]
    assert args["scenario"]["edits"][0]["at"] == {"place": {"label": "Meadow View"}}
    q = "If load increases by 20%, where should capacitors go and what happens to energy losses per day?"
    assert _study_intent(q, q.lower())[1]["studies"] == ["powerflow", "capacitor_placement", "losses_energy"]
    q = "what if load increases by 20 %?"
    assert "studies" not in _study_intent(q, q.lower())[1]
    WhatIfArgs.model_validate(
        {"scenario": {"edits": []}, "studies": ["der_impact", "harmonics", "reliability"]}
    )

    ui = UiBuilder()
    ui.from_tool("study_result", {
        "study_id": "st_m", "feeder": "F1", "status": "done", "scenario_name": "1000 kW PV at X",
        "study_types": ["der_impact", "protection_adequacy"],
        "summary": {"min_voltage_pu": 0.97, "devices": 3, "devices_failing_duty": 1, "violations": 1},
        "delta": {"min_voltage_pu": 0.01}, "base": {"min_voltage_pu": 0.96}, "scenario": {"min_voltage_pu": 0.97},
        "table": {"title": "Devices", "columns": ["Device", "Margin"], "rows": [{"cells": ["CB1", -5], "ref": None}]},
        "overlays": {"fault_margin": "/o", "delta_voltage": "/d"}, "engine": {"converged": True},
    })  # fmt: skip
    program = ui.program() or ""
    assert "What-if" in program and "Protection adequacy" in program and "with 1000 kW PV at X" in program


def test_phase6_ev_intent_payback_and_maifi() -> None:
    from gridwright.agents.genui import UiBuilder
    from gridwright.agents.rules_planner import _study_answer

    q = "Add 50 EV chargers of 7 kW at Meadow View"
    tool, args = _study_intent(q, q.lower())
    edit = args["scenario"]["edits"][0]
    assert tool == "what_if" and args["studies"] == ["powerflow", "losses_energy"]
    assert (
        edit["op"] == "add_load"
        and edit["profile"] == "ev_home"
        and edit["kva"] == pytest.approx(368.4, abs=0.1)
    )
    q = "what is MAIFI with fuse saving off?"
    assert _study_intent(q, q.lower()) == (
        "run_study",
        {"study_type": "reliability", "options": {"fuse_saving": False}},
    )

    econ = {
        "currency": "INR",
        "annual_benefit": 90920,
        "capex": 50000,
        "simple_payback_years": 0.5,
        "npv": 641500,
    }
    r = {"study_id": "st_r", "feeder": "F1", "status": "done", "study_types": ["reliability"],
         "summary": {"saifi": 0.37, "saidi_h": 2.15, "caidi_h": 5.9, "maifi": 0.01, "ens_kwh": 6000, "customers": 764,
                     "basis": "customers (estimated from kVA)", "fuse_saving": True, "reclosing_devices": 8},
         "recommendations": [{"title": "Add a fuse at the start of S1", "effect": {"ens_kwh": -909.2},
                              "economics": econ,
                              "scenario": {"edits": [{"op": "add_protection", "section": "S1"}]}}],
         "overlays": {"interruptions": "/o"}, "engine": {"converged": True}}  # fmt: skip
    text = _study_answer(r)
    assert "MAIFI 0.01" in text and "pays back in 0.5 years" in text and "INR 90,920" in text
    ui = UiBuilder()
    ui.from_tool("study_result", r)
    program = ui.program() or ""
    assert "MAIFI" in program and "Payback" in program and "0.5 yr" in program
    assert study_digest(r)["recommendations"][0]["economics"]["simple_payback_years"] == 0.5


async def test_substation_studies(ctx: ToolContext) -> None:
    from gridwright.agents.genui import UiBuilder

    q = "Run a load flow on both feeders of Ashbourne"
    assert _study_intent(q, q.lower()) == (
        "run_study",
        {"study_type": "powerflow", "substation": "Ashbourne"},
    )
    h = await ctx.services.hierarchy.get()
    sub = next(s for s in h.substations if h.feeders_of(s.code))
    body = await GridStudyClient.payload_substation(ctx.services, sub.code)
    assert ("networks" in body) or ("network" in body)
    if "networks" in body:
        assert body["substation"]["code"] == sub.code and len(body["networks"]) >= 2
    ui = UiBuilder()
    ui.from_tool("study_result", {
        "study_id": "st_s", "feeder": "SUB", "status": "done", "study_types": ["contingency_n1"],
        "summary": {"contingencies": 9}, "feeders": ["F1", "F2"], "merge": {"ties": {"SW9": {}}},
        "by_feeder": {"F1": {"min_voltage_pu": 0.98, "losses_kw": 10, "load_kw": 400, "violations": 0,
                             "backfed_by": [{"outage": "S1", "tie": "SW9", "from_feeder": "F2", "restored_kw": 400,
                                             "unserved_kw": 0}]},
                      "F2": {"min_voltage_pu": 0.97, "losses_kw": 12, "load_kw": 500, "violations": 1}},
        "overlays": {}, "engine": {"converged": True},
    })  # fmt: skip
    program = ui.program() or ""
    assert "Per feeder" in program and "Backfed from" in program
    digest = study_digest({"study_id": "st_s", "feeder": "SUB", "status": "done", "study_types": ["powerflow"],
                           "summary": {}, "by_feeder": {"F1": {"load_kw": 1, "x": 2}}})  # fmt: skip
    assert digest["by_feeder"] == {"F1": {"load_kw": 1}}


def test_phase7_and_10_intents_and_cards() -> None:
    from gridwright.agents.genui import UiBuilder
    from gridwright.agents.rules_planner import _study_answer

    for q, kind in (("Are the fuses coordinated?", "protection_coordination"),
                    ("check relay grading and time dial settings", "protection_coordination"),
                    ("What is the arc flash energy at the breaker?", "arc_flash"),
                    ("which PPE category do linemen need?", "arc_flash")):  # fmt: skip
        assert _study_intent(q, q.lower()) == ("run_study", {"study_type": kind}), q
    q = "Can we start a 200 kW motor at the pump house with a star-delta starter?"
    assert _study_intent(q, q.lower()) == (
        "run_study",
        {
            "study_type": "motor_starting",
            "options": {"kw": 200.0, "place": {"label": "pump house"}, "starter": "star_delta"},
        },
    )
    q = "voltage dip when a 1 MW compressor starts on node N4"
    assert _study_intent(q, q.lower())[1]["options"] == {"kw": 1000.0, "node": "N4", "load_type": "constant"}

    r = {"study_id": "st_m", "feeder": "F1", "status": "done", "study_types": ["motor_starting"],
         "summary": {"motor_kw": 200, "starter": "dol", "motor_node": "N2L", "dip_motor_pct": 22.0,
                     "dip_motor_limit_pct": 15, "max_dip_others_pct": 21.0, "dip_others_limit_pct": 4,
                     "can_start": False, "recommended_starter": "vfd", "recommended_dip_motor_pct": 2.8,
                     "recommended_dip_others_pct": 2.6, "acceleration_time_s": 1.3},
         "details": {"motor_starting": {"dynamics": [{"starter": "dol", "series": [
             {"t_s": i * 0.02, "v_bus_pu": 0.8, "speed_pu": i / 100} for i in range(60)]}]}},
         "overlays": {"voltage_dip": "/o"}, "engine": {"converged": True}}  # fmt: skip
    assert "Use a vfd starter" in _study_answer(r)
    ui = UiBuilder()
    ui.from_tool("study_result", r)
    program = ui.program() or ""
    assert "Motor starting" in program and "LineChart(" in program and "Map: voltage dip" in program


def test_phase8_intents_and_cards() -> None:
    from gridwright.agents.genui import UiBuilder

    for q in ("What are the annual energy losses?", "run an 8760 yearly simulation",
              "how many hours a year is the voltage below the limit?"):  # fmt: skip
        assert _study_intent(q, q.lower()) == ("run_study", {"study_type": "yearly_energy"}), q
    q = "What are SAIFI and SAIDI per year?"
    assert _study_intent(q, q.lower())[1]["study_type"] == "reliability"
    q = "Can the area below SW-12 run as a microgrid for 4 hours?"
    assert _study_intent(q, q.lower()) == (
        "run_study",
        {"study_type": "microgrid_island", "options": {"boundary": "SW-12", "duration_h": 4}},
    )
    q = "can the battery keep the colony behind switch SW-9 running overnight during an outage?"
    assert _study_intent(q, q.lower())[1]["options"] == {
        "boundary": "SW-9",
        "start_hour": 18,
        "duration_h": 14,
    }
    ui = UiBuilder()
    ui.from_tool("study_result", {
        "study_id": "st_y", "feeder": "F1", "status": "done", "study_types": ["yearly_energy"],
        "summary": {"energy_load_mwh": 2751.8, "energy_losses_mwh": 10.1, "peak_kw": 406, "method": "representative_days"},
        "details": {"yearly_energy": {"monthly": [{"month": "Jan", "load_mwh": 213, "losses_mwh": 0.8}] * 12}},
        "overlays": {"yearly_losses": "/o"}, "engine": {"converged": True},
    })  # fmt: skip
    program = ui.program() or ""
    assert "A year of energy" in program and "Energy by month" in program
