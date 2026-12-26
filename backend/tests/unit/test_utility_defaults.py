"""What the platform assumes follows the imported utility (here 13.8 kV, overhead), not fixed values."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from gridwright.agents.genui import UiBuilder
from gridwright.agents.threads import Thread
from gridwright.agents.tools import TOOLS, ToolContext
from gridwright.config import Settings
from gridwright.design.spec import Construction
from gridwright.domain.enums import EquipmentType, HierarchyLevel
from gridwright.formats.nahb import NahbDocument
from gridwright.geo.osm import GeoService
from gridwright.knowledge.profile import build_design_profile
from gridwright.knowledge.service import KnowledgeService
from gridwright.main import create_app
from gridwright.services.container import Services, build_services
from gridwright.sketch.corrections import AutoComplete, apply_corrections
from gridwright.sketch.equipment import enrich
from gridwright.store.memory import MemoryStore
from tests.fixtures.utility import utility_network

FEEDER = "RVS-13.8KV-000001"


@pytest.fixture
def store() -> MemoryStore:
    return MemoryStore(document=utility_network()[0])


@pytest.fixture
def utility(test_settings: Settings, store: MemoryStore) -> Services:
    services = build_services(test_settings, store)
    services.apply_profile(build_design_profile(store._networks.values(), store._library, source="test"))
    return services


async def test_new_elements_get_the_utilitys_voltage(utility: Services) -> None:
    h = utility.hierarchy
    station = await h.create(HierarchyLevel.SUBSTATION, {"name": "Elm Grove"})
    assert station.voltage_secondary_kv == 13.8 and station.sub_region_code == "UNASSIGNED"
    other = await h.create(HierarchyLevel.SUBSTATION, {"name": "Oak Hill", "voltage_secondary_kv": 34.5})
    assert other.voltage_secondary_kv == 34.5
    # A feeder leaves at the voltage of its substation.
    feeder = await h.create(HierarchyLevel.FEEDER, {"name": "Oak one", "substation_code": other.code})
    assert feeder.voltage_kv == 34.5
    orphan = await h.create(HierarchyLevel.FEEDER, {"name": "Somewhere"})
    assert orphan.substation_code == "UNASSIGNED" and orphan.voltage_kv == 13.8


async def _quiet(_: dict[str, Any]) -> None:
    return None


async def test_the_assistant_creates_substations_at_the_utilitys_voltage(utility: Services) -> None:
    ctx = ToolContext(
        services=utility,
        geo=GeoService(utility.settings),
        knowledge=KnowledgeService(utility),
        thread=Thread(),
        emit=_quiet,
    )
    tool = TOOLS["create_hierarchy_element"]
    await tool.handler(ctx, tool.args.model_validate({"level": "substation", "name": "Elm Grove"}))
    station = await utility.hierarchy.find(HierarchyLevel.SUBSTATION, "ELM_GROVE")
    assert getattr(station, "voltage_secondary_kv", None) == 13.8


async def test_the_network_centre_is_the_mean_of_the_substations(
    utility: Services, services: Services
) -> None:
    points = [s.location for s in (await utility.hierarchy.get()).substations if s.location]
    centre = await utility.hierarchy.centre()
    assert centre is not None and points
    assert centre[0] == pytest.approx(sum(p[0] for p in points) / len(points))
    assert centre[1] == pytest.approx(sum(p[1] for p in points) / len(points))
    empty = build_services(services.settings, MemoryStore(document=NahbDocument()))
    assert await empty.hierarchy.centre() is None


@pytest.mark.parametrize(("setting", "sent"), [("", None), ("br", "br"), ("BR, py", "br,py")])
async def test_place_search_countries_are_a_setting(
    test_settings: Settings, setting: str, sent: str | None
) -> None:
    asked: list[httpx.QueryParams] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.params)
        return httpx.Response(200, json=[{"display_name": "Elm Grove", "lon": "-48.1", "lat": "-15.8"}])

    settings = test_settings.model_copy(update={"geo_offline": False, "geocode_countries": setting})
    geo = GeoService(settings, transport=httpx.MockTransport(answer))
    places = await geo.geocode("Elm Grove", near=(-48.1, -15.8))
    await geo.close()
    assert places[0].lonlat == (-48.1, -15.8)
    assert asked[0].get("countrycodes") == sent


async def test_a_design_like_an_overhead_feeder_is_overhead(utility: Services) -> None:
    spec = await KnowledgeService(utility).spec_like(FEEDER, substation_code="RVS", name="LIKE ONE")
    assert spec.construction is Construction.OVERHEAD
    library = await utility.store.library()
    trunk = library.get(EquipmentType.OVERHEAD_LINE, spec.trunk_equipment or "")
    assert trunk is not None and trunk.phases == 3


async def test_a_sheet_without_a_voltage_gets_the_utilitys(utility: Services) -> None:
    from tests.unit.test_sketch import CATALOGUE, _ir

    library = await utility.store.library()

    def sheet() -> Any:
        ir = _ir()
        ir.meta.voltage_kv = None
        for eq in ir.equipment:
            eq.attributes.pop("kv", None)
        return ir

    sources = [eq.id for eq in sheet().equipment if CATALOGUE.get(eq.symbol).platform == "source"]
    assert sources
    ir = enrich(sheet(), library, CATALOGUE, nominal_kv=13.8).equipment_by_id()
    for ident in sources:
        assert ir[ident].attributes["kv"].value == 13.8
        assert ir[ident].attributes["kv"].reason == "nominal 13.8 kV feeder"
    completed, _ = apply_corrections(sheet(), [AutoComplete()], CATALOGUE, 13.8)
    for ident in sources:
        assumed = completed.equipment_by_id()[ident].attributes["kv"]
        assert (assumed.value, assumed.reason) == (13.8, "assumed 13.8 kV (auto-complete)")


def test_the_screen_learns_the_feeder_voltage(
    test_settings: Settings, store: MemoryStore, tmp_path: Path
) -> None:
    with TestClient(create_app(test_settings, store, seed=False)) as client:
        before = client.get("/api/v1/meta").json()["nominal_kv"]
        services: Services = client.app.state.services  # type: ignore[attr-defined]
        services.apply_profile(build_design_profile(store._networks.values(), store._library, source="test"))
        after = client.get("/api/v1/meta").json()["nominal_kv"]
    assert (before, after) == (11.0, 13.8)


def test_the_result_card_shows_the_substation_transformer() -> None:
    def card(loading: float) -> str:
        ui = UiBuilder()
        ui.from_tool(
            "study_result",
            {
                "study_id": "s1",
                "status": "done",
                "feeder": "RVS",
                "study_types": ["power_flow"],
                "limits": {"transformer_loading_max_pct": 90},
                "summary": {
                    "min_voltage_pu": 0.97,
                    "substation_transformer_loading_pct": loading,
                    "losses_kw": 5,
                },
                "violations": [],
            },
        )
        return ui.program() or ""

    assert '{label: "Substation transformer", value: 80, unit: "%", tone: "ok"}' in card(80.2)
    assert '{label: "Substation transformer", value: 96, unit: "%", tone: "bad"}' in card(96.3)
