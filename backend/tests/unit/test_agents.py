from __future__ import annotations

import json
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from gridwright.agents.rules_planner import _suggestions, parse_feeder_brief, parse_hierarchy
from gridwright.agents.service import ChatService
from gridwright.agents.threads import FileThreadStore
from gridwright.config import Settings
from gridwright.core.errors import DependencyUnavailableError
from gridwright.geo.gazetteer import make_gazetteer
from gridwright.geo.osm import GeoService
from gridwright.knowledge.service import KnowledgeService
from gridwright.llm.gateway import LLMResponse, ScriptedLLM, tool_call
from gridwright.main import create_app
from gridwright.mcp_server import build_mcp_server
from gridwright.services.container import Services
from gridwright.store.memory import MemoryStore


def chat_service(services: Services, llm: Any = None, tmp_path: Any = None) -> ChatService:
    geo = GeoService(services.settings, gazetteer=make_gazetteer(services))
    return ChatService(
        services,
        geo,
        KnowledgeService(services),
        FileThreadStore(tmp_path / "t.json" if tmp_path else None),
        llm,
    )


class TestParsing:
    def test_feeder_brief(self) -> None:
        b = parse_feeder_brief(
            "Create a new 11 kV feeder from RIVERSIDE GRID to Elm Grove, underground, 3 RMUs, "
            "40 single-phase 25 kVA DTs, 2.5 MW load and tie it to feeder E-2 ELM GROVE"
        )
        assert b["substation"] == "RIVERSIDE GRID"
        assert b["destination_query"] == "Elm Grove"
        assert b["rmu_count"] == 3 and b["dt_count"] == 40 and b["dt_kva"] == 25
        assert b["target_load_kva"] == 2500
        assert b["tie_to_feeder"] == "E-2 ELM GROVE"
        assert b["dt_strategy"] == "hvds_1p"
        assert "mode" not in b

    def test_schematic_three_phase_named(self) -> None:
        b = parse_feeder_brief(
            "create a connectivity only feeder from HILLTOP GRID with 6 three-phase "
            "400 kVA DTs named TEST 3P, 4 km long"
        )
        assert b["mode"] == "schematic" and b["dt_strategy"] == "three_phase"
        b2 = parse_feeder_brief("feeder from X with 6 three-phase 400 kVA DTs")
        assert b2["dt_strategy"] == "three_phase" and b2["dt_kva"] == 400
        assert parse_feeder_brief("feeder from X with 4 630 kVA DTs")["dt_strategy"] == "three_phase"
        assert b["name"] == "TEST 3P" and b["dt_count"] == 6 and b["trunk_length_m"] == 4000

    def test_like(self) -> None:
        b = parse_feeder_brief("make a feeder like RVSD-11KV-013272 but for 2 MW from RIVERSIDE GRID")
        assert b["like_feeder"] == "RVSD-11KV-013272"
        assert b["target_load_kva"] == 2000

    def test_hierarchy_chain(self) -> None:
        items = parse_hierarchy(
            "Create region EAST, sub-region RIVERSIDE and add "
            "substation SV NEW GRID 66/11 kV at 28.712, 77.255"
        )
        assert [i["level"] for i in items] == ["region", "sub_region", "substation"]
        assert items[1]["parent_name"] == "EAST" and items[2]["parent_name"] == "RIVERSIDE"
        assert items[2]["lat"] == 28.712 and items[2]["lon"] == 77.255

    def test_old_level_names_still_work(self) -> None:
        items = parse_hierarchy("Create circle EAST, division HILLTOP and substation NEW GRID")
        assert [i["level"] for i in items] == ["region", "sub_region", "substation"]

    def test_explicit_parent(self) -> None:
        items = parse_hierarchy("create division NORTH under circle EAST")
        assert items == [{"level": "sub_region", "name": "NORTH", "parent_name": "EAST"}]


