"""The database as the system of record, on both supported databases.

By default every test runs on a fresh SQLite file. To run them on PostgreSQL, point them at a disposable database:

GRIDWRIGHT_TEST_DATABASE_URL=postgresql://user:pass@host:5432/db GRIDWRIGHT_TEST_DATABASE_SCHEMA=gridwright_test \
    uv run pytest -m database

On PostgreSQL the tests drop and recreate every table in the test schema, so never point them at real data. The
database user only needs rights inside that schema (no extensions, no superuser).
"""

from __future__ import annotations

import json
import os
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from fastapi.testclient import TestClient
from sqlalchemy import MetaData, text
from sqlalchemy.engine import Connection

from gridwright.agents.threads import ChatMessage
from gridwright.config import Settings
from gridwright.core.errors import NotFoundError
from gridwright.db import repository as repo
from gridwright.db.models import NAMING_CONVENTION, Base
from gridwright.db.session import create_engine, migrate, session_factory, transaction
from gridwright.domain.enums import DeviceType, EquipmentType, Phase, SwitchState
from gridwright.domain.equipment import EquipmentLibrary
from gridwright.domain.grid import GridModel
from gridwright.domain.hierarchy import Feeder
from gridwright.domain.network import Device, FeederNetwork, Node
from gridwright.importers.cyme import CymeImportResult
from gridwright.knowledge.embedding import HashingEmbedder
from gridwright.knowledge.repository import PostgresKnowledgeRepository
from gridwright.knowledge.service import KnowledgeService
from gridwright.main import create_app
from gridwright.rules.base import Severity
from gridwright.rules.repository import RulePatch
from gridwright.rules.rulebook import builtin_rulebook
from gridwright.services.bootstrap import import_cim_reference
from gridwright.services.container import build_services
from gridwright.services.geojson import overview_collection
from gridwright.services.import_service import persist_import
from gridwright.services.rulebook_service import RulebookService
from gridwright.sld.document import Placement
from gridwright.store.base import hierarchy_entities
from gridwright.store.memory import MemoryStore
from gridwright.store.postgres import PostgresStore
from gridwright.store.postgres_attachments import PostgresAttachmentStore
from gridwright.store.postgres_rules import PostgresLlmCallLog, PostgresRulebookRepository
from gridwright.store.postgres_threads import PostgresThreadStore

URL = os.environ.get("GRIDWRIGHT_TEST_DATABASE_URL")  # PostgreSQL; unset: a fresh SQLite file per test
SCHEMA = os.environ.get("GRIDWRIGHT_TEST_DATABASE_SCHEMA", "gridwright_test")
SQLITE = not URL

pytestmark = [pytest.mark.database]
postgres_only = pytest.mark.skipif(SQLITE, reason="PostgreSQL only (set GRIDWRIGHT_TEST_DATABASE_URL)")


def T(table: str) -> str:
    """A table name in raw SQL: schema-qualified on PostgreSQL, plain on SQLite (no schemas)."""
    return table if SQLITE else f'"{SCHEMA}".{table}'


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        database_url=URL or f"sqlite+aiosqlite:///{(tmp_path / 'db' / 'test.db').as_posix()}",
        database_schema=SCHEMA,
        environment="test",
        workspace_file=tmp_path / "var" / "workspace.nahb",
        knowledge_dir=tmp_path / "knowledge",
        auto_import_cyme=False,
        auto_import_cim=False,
        geo_offline=True,
        openrouter_api_keys=[],
        openrouter_api_keys_file=None,
        huggingface_api_keys=[],
        huggingface_api_keys_file=None,
        gemini_api_keys=[],
        gemini_api_keys_file=None,
        local_llm_base_url=None,
        static_dir=tmp_path / "no-frontend",
        rate_limit_per_minute=0,
    )


class CountingEmbedder(HashingEmbedder):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls += len(texts)
        return await super().embed(texts)


