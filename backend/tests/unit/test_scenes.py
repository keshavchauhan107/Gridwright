"""The 3D view's API: what is sent to the 3D service, and what is passed on from it.

The service itself is tested in gridwright-3d/tests; here its HTTP answers are canned.
"""

from __future__ import annotations

import gzip
import json
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from gridwright.agents import command_info
from gridwright.agents.rules_planner import RulePlanner
from gridwright.agents.threads import Thread
from gridwright.agents.tools import ToolContext, execute
from gridwright.config import Settings
from gridwright.domain.enums import EquipmentType
from gridwright.domain.grid import (
    GridModel,
    HvLine,
    HvSegment,
    LvLoad,
    LvSegment,
    PowerTransformer,
    Structure,
)
from gridwright.geo.osm import GeoService
from gridwright.knowledge.service import KnowledgeService
from gridwright.main import create_app
from gridwright.services.container import Services
from gridwright.services.gridwright_3d_client import SceneClient
from gridwright.store.memory import MemoryStore

SCENE = "0123456789abcdef0123"
CAPTURE = "fedcba98765432100123"
TILE = b"glTF" + bytes(3000)
REPORT = {
    "checked": {"lv": 2, "mv": 10, "hv": 0},
    "surroundings": {"used": True, "missing": 0},
    "total": 4,
    "rules": [
        {"rule": "street", "text": "Above streets", "findings": 3, "doubtful": 1, "worst_m": 1.2},
        {"rule": "building", "text": "Beside buildings", "findings": 1, "doubtful": 0, "worst_m": 0.6},
    ],
    "findings": [
        {
            "rule": "street",
            "span": "13.8 kV, 35 m between P1 and P2",
            "text": "4.8 m above the ground, 6 m needed",
            "doubts": [],
            "suggestions": [{"kind": "longer_poles", "text": "Longer poles: 12 m instead of 10 m at P1", "at": []}],
        },
        {"rule": "building", "span": "Low voltage, 20 m between P3 and P4", "text": "0.4 m beside a building, 1 m needed",
         "doubts": []},
        {"rule": "street", "span": "13.8 kV, 30 m between P2 and P3", "text": "5.9 m above the ground, 6 m needed",
         "doubts": ["The height of P3 is not in the data"], "suggestions": []},
        {"rule": "street", "span": "13.8 kV, 31 m between P4 and P5", "text": "5.95 m above the ground, 6 m needed",
         "doubts": [], "suggestions": []},
    ],
    "notes": ["Counted at the greatest sag"],
}  # fmt: skip


class Service:
    """Stands for gridwright-3d and remembers what it was asked."""

    def __init__(self) -> None:
        self.asked: list[httpx.Request] = []
        self.answer: httpx.Response | Exception | None = None
        self.breaks: list[Exception] = []  # connections, before it answers
        self.keys: set[str] = set()  # under which scenes were ordered
        self.status = "done"  # of a scene that was asked for by its id
        self.report: dict[str, Any] = REPORT

    def scene(self) -> dict[str, Any]:
        problem = {"error": {"error": "too_large", "message": "The area is too large"}}
        return {"id": SCENE, "status": self.status} | (problem if self.status == "failed" else {})

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        if self.breaks:
            raise self.breaks.pop()
        if isinstance(self.answer, Exception):
            raise self.answer
        if self.answer is not None:
            return self.answer
        path, params = request.url.path, request.url.params
        if path == "/v1/scenes" and request.method == "GET":
            known = params["key"] in self.keys
            answer = self.scene() if known else {"message": "No scene was ordered so"}
            return httpx.Response(200 if known else 404, json=answer)
        if path == "/v1/scenes":
            self.keys.add(params["key"])
            return httpx.Response(202, json={"id": SCENE, "status": "building", "reused": False})
        if path == f"/v1/scenes/{SCENE}":
            return httpx.Response(200, json=self.scene())
        if path.endswith("/clearances") and params.get("limit") == "1000":
            assert params["feeder"]  # the assistant speaks of one feeder, not of all that stands around it
            return httpx.Response(200, json=self.report)
        if path.endswith(".glb"):
            packed = "gzip" in request.headers["accept-encoding"]
            headers = {"content-type": "model/gltf-binary", "cache-control": "immutable", "x-internal": "1"}
            headers |= {"content-encoding": "gzip"} if packed else {}
            # as a stream: a response with a finished body cannot be passed on unread
            data = gzip.compress(TILE) if packed else TILE
            return httpx.Response(200, headers=headers, stream=httpx.ByteStream(data))
        if path == "/v1/captures" and request.method == "GET":
            return httpx.Response(200, json=[{"id": CAPTURE, "name": "Yard"}])
        if path == "/v1/terrain":
            return httpx.Response(200, json={"tiles": ["v1/terrain/{z}/{x}/{y}.png?v=abc"], "maxzoom": 15})
        if path.endswith(".png"):
            return httpx.Response(304, headers={"etag": '"e1"'}, stream=httpx.ByteStream(b""))
        return httpx.Response(200, json={"path": path, "query": dict(request.url.params)})