class TestRuleChat:
    async def test_conversation(self, services: Services, tmp_path: Any) -> None:
        chat = chat_service(services, tmp_path=tmp_path)
        r = await chat.send(None, "create a network")
        assert "Where should the new feeder go" in r["message"]["content"] and r["message"]["suggestions"]
        tid = r["thread_id"]
        r = await chat.send(
            tid,
            "Create region EAST, sub-region EASTGATE NORTH and substation GTB GRID at 28.6862, 77.3070",
        )
        assert "GTB_GRID" in r["message"]["content"]
        r = await chat.send(
            tid,
            "create a connectivity only feeder from GTB GRID with 9 single-phase DTs and 2 RMUs "
            "named GTB ONE",
        )
        content = r["message"]["content"]
        assert "Created draft feeder" in content and "passed" in content, content
        assert any(a["type"] == "focus_feeder" for a in r["message"]["actions"])
        r = await chat.send(tid, "validate it")
        assert "passes validation" in r["message"]["content"]
        r = await chat.send(tid, "run load flow")
        assert "converged" in r["message"]["content"]
        types = [e["type"] for e in r["events"]]
        assert types[0] == "thread" and "tool" in types and types[-1] == "done"
        r = await chat.send(tid, "delete feeder GTB ONE")
        approval = next(e for e in r["events"] if e["type"] == "approval")
        decided = await chat.decide(tid, approval["action"]["id"], True)
        assert decided["message"]["content"].startswith("Done")
        h = await services.hierarchy.get()
        assert not any(f.name == "GTB ONE" for f in h.feeders)
        thread = await chat.threads.get(tid)
        assert thread.title == "create a network" and len(thread.messages) == 13

    async def test_geo_feeder_with_unknown_place_still_builds(
        self, services: Services, tmp_path: Any
    ) -> None:
        chat = chat_service(services, tmp_path=tmp_path)
        r = await chat.send(None, "create a feeder from RIVERSIDE GRID to Atlantis with 6 DTs")
        content = r["message"]["content"]
        assert "Created draft feeder" in content and "Could not locate" in content

    async def test_questions_and_lists(self, services: Services, tmp_path: Any) -> None:
        chat = chat_service(services, tmp_path=tmp_path)
        r = await chat.send(None, "list feeders of RIVERSIDE GRID")
        assert "RVSD-11KV-000001" in r["message"]["content"]
        r = await chat.send(None, "what does rule PROT-003 check about fuse sizing")
        assert "PROT-003" in r["message"]["content"]
        r = await chat.send(None, "hello")
        assert r["message"]["suggestions"]


