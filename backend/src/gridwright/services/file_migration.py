"""One-off move of the database-less workspace (``backend/var``) into the database.

Copies ``workspace.nahb`` (hierarchy, networks, their diagrams, equipment library), ``threads.json`` (chats) and
``memories.json`` (long-term memory). Existing rows with the same keys are overwritten; the files are left
in place so the user can delete them after checking the result.
"""

from __future__ import annotations

import json
from pathlib import Path

from gridwright.agents.threads import Thread
from gridwright.config import Settings
from gridwright.core.logging import get_logger
from gridwright.db import grid_repository
from gridwright.db import repository as repo
from gridwright.db.session import create_engine, migrate, session_factory, transaction
from gridwright.knowledge.corpus import Chunk
from gridwright.knowledge.repository import Memory, PostgresKnowledgeRepository
from gridwright.store.postgres_threads import PostgresThreadStore

log = get_logger(__name__)


async def import_workspace_files(settings: Settings, var_dir: Path | None = None) -> dict[str, int]:
    from gridwright.formats.nahb import NahbKeyring, read_nahb

    var = var_dir or settings.workspace_file.parent
    engine = create_engine(settings)
    counts = {"feeders": 0, "diagrams": 0, "equipment": 0, "threads": 0, "memories": 0}
    try:
        await migrate(engine, settings.database_schema)
        sessions = session_factory(engine)
        workspace = var / settings.workspace_file.name
        if workspace.is_file():
            doc = read_nahb(workspace, keyring=NahbKeyring.from_settings(settings))
            async with transaction(sessions) as session:
                counts["equipment"] = await repo.upsert_equipment(session, doc.equipment.items)
                await repo.upsert_hierarchy(session, doc.hierarchy)
                for net in doc.networks:
                    await repo.replace_network(session, net)
                await grid_repository.save_grid(session, doc.grid)
                imported = {net.feeder_code for net in doc.networks}
                for diagram in doc.diagrams:
                    if diagram.feeder_code in imported:
                        await repo.save_diagram(session, diagram)
                        counts["diagrams"] += 1
            counts["feeders"] = len(doc.networks)
        threads_file = var / "threads.json"
        if threads_file.is_file():
            store = PostgresThreadStore(sessions)
            for raw in json.loads(threads_file.read_text(encoding="utf-8")).get("threads", []):
                await store.save(Thread.model_validate(raw), touch=False)
                counts["threads"] += 1
        memories_file = var / "memories.json"
        if memories_file.is_file():
            knowledge = PostgresKnowledgeRepository(sessions)
            known = {m.chunk.id for m in await knowledge.load_memories()}
            for raw in json.loads(memories_file.read_text(encoding="utf-8")):
                chunk = Chunk.model_validate(raw)
                if chunk.id not in known:
                    await knowledge.add_memory(Memory(chunk))  # embedded on the next knowledge build
                    counts["memories"] += 1
    finally:
        await engine.dispose()
    log.info("workspace files imported into the database", **counts)
    return counts