@pytest.fixture
def service() -> Service:
    return Service()


@pytest.fixture
def client(test_settings: Settings, seeded_store: MemoryStore, service: Service) -> Iterator[TestClient]:
    test_settings.scene_url = "http://scenes.test"
    test_settings.scene_api_key = SecretStr("secret")
    with TestClient(create_app(test_settings, seeded_store, seed=False)) as c:
        scenes = SceneClient(test_settings)
        scenes.http = httpx.AsyncClient(
            base_url=scenes.base, headers=scenes.http.headers, transport=httpx.MockTransport(service)
        )
        c.app.state.services.extras["scenes"] = scenes  # type: ignore[attr-defined]
        yield c


async def test_a_scene_is_ordered_with_all_it_needs_and_nothing_else(
    client: TestClient, seeded_store: MemoryStore, service: Service
) -> None:
    networks = (await seeded_store.hierarchy()).feeders
    code = networks[0].code
    place = next(n.lonlat for n in (await seeded_store.get_network(code)).nodes if n.lonlat)
    a, b, far = place, (place[0] + 0.0003, place[1]), (place[0] + 1, place[1])
    segment = {"feeder_code": code, "transformer_id": "DT1", "from_node": "n1", "to_node": "n2"}
    span = {"from_node": "h1", "to_node": "h2", "length_m": 30, "equipment_id": "HV-ACSR"}
    await seeded_store.save_grid(
        GridModel(
            structures=[
                Structure(id="P1", lonlat=a, height_m=11),
                Structure(id="P2", lonlat=b, height_m=9),
                Structure(id="T1", kind="tower", lonlat=a),
                Structure(id="T2", kind="tower", lonlat=far),
                Structure(id="T3", kind="tower", lonlat=far),
            ],
            power_transformers=[
                PowerTransformer(
                    id=f"PT-{s}", substation_code=s, primary_kv=138, secondary_kv=13.8, rated_mva=20
                )
                for s in (networks[0].substation_code, "ELSEWHERE")
            ],
            hv_lines=[HvLine(id=i, name=i, nominal_kv=138) for i in ("near", "far")],
            hv_segments=[
                HvSegment(
                    id="H1", line_id="near", from_structure="T1", to_structure="T2", path=[a, far], **span
                ),
                HvSegment(
                    id="H2", line_id="far", from_structure="T2", to_structure="T3", path=[far, far], **span
                ),
            ],
            lv_segments=[
                LvSegment(
                    id="V1", **segment, from_structure="P1", to_structure="P2", length_m=30, path=[a, b]
                )
            ],
            lv_loads=[
                LvLoad(
                    feeder_code=code, transformer_id="DT1", node="n2", consumer_class="Domestic", customers=4
                )
            ],
        )
    )
    r = client.post("/api/v1/scenes?wait=5", json={"feeders": [code, code]})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "building"
    request = service.asked[-1]
    assert request.url.params["wait"] == "5.0"
    assert request.headers["x-api-key"] == "secret"
    body: dict[str, Any] = json.loads(request.content)
    (network,) = body["networks"]  # named twice, sent once
    assert network["feeder_code"] == code
    assert network["sections"] and network["devices"]
    assert "loads" not in network
    grid = {name: {r["id"] for r in records} for name, records in body["grid"].items()}  # no customers
    assert grid == {
        "structures": {"P1", "P2", "T1", "T2"},
        "lv_segments": {"V1"},
        "power_transformers": {f"PT-{networks[0].substation_code}"},
        "substation_equipment": set(),
        "hv_lines": {"near"},
        "hv_segments": {"H1"},
    }
    used = {d["equipment_id"] for d in network["devices"]} | {network["source"]["equipment_id"]}
    assert body["equipment"]
    assert {e["id"] for e in body["equipment"]} <= used
    assert all("raw" not in e for e in body["equipment"])


