"""Slash commands (agents/commands.py) and study-aware follow-up suggestions (agents/followups.py)."""

from __future__ import annotations

from typing import Any

import pytest

from gridwright.agents import commands
from gridwright.agents.command_info import EXAMPLES
from gridwright.agents.followups import study_brief, study_followups, suggest
from gridwright.agents.rules_planner import RulePlanner, _study_intent
from gridwright.agents.threads import Thread
from gridwright.agents.tools import ToolContext
from gridwright.geo.osm import GeoService
from gridwright.knowledge.service import KnowledgeService
from gridwright.services.container import Services


@pytest.fixture
def ctx(services: Services) -> ToolContext:
    async def emit(event: dict[str, Any]) -> None:
        return None

    return ToolContext(services=services, geo=GeoService(services.settings), knowledge=KnowledgeService(services),
                       thread=Thread(), emit=emit)  # fmt: skip


def test_commands_plan_tools_and_sentences() -> None:
    assert commands.plan("/pv 1MW Meadow View")[1] == (
        "what_if",
        {
            "scenario": {
                "name": "1000 kW PV at Meadow View",
                "edits": [
                    {
                        "op": "add_der",
                        "kind": "pv",
                        "kw": 1000.0,
                        "at": {"place": {"label": "Meadow View"}},
                    }
                ],
            }
        },
    )
    _, plan, _ = commands.plan("/load +20% with=capacitors feeder=F1")
    assert plan[1]["studies"] == ["powerflow", "capacitor_placement"] and plan[1]["feeder"] == "F1"
    assert commands.plan("/motor 200kW pump house starter=star_delta")[1] == (
        "run_study",
        {
            "study_type": "motor_starting",
            "options": {"kw": 200.0, "starter": "star_delta", "place": {"label": "pump house"}},
        },
    )
    assert commands.plan("/substation Ashbourne n1")[1] == (
        "run_study",
        {"study_type": "contingency_n1", "substation": "Ashbourne"},
    )
    assert commands.plan("/validate RVSD-11KV-013272")[1] == "validate RVSD-11KV-013272"
    assert commands.plan("/tcc")[1] == ("run_study", {"study_type": "protection_coordination"})  # alias
    _, _, err = commands.plan("/pv Meadow")
    assert err and "give a size" in err and "/pv 1MW" in err
    assert "Unknown command /zzz" in commands.plan("/zzz")[2]
    # every command has a usage, an example that parses, and a category
    for c in commands.COMMANDS:
        assert c.usage.startswith(f"/{c.name}") and c.category and c.example.startswith(f"/{c.name}")
        if "st_" not in c.example:
            assert commands.plan(c.example)[2] is None, c.example
    text = commands.help_text()
    assert "**Studies**" in text and "/coordination" in text and "/ev" in text
    assert "/help" in commands.prompt_summary()


async def test_slash_commands_run_without_the_model(ctx: ToolContext) -> None:
    planner = RulePlanner()
    r = await planner.reply(ctx, "/help")
    assert "**What-if**" in r.text and not r.steps
    r = await planner.reply(ctx, "/help pv")
    assert "Usage: `/pv" in r.text
    r = await planner.reply(ctx, "/nope")
    assert r.text.startswith("Unknown command") and r.suggestions == ["/help"]
    h = await ctx.services.hierarchy.get()
    r = await planner.reply(ctx, f"/validate {h.feeders[0].code}")
    assert r.steps and r.steps[0]["tool"] == "validate_feeder"


def test_followups_follow_the_study() -> None:
    pv = {
        "study_id": "st_1",
        "status": "done",
        "feeder": "RVSD-11KV-013272",
        "study_types": ["der_impact"],
        "scenario_name": "1000 kW PV at Meadow View",
        "delta": {},
        "summary": {"reverse_flow_kw": 516},
        "resolved": [{"op": "add_der", "place": "Meadow View"}],
        "recommendations": [{"title": "Enable volt-var", "scenario": {"edits": [{"op": "add_der"}]}}],
    }
    out = study_followups(study_brief(pv), "add 1 MW PV at Meadow View")
    assert out[0] == "Apply recommendation 1 of study st_1"
    assert "Add a 500 kW battery at Meadow View" in out
    assert "Add 1000 kW PV at Meadow View - are the breakers still adequate?" in out
    for q in out:  # every chip is something the built-in planner (or a command) can run
        if not q.startswith(("Apply", "/")):
            assert _study_intent(q, q.lower()) is not None, q
    prot = {"study_id": "st_2", "status": "done", "study_types": ["protection_adequacy"], "summary": {}}
    assert study_followups(study_brief(prot))[:2] == [
        "Are the fuses coordinated?",
        "What is the arc flash energy at the breaker?",
    ]
    motor = {
        "study_id": "st_3",
        "status": "done",
        "study_types": ["motor_starting"],
        "summary": {"motor_kw": 200, "motor_node": "N2L", "starter": "dol", "recommended_starter": "vfd"},
    }
    assert (
        study_followups(study_brief(motor))[0]
        == "Can we start a 200 kW motor at node N2L with a vfd starter?"
    )
    # this turn ran a study -> its follow-ups; a later chat turn still offers the open recommendation once
    steps = [{"tool": "what_if", "status": "done"}]
    assert suggest("add 1 MW PV", steps, "RVSD-11KV-013272", study_brief(pv))[0].startswith(
        "Apply recommendation"
    )
    later = suggest("what does reverse flow mean?", [], "RVSD-11KV-013272", study_brief(pv))
    assert later[0] == "Apply recommendation 1 of study st_1"
    assert "Validate RVSD-11KV-013272 again" in suggest(
        "fix RVSD-11KV-013272", [{"tool": "auto_fix"}], None
    )  # a real feeder code is recognised


async def test_about_commands_answer_from_live_data(ctx: ToolContext) -> None:
    planner = RulePlanner()
    expect = {
        "/features": "OpenDSS studies", "/status": "| Database |", "/modules": "| Gridwright Study (OpenDSS) |",
        "/studies": "/coordination", "/scenarios": "operations", "/overlays": "overlay", "/rules": "Rule book",
        "/tools": "run_study", "/agents": "engineer", "/model": "planner", "/context": "Active feeder",
        "/memory": "memor", "/examples protection": "click one", "/shortcuts": "Shift + Enter",
        "/version": "Gridwright",
    }  # fmt: skip
    for cmd, needle in expect.items():
        r = await planner.reply(ctx, cmd)
        assert needle.lower() in r.text.lower(), (cmd, r.text[:300])
        assert not r.steps, cmd  # no tool, no model: answered from the registries
    ctx.ui.blocks.clear()
    await planner.reply(ctx, "/examples")  # every topic is a card whose buttons send the question
    program = ctx.ui.program() or ""
    assert len(ctx.ui.blocks) == len(EXAMPLES)
    assert 'Button("Are the fuses coordinated?", "Are the fuses coordinated?")' in program
    r = await planner.reply(ctx, "/new")
    assert r.text == "Starting a new chat."
    assert "**About**" in commands.help_text()