class TestLLMChat:
    async def test_suggestions_name_the_loaded_network(self, services: Services) -> None:
        ctx: Any = SimpleNamespace(services=services)
        h = await services.hierarchy.get()
        offered = await _suggestions(ctx)
        assert any(s.name in offered[0] for s in h.substations)
        assert offered[-1].removeprefix("Validate feeder ") in {f.code for f in h.feeders}

    async def test_supervisor_delegates_to_designer(self, services: Services, tmp_path: Any) -> None:
        llm = ScriptedLLM(
            [
                tool_call("write_todos", todos=[{"task": "Create the feeder", "status": "in_progress"}]),
                tool_call(
                    "delegate",
                    agent="designer",
                    task="Create a schematic feeder from RVSD named LLM ONE, 6 DTs",
                ),
                tool_call(
                    "create_feeder",
                    substation="RVSD",
                    name="LLM ONE",
                    mode="schematic",
                    dt_count=6,
                    rmu_count=1,
                ),
                LLMResponse(content="Created LLM ONE."),
                LLMResponse(content="Your schematic feeder LLM ONE is ready and passes validation."),
            ]
        )
        chat = chat_service(services, llm, tmp_path)
        r = await chat.send(None, "Create a connectivity-only feeder LLM ONE from RIVERSIDE GRID with 6 DTs")
        assert r["message"]["content"].startswith("Your schematic feeder")
        events = r["events"]
        assert any(e["type"] == "plan" for e in events)
        tools = [e.get("tool") for e in events if e["type"] == "tool" and e.get("status") == "done"]
        assert tools == ["write_todos", "create_feeder", "delegate"]
        # the stored answer nests the specialist's steps under its delegation step (shown nested in the chat)
        stored = r["message"]["steps"]
        assert [s["tool"] for s in stored] == ["write_todos", "delegate"]
        assert [s["tool"] for s in stored[1]["steps"]] == ["create_feeder"]
        assert stored[1]["steps"][0]["agent"] == "designer"
        assert not any("_steps" in e for e in events)  # internal: never sent as an event
        assert any(f.name == "LLM ONE" for f in (await services.hierarchy.get()).feeders)
        # the designer saw only its own tools; the supervisor prompt carries the plan instructions
        designer_call = llm.calls[2]
        assert "feeder design specialist" in designer_call[0]["content"]

    async def test_specialist_cannot_use_foreign_tools(self, services: Services, tmp_path: Any) -> None:
        llm = ScriptedLLM(
            [
                tool_call("delegate", agent="analyst", task="delete it"),
                tool_call("delete_feeder", feeder="RVSD-11KV-000001"),
                LLMResponse(content="I cannot delete."),
                LLMResponse(content="Nothing deleted."),
            ]
        )
        r = await chat_service(services, llm, tmp_path).send(None, "delete stuff")
        errors = [e for e in r["events"] if e["type"] == "tool" and e.get("status") == "error"]
        assert errors and "not available" in errors[0]["summary"]

    async def test_falls_back_to_rules_when_llm_unavailable(self, services: Services, tmp_path: Any) -> None:
        class Down:
            async def chat(self, *a: Any, **k: Any) -> LLMResponse:
                raise DependencyUnavailableError("all keys exhausted")

        r = await chat_service(services, Down(), tmp_path).send(None, "list feeders of RIVERSIDE GRID")
        assert r["message"]["agent"] == "planner"
        assert any(e["type"] == "status" and "unavailable" in e["text"] for e in r["events"])

    async def test_chosen_builtin_planner_answers_without_the_llm(
        self, services: Services, tmp_path: Any
    ) -> None:
        from gridwright.agents.service import BUILTIN_PLANNER

        llm = ScriptedLLM([LLMResponse(content="from the model")])
        r = await chat_service(services, llm, tmp_path).send(
            None, "list feeders of RIVERSIDE GRID", None, None, BUILTIN_PLANNER
        )
        message = r["message"]
        assert message["agent"] == "planner" and message["model"] == "planner"
        assert message["fallback"] is None  # chosen, not a failure: no warning in the UI
        assert "RVSD-11KV-000001" in message["content"]
        assert llm.calls == []  # no AI model was asked

    async def test_summary_keeps_context_small(self, services: Services, tmp_path: Any) -> None:
        chat = chat_service(services, tmp_path=tmp_path)
        tid = None
        for i in range(10):
            tid = (await chat.send(tid, f"hello {i}"))["thread_id"]
        thread = await chat.threads.get(tid)
        assert thread.summary and thread.summarised_until > 0
        assert len(chat._history(thread)) <= 12


@pytest.fixture
def api(test_settings: Settings, seeded_store: MemoryStore) -> Iterator[TestClient]:
    with TestClient(create_app(test_settings, seeded_store, seed=False)) as c:
        yield c


def test_chat_api_streams_sse(api: TestClient) -> None:
    with api.stream(
        "POST", "/api/v1/chat/threads/new/messages", json={"content": "list feeders of RIVERSIDE GRID"}
    ) as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        body = "".join(r.iter_text())
    events = [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]
    assert events[0]["type"] == "thread" and events[-1]["type"] == "done"
    message = next(e for e in events if e["type"] == "message")["message"]
    thread_id = events[-1]["thread_id"]
    assert api.get(f"/api/v1/chat/threads/{thread_id}").json()["messages"][-1]["id"] == message["id"]
    assert api.get("/api/v1/chat/threads").json()[0]["id"] == thread_id
    plain = api.post(
        f"/api/v1/chat/threads/{thread_id}/messages",
        params={"stream": False},
        json={"content": "validate RVSD-11KV-000001"},
    ).json()
    assert "validation" in plain["message"]["content"]
    assert api.get("/api/v1/chat/status").json()["mode"] == "rule-based"
    # the built-in planner can always be picked in the composer, even without any AI model
    assert api.get("/api/v1/chat/models").json()["models"][-1]["id"] == "builtin::planner"
    assert (
        api.post(f"/api/v1/chat/threads/{thread_id}/actions/nope", json={"approve": True}).status_code == 404
    )
    assert api.delete(f"/api/v1/chat/threads/{thread_id}").status_code == 200