@pytest.fixture
async def settings(tmp_path: Path, cyme_result: CymeImportResult) -> Settings:
    """A freshly migrated test schema holding the two fixture feeders."""
    s = _settings(tmp_path)
    engine = create_engine(s)
    if not SQLITE:  # a SQLite file is new for every test
        async with engine.begin() as conn:
            tables = (
                await conn.execute(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = :s"), {"s": SCHEMA}
                )
            ).scalars()
            for table in tables:
                await conn.execute(text(f'DROP TABLE IF EXISTS "{SCHEMA}"."{table}" CASCADE'))
    await migrate(engine, SCHEMA)
    await migrate(engine, SCHEMA)  # idempotent
    await engine.dispose()
    await persist_import(s, cyme_result)
    return s


async def test_network_round_trip(settings: Settings, cyme_result: CymeImportResult) -> None:
    counts = await persist_import(settings, cyme_result)  # importing twice is idempotent
    assert counts["feeders"] == 2
    engine = create_engine(settings)
    try:
        async with transaction(session_factory(engine)) as session:
            hierarchy = await repo.load_hierarchy(session)
            assert hierarchy == cyme_result.hierarchy.model_copy(
                update={"substations": sorted(cyme_result.hierarchy.substations, key=lambda s: s.code)}
            )
            for original in cyme_result.networks:
                loaded = await repo.load_network(session, original.feeder_code)
                assert {n.id: n for n in loaded.nodes} == {n.id: n for n in original.nodes}
                assert sorted(loaded.sections, key=lambda s: s.id) == sorted(
                    original.sections, key=lambda s: s.id
                )
                assert sorted(loaded.devices, key=lambda d: d.uid) == sorted(
                    original.devices, key=lambda d: d.uid
                )
                assert loaded.source == original.source
            # CYME keeps one customer-load row per phase: the same customer on A, B and C must persist.
            net = next(n for n in cyme_result.networks if n.loads)
            first = net.loads[0]
            per_phase = [first.model_copy(update={"phase": p}) for p in (Phase.A, Phase.B, Phase.C)]
            await repo.replace_network(
                session, net.model_copy(update={"loads": [*per_phase, *net.loads[1:]]})
            )
            reloaded = await repo.load_network(session, net.feeder_code)
            assert {ld.phase for ld in reloaded.loads if ld.customer_id == first.customer_id} >= {
                Phase.A,
                Phase.B,
                Phase.C,
            }
            cables = await repo.list_equipment(session, EquipmentType.CABLE)
            assert {c.id for c in cables} >= {"11KV_3P_300_AL_XLPE"}
            if not SQLITE:
                schema = (await session.execute(text("SELECT current_schemas(false)"))).scalar()
                assert schema is not None
    finally:
        await engine.dispose()


