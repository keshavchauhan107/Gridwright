"""Earlier studies against the network as it is now (services/study_history.py): which still hold, and running one
again. The Study service is played by ``FakeStudy``; its own history is tested in gridwright-study/tests/test_history.py."""

from __future__ import annotations

import json
import ssl
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from gridwright.agents.rules_planner import RulePlanner, _study_intent
from gridwright.agents.threads import Thread
from gridwright.agents.tools import ToolContext, execute
from gridwright.config import Settings
from gridwright.design.spec import FeederDesignSpec
from gridwright.geo.osm import GeoService
from gridwright.knowledge.service import KnowledgeService
from gridwright.main import create_app
from gridwright.services.container import Services
from gridwright.services.gridwright_study_client import GridStudyClient
from gridwright.services.study_history import rerun, with_state
from gridwright.store.memory import MemoryStore
from tests.fixtures.study_service import FakeStudy

API = "/api/v1/studies"


@pytest.fixture
def study(monkeypatch: pytest.MonkeyPatch) -> FakeStudy:
    return FakeStudy().install(monkeypatch)


@pytest.fixture
def client(test_settings: Settings, seeded_store: MemoryStore, study: FakeStudy) -> Iterator[TestClient]:
    settings = test_settings.model_copy(update={"study_url": "http://study.test"})
    with TestClient(create_app(settings, seeded_store, seed=False)) as c:
        yield c


@pytest.fixture
def ctx(services: Services, study: FakeStudy) -> ToolContext:
    async def emit(_: dict[str, Any]) -> None: ...

    services.settings.study_url = "http://study.test"
    return ToolContext(services=services, geo=GeoService(services.settings), knowledge=KnowledgeService(services),
                       thread=Thread(), emit=emit)  # fmt: skip


def add_node(code: str) -> list[dict[str, Any]]:
    return [{"op": "add_node", "node": {"id": f"{code}-NEW", "lonlat": [77.2, 28.7]}}]


def test_certificates_are_read_once_and_only_for_https(test_settings: Settings) -> None:
    """Reading them takes about a second on Windows, and opening a study makes three calls."""

    def client(url: str) -> GridStudyClient:
        return GridStudyClient(test_settings.model_copy(update={"study_url": url}))

    assert client("http://localhost:8095").verify is False
    secure = client("https://study.test").verify
    assert isinstance(secure, ssl.SSLContext) and secure.verify_mode is ssl.CERT_REQUIRED
    assert client("https://study.test").verify is secure


async def state_of(services: Services, client: GridStudyClient, result: dict[str, Any]) -> str:
    return (await with_state(services, client, result))["network_state"]


async def feeder_of(services: Services) -> str:
    return (await services.hierarchy.get()).feeders[0].code


async def test_an_edit_makes_a_result_an_earlier_one_and_its_undo_makes_it_current_again(
    ctx: ToolContext, study: FakeStudy
) -> None:
    code = await feeder_of(ctx.services)
    client = GridStudyClient(ctx.services.settings)
    result = await client.submit(
        await client.payload(ctx.services, code) | {"study_type": "powerflow"}, False
    )
    assert await state_of(ctx.services, client, result) == "current"
    await ctx.services.networks.apply(code, add_node(code))
    assert await state_of(ctx.services, client, result) == "changed"
    await ctx.services.networks.undo(code)
    assert await state_of(ctx.services, client, result) == "current"

    assert await state_of(ctx.services, client, result | {"feeder": "GONE"}) == "changed"
    assert await state_of(ctx.services, client, result | {"input_revision": None}) == "unknown"
    study.has_revision = False  # a service before 0.2
    assert await state_of(ctx.services, client, result) == "unknown"