def test_geo_and_knowledge_api(api: TestClient) -> None:
    assert api.get("/api/v1/geo/search", params={"q": "RIVERSIDE GRID"}).json()[0]["ref"] == "RVSD"
    route = api.post("/api/v1/geo/route", json={"points": [[77.0, 28.0], [77.01, 28.0]]}).json()
    assert route["source"] == "straight"
    assert (
        api.get("/api/v1/geo/roads", params={"west": 0, "south": 0, "east": 1, "north": 1}).status_code == 422
    )
    hits = api.get("/api/v1/knowledge/search", params={"q": "fuse sizing transformer", "kind": "rule"}).json()
    assert hits and all(h["kind"] == "rule" for h in hits)
    assert api.post("/api/v1/knowledge/rebuild").json()["chunks"] > 20
    assert api.get("/api/v1/knowledge/graph/substation:RVSD").json()["neighbours"]


class TestKnowledge:
    async def test_search_memory_and_archetype(self, services: Services) -> None:
        k = KnowledgeService(services)
        await k.build()
        rules = await k.search("transformer fuse rating full load current", kinds={"rule"})
        assert "rule:PROT-003" in [h.id for h in rules[:3]]
        mixed = await k.search("feeder one riverside")
        assert any(h.kind == "feeder" for h in mixed)
        await k.remember("The planner prefers overhead construction in villages")
        assert (await k.recall("overhead villages"))[0].text.startswith("The planner prefers")
        await k.build()
        assert k.memories()  # memories survive a rebuild
        spec = await k.spec_like("RVSD-11KV-000001", substation_code="RVSD", name="LIKE ONE")
        persisted = KnowledgeService(
            services, memory_path=services.settings.workspace_file.with_name("m.json")
        )
        await persisted.remember("Use 400 kVA DTs for commercial areas")
        reloaded = KnowledgeService(
            services, memory_path=services.settings.workspace_file.with_name("m.json")
        )
        await reloaded.ensure_built()  # memories load with the knowledge base
        assert [m.text for m in reloaded.memories()] == ["Use 400 kVA DTs for commercial areas"]
        assert spec.dt_strategy.value == "hvds_1p" and spec.dt_count == 1


async def test_first_search_waits_for_the_warm_up_build(services: Services) -> None:
    """A chat that arrives during the start-up build must not build the corpus a second time."""
    import asyncio

    k = KnowledgeService(services)
    calls = 0
    real_load = k.repository.load_vectors

    async def counting_load() -> Any:
        nonlocal calls
        calls += 1
        return await real_load()

    k.repository.load_vectors = counting_load  # type: ignore[method-assign]
    warm_up = asyncio.create_task(k.build())
    await asyncio.sleep(0)  # the warm-up holds the lock
    await k.search("fuse sizing")
    await warm_up
    assert calls == 1


async def test_mcp_server(services: Services) -> None:
    server = build_mcp_server(services)
    names = {t.name for t in await server.list_tools()}
    assert {"create_feeder", "validate_feeder", "hierarchy_search"} <= names
    assert "delete_feeder" not in names
    result = await server.call_tool("hierarchy_search", {"query": "hilltop grid"})
    assert "HLTP" in str(result)