async def test_sld_diagram_and_coordinate_systems(settings: Settings) -> None:
    """Map and SLD positions live in different tables and coordinate systems; the SLD is stored per feeder."""
    services = build_services(settings)
    try:
        code = "RVSD-11KV-000001"
        assert services.sld is not None
        assert await services.store.get_diagram(code) is None
        view = await services.sld.get(code)  # first view: laid out and stored
        stored = await services.store.get_diagram(code)
        assert stored is not None and stored.dump() == view.diagram.dump()

        moved = view.diagram.model_copy(deep=True)
        eid = moved.elements[0].id
        moved.layout[eid] = Placement(at=(980.0, 40.0), rot=90)
        saved = await services.sld.save(code, moved, base_revision=view.revision)
        again = await services.store.get_diagram(code)
        assert again is not None and again.dump() == saved.diagram.dump()
        assert again.layout[eid].at == (980.0, 40.0) and again.revision == 1

        assert isinstance(services.store, PostgresStore)
        async with services.store.sessions() as session:
            systems = dict(
                (
                    await session.execute(text(f"SELECT id, kind FROM {T('coordinate_system')} ORDER BY id"))
                ).all()
            )
            assert systems == {"EPSG:4326": "geographic", "SLD-GRID": "diagram"}
            grid = (
                await session.execute(
                    text(f"SELECT grid FROM {T('coordinate_system')} WHERE id = :i"), {"i": "SLD-GRID"}
                )
            ).scalar()
            assert grid == 10
            crs = (
                await session.execute(text(f"SELECT map_crs FROM {T('feeder')} WHERE code = :c"), {"c": code})
            ).scalar()
            assert crs == "EPSG:4326"
            cs = (
                await session.execute(
                    text(
                        f"SELECT coordinate_system_id, source FROM {T('sld_diagram')} WHERE feeder_code = :c"
                    ),
                    {"c": code},
                )
            ).one()
            assert tuple(cs) == ("SLD-GRID", "user")
            # a row written before migration 0007 (1.0 parts, no document) is converted on read
            legacy = {
                "elements": [{"id": "breaker:X", "kind": "breaker", "ref": "breaker:X", "at": [0, 40]}],
                "buses": [], "junctions": [{"id": "j:A", "node": "A", "at": [0, 0]}],
                "wires": [{"id": "w", "ends": [{"id": "j:A"}, {"id": "breaker:X", "terminal": "t1"}]}],
            }  # fmt: skip
            await session.execute(
                text(
                    f"UPDATE {T('sld_diagram')} SET document = NULL, format_version = :v, "
                    + (
                        "elements = :e, buses = :b, junctions = :j, wires = :w WHERE feeder_code = :c"
                        if SQLITE
                        else "elements = CAST(:e AS jsonb), buses = CAST(:b AS jsonb), junctions = CAST(:j AS jsonb), "
                        "wires = CAST(:w AS jsonb) WHERE feeder_code = :c"
                    )
                ),
                {"c": code, "v": "1.0.0", **{k[0]: json.dumps(v) for k, v in legacy.items()}},
            )
            await session.commit()
        converted = await services.store.get_diagram(code)
        assert converted is not None and converted.source.value == "user" and converted.revision == 1
        x = next(e for e in converted.elements if e.ref == "breaker:X")
        assert converted.terminal_point(x, "t1") == (0, 20)
        async with services.store.sessions() as session:
            query = (
                text("SELECT name FROM pragma_table_info('node')")
                if SQLITE
                else text(
                    "SELECT column_name FROM information_schema.columns WHERE table_schema = :s AND table_name = 'node'"
                )
            )
            columns = (await session.execute(query, {} if SQLITE else {"s": SCHEMA})).scalars().all()
            assert "schematic_x" not in columns and {"lon", "lat"} <= set(columns)

        from gridwright.domain.enums import HierarchyLevel

        await services.hierarchy.delete(HierarchyLevel.FEEDER, code)  # the diagram goes with its feeder
        assert await services.store.get_diagram(code) is None
    finally:
        await services.close()


async def test_overview_is_set_based_and_cached(settings: Settings, cyme_result: CymeImportResult) -> None:
    """The SQL overview matches the reference builder and is rebuilt only when a feeder changes."""
    engine = create_engine(settings)
    store = PostgresStore(engine, session_factory(engine))
    try:
        hierarchy = await store.hierarchy()
        networks = {f.code: await store.get_network(f.code) for f in hierarchy.feeders}
        etag, collection = await store.overview()

        def key(f: dict[str, Any]) -> tuple[str, str]:
            return f["properties"]["feeder"], f["id"]

        expected = overview_collection(hierarchy.feeders, networks)
        assert sorted(collection["features"], key=key) == sorted(expected["features"], key=key)
        assert collection["properties"] == expected["properties"]
        assert any(f["properties"]["layer"] == "section" for f in collection["features"])
        assert etag and (await store.overview()) == (etag, collection)  # unchanged: served from the cache

        # Opening a switch is an edit (new feeder version): new ETag, and the section shows as open.
        net = next(iter(networks.values()))
        section = net.sections[0]
        switch = Device(id="TEST-SW", type=DeviceType.SWITCH, section_id=section.id, state=SwitchState.OPEN)
        await store.save_network(net.model_copy(update={"devices": [*net.devices, switch]}))
        etag2, collection2 = await store.overview()
        assert etag2 != etag
        opened = {f["id"] for f in collection2["features"] if f["properties"].get("open")}
        geo = any(f["id"] == f"section:{section.id}" for f in collection["features"])
        assert (f"section:{section.id}" in opened) is geo
    finally:
        await engine.dispose()


