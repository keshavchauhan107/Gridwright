"""Persist an import (equipment, hierarchy, networks, grid) into the database in one transaction."""

from __future__ import annotations

import datetime as dt

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from gridwright.config import Settings
from gridwright.core.logging import get_logger
from gridwright.db import repository as repo
from gridwright.db.grid_repository import clear_grid, save_grid
from gridwright.db.models import (
    EditCommandRow,
    EquipmentRow,
    FeederRow,
    ImportJobRow,
    KbDocumentRow,
    RegionRow,
    SldDiagramRow,
    SubRegionRow,
    SubstationRow,
    ValidationRunRow,
)
from gridwright.db.session import create_engine, session_factory, transaction
from gridwright.formats.nahb import NahbDocument
from gridwright.importers.cyme import CymeImportResult
from gridwright.importers.report import ImportReport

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


async def clear_networks(session: AsyncSession) -> None:
    """Remove every network and what was derived from it: hierarchy, equipment, diagrams, edit history, checks and
    the learned design profile. Chats, memories, sketches and the rule book stay."""
    await clear_grid(session)
    for row in (
        ValidationRunRow,
        EditCommandRow,
        SldDiagramRow,
        FeederRow,  # nodes, sections, devices and loads go with it
        SubstationRow,
        SubRegionRow,
        RegionRow,
        EquipmentRow,
    ):
        await session.execute(delete(row))
    await session.execute(delete(KbDocumentRow).where(KbDocumentRow.key == "design_profile"))


async def persist_document(
    settings: Settings, document: NahbDocument, report: ImportReport, *, replace: bool = False
) -> dict[str, int]:
    """Store a checked import (``gridwright-etl``) in one transaction.

    With ``replace`` it becomes the only network in the database, and the design profile is learned from it."""
    from gridwright.knowledge.profile import build_design_profile

    engine = create_engine(settings)
    try:
        async with transaction(session_factory(engine)) as session:
            if replace:
                await clear_networks(session)
            job = ImportJobRow(source=report.source, status="running")
            session.add(job)
            await repo.upsert_equipment(session, document.equipment.items)
            await repo.upsert_hierarchy(session, document.hierarchy)
            for net in document.networks:
                await repo.replace_network(session, net)
            await save_grid(session, document.grid)
            for diagram in document.diagrams:
                await repo.save_diagram(session, diagram, actor="import")
            if replace:
                profile = build_design_profile(document.networks, document.equipment, source=report.source)
                session.add(KbDocumentRow(key="design_profile", content=profile))
            job.status = "succeeded"
            job.finished_at = dt.datetime.now(dt.UTC)
            job.counts = report.counts
            job.report = {"network": report.model_dump(mode="json")}
        log.info("import persisted", replace=replace, **report.counts)
        return dict(report.counts)
    finally:
        await engine.dispose()