class TestOptionalParents:
    def test_substation_at_place_is_a_location(self) -> None:
        items = parse_hierarchy("create a new substation at linden fairview")
        assert items == [{"level": "substation", "name": None, "location_query": "linden fairview"}]
        assert (
            parse_feeder_brief("create a feeder at Linden Fairview with 6 DTs")["start_query"]
            == "Linden Fairview"
        )

    async def test_service_creates_unassigned_chain(self, services: Services) -> None:
        from gridwright.domain.enums import HierarchyLevel

        station = await services.hierarchy.create(HierarchyLevel.SUBSTATION, {"name": "Lonely Grid"})
        assert station.sub_region_code == "UNASSIGNED"  # type: ignore[union-attr]
        feeder = await services.hierarchy.create(
            HierarchyLevel.FEEDER, {"code": "FDR-11KV-000001", "name": "x"}
        )
        assert feeder.substation_code == "UNASSIGNED"  # type: ignore[union-attr]
        h = await services.hierarchy.get()
        assert h.integrity_errors() == []
        assert h.substation("UNASSIGNED") is not None and h.feeder("FDR-11KV-000001") is not None

    async def test_chat_without_parents_then_assign(self, services: Services, tmp_path: Any) -> None:
        chat = chat_service(services, tmp_path=tmp_path)
        r = await chat.send(None, "create a new substation at linden fairview")
        content = r["message"]["content"]
        assert (
            "Created substation **LINDEN_FAIRVIEW_SS**" in content and "Not yet under a sub-region" in content
        ), content
        tid = r["thread_id"]
        r = await chat.send(tid, "assign substation LINDEN FAIRVIEW SS to sub-region HILLTOP")
        assert "Moved substation **LINDEN_FAIRVIEW_SS**" in r["message"]["content"], r["message"]["content"]
        r = await chat.send(tid, "create a connectivity only feeder named FLOATING ONE with 6 DTs")
        content = r["message"]["content"]
        assert "Created draft feeder **FDR-11KV-" in content, content
        h = await services.hierarchy.get()
        floating = next(f for f in h.feeders if f.name == "FLOATING ONE")
        assert floating.substation_code == "UNASSIGNED"
        r = await chat.send(tid, f"move feeder {floating.code} to substation RIVERSIDE GRID")
        assert "under **RVSD**" in r["message"]["content"], r["message"]["content"]

    async def test_geo_feeder_from_coordinates_without_substation(self, services: Services) -> None:
        from gridwright.agents.threads import Thread
        from gridwright.agents.tools import ToolContext, execute

        async def emit(_: dict[str, Any]) -> None:
            return None

        ctx = ToolContext(
            services=services,
            geo=GeoService(services.settings),
            knowledge=KnowledgeService(services),
            thread=Thread(),
            emit=emit,
        )
        r = await execute(
            ctx, "create_feeder", {"name": "Linden", "start_lon": 77.38, "start_lat": 28.57, "dt_count": 6}
        )
        assert "error" not in r, r
        assert r["feeder"].startswith("FDR-11KV-") and r["validation"]["passed"]
        net = await services.networks.get(r["feeder"])
        head = next(n for n in net.nodes if n.id == net.head_node_id)
        assert head.lonlat == (77.38, 28.57)
        assert any("UNASSIGNED" in n for n in r["warnings"])
        missing = await execute(ctx, "create_feeder", {"name": "Nowhere", "dt_count": 3})
        assert "needs a start" in missing["error"]


async def test_creating_an_existing_substation_reuses_it(services: Services, tmp_path: Any) -> None:
    chat = chat_service(services, tmp_path=tmp_path)
    first = await chat.send(None, "create a new substation at linden fairview")
    assert "Created substation **LINDEN_FAIRVIEW_SS**" in first["message"]["content"]
    again = await chat.send(first["thread_id"], "create a new substation at linden fairview")
    assert again["message"] is not None, again["events"]
    content = again["message"]["content"]
    assert "**LINDEN_FAIRVIEW_SS** (LINDEN FAIRVIEW SS) already exists" in content, content
    assert not any(e["type"] == "error" for e in again["events"])
    assert "Create a feeder from LINDEN FAIRVIEW SS with 20 DTs" in again["message"]["suggestions"]
    assert again["message"]["suggestions"][0].startswith("Set the location of substation LINDEN FAIRVIEW SS")
    steps = again["message"]["steps"]
    assert steps and steps[0]["status"] == "done"
    h = await services.hierarchy.get()
    assert sum(1 for s in h.substations if s.code == "LINDEN_FAIRVIEW_SS") == 1
    # an existing substation without a location gets the one supplied now
    r = await chat.send(None, "create substation LINDEN FAIRVIEW SS at 28.6036, 77.3755")
    assert "location you gave was added" in r["message"]["content"], r["message"]["content"]
    assert (await services.hierarchy.get()).substation("LINDEN_FAIRVIEW_SS").location == (77.3755, 28.6036)  # type: ignore[union-attr]