async def test_threads_in_database(settings: Settings) -> None:
    engine = create_engine(settings)
    store = PostgresThreadStore(session_factory(engine))
    try:
        thread = await store.create("Planning chat")
        thread.messages += [
            ChatMessage(role="user", content="create a feeder"),
            ChatMessage(role="assistant", content="Done", steps=[{"tool": "create_feeder"}], ui=["card"]),
        ]
        thread.entities["feeder"] = "RVSD-11KV-000001"
        await store.save(thread)
        loaded = await store.get(thread.id)
        assert [m.content for m in loaded.messages] == ["create a feeder", "Done"]
        assert loaded.messages[1].steps == [{"tool": "create_feeder"}] and loaded.entities["feeder"]
        loaded.messages = loaded.messages[:1]  # shrinking a thread removes the extra rows
        await store.save(loaded)
        assert len((await store.get(thread.id)).messages) == 1
        assert [t.id for t in await store.list()] == [thread.id]
        await store.delete(thread.id)
        assert await store.count() == 0
    finally:
        await engine.dispose()


async def test_chat_photos_in_database(settings: Settings) -> None:
    engine = create_engine(settings)
    sessions = session_factory(engine)
    threads, photos = PostgresThreadStore(sessions), PostgresAttachmentStore(sessions)
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    try:
        thread = await threads.create()
        photo = await photos.put("site.png", "image/png", png)
        [linked] = await photos.link([photo.id], thread.id)
        thread.messages.append(ChatMessage(role="user", content="", attachments=[linked]))
        await threads.save(thread)
        assert (await threads.get(thread.id)).messages[0].attachments[0].name == "site.png"
        assert (await photos.get(photo.id))[1] == png
        with pytest.raises(NotFoundError):
            await photos.link(["missing"], thread.id)
        await threads.delete(thread.id)  # deleting the chat deletes its photos
        with pytest.raises(NotFoundError):
            await photos.get(photo.id)
    finally:
        await engine.dispose()


async def test_knowledge_graph_in_database(settings: Settings) -> None:
    engine = create_engine(settings)
    sessions = session_factory(engine)
    services = build_services(settings)
    try:
        embedder = CountingEmbedder()
        k = KnowledgeService(services, embedder, repository=PostgresKnowledgeRepository(sessions))
        chunks = await k.build()
        assert embedder.calls == chunks
        async with sessions() as session:
            stored = (await session.execute(text(f"SELECT count(*) FROM {T('kb_chunk')}"))).scalar()
            governs = (
                await session.execute(
                    text(
                        f"SELECT count(*) FROM {T('kb_edge')} WHERE relation = 'governs' "
                        "AND src = 'rule:CIM-003' AND dst = 'cim:ACLineSegment'"
                    )
                )
            ).scalar()
            subclass = (
                await session.execute(
                    text(
                        f"SELECT count(*) FROM {T('kb_edge')} WHERE relation = 'subclass_of' "
                        "AND src = 'cim:Breaker'"
                    )
                )
            ).scalar()
        assert stored == chunks and governs == 1 and subclass == 1

        await k.remember("Prefer 300 sq mm XLPE trunks", feeder="RVSD-11KV-000001")
        second = CountingEmbedder()
        again = KnowledgeService(services, second, repository=PostgresKnowledgeRepository(sessions))
        await again.build()
        assert second.calls == 0  # unchanged chunks and memories reuse their stored embeddings
        assert [m.text for m in again.memories()] == ["Prefer 300 sq mm XLPE trunks"]
        hits = await again.search("what must a power transformer have", kinds={"cim", "rule"})
        assert any(h.id == "cim:PowerTransformer" for h in hits)
    finally:
        await services.close()
        await engine.dispose()


