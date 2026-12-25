"""Agent evaluation suite: golden prompts (prompt.md section 1.1) with outcome checks.

Each case runs a full chat turn and checks *outcomes* (what exists in the network afterwards, validation
results, UI actions), not wording. The suite runs against the deterministic planner in CI; with
``GRIDWRIGHT_EVAL_LLM=1`` and OpenRouter keys configured it runs the same cases against the LLM agents.
"""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import pytest

from gridwright.agents.service import ChatService
from gridwright.agents.threads import FileThreadStore
from gridwright.domain.enums import DeviceType, NetworkMode, SwitchState
from gridwright.geo.gazetteer import make_gazetteer
from gridwright.geo.osm import GeoService
from gridwright.knowledge.service import KnowledgeService
from gridwright.llm.gateway import OpenRouterClient
from gridwright.services.container import Services

Check = Callable[[Services, dict[str, Any]], Awaitable[None]]


@dataclass
class Case:
    name: str
    prompts: list[str]
    check: Check


async def _feeder_named(services: Services, name: str) -> Any:
    h = await services.hierarchy.get()
    matches = [f for f in h.feeders if f.name == name.upper()]
    assert matches, f"no feeder named {name}"
    return matches[0]


async def check_hierarchy(services: Services, _: dict[str, Any]) -> None:
    h = await services.hierarchy.get()
    assert h.substation("SV_NEW_GRID") is not None
    station = h.substation("SV_NEW_GRID")
    assert station.location == (77.255, 28.712)  # type: ignore[union-attr]
    assert h.integrity_errors() == []


async def check_geo_feeder(services: Services, reply: dict[str, Any]) -> None:
    feeder = await _feeder_named(services, "ELM GROVE")
    net = await services.networks.get(feeder.code)
    assert feeder.mode is NetworkMode.GEO
    assert len(net.devices_of_type(DeviceType.TRANSFORMER)) == 12
    assert any(d.state is SwitchState.OPEN for d in net.devices), "tie must be normally open"
    assert all(n.lonlat for n in net.nodes)
    report = await services.networks.validate(feeder.code)
    assert report.passed, report.summary()
    assert any(a["type"] == "focus_feeder" for a in reply["message"]["actions"])


async def check_schematic(services: Services, _: dict[str, Any]) -> None:
    feeder = await _feeder_named(services, "SLD ONE")
    net = await services.networks.get(feeder.code)
    assert feeder.mode is NetworkMode.SCHEMATIC
    assert all(n.lonlat is None for n in net.nodes)
    assert services.sld is not None and (await services.sld.get(feeder.code)).diagram.elements
    assert {d.equipment_id for d in net.devices_of_type(DeviceType.TRANSFORMER)} == {"3P_11/0.415KV_630KVA"}


async def check_like(services: Services, _: dict[str, Any]) -> None:
    feeder = await _feeder_named(services, "LIKE FEEDER ONE")
    net = await services.networks.get(feeder.code)
    assert round(sum(ld.kva for ld in net.loads)) == 500


async def check_validate_fix(services: Services, reply: dict[str, Any]) -> None:
    assert "validation" in reply["message"]["content"]
    assert (await services.networks.validate("RVSD-11KV-000001", rule_ids=["GEO-002"])).findings == []


async def check_list(_: Services, reply: dict[str, Any]) -> None:
    content = reply["message"]["content"]
    assert "RVSD-11KV-000001" in content and "HLTP-11KV-000002" not in content


async def check_export(_: Services, reply: dict[str, Any]) -> None:
    assert any(a["type"] == "download" for a in reply["message"]["actions"])


CASES = [
    Case(
        "hierarchy chain with coordinates",
        [
            "Create circle EAST, division HILLTOP EAST, sub-division RIVERSIDE SD and add substation "
            "SV NEW GRID 66/11 kV at 28.712, 77.255"
        ],
        check_hierarchy,
    ),
    Case(
        "geo feeder with tie",
        [
            "Create a new feeder from RIVERSIDE GRID to Elm Grove with 12 single-phase DTs, 2 RMUs and tie it to "
            "HLTP-11KV-000002"
        ],
        check_geo_feeder,
    ),
    Case(
        "connectivity-only feeder",
        [
            "Create a connectivity only feeder from RIVERSIDE GRID with 4 three-phase 500 kVA DTs named SLD ONE"
        ],
        check_schematic,
    ),
    Case(
        "reuse a design with a load target",
        ["make a feeder like RVSD-11KV-000001 for 500 kW from RIVERSIDE GRID named LIKE FEEDER ONE"],
        check_like,
    ),
    Case(
        "validate then fix",
        ["edit nothing", "fix feeder RVSD-11KV-000001", "validate feeder RVSD-11KV-000001"],
        check_validate_fix,
    ),
    Case("filtered listing", ["list feeders of RIVERSIDE GRID with more than 0 DTs"], check_list),
    Case("export", ["export feeder RVSD-11KV-000001"], check_export),
]


def _llm(services: Services) -> Any:
    if os.environ.get("GRIDWRIGHT_EVAL_LLM") == "1" and services.settings.llm_enabled:
        return OpenRouterClient(services.settings)
    return None


@pytest.mark.parametrize("case", CASES, ids=[c.name for c in CASES])
async def test_golden_prompt(case: Case, services: Services) -> None:
    # make the fixture feeder's geometry disagree with its length so "fix" has work to do
    await services.networks.apply(
        "RVSD-11KV-000001", [{"op": "update_device", "type": "cable", "id": "S1", "length_m": 5000}]
    )
    chat = ChatService(
        services,
        GeoService(services.settings, gazetteer=make_gazetteer(services)),
        KnowledgeService(services),
        FileThreadStore(None),
        _llm(services),
    )
    reply: dict[str, Any] = {}
    thread = None
    for prompt in case.prompts:
        reply = await chat.send(thread, prompt)
        thread = reply["thread_id"]
        assert reply["message"] is not None, reply["events"]
    await case.check(services, reply)
