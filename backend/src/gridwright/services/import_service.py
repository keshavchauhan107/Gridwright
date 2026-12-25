"""Persist a CYME import (equipment, hierarchy, networks) into PostgreSQL in one transaction."""

from __future__ import annotations

import datetime as dt

from gridwright.config import Settings
from gridwright.core.logging import get_logger
from gridwright.db import repository as repo
from gridwright.db.models import ImportJobRow
from gridwright.db.session import create_engine, session_factory, transaction
from gridwright.importers.cyme import CymeImportResult

log = get_logger(__name__)


async def persist_import(settings: Settings, result: CymeImportResult) -> dict[str, int]:
    engine = create_engine(settings)
    try:
        async with transaction(session_factory(engine)) as session:
            job = ImportJobRow(source=result.network_report.source, status="running")
            session.add(job)
            equipment = await repo.upsert_equipment(session, result.library.items)
            await repo.upsert_hierarchy(session, result.hierarchy)
            for net in result.networks:
                await repo.replace_network(session, net)
            counts = {
                "equipment": equipment,
                "feeders": len(result.networks),
                **{k: v for k, v in result.network_report.counts.items() if "." not in k},
            }
            job.status = "succeeded"
            job.finished_at = dt.datetime.now(dt.UTC)
            job.counts = counts
            job.report = {
                "equipment": result.equipment_report.model_dump(mode="json"),
                "network": result.network_report.model_dump(mode="json"),
            }
        log.info("import persisted", **counts)
        return counts
    finally:
        await engine.dispose()