async def test_a_scene_is_only_ordered_again_when_something_changed(
    client: TestClient, seeded_store: MemoryStore, service: Service
) -> None:
    feeders = [f.code for f in (await seeded_store.hierarchy()).feeders]

    def ordered(codes: list[str]) -> bool:
        service.asked.clear()
        found = client.post("/api/v1/scenes", json={"feeders": codes}).json()
        new = any(q.method == "POST" for q in service.asked)
        assert (found["id"], found["reused"]) == (SCENE, not new)
        return new

    assert ordered(feeders)
    assert client.app.state.services.extras["scenes"].shown == sorted(feeders)  # type: ignore[attr-defined]
    assert not ordered(feeders[::-1])
    assert ordered(feeders[:1])
    await seeded_store.save_grid(GridModel(structures=[Structure(id="P9", lonlat=(77.25, 28.71))]))
    assert ordered(feeders)
    assert not ordered(feeders)
    wire = next(e for e in (await seeded_store.library()).items if e.type is EquipmentType.OVERHEAD_LINE)
    wire.params["size"] = "1/0"  # not through this store: another process
    assert ordered(feeders)
    service.keys.clear()  # deleted there, or new rules
    assert ordered(feeders)


def test_files_are_passed_on_as_they_are(client: TestClient, service: Service) -> None:
    path = f"/api/v1/scenes/{SCENE}/t/16-1-2.glb"
    r = client.get(path)
    assert r.content == TILE
    assert r.headers["content-encoding"] == "gzip"  # compressed once, by the service
    assert r.headers["cache-control"] == "immutable"
    assert "x-internal" not in r.headers
    assert client.get(path, headers={"accept-encoding": "identity"}).content == TILE
    assert [q.url.path for q in service.asked] == [f"/v1/scenes/{SCENE}/t/16-1-2.glb"] * 2


@pytest.mark.parametrize("error", [httpx.RemoteProtocolError("Server disconnected"), httpx.ReadError("")])
def test_a_connection_that_was_just_being_closed(
    client: TestClient, service: Service, error: Exception
) -> None:
    """The service closes connections that are idle for some seconds. One of hundreds of files meets that moment."""
    service.breaks = [error]
    assert client.get(f"/api/v1/scenes/{SCENE}/t/17-1-2.glb").content == TILE
    service.breaks = [error]
    assert client.get(f"/api/v1/scenes/{SCENE}").json()["id"] == SCENE
    service.breaks = [error, error]  # no accident: it is not there
    assert client.get(f"/api/v1/scenes/{SCENE}").status_code == 503


def test_the_ground_is_found_through_this_app(client: TestClient, service: Service) -> None:
    assert client.get("/api/v1/terrain").json()["tiles"] == ["/api/v1/terrain/{z}/{x}/{y}.png?v=abc"]
    r = client.get("/api/v1/terrain/15/1/2.png?v=abc", headers={"if-none-match": '"e1"'})
    assert (r.status_code, r.headers["etag"]) == (304, '"e1"')
    assert service.asked[-1].headers["if-none-match"] == '"e1"'


def test_ids_reach_the_service_whole(client: TestClient, service: Service) -> None:
    r = client.get(
        f"/api/v1/scenes/{SCENE}/elements/device/transformer:A%2FB%3F%20C", params={"feeder": "RVS-01"}
    )
    assert r.json()["query"] == {"feeder": "RVS-01"}
    assert r.json()["path"] == f"/v1/scenes/{SCENE}/elements/device/transformer:A/B? C"
    r = client.get(f"/api/v1/scenes/{SCENE}/assumptions/pole.assumed?limit=5")
    assert r.json()["query"] == {"offset": "0", "limit": "5"}