def test_app_keeps_everything_in_the_database(settings: Settings) -> None:
    with TestClient(create_app(settings)) as api:
        assert api.get("/ready").status_code == 200
        reply = api.post(
            "/api/v1/chat/threads/new/messages", params={"stream": "false"}, json={"content": "list feeders"}
        ).json()
        thread_id = reply["thread_id"]
        assert api.get(f"/api/v1/chat/threads/{thread_id}").json()["messages"]
        assert api.get("/api/v1/feeders/RVSD-11KV-000001/geojson").json()["features"]
        assert api.get("/api/v1/rulebook").json()["version"] == builtin_rulebook().version
        api.post("/api/v1/feeders/RVSD-11KV-000001/validate", json={})
    with TestClient(create_app(settings)) as api:  # a restart reads the same thread back
        assert any(t["id"] == thread_id for t in api.get("/api/v1/chat/threads").json())
        assert api.get("/api/v1/feeders/RVSD-11KV-000001/validations").json()[0]["trigger"] == "manual"
    var = settings.workspace_file.parent
    assert not var.exists() or not any(var.iterdir()), "nothing may be written to backend/var"


async def test_rulebook_and_validation_history_in_database(settings: Settings, cim_export: Path) -> None:
    services = build_services(settings)
    try:
        book = builtin_rulebook()
        assert sorted(await services.rulebook.sync()) == sorted(r.id for r in book.rules)
        assert await services.rulebook.sync() == []  # unchanged content hash: nothing to do
        await services.rulebook.update_rule(
            "PROT-003", RulePatch(severity=Severity.ERROR, param_overrides={"fuse_ratio_max": 2.5}), "planner"
        )
        store = services.store
        assert isinstance(store, PostgresStore)
        fresh = RulebookService(PostgresRulebookRepository(store.sessions))  # another process reads it back
        prot = (await fresh.active()).get("PROT-003")
        assert (
            prot is not None
            and prot.severity is Severity.ERROR
            and prot.param_overrides == {"fuse_ratio_max": 2.5}
        )
        assert prot.default_severity is Severity.WARNING and prot.revision == 2
        assert [c.actor for c in await fresh.changes("PROT-003")] == ["planner", "rulebook-sync"]

        report = await services.networks.validate("RVSD-11KV-000001", trigger="manual", actor="tester")
        (run,) = await services.rulebook.history("RVSD-11KV-000001")
        assert run.trigger == "manual" and run.actor == "tester" and run.counts == report.counts
        stored = await services.rulebook.run(run.id)
        assert stored.findings == report.findings

        assert await import_cim_reference(services, cim_export) == 1
        net = await services.store.get_network("CIM100-17.28KV-000042")
        assert net.source is not None and net.source.kvll == 17.28
        assert (await services.rulebook.history("CIM100-17.28KV-000042"))[0].trigger == "import"

        log = PostgresLlmCallLog(store.sessions)
        await log(
            {"model": "m1", "purpose": "planner", "total_tokens": 120, "latency_ms": 900, "status": "ok"}
        )
        await log(
            {"model": "m1", "purpose": "planner", "total_tokens": 80, "latency_ms": 300, "status": "ok"}
        )
        assert await log.summary() == [{"model": "m1", "calls": 2, "tokens": 200, "avg_latency_ms": 600}]
        calls = await log.calls(None, 10)
        assert [(c.total_tokens, c.ok) for c in calls] == [(80, True), (120, True)]  # newest first
        since = calls[0].at - timedelta(minutes=1)
        assert len(await log.calls(since, 1)) == 1 and not await log.calls(since + timedelta(hours=1), 10)
    finally:
        await services.close()


@postgres_only  # a SQLite database is created from the models themselves
async def test_migrations_match_the_models(settings: Settings) -> None:
    """Alembic's head schema equals the ORM models (no drift between migrations and models)."""
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    for table in Base.metadata.sorted_tables:
        table.to_metadata(metadata, schema=SCHEMA, referred_schema_fn=lambda *_: SCHEMA)

    def diff(connection: Connection) -> list[Any]:
        context = MigrationContext.configure(
            connection,
            opts={
                "include_schemas": True,
                "include_name": lambda name, type_, _parent: type_ != "schema" or name == SCHEMA,
                "compare_type": True,
            },
        )
        return [d for d in compare_metadata(context, metadata) if "alembic_version" not in str(d)]

    engine = create_engine(settings)
    try:
        async with engine.connect() as conn:
            assert await conn.run_sync(diff) == []
    finally:
        await engine.dispose()