class TestMoveRequests:
    async def test_screenshot_message_asks_instead_of_creating(
        self, services: Services, tmp_path: Any
    ) -> None:
        chat = chat_service(services, tmp_path=tmp_path)
        before = len((await services.hierarchy.get()).feeders)
        r = await chat.send(None, "RVSD-11KV-000001 NEW FEEDER move to this feeder")
        content = r["message"]["content"]
        assert content.startswith("Which substation should feeder RVSD-11KV-000001 move to?"), content
        assert len((await services.hierarchy.get()).feeders) == before
        assert r["message"]["suggestions"][0].startswith("Move feeder RVSD-11KV-000001 to substation")

    async def test_loose_move_phrasing_resolves(self, services: Services, tmp_path: Any) -> None:
        chat = chat_service(services, tmp_path=tmp_path)
        r = await chat.send(None, "RVSD-11KV-000001 move to HILLTOP GRID")
        assert "under substation **HLTP**" in r["message"]["content"], r["message"]["content"]
        assert (await services.hierarchy.get()).feeder("RVSD-11KV-000001").substation_code == "HLTP"  # type: ignore[union-attr]

    def test_pronouns_are_not_places(self) -> None:
        brief = parse_feeder_brief("create a feeder from RIVERSIDE GRID to this feeder with 4 DTs")
        assert "destination_query" not in brief
        assert "start_query" not in parse_feeder_brief("create a feeder in this area with 4 DTs")


async def test_far_away_places_are_rejected(services: Services) -> None:
    import httpx

    from gridwright.agents.threads import Thread
    from gridwright.agents.tools import ToolContext, find_places

    def handler(request: httpx.Request) -> httpx.Response:
        if "nominatim" in str(request.url):
            return httpx.Response(
                200,
                json=[
                    {
                        "display_name": "Somewhere, Tamil Nadu",
                        "lon": "79.55",
                        "lat": "10.75",
                        "type": "village",
                    }
                ],
            )
        return httpx.Response(200, json={"features": []})

    async def emit(_: dict[str, Any]) -> None:
        return None

    geo = GeoService(
        services.settings.model_copy(update={"geo_offline": False}), transport=httpx.MockTransport(handler)
    )
    ctx = ToolContext(
        services=services, geo=geo, knowledge=KnowledgeService(services), thread=Thread(), emit=emit
    )
    assert await find_places(ctx, "some vague words") == []
    near = await find_places(ctx, "some vague words", near=(79.5, 10.7))
    assert near and near[0].name == "Somewhere, Tamil Nadu"


async def test_hierarchy_overview_is_not_a_feeder_summary(services: Services, tmp_path: Any) -> None:
    chat = chat_service(services, tmp_path=tmp_path)
    out = await chat.send(None, "Show the hierarchy overview")
    assert [s["tool"] for s in out["message"]["steps"]] == ["hierarchy_overview"]
    assert "substation(s)" in out["message"]["content"]
    assert out["message"]["model"] == "planner"
    assert out["message"]["duration_ms"] is not None


async def test_substation_without_location_asks_the_map_to_place_it(
    services: Services, tmp_path: Any
) -> None:
    chat = chat_service(services, tmp_path=tmp_path)
    out = await chat.send(None, "create a substation at nowhere-in-particular")
    actions = out["message"]["actions"]
    assert {
        "type": "place_substation",
        "code": "NOWHERE-IN-PARTICULAR_SS",
        "name": "NOWHERE-IN-PARTICULAR SS",
    } in actions or any(a["type"] == "place_substation" for a in actions)
    content = out["message"]["content"]
    assert "\n   - " in content  # notes nested under the item, no empty bullets
    assert "<code>" not in content