def test_clearances_are_asked_for_with_patience(
    client: TestClient, service: Service, test_settings: Settings
) -> None:
    r = client.get(f"/api/v1/scenes/{SCENE}/clearances?feeder=RVS-01&rule=street&limit=5")
    assert r.json() == {
        "path": f"/v1/scenes/{SCENE}/clearances",
        "query": {"feeder": "RVS-01", "rule": "street", "offset": "0", "limit": "5", "online": "false"},
    }  # these tests must not go online, and neither must the service for them
    assert service.asked[-1].extensions["timeout"]["read"] > 120
    assert SceneClient(test_settings.model_copy(update={"geo_offline": False})).online


@pytest.mark.parametrize("path", ["scenes/..%2Fhealth", f"scenes/{SCENE}/t/..%2F..%2Fhealth", "scenes/abc"])
def test_only_scenes_can_be_asked_for(client: TestClient, service: Service, path: str) -> None:
    assert client.get(f"/api/v1/{path}").status_code in (404, 422)
    assert not service.asked


@pytest.mark.parametrize(
    ("answer", "status", "text"),
    [
        (httpx.Response(404, json={"error": "not_found", "message": "No such scene"}), 404, "No such scene"),
        (httpx.Response(409, json={"message": "The scene is building"}), 409, "is building"),
        (httpx.Response(422, json={"message": "Nothing has a position"}), 422, "Nothing has a position"),
        (httpx.Response(401, json={"message": "Missing or wrong X-API-Key"}), 503, "X-API-Key"),
        (httpx.Response(500, text="oops"), 503, "answered 500"),
        (httpx.ConnectError("refused"), 503, "not reachable"),
    ],
)
def test_problems_are_explained(
    client: TestClient, service: Service, answer: Any, status: int, text: str
) -> None:
    service.answer = answer
    r = client.get(f"/api/v1/scenes/{SCENE}")
    assert r.status_code == status
    assert text in r.json()["detail"]


# ---------------------------------------------------------------------- the assistant
@pytest.fixture
def ctx(services: Services, service: Service) -> ToolContext:
    async def emit(_: dict[str, Any]) -> None:
        return None

    services.settings.scene_url = "http://scenes.test"
    scenes = SceneClient(services.settings)
    scenes.http = httpx.AsyncClient(base_url=scenes.base, transport=httpx.MockTransport(service))
    services.extras["scenes"] = scenes
    geo, knowledge = GeoService(services.settings), KnowledgeService(services)
    return ToolContext(services=services, geo=geo, knowledge=knowledge, thread=Thread(), emit=emit)


# ---------------------------------------------------------------------- captures


def test_a_capture_is_passed_on_piece_by_piece(client: TestClient, service: Service) -> None:
    data = bytes(range(256)) * 5000
    about = {"name": "Yard & street", "credit": "Nobody", "api_key": "of this app"}
    answer = client.post("/api/v1/captures", params=about, content=data)
    assert answer.status_code == 200, answer.text
    (sent,) = service.asked
    assert sent.content == data
    assert sent.headers["content-length"] == str(len(data))
    assert dict(sent.url.params) == {"name": "Yard & street", "credit": "Nobody"}
    assert sent.headers["authorization" if "authorization" in sent.headers else "x-api-key"].endswith(
        "secret"
    )


def test_an_upload_is_not_sent_twice(client: TestClient, service: Service) -> None:
    service.breaks = [httpx.ReadError("closed")]  # the file has gone by then
    assert client.post("/api/v1/captures", content=b"splats").status_code == 503
    assert len(service.asked) == 1


def test_a_capture_is_placed_changed_and_deleted(client: TestClient, service: Service) -> None:
    place = {"points": [{"at": [1, 2, 3], "lon": -93.0, "lat": 45.0, "name": "T1"}]}
    url = f"/api/v1/captures/{CAPTURE}"
    assert client.put(f"{url}/placement?save=false", json=place).json()["query"] == {"save": "false"}
    assert client.put(f"{url}/placement", json=place).json()["query"] == {"save": "true"}
    assert client.patch(url, json={"name": "Garden"}).status_code == 200
    assert client.delete(url).status_code == 204
    assert [(r.method, r.url.path) for r in service.asked] == [
        ("PUT", f"/v1/captures/{CAPTURE}/placement"),
        ("PUT", f"/v1/captures/{CAPTURE}/placement"),
        ("PATCH", f"/v1/captures/{CAPTURE}"),
        ("DELETE", f"/v1/captures/{CAPTURE}"),
    ]
    assert json.loads(service.asked[0].content) == place