async def test_sketch_import_in_database(settings: Settings) -> None:
    """A hand-drawn SLD from upload to approved feeder, every record in the database (migration 0004)."""
    from gridwright.sketch.detect import StaticDetector
    from gridwright.sketch.service import SketchService
    from gridwright.sketch.store import JobStatus
    from gridwright.store.postgres_sketches import PostgresSketchStore
    from tests.fixtures.sketches import feeder_sketch

    services = build_services(settings)
    try:
        store = services.store
        assert isinstance(store, PostgresStore)
        sketch = feeder_sketch()
        service = SketchService(
            services, PostgresSketchStore(store.sessions), StaticDetector(sketch.detections)
        )
        job = await service.run((await service.create(sketch.png, "image/png", "sld.png")).id)
        assert job.status is JobStatus.NEEDS_REVIEW
        assert (await service.create(sketch.png, "image/png")).id == job.id
        view = await service.view(job.id)
        crossing = next(i for i in view.ir.issues if i.kind.value == "crossing")  # type: ignore[union-attr]
        await service.correct(
            job.id,
            [
                {"op": "resolve_issue", "issue_id": crossing.id, "join": True},
                {"op": "remove_equipment", "equipment_id": "E9"},
                {"op": "set_attribute", "equipment_id": "E6", "key": "kva", "value": 630},
                {"op": "accept_suggestions"},
            ],
        )
        result = await service.approve(job.id, accept_warnings=True)
        fresh = SketchService(services, PostgresSketchStore(store.sessions))  # another process reads it back
        stored = await fresh.store.get_job(job.id)
        assert stored.status is JobStatus.APPROVED and stored.feeder_code == result.feeder.code
        assert (await fresh.store.get_revision(job.id)).number == 2
        assert (await fresh.store.corrections(job.id))[0].corrections[0]["op"] == "resolve_issue"
        assert (await fresh.store.get_file(job.id, "original"))[1] == sketch.png
        assert (await services.networks.get(result.feeder.code)).summary()["transformers"] == 1
    finally:
        await services.close()


async def test_grid_round_trip(settings: Settings) -> None:
    from tests.unit.test_grid_model import FEEDER, grid, hierarchy

    engine = create_engine(settings)
    store = PostgresStore(engine, session_factory(engine))
    try:
        for entity in hierarchy_entities(hierarchy()):
            await store.save_entity(entity)
        assert (await store.hierarchy()).feeder(FEEDER).power_transformer_id == "T1"  # type: ignore[union-attr]
        await store.save_grid(grid())
        await store.save_grid(grid())  # idempotent
        full = await store.full_grid()
        assert full.counts() == grid().counts() and full.reference_errors() == []
        feeder, expected = await store.grid(feeder=FEEDER), grid().for_feeder(FEEDER)
        assert feeder.lv_segments == expected.lv_segments and feeder.lv_loads == expected.lv_loads
        assert {s.id for s in feeder.structures} == {"P1", "P2"}
        station = await store.grid(substation="RVS")
        assert station.power_transformers == grid().power_transformers and station.hv_segments
        assert len(await store.load_profiles([FEEDER])) == 2
        await store.delete_entity(Feeder, FEEDER)
        assert not (await store.full_grid()).lv_segments
    finally:
        await engine.dispose()


async def test_surroundings_and_revision(settings: Settings) -> None:
    """The 3D view reads the same from the database as from a workspace file, and learns of every change."""
    from tests.unit.test_grid_model import FEEDER, grid, hierarchy

    engine = create_engine(settings)
    store = PostgresStore(engine, session_factory(engine))
    try:
        for entity in hierarchy_entities(hierarchy()):
            await store.save_entity(entity)
        await store.save_grid(grid())
        nodes = [
            Node(id="N1", lonlat=(-48.001, -15.8), structure_id="UNUSED"),
            Node(id="N2", lonlat=(-48.0, -15.8)),
        ]
        await store.save_network(FeederNetwork(feeder_code=FEEDER, head_node_id="N1", nodes=nodes))
        (network,), around = await store.surroundings([FEEDER])
        assert network.nodes == nodes
        expected = grid().around({FEEDER: [(n.lonlat, n.structure_id) for n in nodes]}, {"RVS"})
        assert around == expected and around.hv_segments and around.lv_segments

        # The same revision after a restart; another one after each kind of change
        seen = [await store.revision()]
        assert await PostgresStore(engine, session_factory(engine)).revision() == seen[0]
        far = [Node(id="N1", lonlat=(-49.0, -15.8))]
        await store.save_network(FeederNetwork(feeder_code=FEEDER, head_node_id="N1", nodes=far))
        seen.append(await store.revision())
        assert not (await store.surroundings([FEEDER]))[1].hv_segments
        await store.save_grid(GridModel(structures=grid().structures))
        seen.append(await store.revision())
        await store.save_equipment(EquipmentLibrary(items=(await store.library()).items[:1]))
        seen.append(await store.revision())
        assert len(set(seen)) == 4
        with pytest.raises(NotFoundError):
            await store.surroundings(["NO-SUCH"])
    finally:
        await engine.dispose()


