"""Persistence of the grid around the feeders (``gridwright.domain.grid``)."""

from __future__ import annotations

from collections.abc import Sequence
from functools import lru_cache
from typing import Any

from pydantic import TypeAdapter
from sqlalchemy import delete, func, insert, or_, select, union
from sqlalchemy.ext.asyncio import AsyncSession

from gridwright.db.dialect import batch_rows, from_json, rows_json
from gridwright.db.models import (
    FeederRow,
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
from gridwright.db.repository import mark_feeders_changed
from gridwright.domain.grid import (
    NEARBY_DEG,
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


@lru_cache
def _reader(record: Any) -> TypeAdapter[list[Any]]:
    return TypeAdapter(list[record])


async def clear_grid(session: AsyncSession) -> None:
    for row, _ in reversed(TABLES.values()):
        await session.execute(delete(row))
    await mark_feeders_changed(session)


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
    await mark_feeders_changed(session)
    return grid.counts()


async def _records(session: AsyncSession, name: str, *where: Any) -> list[Any]:
    """The matching records. A feeder has thousands: as one JSON value they are read several times faster than as
    row objects."""
    row, record = TABLES[name]
    fields = [c.key for c in row.__table__.columns if c.key in {*record.model_fields, "lon", "lat"}]
    columns, order = (
        [getattr(row, f) for f in fields],
        [getattr(row, c.key) for c in row.__table__.primary_key],
    )
    found = from_json(await session.scalar(select(rows_json(session, columns, order, *where))))
    rows = [dict(zip(fields, values, strict=True)) for values in found]
    if "lonlat" in record.model_fields:
        for r in rows:
            lon, lat = r.pop("lon"), r.pop("lat")
            r["lonlat"] = (lon, lat) if lon is not None and lat is not None else None
    return _reader(record).validate_python(rows)


def _hold(row: Any, *where: Any) -> list[Any]:
    """Queries for the ids of the structures that lines (``row``) hang on."""
    return [select(end).where(*where) for end in (row.from_structure, row.to_structure)]


async def _structures(session: AsyncSession, *used: Any) -> list[Structure]:
    return await _records(session, "structures", StructureRow.id.in_(union(*used)))


async def load_grid(
    session: AsyncSession, substation: str | None = None, feeder: str | None = None
) -> GridModel:
    """The part of the grid at a feeder or a substation; without either, the grid above all feeders."""
    if feeder is not None:
        profile = or_(LoadProfileRow.owner_kind == "consumer_class", LoadProfileRow.owner == feeder)
        low_voltage, loads = LvSegmentRow.feeder_code == feeder, LvLoadRow.feeder_code == feeder
        return GridModel(
            structures=await _structures(
                session,
                select(NodeRow.structure_id).where(NodeRow.feeder_code == feeder),
                *_hold(LvSegmentRow, low_voltage),
                select(LvLoadRow.structure_id).where(loads),
            ),
            lv_segments=await _records(session, "lv_segments", low_voltage),
            lv_loads=await _records(session, "lv_loads", loads),
            load_profiles=await _records(session, "load_profiles", profile),
        )
    if substation is not None:
        # The list of substations is an array on PostgreSQL and JSON on SQLite; there are few lines: filter here.
        lines = [ln for ln in await _records(session, "hv_lines") if substation in ln.substation_codes]
        reach = HvSegmentRow.line_id.in_([ln.id for ln in lines])
        return GridModel(
            structures=await _structures(session, *_hold(HvSegmentRow, reach)),
            power_transformers=await _records(
                session, "power_transformers", PowerTransformerRow.substation_code == substation
            ),
            substation_equipment=await _records(
                session, "substation_equipment", SubstationEquipmentRow.substation_code == substation
            ),
            hv_lines=lines,
            hv_segments=await _records(session, "hv_segments", reach),
        )
    names = ("power_transformers", "substation_equipment", "hv_lines", "hv_segments")
    return GridModel(**{n: await _records(session, n) for n in names})


async def load_surroundings(session: AsyncSession, feeders: Sequence[str]) -> GridModel:
    """What stands around some feeders, see :meth:`GridModel.around`."""
    here = NodeRow.feeder_code.in_(feeders)
    ends = (func.min(NodeRow.lon), func.min(NodeRow.lat), func.max(NodeRow.lon), func.max(NodeRow.lat))
    box: Any = (await session.execute(select(*ends).where(here))).one()
    low_voltage = LvSegmentRow.feeder_code.in_(feeders)
    used = [select(NodeRow.structure_id).where(here), *_hold(LvSegmentRow, low_voltage)]
    segments: list[HvSegment] = []
    if box[0] is not None:  # some node has a place
        west, south, east, north = box
        near = select(StructureRow.id).where(
            StructureRow.lon.between(west - NEARBY_DEG, east + NEARBY_DEG),
            StructureRow.lat.between(south - NEARBY_DEG, north + NEARBY_DEG),
        )
        passing = or_(HvSegmentRow.from_structure.in_(near), HvSegmentRow.to_structure.in_(near))
        segments = await _records(session, "hv_segments", passing)
        used += _hold(HvSegmentRow, passing)
    substations = select(FeederRow.substation_code).where(FeederRow.code.in_(feeders))
    return GridModel(
        structures=await _structures(session, *used),
        lv_segments=await _records(session, "lv_segments", low_voltage),
        power_transformers=await _records(
            session, "power_transformers", PowerTransformerRow.substation_code.in_(substations)
        ),
        substation_equipment=await _records(
            session, "substation_equipment", SubstationEquipmentRow.substation_code.in_(substations)
        ),
        hv_lines=await _records(session, "hv_lines", HvLineRow.id.in_({s.line_id for s in segments})),
        hv_segments=segments,
    )


async def sharing_poles(session: AsyncSession, feeder: str) -> list[str]:
    """The other feeders with lines on poles of this one."""
    used: list[tuple[Any, Any]] = [
        (NodeRow, NodeRow.structure_id),
        (LvSegmentRow, LvSegmentRow.from_structure),
        (LvSegmentRow, LvSegmentRow.to_structure),
    ]
    own = union(*(select(pole).where(row.feeder_code == feeder) for row, pole in used))
    others = (select(row.feeder_code).where(row.feeder_code != feeder, pole.in_(own)) for row, pole in used)
    return sorted((await session.scalars(union(*others))).all())


async def load_profiles(session: AsyncSession, owners: list[str]) -> list[LoadProfile]:
    where = or_(LoadProfileRow.owner_kind == "consumer_class", LoadProfileRow.owner.in_(owners))
    return await _records(session, "load_profiles", where)


async def load_all(session: AsyncSession) -> GridModel:
    """The whole grid model (file export)."""
    return GridModel(**{name: await _records(session, name) for name in TABLES})