def test_captures_and_their_tiles_are_read(client: TestClient, service: Service) -> None:
    assert client.get("/api/v1/captures").json() == [{"id": CAPTURE, "name": "Yard"}]
    assert client.get("/api/v1/captures/room?bytes=9").json()["query"] == {"bytes": "9"}
    assert client.get(f"/api/v1/captures/{CAPTURE}?wait=2").json()["query"] == {"wait": "2.0"}
    tile = client.get(f"/api/v1/captures/{CAPTURE}/t/012.glb")
    assert tile.content == TILE
    assert tile.headers["cache-control"] == "immutable"
    before = len(service.asked)
    for path in ("captures/xyz", f"captures/{CAPTURE}/t/a.glb", f"captures/{CAPTURE}/t/..%2F1.glb"):
        assert client.get(f"/api/v1/{path}").status_code in (404, 422)
    assert len(service.asked) == before


@pytest.mark.parametrize("code", [413, 507])
def test_a_capture_that_there_is_no_room_for(client: TestClient, service: Service, code: int) -> None:
    service.answer = httpx.Response(
        code, json={"error": "x", "message": "There is too little room on the disk"}
    )
    answer = client.get("/api/v1/captures/room?bytes=9")
    assert answer.status_code == 422
    assert "too little room" in answer.text


async def test_the_assistant_checks_clearances(ctx: ToolContext) -> None:
    feeder = (await ctx.services.hierarchy.get()).feeders[0].code
    r = await execute(ctx, "check_clearances", {"feeder": feeder})
    assert (r["feeder"], r["spans_checked"], r["findings"]) == (feeder, 12, 4)
    street, building = r["rules"]
    assert [w["distance"][:5] for w in street["worst"]] == ["4.8 m", "5.9 m"]  # two of each rule, not all
    assert street["worst"][0]["would_help"] == ["Longer poles: 12 m instead of 10 m at P1"]
    assert "doubts" not in street["worst"][0]
    assert street["worst"][1]["doubts"] == ["The height of P3 is not in the data"]
    assert set(building["worst"][0]) == {"where", "distance"}
    assert ctx.actions == [
        {"type": "focus_feeder", "feeder": feeder, "view": "3d"},
        {"type": "show_clearances", "feeder": feeder},
    ]
    card = ctx.ui.program() or ""
    assert f"Clearances · {feeder}" in card
    assert "4.8 m above the ground, 6 m needed" in card


async def test_other_feeders_on_the_same_poles_count(ctx: ToolContext, service: Service) -> None:
    """Their lines decide how high the feeder's own ones hang."""
    store = ctx.services.store
    first, second = (await ctx.services.hierarchy.get()).feeders
    own, other, third = first.code, second.code, "RVS-03"
    await store.save_entity(first.model_copy(update={"code": third, "name": third}))
    await store.save_network((await store.get_network(own)).model_copy(update={"feeder_code": third}))
    pole = Structure(id="P1", lonlat=(77.25, 28.71))
    span = {
        "transformer_id": "DT1",
        "from_node": "n1",
        "to_node": "n2",
        "length_m": 30,
        "path": [(77.25, 28.71)] * 2,
    }
    lines = [
        LvSegment(id="V1", feeder_code=own, from_structure="P1", **span),
        LvSegment(id="V2", feeder_code=other, to_structure="P1", **span),
        LvSegment(id="V3", feeder_code=third, **span),  # on no known pole, like the first at its end
    ]
    await store.save_grid(GridModel(structures=[pole], lv_segments=lines))

    async def ordered() -> list[str]:
        service.asked.clear()
        assert "error" not in await execute(ctx, "check_clearances", {"feeder": own})
        orders = [json.loads(q.content) for q in service.asked if q.method == "POST"]
        return sorted(n["feeder_code"] for order in orders for n in order["networks"])

    both = sorted([own, other])
    assert await ordered() == both
    # What the 3D view shows is used if they are all in it, and as they are now
    scenes = ctx.services.extras["scenes"]
    service.keys.clear()
    scenes.shown = sorted([own, third])
    await scenes.open(ctx.services, scenes.shown, 0)
    assert await ordered() == both
    service.keys.clear()
    scenes.shown = sorted([own, other, third])
    assert await ordered() == both
    service.keys.clear()
    await scenes.open(ctx.services, scenes.shown, 0)
    assert await ordered() == []
    await store.save_grid(GridModel(structures=[pole]))
    assert await ordered() == both
    # While that is still being built, a scene of its own is ordered: it has fewer feeders
    service.keys.clear()
    await scenes.open(ctx.services, scenes.shown, 0)
    service.status = "building"
    service.asked.clear()
    await scenes.around(ctx.services, own, 0)
    assert [q.method for q in service.asked].count("POST") == 1