async def test_feeders_on_the_same_poles(settings: Settings) -> None:
    from tests.unit.test_grid_model import FEEDER, grid, hierarchy

    engine = create_engine(settings)
    try:
        for store in (PostgresStore(engine, session_factory(engine)), MemoryStore()):
            for entity in hierarchy_entities(hierarchy()):
                await store.save_entity(entity)
            await store.save_network(FeederNetwork(feeder_code=FEEDER, head_node_id=""))
            for code, pole in (("MV-THERE", "P1"), ("LV-THERE", None), ("ELSEWHERE", "UNUSED")):
                await store.save_entity(Feeder(code=code, name=code, substation_code="RVS"))
                node = Node(id="N1", lonlat=(-48.0, -15.8), structure_id=pole)
                await store.save_network(FeederNetwork(feeder_code=code, head_node_id="N1", nodes=[node]))
            (line,) = grid().lv_segments  # from P1 to P2
            other = line.model_copy(update={"id": "S2", "feeder_code": "LV-THERE", "from_structure": None})
            await store.save_grid(GridModel(structures=grid().structures, lv_segments=[line, other]))
            assert await store.sharing_poles(FEEDER) == ["LV-THERE", "MV-THERE"]
            assert await store.sharing_poles("LV-THERE") == [FEEDER]  # at P2
            assert await store.sharing_poles("MV-THERE") == [FEEDER]  # at P1
            assert await store.sharing_poles("ELSEWHERE") == []
    finally:
        await engine.dispose()


async def test_migration_0008_keeps_the_data(settings: Settings, cyme_result: CymeImportResult) -> None:
    """Down to 0007 (circle/division/sub-division) and up again: hierarchy and networks survive on both databases."""
    from alembic import command

    from gridwright.db.session import _alembic_config

    engine = create_engine(settings)
    sessions = session_factory(engine)

    def downgrade(connection: Connection) -> None:
        command.downgrade(_alembic_config(connection, None if SQLITE else SCHEMA), "0007_sld_document")  # type: ignore[arg-type]

    async def counts() -> list[int]:
        async with sessions() as s:
            tables = ("substation", "feeder", "node", "section", "device", "customer_load")
            return [(await s.execute(text(f"SELECT count(*) FROM {T(t)}"))).scalar_one() for t in tables]

    try:
        before = await counts()
        assert all(before)
        async with engine.connect() as conn:
            if SQLITE:
                await conn.exec_driver_sql("PRAGMA foreign_keys = OFF")
                await conn.commit()
            await conn.run_sync(downgrade)
            await conn.commit()
            if SQLITE:
                await conn.exec_driver_sql("PRAGMA foreign_keys = ON")
                await conn.commit()
        async with sessions() as s:
            sub_divisions = (await s.execute(text(f"SELECT code FROM {T('sub_division')}"))).scalars().all()
        assert "HILLTOP" in sub_divisions
        assert await counts() == before
        await migrate(engine, SCHEMA)
        assert await counts() == before
        async with sessions() as s:
            hierarchy = await repo.load_hierarchy(s)
            assert hierarchy.sub_regions == cyme_result.hierarchy.sub_regions
            assert hierarchy.integrity_errors() == []
    finally:
        await engine.dispose()
