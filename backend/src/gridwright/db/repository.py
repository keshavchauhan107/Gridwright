"""Persistence of domain objects. Converts between Pydantic domain models and database rows.

Writes use bulk Core statements (fast for imports with tens of thousands of rows); reads rebuild
complete domain objects so services never see ORM rows.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from typing import Any

from sqlalchemy import JSON, aggregate_order_by, delete, func, insert, literal_column, null, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from gridwright.core.errors import NotFoundError
from gridwright.db.dialect import batch_rows, insert_for, is_sqlite
from gridwright.db.models import (
    CustomerLoadRow,
    DeviceRow,
    EquipmentRow,
    FeederRow,
    NodeRow,
    RegionRow,
    SectionRow,
    SldDiagramRow,
    SubRegionRow,
    SubstationRow,
)
from gridwright.domain.enums import (
    DesignStatus,
    DeviceLocation,
    DeviceType,
    EquipmentType,
    NetworkMode,
    Phase,
    SwitchState,
)
from gridwright.domain.equipment import Equipment
from gridwright.domain.hierarchy import Feeder, Hierarchy, Region, SubRegion, Substation
from gridwright.domain.network import CustomerLoad, Device, FeederNetwork, Node, Section, Source
from gridwright.sld.document import COORDINATE_SYSTEM_ID, FORMAT, FORMAT_VERSION, DiagramFile
from gridwright.sld.render import load_document

CHUNK = 5_000


def _chunks(rows: list[dict[str, Any]], size: int = CHUNK) -> Iterable[list[dict[str, Any]]]:
    for i in range(0, len(rows), size):
        yield rows[i : i + size]


async def _upsert(session: AsyncSession, model: Any, rows: list[dict[str, Any]], keys: list[str]) -> None:
    if not rows:
        return
    for chunk in _chunks(rows, batch_rows(session, len(rows[0]), CHUNK)):
        stmt = insert_for(session, model).values(chunk)
        update_cols = {c: stmt.excluded[c] for c in chunk[0] if c not in keys}
        stmt = (
            stmt.on_conflict_do_update(index_elements=keys, set_=update_cols)
            if update_cols
            else stmt.on_conflict_do_nothing(index_elements=keys)
        )
        await session.execute(stmt)


async def _insert(session: AsyncSession, model: Any, rows: list[dict[str, Any]]) -> None:
    for chunk in _chunks(rows):
        await session.execute(insert(model), chunk)


# --------------------------------------------------------------------------- equipment
async def upsert_equipment(session: AsyncSession, items: Iterable[Equipment]) -> int:
    rows = [
        {
            "type": e.type.value,
            "id": e.id,
            "description": e.description,
            "rated_kv": e.rated_kv,
            "phases": e.phases,
            "rated_current_a": e.rated_current_a,
            "rated_kva": e.rated_kva,
            "params": e.params,
            "raw": e.raw,
            "source": e.source,
        }
        for e in items
    ]
    if rows:
        await _upsert(session, EquipmentRow, rows, ["type", "id"])
    return len(rows)


def _equipment(row: EquipmentRow) -> Equipment:
    return Equipment(
        type=EquipmentType(row.type),
        id=row.id,
        description=row.description,
        rated_kv=row.rated_kv,
        phases=row.phases,
        rated_current_a=row.rated_current_a,
        rated_kva=row.rated_kva,
        params=row.params,
        raw=row.raw,
        source=row.source,
    )


async def list_equipment(
    session: AsyncSession,
    type_: EquipmentType | None = None,
    query: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[Equipment]:
    stmt = select(EquipmentRow).order_by(EquipmentRow.type, EquipmentRow.id).limit(limit).offset(offset)
    if type_ is not None:
        stmt = stmt.where(EquipmentRow.type == type_.value)
    if query:
        stmt = stmt.where(EquipmentRow.id.ilike(f"%{query}%"))
    return [_equipment(r) for r in (await session.scalars(stmt)).all()]


# --------------------------------------------------------------------------- hierarchy
async def upsert_hierarchy(session: AsyncSession, h: Hierarchy) -> None:
    def base(e: Any) -> dict[str, Any]:
        return {"code": e.code, "name": e.name, "aliases": list(e.aliases)}

    if h.regions:
        await _upsert(session, RegionRow, [base(c) for c in h.regions], ["code"])
    if h.sub_regions:
        await _upsert(
            session,
            SubRegionRow,
            [{**base(d), "region_code": d.region_code} for d in h.sub_regions],
            ["code"],
        )
    if h.substations:
        await _upsert(
            session,
            SubstationRow,
            [
                {
                    **base(s),
                    "sub_region_code": s.sub_region_code,
                    "voltage_primary_kv": s.voltage_primary_kv,
                    "voltage_secondary_kv": s.voltage_secondary_kv,
                    "lon": s.location[0] if s.location else None,
                    "lat": s.location[1] if s.location else None,
                    "source_equipment_ids": list(s.source_equipment_ids),
                    "capacity_mva": s.capacity_mva,
                }
                for s in h.substations
            ],
            ["code"],
        )
    if h.feeders:
        await _upsert(
            session,
            FeederRow,
            [
                {
                    **base(f),
                    "substation_code": f.substation_code,
                    "voltage_kv": f.voltage_kv,
                    "mode": f.mode.value,
                    "status": f.status.value,
                    "power_transformer_id": f.power_transformer_id,
                }
                for f in h.feeders
            ],
            ["code"],
        )


async def load_hierarchy(session: AsyncSession) -> Hierarchy:
    """All four levels in one round trip (see ``_rows_json``)."""
    c, dv, ss, f = RegionRow, SubRegionRow, SubstationRow, FeederRow
    row = (
        await session.execute(
            select(
                _rows_json(session, [c.code, c.name, c.aliases], [c.code]),
                _rows_json(session, [dv.code, dv.name, dv.aliases, dv.region_code], [dv.code]),
                _rows_json(
                    session,
                    [
                        ss.code,
                        ss.name,
                        ss.aliases,
                        ss.sub_region_code,
                        ss.voltage_primary_kv,
                        ss.voltage_secondary_kv,
                        ss.lon,
                        ss.lat,
                        ss.source_equipment_ids,
                        ss.capacity_mva,
                    ],
                    [ss.code],
                ),
                _rows_json(
                    session,
                    [
                        f.code,
                        f.name,
                        f.aliases,
                        f.substation_code,
                        f.voltage_kv,
                        f.mode,
                        f.status,
                        f.power_transformer_id,
                    ],
                    [f.code],
                ),
            )
        )
    ).one()
    regions, sub_regions, substations, feeders = (_json(v) for v in row)
    return Hierarchy(
        regions=[
            Region(code=code, name=name, aliases=tuple(aliases or ())) for code, name, aliases in regions
        ],
        sub_regions=[
            SubRegion(code=code, name=name, aliases=tuple(aliases or ()), region_code=parent)
            for code, name, aliases, parent in sub_regions
        ],
        substations=[
            Substation(
                code=code,
                name=name,
                aliases=tuple(aliases or ()),
                sub_region_code=parent,
                voltage_primary_kv=kv1,
                voltage_secondary_kv=kv2,
                location=(lon, lat) if lon is not None and lat is not None else None,
                source_equipment_ids=tuple(sources or ()),
                capacity_mva=mva,
            )
            for code, name, aliases, parent, kv1, kv2, lon, lat, sources, mva in sorted(
                substations, key=lambda r: r[0]
            )
        ],
        feeders=[
            Feeder(
                code=code,
                name=name,
                aliases=tuple(aliases or ()),
                substation_code=parent,
                voltage_kv=kv,
                mode=NetworkMode(mode),
                status=DesignStatus(status),
                power_transformer_id=transformer,
            )
            for code, name, aliases, parent, kv, mode, status, transformer in feeders
        ],
    )


# --------------------------------------------------------------------------- networks
async def replace_network(session: AsyncSession, net: FeederNetwork) -> None:
    """Replace the full content of one feeder (the feeder row must exist)."""
    feeder = await session.get(FeederRow, net.feeder_code)
    if feeder is None:
        raise NotFoundError(f"Feeder {net.feeder_code!r} does not exist")
    for model in (CustomerLoadRow, DeviceRow, SectionRow, NodeRow):
        await session.execute(delete(model).where(model.feeder_code == net.feeder_code))
    feeder.head_node_id = net.head_node_id
    feeder.source = net.source.model_dump(mode="json") if net.source else None
    feeder.version = (feeder.version or 0) + 1

    code = net.feeder_code
    await _insert(
        session,
        NodeRow,
        [
            {
                "feeder_code": code,
                "id": n.id,
                "lon": n.lonlat[0] if n.lonlat else None,
                "lat": n.lonlat[1] if n.lonlat else None,
                "label": n.label,
                "structure_id": n.structure_id,
            }
            for n in net.nodes
        ],
    )
    await _insert(
        session,
        SectionRow,
        [
            {
                "feeder_code": code,
                "id": s.id,
                "from_node": s.from_node,
                "to_node": s.to_node,
                "phase": s.phase.value,
                "vertices": [list(v) for v in s.vertices] or None,
            }
            for s in net.sections
        ],
    )
    await _insert(
        session,
        DeviceRow,
        [
            {
                "feeder_code": code,
                "type": d.type.value,
                "id": d.id,
                "section_id": d.section_id,
                "location": d.location.value,
                "equipment_id": d.equipment_id,
                "phase": d.phase.value if d.phase else None,
                "state": d.state.value,
                "length_m": d.length_m,
                "normal_feeding_node": d.normal_feeding_node,
                "label": d.label,
                "attributes": d.attributes,
            }
            for d in net.devices
        ],
    )
    await _insert(
        session,
        CustomerLoadRow,
        [
            {
                "feeder_code": code,
                "device_id": ld.device_id,
                "customer_id": ld.customer_id,
                "consumer_class": ld.consumer_class,
                "kva": ld.kva,
                "power_factor_pct": ld.power_factor_pct,
                "phase": ld.phase.value,
                "load_year": ld.load_year,
                "customers": ld.customers,
                "energy_kwh_year": ld.energy_kwh_year,
            }
            for ld in net.loads
        ],
    )


def _rows_json(session: AsyncSession, columns: list[Any], order_by: list[Any], *where: Any) -> Any:
    """Scalar subquery: the selected columns of every matching row as one JSON array of arrays.

    Lets a single statement return a feeder (or the hierarchy) with all its child rows, so a read costs
    one database round trip instead of one per table (the database may be far away: ~0.5 s per trip).
    PostgreSQL: ``json_agg(json_build_array(...) ORDER BY ...)``; SQLite: ``json_group_array(json_array(...)
    ORDER BY ...)``, with JSON columns passed through ``json()`` so they nest instead of becoming strings.
    """
    empty: Any
    if is_sqlite(session):
        row = func.json_array(
            *(func.json(c) if isinstance(getattr(c, "type", None), JSON) else c for c in columns)
        )
        agg, empty = aggregate_order_by(func.json_group_array(row), *order_by), literal_column("'[]'")
    else:
        row = func.json_build_array(*columns)
        agg, empty = aggregate_order_by(func.json_agg(row), *order_by), text("'[]'::json")
    return select(func.coalesce(agg, empty)).where(*where).scalar_subquery()


def _json(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


async def load_network(session: AsyncSession, feeder_code: str) -> FeederNetwork:
    n, s, d, ld = NodeRow, SectionRow, DeviceRow, CustomerLoadRow
    stmt = select(
        FeederRow.head_node_id,
        FeederRow.source,
        _rows_json(
            session, [n.id, n.lon, n.lat, n.label, n.structure_id], [n.id], n.feeder_code == feeder_code
        ),
        _rows_json(
            session, [s.id, s.from_node, s.to_node, s.phase, s.vertices], [s.id], s.feeder_code == feeder_code
        ),
        _rows_json(
            session,
            [
                d.id,
                d.type,
                d.section_id,
                d.location,
                d.equipment_id,
                d.phase,
                d.state,
                d.length_m,
                d.normal_feeding_node,
                d.label,
                d.attributes,
            ],
            [d.type, d.id],
            d.feeder_code == feeder_code,
        ),
        _rows_json(
            session,
            [
                ld.device_id,
                ld.customer_id,
                ld.consumer_class,
                ld.kva,
                ld.power_factor_pct,
                ld.phase,
                ld.load_year,
                ld.customers,
                ld.energy_kwh_year,
            ],
            [ld.device_id, ld.customer_id],
            ld.feeder_code == feeder_code,
        ),
    ).where(FeederRow.code == feeder_code)
    row = (await session.execute(stmt)).first()
    if row is None:
        raise NotFoundError(f"Feeder {feeder_code!r} does not exist")
    head, source, nodes, sections, devices, loads = row
    return FeederNetwork(
        feeder_code=feeder_code,
        head_node_id=head or "",
        source=Source.model_validate(source) if source else None,
        nodes=[
            Node(
                id=nid,
                lonlat=(lon, lat) if lon is not None and lat is not None else None,
                label=label,
                structure_id=structure,
            )
            for nid, lon, lat, label, structure in _json(nodes)
        ],
        sections=[
            Section(
                id=sid,
                from_node=from_node,
                to_node=to_node,
                phase=Phase(phase),
                vertices=[tuple(v) for v in (vertices or [])],
            )
            for sid, from_node, to_node, phase, vertices in _json(sections)
        ],
        devices=[
            Device(
                id=did,
                type=DeviceType(dtype),
                section_id=section_id,
                location=DeviceLocation(location),
                equipment_id=equipment_id,
                phase=Phase(phase) if phase else None,
                state=SwitchState(state),
                length_m=length_m,
                normal_feeding_node=feeding,
                label=label,
                attributes=attributes or {},
            )
            for did, dtype, section_id, location, equipment_id, phase, state, length_m, feeding, label, attributes in _json(
                devices
            )
        ],
        loads=[
            CustomerLoad(
                device_id=device_id,
                customer_id=customer_id,
                consumer_class=consumer_class,
                kva=kva,
                power_factor_pct=pf,
                phase=Phase(phase),
                load_year=load_year,
                customers=customers,
                energy_kwh_year=energy,
            )
            for device_id, customer_id, consumer_class, kva, pf, phase, load_year, customers, energy in _json(
                loads
            )
        ],
    )


# Switching device types (DeviceType.is_switching), whose open state breaks a section on the map.
_SWITCHING = [t.value for t in DeviceType if t.is_switching]


async def network_fingerprint(session: AsyncSession) -> str:
    """Changes whenever any feeder is added, removed, edited (version) or switches view mode."""
    if is_sqlite(session):  # no md5/string_agg: hash the same text here (a local file, no round-trip cost)
        rows = await session.execute(
            select(FeederRow.code, FeederRow.version, FeederRow.mode, FeederRow.updated_at).order_by(
                FeederRow.code
            )
        )
        text_ = ",".join(":".join("" if v is None else str(v) for v in r) for r in rows)
        return hashlib.md5(text_.encode("utf-8"), usedforsecurity=False).hexdigest()
    stmt = select(
        func.md5(
            func.coalesce(
                aggregate_order_by(
                    func.string_agg(
                        func.concat_ws(
                            ":", FeederRow.code, FeederRow.version, FeederRow.mode, FeederRow.updated_at
                        ),
                        literal_column("','"),
                    ),
                    FeederRow.code,
                ),
                "",
            )
        )
    )
    return str((await session.execute(stmt)).scalar_one())


async def load_overview(session: AsyncSession) -> dict[str, Any]:
    """Sections and sources of every georeferenced feeder as one GeoJSON collection (map context layer).

    Set-based: two statements for the whole network, whatever the number of feeders.
    """
    s, f = SectionRow, FeederRow
    a, b = NodeRow.__table__.alias("a"), NodeRow.__table__.alias("b")
    d = DeviceRow
    is_open = (
        select(literal_column("1"))
        .where(
            d.feeder_code == s.feeder_code,
            d.section_id == s.id,
            d.state == SwitchState.OPEN.value,
            d.type.in_(_SWITCHING),
        )
        .exists()
    )
    sections = await session.execute(
        select(s.feeder_code, s.id, s.phase, a.c.lon, a.c.lat, b.c.lon, b.c.lat, s.vertices, is_open)
        .join(f, f.code == s.feeder_code)
        .join(a, (a.c.feeder_code == s.feeder_code) & (a.c.id == s.from_node))
        .join(b, (b.c.feeder_code == s.feeder_code) & (b.c.id == s.to_node))
        .where(
            f.mode != NetworkMode.SCHEMATIC.value,
            a.c.lon.is_not(None),
            a.c.lat.is_not(None),
            b.c.lon.is_not(None),
            b.c.lat.is_not(None),
        )
        .order_by(s.feeder_code, s.id)
    )
    features: list[dict[str, Any]] = [
        {
            "type": "Feature",
            "id": f"section:{sid}",
            "geometry": {
                "type": "LineString",
                "coordinates": [[lon1, lat1], *[list(v) for v in (vertices or [])], [lon2, lat2]],
            },
            "properties": {
                "layer": "section",
                "feeder": code,
                "id": sid,
                "phase": phase,
                "open": bool(opened),
            },
        }
        for code, sid, phase, lon1, lat1, lon2, lat2, vertices, opened in sections
    ]
    n = NodeRow
    sources = await session.execute(
        select(f.code, f.source, n.lon, n.lat, n.label)
        .join(n, (n.feeder_code == f.code) & (n.id == f.source["node_id"].as_string()))
        .where(
            f.mode != NetworkMode.SCHEMATIC.value,
            f.source.is_not(None),
            n.lon.is_not(None),
            n.lat.is_not(None),
        )
        .order_by(f.code)
    )
    for code, raw, lon, lat, label in sources:
        src = Source.model_validate(raw)
        features.append(
            {
                "type": "Feature",
                "id": f"source:{src.id}",
                "geometry": {"type": "Point", "coordinates": [lon, lat]},
                "properties": {
                    "layer": "source",
                    "feeder": code,
                    "id": src.id,
                    "equipment_id": src.equipment_id,
                    "kvll": src.kvll,
                    "label": label,
                },
            }
        )
    feeders = (await session.execute(select(func.count()).select_from(f))).scalar_one()
    return {
        "type": "FeatureCollection",
        "features": features,
        "bbox": None,
        "properties": {"feeders": feeders},
    }


# --------------------------------------------------------------------------- single-line diagrams
_LEGACY_PARTS = ("elements", "buses", "junctions", "wires", "underlay")


async def load_diagram(session: AsyncSession, feeder_code: str) -> DiagramFile | None:
    """The stored SLD document. A row written before migration 0007 has no ``document``: its 1.0 parts are
    converted here (and replaced by the 2.0 document the next time the diagram is stored)."""
    row = await session.get(SldDiagramRow, feeder_code)
    if row is None:
        return None
    if row.document is not None:
        diagram = load_document(row.document)
    else:
        diagram = load_document(
            {
                "format": FORMAT,
                "format_version": row.format_version,
                "feeder_code": row.feeder_code,
                "source": row.source,
                "revision": row.revision,
                **{part: getattr(row, part) for part in _LEGACY_PARTS},
            }
        )
    return diagram.stamp(feeder_code=row.feeder_code, revision=row.revision)


async def save_diagram(session: AsyncSession, diagram: DiagramFile, actor: str = "system") -> None:
    """One statement: the feeder's existence is checked by the foreign key."""
    values = {
        "feeder_code": diagram.feeder_code,
        "coordinate_system_id": COORDINATE_SYSTEM_ID,
        "format_version": FORMAT_VERSION,
        "source": diagram.source.value,
        "revision": diagram.revision,
        "document": diagram.dump(),
        "updated_by": actor,
        **{part: null() for part in _LEGACY_PARTS},  # SQL NULL, not JSON null
    }
    stmt = insert_for(session, SldDiagramRow).values(values)
    update = {k: stmt.excluded[k] for k in values if k != "feeder_code"} | {"updated_at": func.now()}
    try:
        await session.execute(stmt.on_conflict_do_update(index_elements=["feeder_code"], set_=update))
    except IntegrityError as exc:
        raise NotFoundError(f"Feeder {diagram.feeder_code!r} does not exist") from exc