@pytest.mark.parametrize(
    "question",
    [
        "/clearances {f}",
        "Check the clearances of {f}",
        "Are the conductors of feeder {f} high enough?",
        "How far are the lines of {f} from the buildings?",
        "Suggest pole heights for {f}",
    ],
)
async def test_questions_about_clearances(ctx: ToolContext, question: str) -> None:
    feeder = (await ctx.services.hierarchy.get()).feeders[1].code
    reply = await RulePlanner().reply(ctx, question.format(f=feeder))
    assert [s["tool"] for s in reply.steps] == ["check_clearances"]
    assert reply.steps[0]["summary"] == "4 places too close, on 12 spans"
    assert f"**{feeder}**: 12 spans" in reply.text
    assert (
        "- Above streets: 3. Worst: 4.8 m above the ground, 6 m needed (13.8 kV, 35 m between P1 and P2)"
        in reply.text
    )
    assert "Longer poles: 12 m instead of 10 m at P1" in reply.text


@pytest.mark.parametrize(
    "question", ["What is the fault clearance time?", "Show the lines of the feeder", "Clear the map"]
)
async def test_other_questions_are_not_about_clearances(ctx: ToolContext, question: str) -> None:
    reply = await RulePlanner().reply(ctx, question)
    assert "check_clearances" not in [s["tool"] for s in reply.steps]


async def test_a_feeder_without_findings(ctx: ToolContext, service: Service) -> None:
    service.report = REPORT | {"total": 0, "rules": [], "findings": []}
    reply = await RulePlanner().reply(ctx, "/clearances")
    assert reply.text.startswith("Sorry, which feeder?")
    ctx.thread.entities["active_feeder"] = (await ctx.services.hierarchy.get()).feeders[0].code
    reply = await RulePlanner().reply(ctx, "/clearances")
    assert reply.text.endswith("far enough from the ground and from buildings.")
    service.report = service.report | {"surroundings": {"used": False, "missing": 4}}
    reply = await RulePlanner().reply(ctx, "/clearances")
    assert reply.text.endswith("Buildings are not known.")
    assert "Without a map" in (ctx.ui.program() or "")
    service.report = service.report | {"checked": {"lv": 0, "mv": 0, "hv": 0}}
    reply = await RulePlanner().reply(ctx, "/clearances")
    assert "has no overhead lines on the map" in reply.text
    assert "Without a map" not in (ctx.ui.program() or "")


async def test_a_clearance_check_that_is_not_possible(ctx: ToolContext, service: Service) -> None:
    feeder = {"feeder": (await ctx.services.hierarchy.get()).feeders[0].code}
    service.status = "building"
    assert "still being built" in (await execute(ctx, "check_clearances", feeder))["error"]
    service.status = "failed"
    assert (await execute(ctx, "check_clearances", feeder))["error"] == "The area is too large"
    ctx.services.settings.scene_url = None
    assert "GRIDWRIGHT_SCENE_URL" in (await execute(ctx, "check_clearances", feeder))["error"]
    assert ctx.actions == []


async def test_the_app_says_whether_it_is_connected(
    ctx: ToolContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def ping(url: str | None, *_: Any) -> tuple[str, dict[str, Any]]:
        return ("up", {}) if url == "http://scenes.test" else ("not configured", {})

    monkeypatch.setattr(command_info, "_ping", ping)
    assert "| Gridwright 3D | up · http://scenes.test |" in (await RulePlanner().reply(ctx, "/status")).text


def test_without_the_service_there_is_no_3d_view(test_settings: Settings, seeded_store: MemoryStore) -> None:
    with TestClient(create_app(test_settings, seeded_store, seed=False)) as c:
        assert c.get("/api/v1/meta").json()["scenes"] is False
        r = c.get("/api/v1/terrain")
        assert r.status_code == 503
        assert "GRIDWRIGHT_SCENE_URL" in r.json()["detail"]
