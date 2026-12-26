"""Persistence of the grid around the feeders (``gridwright.domain.grid``)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete, insert, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from gridwright.db.dialect import batch_rows
from gridwright.db.models import (
    HvLineRow,
    HvSegmentRow,
    LoadProfileRow,
    LvLoadRow,
    LvSegmentRow,
    NodeRow,
    PowerTransformerRow,
    StructureRow,
    SubstationEquipmentRow,
)
from gridwright.domain.grid import (
    GridModel,
    HvLine,
    HvSegment,
    LoadProfile,
    LvLoad,
    LvSegment,
    PowerTransformer,
    Structure,
    SubstationEquipment,
)

CHUNK = 5_000

# GridModel field -> (row, record), parents before children.
TABLES: dict[str, tuple[Any, Any]] = {
    "structures": (StructureRow, Structure),
    "power_transformers": (PowerTransformerRow, PowerTransformer),
    "substation_equipment": (SubstationEquipmentRow, SubstationEquipment),
    "hv_lines": (HvLineRow, HvLine),
    "hv_segments": (HvSegmentRow, HvSegment),
    "lv_segments": (LvSegmentRow, LvSegment),
    "lv_loads": (LvLoadRow, LvLoad),
    "load_profiles": (LoadProfileRow, LoadProfile),
}


def _to_row(record: Any) -> dict[str, Any]:
    data = record.model_dump(mode="json")
    if "lonlat" in data:
        lonlat = data.pop("lonlat")
        data["lon"], data["lat"] = lonlat if lonlat else (None, None)
    return dict(data)


def _to_record(row: Any, record: Any) -> Any:
    names = set(record.model_fields)
    data = {c.key: getattr(row, c.key) for c in row.__table__.columns if c.key in names}
    if "lonlat" in names:
        data["lonlat"] = (row.lon, row.lat) if row.lon is not None and row.lat is not None else None
    return record.model_validate(data)


async def _ids_present(session: AsyncSession, column: Any, ids: list[str]) -> list[Any]:
    """Rows of ``column``'s table whose value is in ``ids``, read in batches."""
    rows: list[Any] = []
    for i in range(0, len(ids), CHUNK):
        rows += (await session.scalars(select(column.class_).where(column.in_(ids[i : i + CHUNK])))).all()
    return rows


async def clear_grid(session: AsyncSession) -> None:
    for row, _ in reversed(TABLES.values()):
        await session.execute(delete(row))


async def save_grid(session: AsyncSession, grid: GridModel) -> dict[str, int]:
    """Add the records, replacing those with the same key (substations and feeders must exist)."""
    for name, (row, _) in TABLES.items():
        rows = [_to_row(r) for r in getattr(grid, name)]
        if not rows:
            continue
        keys = [c.key for c in row.__table__.primary_key.columns]
        if len(keys) == 1:
            column, ids = getattr(row, keys[0]), [r[keys[0]] for r in rows]
            for i in range(0, len(ids), CHUNK):
                await session.execute(delete(row).where(column.in_(ids[i : i + CHUNK])))
        elif name == "lv_loads":
            await session.execute(delete(row).where(row.feeder_code.in_({r["feeder_code"] for r in rows})))
        else:
            await session.execute(delete(row).where(row.owner.in_({r["owner"] for r in rows})))
        size = batch_rows(session, len(rows[0]), CHUNK)
        for i in range(0, len(rows), size):
            await session.execute(insert(row), rows[i : i + size])
    return grid.counts()


async def _records(session: AsyncSession, name: str, *where: Any) -> list[Any]:
    row, record = TABLES[name]
    stmt = select(row).where(*where).order_by(*row.__table__.primary_key.columns)
    return [_to_record(r, record) for r in (await session.scalars(stmt)).all()]


async def _with_structures(session: AsyncSession, grid: GridModel, extra: set[str]) -> GridModel:
    ids = sorted(extra | grid.structure_ids())
    grid.structures = [_to_record(r, Structure) for r in await _ids_present(session, StructureRow.id, ids)]
    return grid


async def load_grid(
    session: AsyncSession, substation: str | None = None, feeder: str | None = None
) -> GridModel:
    """The part of the grid at a feeder or a substation; without either, the grid above all feeders."""
    if feeder is not None:
        nodes = await session.scalars(
            select(NodeRow.structure_id)
            .where(NodeRow.feeder_code == feeder, NodeRow.structure_id.is_not(None))
            .distinct()
        )
        used = {i for i in nodes.all() if i}
        profile = or_(LoadProfileRow.owner_kind == "consumer_class", LoadProfileRow.owner == feeder)
        grid = GridModel(
            lv_segments=await _records(session, "lv_segments", LvSegmentRow.feeder_code == feeder),
            lv_loads=await _records(session, "lv_loads", LvLoadRow.feeder_code == feeder),
            load_profiles=await _records(session, "load_profiles", profile),
        )
        return await _with_structures(session, grid, used)
    if substation is not None:
        # The list of substations is an array on PostgreSQL and JSON on SQLite; there are few lines: filter here.
        lines = [ln for ln in await _records(session, "hv_lines") if substation in ln.substation_codes]
        grid = GridModel(
            power_transformers=await _records(
                session, "power_transformers", PowerTransformerRow.substation_code == substation
            ),
            substation_equipment=await _records(
                session, "substation_equipment", SubstationEquipmentRow.substation_code == substation
            ),
            hv_lines=lines,
            hv_segments=await _records(
                session, "hv_segments", HvSegmentRow.line_id.in_([ln.id for ln in lines])
            ),
        )
        return await _with_structures(session, grid, set())
    names = ("power_transformers", "substation_equipment", "hv_lines", "hv_segments")
    return GridModel(**{n: await _records(session, n) for n in names})


async def load_profiles(session: AsyncSession, owners: list[str]) -> list[LoadProfile]:
    where = or_(LoadProfileRow.owner_kind == "consumer_class", LoadProfileRow.owner.in_(owners))
    return await _records(session, "load_profiles", where)


async def load_all(session: AsyncSession) -> GridModel:
    """The whole grid model (file export)."""
    return GridModel(**{name: await _records(session, name) for name in TABLES})
