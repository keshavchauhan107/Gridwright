"""The screen context: validation, the compact summary, and how a chat turn uses it."""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import ValidationError

from gridwright.agents.service import ChatService
from gridwright.agents.threads import FileThreadStore
from gridwright.geo.gazetteer import make_gazetteer
from gridwright.geo.osm import GeoService
from gridwright.knowledge.service import KnowledgeService
from gridwright.llm.gateway import LLMResponse, ScriptedLLM
from gridwright.services.container import Services
from gridwright.voice.context import SUMMARY_MAX_CHARS, ScreenContext, parse_context

FULL: dict[str, Any] = {
    "view": "schematic",
    "active_feeder": "RVSD-11KV-000001",
    "active_feeder_name": "FEEDER ONE",
    "selection": [{"type": "breaker", "id": "BRK-1", "label": "BRK-1"}],
    "selected": {"type": "fuse", "id": "FU-3"},
    "panels": {"chat": True, "drawer": True, "drawer_tab": "hierarchy", "search": False, "findings": 3},
    "map": {"center": [77.212345678, 28.61], "zoom": 14.23, "bbox": [77.1, 28.5, 77.3, 28.7]},
    "sld": {"open": True, "has_selection": True, "status": "saved"},
    "tool": "breaker",
    "overlay": {"study_id": "st_123", "name": "voltage"},
    "last_study_id": "st_123",
    "draw_cursor": {"element_id": "BRK-1", "direction": "down"},
}


def test_old_ui_context_is_still_valid() -> None:
    ctx = ScreenContext.model_validate({"active_feeder": "RVSD-11KV-000001", "view": "geo"})
    assert ctx.active_feeder == "RVSD-11KV-000001" and ctx.view == "geo" and ctx.selection == []


def test_unknown_fields_are_dropped_everywhere() -> None:
    ctx = ScreenContext.model_validate(
        {
            **FULL,
            "future": 1,
            "panels": {**FULL["panels"], "new_panel": True},
            "map": {"zoom": 3, "pitch": 40},
        }
    )
    dumped = ctx.model_dump()
    assert "future" not in dumped and "new_panel" not in dumped["panels"] and "pitch" not in dumped["map"]


def test_limits() -> None:
    many = [{"type": "node", "id": f"N{i}"} for i in range(80)]
    assert len(ScreenContext.model_validate({"selection": many}).selection) == 50  # capped, not rejected
    with pytest.raises(ValidationError):
        ScreenContext.model_validate({"active_feeder": "X" * 65})
    with pytest.raises(ValidationError):
        ScreenContext.model_validate({"active_feeder_name": "X" * 121})
    assert parse_context({"active_feeder": "X" * 65}) == ScreenContext()  # the router never fails on it
    assert parse_context("not an object") == ScreenContext()


def test_summary_is_compact_and_ordered() -> None:
    line = ScreenContext.model_validate(FULL).summary()
    assert line.startswith("Screen: {")
    data = json.loads(line.removeprefix("Screen: "))
    assert list(data) == [
        "view", "active_feeder", "active_feeder_name", "selection", "selected", "panels", "map", "sld", "tool",
        "overlay", "last_study_id", "draw_cursor",
    ]  # fmt: skip
    assert data["selection"] == ["breaker:BRK-1"] and data["selected"] == "fuse:FU-3"
    assert data["panels"] == {
        "chat": True,
        "drawer": True,
        "drawer_tab": "hierarchy",
        "findings": 3,
    }  # no false
    assert data["map"] == {"center": [77.21235, 28.61], "zoom": 14.2}  # bbox dropped, rounded
    assert ScreenContext().summary() == ""
    assert ScreenContext(view="geo").summary() == 'Screen: {"view":"geo"}'


def test_summary_is_capped() -> None:
    big = {
        **FULL,
        "selection": [{"type": "section", "id": f"SECTION-{i:04d}-" + "X" * 100} for i in range(50)],
        "selected": {"type": "transformer", "id": "T" * 128},
    }
    ctx = ScreenContext.model_validate(big)
    line = ctx.summary()
    assert len(line) <= SUMMARY_MAX_CHARS
    data = json.loads(line.removeprefix("Screen: "))  # still valid JSON: parts are dropped, not cut
    assert data["active_feeder"] == "RVSD-11KV-000001" and len(data.get("selection", [])) <= 10
    assert data["selection_count"] == 50


def _chat(services: Services, llm: Any, tmp_path: Any) -> ChatService:
    geo = GeoService(services.settings, gazetteer=make_gazetteer(services))
    return ChatService(services, geo, KnowledgeService(services), FileThreadStore(tmp_path / "t.json"), llm)


async def test_the_agent_sees_the_screen(services: Services, tmp_path: Any) -> None:
    llm = ScriptedLLM([LLMResponse(content="The selected breaker is BRK-1.")])
    chat = _chat(services, llm, tmp_path)
    r = await chat.send(None, "what is selected?", {**FULL, "unknown": True})
    assert r["message"]["content"] == "The selected breaker is BRK-1."
    system = llm.calls[0][0]["content"]
    screen = next(line for line in system.splitlines() if line.startswith("Screen: "))
    assert '"selection":["breaker:BRK-1"]' in screen and len(screen) <= SUMMARY_MAX_CHARS
    thread = await chat.threads.get(r["thread_id"])
    # only the active feeder is kept in the thread; the rest of the screen is this turn's alone
    assert thread.entities.get("active_feeder") == "RVSD-11KV-000001"
    assert not any("selection" in json.dumps(v) for v in thread.entities.values())
    second = ScriptedLLM([LLMResponse(content="ok")])
    await _chat(services, second, tmp_path).send(r["thread_id"], "and now?")  # same thread file, no context
    assert "Screen: " not in second.calls[0][0]["content"]
    assert "Working context" in second.calls[0][0]["content"]  # the stored active feeder is still there
