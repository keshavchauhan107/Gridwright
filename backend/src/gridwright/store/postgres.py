"""SQL store (production adapter): PostgreSQL or SQLite through SQLAlchemy (ADR 0015)."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridwright.core.errors import NotFoundError
from gridwright.db import grid_repository
from gridwright.db import repository as repo
from gridwright.db.models import (
    EditCommandRow,
    FeederRow,
    NodeRow,
    RegionRow,
    SubRegionRow,
    SubstationRow,
)
from gridwright.db.session import transaction
from gridwright.domain.equipment import EquipmentLibrary
from gridwright.domain.grid import GridModel, LoadProfile
from gridwright.domain.hierarchy import Feeder, Hierarchy, Region, SubRegion, Substation
from gridwright.domain.network import FeederNetwork
from gridwright.sld.document import DiagramFile
from gridwright.store.base import CommandRecord, HierarchyEntity

_ROWS: dict[type, Any] = {
    Region: RegionRow,
    SubRegion: SubRegionRow,
    Substation: SubstationRow,
    Feeder: FeederRow,
}
_ATTR: dict[type, str] = {
    Region: "regions",
    SubRegion: "sub_regions",
    Substation: "substations",
    Feeder: "feeders",
}


class PostgresStore:
    def __init__(self, engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.engine = engine
        self.sessions = sessions
        self._library: EquipmentLibrary | None = None
        self._overview: tuple[str, dict[str, Any]] | None = None
        self._overview_lock = asyncio.Lock()

    async def hierarchy(self) -> Hierarchy:
        async with self.sessions() as session:
            return await repo.load_hierarchy(session)

    async def save_entity(self, entity: HierarchyEntity) -> None:
        async with transaction(self.sessions) as session:
            await repo.upsert_hierarchy(session, Hierarchy(**{_ATTR[type(entity)]: [entity]}))

    async def delete_entity(self, kind: type[HierarchyEntity], code: str) -> None:
        row = _ROWS[kind]
        async with transaction(self.sessions) as session:
            result = await session.execute(delete(row).where(row.code == code))
            if result.rowcount == 0:  # type: ignore[attr-defined]
                raise NotFoundError(f"{kind.__name__} {code!r} does not exist")

    async def get_network(self, feeder_code: str) -> FeederNetwork:
        async with self.sessions() as session:
            return await repo.load_network(session, feeder_code)

    async def save_network(self, net: FeederNetwork) -> None:
        async with transaction(self.sessions) as session:
            await repo.replace_network(session, net)

    async def get_diagram(self, feeder_code: str) -> DiagramFile | None:
        async with self.sessions() as session:
            return await repo.load_diagram(session, feeder_code)

    async def save_diagram(self, diagram: DiagramFile) -> None:
        async with transaction(self.sessions) as session:
            await repo.save_diagram(session, diagram)

    async def node_index(self) -> dict[str, set[str]]:
        async with self.sessions() as session:
            rows = (await session.execute(select(NodeRow.feeder_code, NodeRow.id))).all()
        index: dict[str, set[str]] = {}
        for feeder_code, node_id in rows:
            index.setdefault(feeder_code, set()).add(node_id)
        return index

    async def revision(self) -> str:
        async with self.sessions() as session:
            return await repo.network_fingerprint(session)

    async def network_extent(self) -> dict[str, tuple[int, int]]:
        """One grouped statement for every feeder (per-feeder round trips are too slow on a remote server)."""
        async with self.sessions() as session:
            rows = (
                await session.execute(
                    select(NodeRow.feeder_code, func.count(), func.count(NodeRow.lon)).group_by(
                        NodeRow.feeder_code
                    )
                )
            ).all()
        return {code: (int(nodes), int(located)) for code, nodes, located in rows}

    async def overview(self) -> tuple[str | None, dict[str, Any]]:
        """Cached until a feeder changes: a fingerprint query (one round trip) decides whether to rebuild."""
        async with self._overview_lock, self.sessions() as session:
            fingerprint = await repo.network_fingerprint(session)
            if self._overview is None or self._overview[0] != fingerprint:
                self._overview = (fingerprint, await repo.load_overview(session))
            return self._overview

    async def grid(self, *, substation: str | None = None, feeder: str | None = None) -> GridModel:
        async with self.sessions() as session:
            return await grid_repository.load_grid(session, substation, feeder)

    async def surroundings(self, feeders: Sequence[str]) -> tuple[list[FeederNetwork], GridModel]:
        async with self.sessions() as session:
            networks = [await repo.load_network(session, code) for code in feeders]
            return networks, await grid_repository.load_surroundings(session, feeders)

    async def sharing_poles(self, feeder_code: str) -> list[str]:
        async with self.sessions() as session:
            return await grid_repository.sharing_poles(session, feeder_code)

    async def full_grid(self) -> GridModel:
        async with self.sessions() as session:
            return await grid_repository.load_all(session)

    async def save_grid(self, grid: GridModel) -> None:
        async with transaction(self.sessions) as session:
            await grid_repository.save_grid(session, grid)

    async def load_profiles(self, feeders: list[str]) -> list[LoadProfile]:
        async with self.sessions() as session:
            return await grid_repository.load_profiles(session, feeders)

    async def library(self) -> EquipmentLibrary:
        if self._library is None:
            async with self.sessions() as session:
                self._library = EquipmentLibrary(items=await repo.list_equipment(session, limit=100_000))
        return self._library

    async def save_equipment(self, library: EquipmentLibrary) -> None:
        async with transaction(self.sessions) as session:
            await repo.upsert_equipment(session, library.items)
        self._library = None

    async def append_commands(self, record: CommandRecord) -> CommandRecord:
        async with transaction(self.sessions) as session:
            row = EditCommandRow(
                feeder_code=record.feeder_code,
                thread_id=record.thread_id,
                actor=record.actor,
                command={"summary": record.summary, "commands": record.commands},
                inverse={"commands": record.inverse},
            )
            session.add(row)
            await session.flush()
            return record.model_copy(update={"id": row.id, "created_at": row.created_at or record.created_at})

    async def history(self, feeder_code: str, limit: int = 50) -> list[CommandRecord]:
        async with self.sessions() as session:
            rows = (
                await session.scalars(
                    select(EditCommandRow)
                    .where(EditCommandRow.feeder_code == feeder_code)
                    .order_by(EditCommandRow.id.desc())
                    .limit(limit)
                )
            ).all()
        return [
            CommandRecord(
                id=r.id,
                feeder_code=r.feeder_code or "",
                thread_id=r.thread_id,
                actor=r.actor,
                summary=r.command.get("summary", ""),
                commands=r.command.get("commands", []),
                inverse=(r.inverse or {}).get("commands", []),
                created_at=r.created_at,
                undone=bool(r.command.get("undone")),
            )
            for r in rows
        ]

    async def mark_undone(self, record_id: int) -> None:
        async with transaction(self.sessions) as session:
            row = await session.get(EditCommandRow, record_id)
            if row is not None:
                await session.execute(
                    update(EditCommandRow)
                    .where(EditCommandRow.id == record_id)
                    .values(command={**row.command, "undone": True})
                )

    async def close(self) -> None:
        await self.engine.dispose()