def test_history_and_rerun_over_http(client: TestClient, study: FakeStudy) -> None:
    services: Services = client.app.state.services  # type: ignore[attr-defined]
    code = client.portal.call(feeder_of, services)  # type: ignore[union-attr]
    body = client.portal.call(GridStudyClient.payload, services, code)  # type: ignore[union-attr]
    old = study.solve(
        body | {"study_type": "powerflow", "options": {"x": 1}, "profiles": {"load": [1.0] * 24}}
    )
    before = json.dumps(old, sort_keys=True)
    assert client.get(f"{API}/st_1").json() == old | {"network_state": "current"}

    r = client.post(f"/api/v1/feeders/{code}/commands", json={"commands": add_node(code), "summary": "node"})
    assert r.status_code == 200, r.text
    assert client.get(f"{API}/st_1").json()["network_state"] == "changed"
    new = client.post(f"{API}/st_1/rerun").json()
    assert (new["study_id"], new["rerun_of"], new["network_state"]) == ("st_2", "st_1", "current")
    sent = study.requests["st_2"]
    assert sent["options"] == {"x": 1} and sent["profiles"] is None  # the feeder has no load curves today
    assert any(n["id"] == f"{code}-NEW" for n in sent["network"]["nodes"])

    assert json.dumps(study.results["st_1"], sort_keys=True) == before
    runs = client.get(API, params={"feeder": code}).json()
    assert [(r["study_id"], r["network_state"]) for r in runs] == [("st_2", "current"), ("st_1", "changed")]
    assert client.get(API, params={"feeder": "NOPE"}).json() == []
    assert client.post(f"{API}/st_9/rerun").status_code == 404


async def test_a_study_of_a_substation_is_compared_and_repeated_as_one(
    ctx: ToolContext, study: FakeStudy
) -> None:
    h = await ctx.services.hierarchy.get()
    sub = h.feeders[0].substation_code
    for name in ("North", "South"):
        await ctx.services.networks.create_feeder(
            FeederDesignSpec(substation_code=sub, name=name, dt_count=2, rmu_count=0)
        )
    client = GridStudyClient(ctx.services.settings)
    body = await client.payload_substation(ctx.services, sub)
    result = await client.submit(body | {"study_type": "powerflow"}, False)
    assert await state_of(ctx.services, client, result) == "current"
    other = result["feeders"][1]
    await ctx.services.networks.apply(other, add_node(other))
    assert await state_of(ctx.services, client, result) == "changed"
    again = await rerun(ctx.services, client, result["study_id"])
    assert again["feeders"] == result["feeders"]
    # the map opens one of its feeders, the one on screen if it can: there is no feeder named as the substation
    for active, shown in ((None, result["feeders"][0]), (other, other), ("ELSEWHERE", result["feeders"][0])):
        ctx.thread.entities["active_feeder"] = active
        await execute(ctx, "show_study_overlay", {"study_id": again["study_id"], "overlay": "voltage"})
        assert ctx.actions[-1]["feeder"] == shown
    assert await state_of(ctx.services, client, again) == "current"


async def test_the_assistant_says_when_a_result_is_an_earlier_one_and_runs_it_again(
    ctx: ToolContext, study: FakeStudy
) -> None:
    code = await feeder_of(ctx.services)
    first = await execute(ctx, "run_study", {"study_type": "powerflow", "feeder": code})
    assert first["network_state"] == "current" and "note" not in first
    assert "Run again" not in (ctx.ui.program() or "")
    await ctx.services.networks.apply(code, add_node(code))

    sid = first["study_id"]
    r = await execute(ctx, "get_study", {"study_id": sid})
    assert r["network_state"] == "changed" and "rerun_study" in r["note"]
    assert f"Run study {sid} again" in (ctx.ui.program() or "")
    shown = await RulePlanner().reply(ctx, f"Show the voltage overlay of study {sid}")
    assert "changed after it ran" in shown.text
    r = await execute(ctx, "compare_studies", {"study_ids": [sid, sid]})
    assert [d["network_state"] for d in r["studies"]] == ["changed", "changed"]

    await RulePlanner().reply(ctx, f"Run study {sid} again")  # the card's button
    assert study.results["st_2"]["rerun_of"] == sid
    shows = [a for a in ctx.actions if a["type"] == "show_overlay"]
    assert shows[-1]["study_id"] == "st_2"


@pytest.mark.parametrize(
    "text", ["Run study st_2026_ab again", "rerun st_2026_ab", "Repeat study st_2026_ab"]
)
def test_rerun_intent(text: str) -> None:
    assert _study_intent(text, text.lower()) == ("rerun_study", {"study_id": "st_2026_ab"})
