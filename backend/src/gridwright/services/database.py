"""Database startup: create/upgrade the schema and load the design profile from the database.

With a database (the default SQLite file, or PostgreSQL) the database is the only system of record. A new SQLite
database first adopts an existing database-less workspace (``backend/var``: workspace.nahb, threads.json,
memories.json); otherwise the CYME training data is imported on first start, and the design profile is learned
from it and stored as the ``design_profile`` document.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select

from gridwright.core.logging import get_logger
from gridwright.knowledge.repository import PostgresKnowledgeRepository
from gridwright.services.container import Services, load_profile
from gridwright.store.postgres import PostgresStore

log = get_logger(__name__)
PROFILE_KEY = "design_profile"


def postgres_store(services: Services) -> PostgresStore | None:
    return services.store if isinstance(services.store, PostgresStore) else None


async def prepare_database(services: Services) -> None:
    """Create the tables when ``database_auto_migrate`` is on; a new SQLite database adopts the workspace files."""
    store = postgres_store(services)
    if store is None:
        return
    if services.settings.database_auto_migrate:
        from gridwright.db.session import migrate

        await migrate(store.engine, services.settings.database_schema)
    await adopt_workspace_files(services, store)


async def adopt_workspace_files(services: Services, store: PostgresStore) -> dict[str, int] | None:
    """First start on SQLite: copy an existing database-less workspace into the empty database (once).

    The files stay where they are; ``backend/var/workspace.nahb`` remains a valid backup until deleted.
    """
    from gridwright.db.models import EquipmentRow, FeederRow

    settings = services.settings
    if not settings.database_is_sqlite or not settings.workspace_file.is_file():
        return None
    async with store.sessions() as session:
        feeders = (await session.execute(select(func.count()).select_from(FeederRow))).scalar_one()
        equipment = (await session.execute(select(func.count()).select_from(EquipmentRow))).scalar_one()
    if feeders or equipment:
        return None
    from gridwright.services.file_migration import import_workspace_files

    counts = await import_workspace_files(settings, settings.workspace_file.parent)
    log.info("workspace files adopted by the new SQLite database", **counts)
    return counts


async def learn_profile(services: Services) -> dict[str, Any]:
    """Learn the design profile from the networks in the store (the imported training data)."""
    from gridwright.knowledge.profile import build_design_profile

    store = services.store
    hierarchy = await store.hierarchy()
    networks = [await store.get_network(f.code) for f in hierarchy.feeders]
    networks = [n for n in networks if n.sections]
    if not networks:
        return {}
    return build_design_profile(networks, await store.library(), source="training data (database)")


async def load_database_profile(services: Services) -> None:
    """Use the stored design profile; learn and store it on first start."""
    store = postgres_store(services)
    if store is None:
        return
    repo = PostgresKnowledgeRepository(store.sessions)
    profile = await repo.get_document(PROFILE_KEY)
    if profile is None:
        profile = await learn_profile(services) or load_profile(
            services.settings.knowledge_dir / "design_profile.json"
        )
        if profile:
            await repo.put_document(PROFILE_KEY, profile)
            log.info("design profile stored in the database", feeders=profile.get("feeders"))
    services.apply_profile(profile or {})
