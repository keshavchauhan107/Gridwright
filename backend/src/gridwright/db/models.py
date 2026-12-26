"""SQLAlchemy ORM models.

The same models serve PostgreSQL and SQLite. Tables are declared in the placeholder schema ``gridplan``; on
PostgreSQL the engine maps it to the configured ``GRIDWRIGHT_DATABASE_SCHEMA`` (``schema_translate_map``), on SQLite
(which has no schemas) to none. The schema needs no database extensions: coordinates are WGS84 (EPSG:4326)
longitude/latitude columns and embeddings are ``real[]`` arrays (JSON arrays on SQLite), so a database user who
may only create tables in its own schema can run the platform.

Column types are portable: each is the PostgreSQL type the platform has always used, with a SQLite variant
(``JSONB`` -> JSON text, ``text[]`` / ``real[]`` -> JSON arrays, ``uuid`` -> 32-character text, ``bigint`` keys ->
SQLite's ``INTEGER`` row ids, timestamps always read back as UTC-aware).
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

from sqlalchemy import (
    ARRAY,
    JSON,
    REAL,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Text,
    TypeDecorator,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

SCHEMA = "gridplan"  # placeholder, translated to settings.database_schema (none on SQLite)

# Portable column types: PostgreSQL keeps its native types, SQLite gets the closest equivalent.
JSONDoc = JSON().with_variant(JSONB(), "postgresql")
TextList = JSON().with_variant(ARRAY(Text), "postgresql")
RealList = JSON().with_variant(ARRAY(REAL), "postgresql")
BigId = BigInteger().with_variant(Integer(), "sqlite")  # SQLite auto-increments only INTEGER PRIMARY KEY


class UTCDateTime(TypeDecorator[dt.datetime]):
    """``timestamptz`` on PostgreSQL; on SQLite (no time zones) stored as UTC and read back UTC-aware."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: dt.datetime | None, dialect: Dialect) -> dt.datetime | None:
        if value is not None and dialect.name == "sqlite" and value.tzinfo is not None:
            return value.astimezone(dt.UTC).replace(tzinfo=None)
        return value

    def process_result_value(self, value: dt.datetime | None, dialect: Dialect) -> dt.datetime | None:
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=dt.UTC)
        return value


NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(schema=SCHEMA, naming_convention=NAMING_CONVENTION)
    type_annotation_map = {dict[str, Any]: JSONDoc, list[str]: TextList}


class TimestampMixin:
    created_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), server_default=func.now())
    updated_at: Mapped[dt.datetime] = mapped_column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now()
    )


# --------------------------------------------------------------------------- hierarchy
class RegionRow(TimestampMixin, Base):
    __tablename__ = "region"

    code: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    aliases: Mapped[list[str]] = mapped_column(default=list)


class SubRegionRow(TimestampMixin, Base):
    __tablename__ = "sub_region"

    code: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    aliases: Mapped[list[str]] = mapped_column(default=list)
    region_code: Mapped[str] = mapped_column(ForeignKey("region.code", onupdate="CASCADE"), index=True)


class SubstationRow(TimestampMixin, Base):
    __tablename__ = "substation"

    code: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    aliases: Mapped[list[str]] = mapped_column(default=list)
    sub_region_code: Mapped[str] = mapped_column(
        ForeignKey("sub_region.code", onupdate="CASCADE"), index=True
    )
    voltage_primary_kv: Mapped[float | None] = mapped_column(Float)
    voltage_secondary_kv: Mapped[float] = mapped_column(Float, default=11.0)
    lon: Mapped[float | None] = mapped_column(Float)
    lat: Mapped[float | None] = mapped_column(Float)
    source_equipment_ids: Mapped[list[str]] = mapped_column(default=list)
    capacity_mva: Mapped[float | None] = mapped_column(Float)


class CoordinateSystemRow(Base):
    """A coordinate system positions are stored in: the map (``EPSG:4326``) or the SLD diagram (``SLD-GRID``)."""

    __tablename__ = "coordinate_system"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))  # geographic | diagram
    name: Mapped[str] = mapped_column(Text)
    units: Mapped[str] = mapped_column(String(16))  # degree | diagram
    axis_order: Mapped[str] = mapped_column(String(16))  # "lon,lat" | "x,y"
    y_axis: Mapped[str] = mapped_column(String(8))  # north | down
    epsg: Mapped[int | None] = mapped_column(Integer)
    grid: Mapped[float | None] = mapped_column(Float)  # snap grid (diagram systems)
    definition: Mapped[dict[str, Any]] = mapped_column(default=dict)

    __table_args__ = (CheckConstraint("kind IN ('geographic', 'diagram')", name="kind"),)


# The coordinate systems every database holds: PostgreSQL gets them from migrations 0006 and 0007, a new SQLite
# database from ``gridwright.db.session.upgrade_sqlite``. Keep both in step when a migration changes them.
COORDINATE_SYSTEMS: list[dict[str, Any]] = [
    {
        "id": "EPSG:4326", "kind": "geographic", "name": "WGS 84 longitude/latitude (map)",
        "units": "degree", "axis_order": "lon,lat", "y_axis": "north", "epsg": 4326, "grid": None,
        "definition": {"datum": "WGS84", "used_by": ["node.lon/lat", "section.vertices", "substation"]},
    },
    {
        "id": "SLD-GRID", "kind": "diagram", "name": "Single-line diagram units",
        "units": "diagram", "axis_order": "x,y", "y_axis": "down", "epsg": None, "grid": 10.0,
        "definition": {"origin": "free", "placement": "symbol hotspot", "used_by": ["sld_diagram"]},
    },
]  # fmt: skip


class FeederRow(TimestampMixin, Base):
    __tablename__ = "feeder"

    code: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    aliases: Mapped[list[str]] = mapped_column(default=list)
    substation_code: Mapped[str] = mapped_column(
        ForeignKey("substation.code", onupdate="CASCADE"), index=True
    )
    voltage_kv: Mapped[float] = mapped_column(Float, default=11.0)
    mode: Mapped[str] = mapped_column(String(16), default="geo")
    status: Mapped[str] = mapped_column(String(16), default="draft")
    head_node_id: Mapped[str | None] = mapped_column(Text)
    source: Mapped[dict[str, Any] | None] = mapped_column()
    version: Mapped[int] = mapped_column(Integer, default=1)
    power_transformer_id: Mapped[str | None] = mapped_column(Text)
    map_crs: Mapped[str] = mapped_column(
        ForeignKey("coordinate_system.id"), server_default=text("'EPSG:4326'")
    )  # coordinate system of node.lon/lat and section.vertices


# --------------------------------------------------------------------------- network
class NodeRow(Base):
    __tablename__ = "node"

    feeder_code: Mapped[str] = mapped_column(
        ForeignKey("feeder.code", ondelete="CASCADE", onupdate="CASCADE"), primary_key=True
    )
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    lon: Mapped[float | None] = mapped_column(Float)
    lat: Mapped[float | None] = mapped_column(Float)
    label: Mapped[str | None] = mapped_column(Text)
    structure_id: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (Index("ix_node_id", "id"),)


class SectionRow(Base):
    __tablename__ = "section"

    feeder_code: Mapped[str] = mapped_column(primary_key=True)
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    from_node: Mapped[str] = mapped_column(Text)
    to_node: Mapped[str] = mapped_column(Text)
    phase: Mapped[str] = mapped_column(String(4))
    vertices: Mapped[list[Any] | None] = mapped_column(JSONDoc)  # intermediate [lon, lat] points

    __table_args__ = (
        ForeignKeyConstraint(["feeder_code"], ["feeder.code"], ondelete="CASCADE", onupdate="CASCADE"),
        ForeignKeyConstraint(
            ["feeder_code", "from_node"],
            ["node.feeder_code", "node.id"],
            ondelete="CASCADE",
            name="fk_section_from_node",
        ),
        ForeignKeyConstraint(
            ["feeder_code", "to_node"],
            ["node.feeder_code", "node.id"],
            ondelete="CASCADE",
            name="fk_section_to_node",
        ),
        Index("ix_section_from", "feeder_code", "from_node"),
        Index("ix_section_to", "feeder_code", "to_node"),
    )


class DeviceRow(Base):
    __tablename__ = "device"

    feeder_code: Mapped[str] = mapped_column(primary_key=True)
    type: Mapped[str] = mapped_column(String(32), primary_key=True)
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    section_id: Mapped[str] = mapped_column(Text)
    location: Mapped[str] = mapped_column(String(8), default="body")
    equipment_id: Mapped[str | None] = mapped_column(Text)
    phase: Mapped[str | None] = mapped_column(String(4))
    state: Mapped[str] = mapped_column(String(8), default="closed")
    length_m: Mapped[float | None] = mapped_column(Float)
    normal_feeding_node: Mapped[str | None] = mapped_column(Text)
    label: Mapped[str | None] = mapped_column(Text)
    attributes: Mapped[dict[str, Any]] = mapped_column(default=dict)

    __table_args__ = (
        ForeignKeyConstraint(
            ["feeder_code", "section_id"],
            ["section.feeder_code", "section.id"],
            ondelete="CASCADE",
            onupdate="CASCADE",
            name="fk_device_section",
        ),
        Index("ix_device_section", "feeder_code", "section_id"),
        Index("ix_device_equipment", "type", "equipment_id"),
        # Open switching devices only (a few hundred of ~60k rows): the map overview's open-section test.
        Index(
            "ix_device_open_switch",
            "feeder_code",
            "section_id",
            postgresql_where=text("state = 'open'"),
            sqlite_where=text("state = 'open'"),
        ),
    )


class CustomerLoadRow(Base):
    __tablename__ = "customer_load"

    feeder_code: Mapped[str] = mapped_column(primary_key=True)
    device_id: Mapped[str] = mapped_column(Text, primary_key=True)
    customer_id: Mapped[str] = mapped_column(Text, primary_key=True)
    consumer_class: Mapped[str] = mapped_column(String(64))
    kva: Mapped[float] = mapped_column(Float)
    power_factor_pct: Mapped[float] = mapped_column(Float)
    phase: Mapped[str] = mapped_column(String(4), primary_key=True)  # CYME keeps one row per phase
    load_year: Mapped[int | None] = mapped_column(Integer)
    customers: Mapped[int | None] = mapped_column(Integer)
    energy_kwh_year: Mapped[float | None] = mapped_column(Float)

    __table_args__ = (
        ForeignKeyConstraint(["feeder_code"], ["feeder.code"], ondelete="CASCADE", onupdate="CASCADE"),
    )


# --------------------------------------------------------------------------- grid around the feeders
class StructureRow(Base):
    """Poles, towers and other supports (``gridwright.domain.grid.Structure``)."""

    __tablename__ = "structure"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    lon: Mapped[float] = mapped_column(Float)
    lat: Mapped[float] = mapped_column(Float)
    ground_elevation_m: Mapped[float | None] = mapped_column(Float)
    height_m: Mapped[float | None] = mapped_column(Float)
    material: Mapped[str | None] = mapped_column(String(32))
    shape: Mapped[str | None] = mapped_column(String(32))
    strength_dan: Mapped[float | None] = mapped_column(Float)
    attributes: Mapped[dict[str, Any]] = mapped_column(default=dict)

    __table_args__ = (Index("ix_structure_lon_lat", "lon", "lat"),)


class PowerTransformerRow(Base):
    __tablename__ = "power_transformer"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    substation_code: Mapped[str] = mapped_column(
        ForeignKey("substation.code", ondelete="CASCADE", onupdate="CASCADE"), index=True
    )
    name: Mapped[str | None] = mapped_column(Text)
    equipment_id: Mapped[str | None] = mapped_column(Text)
    lon: Mapped[float | None] = mapped_column(Float)
    lat: Mapped[float | None] = mapped_column(Float)
    primary_kv: Mapped[float] = mapped_column(Float)
    secondary_kv: Mapped[float] = mapped_column(Float)
    tertiary_kv: Mapped[float | None] = mapped_column(Float)
    rated_mva: Mapped[float] = mapped_column(Float)
    forced_mva: Mapped[list[Any]] = mapped_column(JSONDoc, default=list)
    vector_group: Mapped[str | None] = mapped_column(String(16))
    r_pct: Mapped[float | None] = mapped_column(Float)
    x_pct: Mapped[float | None] = mapped_column(Float)
    no_load_loss_kw: Mapped[float | None] = mapped_column(Float)
    primary_bus: Mapped[str | None] = mapped_column(Text)
    secondary_bus: Mapped[str | None] = mapped_column(Text)
    primary_node: Mapped[str | None] = mapped_column(Text)
    secondary_node: Mapped[str | None] = mapped_column(Text)
    in_service: Mapped[bool] = mapped_column(Boolean, default=True)
    attributes: Mapped[dict[str, Any]] = mapped_column(default=dict)


class SubstationEquipmentRow(Base):
    """Busbars, bays, switchgear and capacitor banks inside substations."""

    __tablename__ = "substation_equipment"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    substation_code: Mapped[str] = mapped_column(
        ForeignKey("substation.code", ondelete="CASCADE", onupdate="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16))
    name: Mapped[str | None] = mapped_column(Text)
    nominal_kv: Mapped[float | None] = mapped_column(Float)
    lon: Mapped[float | None] = mapped_column(Float)
    lat: Mapped[float | None] = mapped_column(Float)
    from_node: Mapped[str | None] = mapped_column(Text)
    to_node: Mapped[str | None] = mapped_column(Text)
    state: Mapped[str] = mapped_column(String(8), default="closed")
    rated_current_a: Mapped[float | None] = mapped_column(Float)
    attributes: Mapped[dict[str, Any]] = mapped_column(default=dict)


class HvLineRow(Base):
    __tablename__ = "hv_line"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    nominal_kv: Mapped[float] = mapped_column(Float)
    substation_codes: Mapped[list[str]] = mapped_column(default=list)
    attributes: Mapped[dict[str, Any]] = mapped_column(default=dict)


class HvSegmentRow(Base):
    __tablename__ = "hv_segment"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    line_id: Mapped[str] = mapped_column(
        ForeignKey("hv_line.id", ondelete="CASCADE", onupdate="CASCADE"), index=True
    )
    from_node: Mapped[str] = mapped_column(Text)
    to_node: Mapped[str] = mapped_column(Text)
    from_structure: Mapped[str | None] = mapped_column(Text)
    to_structure: Mapped[str | None] = mapped_column(Text)
    phase: Mapped[str] = mapped_column(String(4))
    equipment_id: Mapped[str | None] = mapped_column(Text)
    length_m: Mapped[float] = mapped_column(Float)
    underground: Mapped[bool] = mapped_column(Boolean, default=False)
    path: Mapped[list[Any]] = mapped_column(JSONDoc)  # every [lon, lat] point, both ends included
    attributes: Mapped[dict[str, Any]] = mapped_column(default=dict)


class LvSegmentRow(Base):
    __tablename__ = "lv_segment"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    feeder_code: Mapped[str] = mapped_column(
        ForeignKey("feeder.code", ondelete="CASCADE", onupdate="CASCADE")
    )
    transformer_id: Mapped[str] = mapped_column(Text)
    from_node: Mapped[str] = mapped_column(Text)
    to_node: Mapped[str] = mapped_column(Text)
    from_structure: Mapped[str | None] = mapped_column(Text)
    to_structure: Mapped[str | None] = mapped_column(Text)
    phase: Mapped[str] = mapped_column(String(4))
    equipment_id: Mapped[str | None] = mapped_column(Text)
    length_m: Mapped[float] = mapped_column(Float)
    underground: Mapped[bool] = mapped_column(Boolean, default=False)
    path: Mapped[list[Any]] = mapped_column(JSONDoc)
    attributes: Mapped[dict[str, Any]] = mapped_column(default=dict)

    __table_args__ = (Index("ix_lv_segment_feeder_transformer", "feeder_code", "transformer_id"),)


class LvLoadRow(Base):
    """Load totals per LV node, phase set and customer class (never one customer)."""

    __tablename__ = "lv_load"

    feeder_code: Mapped[str] = mapped_column(
        ForeignKey("feeder.code", ondelete="CASCADE", onupdate="CASCADE"), primary_key=True
    )
    transformer_id: Mapped[str] = mapped_column(Text, primary_key=True)
    node: Mapped[str] = mapped_column(Text, primary_key=True)
    consumer_class: Mapped[str] = mapped_column(String(64), primary_key=True)
    phase: Mapped[str] = mapped_column(String(4), primary_key=True)
    customers: Mapped[int] = mapped_column(Integer, default=0)
    energy_kwh_year: Mapped[float] = mapped_column(Float, default=0.0)
    kva: Mapped[float] = mapped_column(Float, default=0.0)
    generation_kw: Mapped[float] = mapped_column(Float, default=0.0)
    structure_id: Mapped[str | None] = mapped_column(Text)
    attributes: Mapped[dict[str, Any]] = mapped_column(default=dict)


class LoadProfileRow(Base):
    __tablename__ = "load_profile"

    owner_kind: Mapped[str] = mapped_column(String(16), primary_key=True)  # consumer_class | feeder
    owner: Mapped[str] = mapped_column(String(64), primary_key=True)
    day_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    values: Mapped[list[Any]] = mapped_column(JSONDoc)
    attributes: Mapped[dict[str, Any]] = mapped_column(default=dict)


# --------------------------------------------------------------------------- single-line diagram
class SldDiagramRow(Base):
    """The single-line diagram of a feeder, in its own coordinate system.

    ``document`` is the whole SLD document (``gridwright.sld.document.DiagramFile``, format 2.0: the SLD
    editor's file with refs into the network); it is edited and loaded as a whole. ``source`` and ``revision``
    repeat ``document.meta.gridplan`` for queries. The part columns (``elements`` ... ``underlay``) hold the
    1.0 diagram of rows written before migration 0007 and are read only while a row has no ``document``.
    """

    __tablename__ = "sld_diagram"

    feeder_code: Mapped[str] = mapped_column(
        ForeignKey("feeder.code", ondelete="CASCADE", onupdate="CASCADE"), primary_key=True
    )
    coordinate_system_id: Mapped[str] = mapped_column(
        ForeignKey("coordinate_system.id"), server_default=text("'SLD-GRID'")
    )
    format_version: Mapped[str] = mapped_column(String(16))
    source: Mapped[str] = mapped_column(String(16))  # auto | sketch | vision | user | migrated
    revision: Mapped[int] = mapped_column(Integer, default=0)
    document: Mapped[dict[str, Any] | None] = mapped_column(JSONDoc)
    elements: Mapped[list[Any] | None] = mapped_column(JSONDoc)  # legacy 1.0 parts (nullable since 0007)
    buses: Mapped[list[Any] | None] = mapped_column(JSONDoc)
    junctions: Mapped[list[Any] | None] = mapped_column(JSONDoc)
    wires: Mapped[list[Any] | None] = mapped_column(JSONDoc)
    underlay: Mapped[dict[str, Any] | None] = mapped_column()
    updated_by: Mapped[str] = mapped_column(Text, default="system")
    updated_at: Mapped[dt.datetime] = mapped_column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now()
    )


# --------------------------------------------------------------------------- equipment
class EquipmentRow(TimestampMixin, Base):
    __tablename__ = "equipment"

    type: Mapped[str] = mapped_column(String(32), primary_key=True)
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    description: Mapped[str | None] = mapped_column(Text)
    rated_kv: Mapped[float | None] = mapped_column(Float)
    phases: Mapped[int | None] = mapped_column(Integer)
    rated_current_a: Mapped[float | None] = mapped_column(Float)
    rated_kva: Mapped[float | None] = mapped_column(Float)
    params: Mapped[dict[str, Any]] = mapped_column(default=dict)
    raw: Mapped[dict[str, Any]] = mapped_column(default=dict)
    source: Mapped[str] = mapped_column(String(32), default="cyme")

    __table_args__ = (Index("ix_equipment_type_kv", "type", "rated_kv"),)


# --------------------------------------------------------------------------- import jobs
class ImportJobRow(Base):
    __tablename__ = "import_job"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    source: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="running")
    started_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), server_default=func.now())
    finished_at: Mapped[dt.datetime | None] = mapped_column(UTCDateTime())
    counts: Mapped[dict[str, Any]] = mapped_column(default=dict)
    report: Mapped[dict[str, Any]] = mapped_column(default=dict)


class EditCommandRow(Base):
    """Audit log of every mutation (filled from Phase 2)."""

    __tablename__ = "edit_command"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    feeder_code: Mapped[str | None] = mapped_column(Text, index=True)
    thread_id: Mapped[str | None] = mapped_column(Text, index=True)
    actor: Mapped[str] = mapped_column(Text, default="system")
    command: Mapped[dict[str, Any]] = mapped_column()
    inverse: Mapped[dict[str, Any] | None] = mapped_column()
    created_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), server_default=func.now())

    __table_args__ = (
        Index("ix_edit_command_feeder_id", "feeder_code", "id"),
    )  # history / undo, newest first


# --------------------------------------------------------------------------- chat (agent sessions)
class ChatThreadRow(Base):
    """One conversation: rolling summary, working entities and actions awaiting approval."""

    __tablename__ = "chat_thread"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(Text, default="New chat")
    created_at: Mapped[dt.datetime] = mapped_column(UTCDateTime())
    updated_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), index=True)
    summary: Mapped[str] = mapped_column(Text, default="")
    summarised_until: Mapped[int] = mapped_column(Integer, default=0)
    entities: Mapped[dict[str, Any]] = mapped_column(default=dict)
    pending: Mapped[list[Any]] = mapped_column(JSONDoc, default=list)


class ChatMessageRow(Base):
    __tablename__ = "chat_message"

    thread_id: Mapped[str] = mapped_column(ForeignKey("chat_thread.id", ondelete="CASCADE"), primary_key=True)
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    id: Mapped[str] = mapped_column(String(64))
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[dt.datetime] = mapped_column(UTCDateTime())
    agent: Mapped[str | None] = mapped_column(Text)
    steps: Mapped[list[Any]] = mapped_column(JSONDoc, default=list)
    actions: Mapped[list[Any]] = mapped_column(JSONDoc, default=list)
    suggestions: Mapped[list[Any]] = mapped_column(JSONDoc, default=list)
    ui: Mapped[list[Any]] = mapped_column(JSONDoc, default=list)
    attachments: Mapped[list[Any]] = mapped_column(JSONDoc, default=list, server_default=text("'[]'"))


class ChatAttachmentRow(Base):
    """An image uploaded in the chat; ``thread_id`` is set once the message that carries it is sent."""

    __tablename__ = "chat_attachment"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    thread_id: Mapped[str | None] = mapped_column(
        ForeignKey("chat_thread.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(Text)
    media_type: Mapped[str] = mapped_column(String(64))
    size: Mapped[int] = mapped_column(Integer)
    data: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[dt.datetime] = mapped_column(UTCDateTime())


# --------------------------------------------------------------------------- knowledge base (Graph RAG)
class KbChunkRow(Base):
    """Retrievable text (rule, CIM class, equipment, feeder archetype, practice, skill) with its embedding."""

    __tablename__ = "kb_chunk"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    title: Mapped[str] = mapped_column(Text)
    text: Mapped[str] = mapped_column(Text)
    refs: Mapped[list[str]] = mapped_column(default=list)
    metadata_: Mapped[dict[str, Any]] = mapped_column("metadata", JSONDoc, default=dict)
    content_hash: Mapped[str] = mapped_column(String(64))
    embedder: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(RealList)
    updated_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), server_default=func.now())


class KbNodeRow(Base):
    """Knowledge-graph vertex: a chunk, a CIM class, an equipment type, a substation, a category ..."""

    __tablename__ = "kb_node"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    label: Mapped[str | None] = mapped_column(Text)
    properties: Mapped[dict[str, Any]] = mapped_column(default=dict)


class KbEdgeRow(Base):
    """Knowledge-graph edge, e.g. ``rule:CIM-003 -governs-> cim:ACLineSegment``."""

    __tablename__ = "kb_edge"

    src: Mapped[str] = mapped_column(Text, primary_key=True)
    dst: Mapped[str] = mapped_column(Text, primary_key=True)
    relation: Mapped[str] = mapped_column(String(48), primary_key=True)
    properties: Mapped[dict[str, Any]] = mapped_column(default=dict)

    __table_args__ = (Index("ix_kb_edge_dst", "dst"),)


class MemoryItemRow(Base):
    """Long-term memory written by the agents (user preferences, design decisions per feeder)."""

    __tablename__ = "memory_item"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    scope: Mapped[str] = mapped_column(String(16), default="user")
    thread_id: Mapped[str | None] = mapped_column(Text, index=True)
    feeder_code: Mapped[str | None] = mapped_column(Text, index=True)
    text: Mapped[str] = mapped_column(Text)
    embedder: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(RealList)
    created_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), server_default=func.now())


class KbDocumentRow(TimestampMixin, Base):
    """Named JSON documents, e.g. the design profile learned from the training data."""

    __tablename__ = "kb_document"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    content: Mapped[dict[str, Any]] = mapped_column()


# --------------------------------------------------------------------------- rule book and validation
class RulebookRow(Base):
    """The rule book a rule set was synchronised from (``rules/rulebook.yaml``)."""

    __tablename__ = "rulebook"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    version: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text, default="")
    parameters: Mapped[dict[str, Any]] = mapped_column(default=dict)  # name -> {unit, description}
    content_hash: Mapped[str] = mapped_column(String(64))
    synced_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), server_default=func.now())


class RuleDefinitionRow(Base):
    """One rule: built-in metadata plus the operator's settings (enabled, severity, parameter overrides).

    Synchronisation updates the built-in columns and keeps the operator's; ``retired_at`` marks rules that left
    the rule book (kept for the audit trail of past validation runs).
    """

    __tablename__ = "rule_definition"

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    rulebook_id: Mapped[str] = mapped_column(ForeignKey("rulebook.id", ondelete="CASCADE"), index=True)
    category: Mapped[str] = mapped_column(String(32), index=True)
    scope: Mapped[str] = mapped_column(String(16), default="feeder")
    title: Mapped[str] = mapped_column(Text)
    statement: Mapped[str] = mapped_column(Text)
    rationale: Mapped[str] = mapped_column(Text, default="")
    evidence: Mapped[str] = mapped_column(Text, default="")
    references: Mapped[list[Any]] = mapped_column(JSONDoc, default=list)
    cim_classes: Mapped[list[str]] = mapped_column(default=list)
    equipment_types: Mapped[list[str]] = mapped_column(default=list)
    parameters: Mapped[list[str]] = mapped_column(default=list)
    default_severity: Mapped[str] = mapped_column(String(8))
    severity: Mapped[str] = mapped_column(String(8))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    param_overrides: Mapped[dict[str, Any]] = mapped_column(default=dict)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    updated_by: Mapped[str] = mapped_column(Text, default="system")
    created_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), server_default=func.now())
    updated_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), server_default=func.now())
    retired_at: Mapped[dt.datetime | None] = mapped_column(UTCDateTime())

    __table_args__ = (CheckConstraint("severity IN ('error', 'warning', 'info')", name="severity"),)


class RuleChangeRow(Base):
    """Audit trail of rule changes (operator edits and rule-book synchronisation)."""

    __tablename__ = "rule_change"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    rule_id: Mapped[str] = mapped_column(String(16), index=True)
    actor: Mapped[str] = mapped_column(Text)
    change: Mapped[dict[str, Any]] = mapped_column()
    created_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), server_default=func.now())


class ValidationRunRow(Base):
    """One validation of a feeder: when, why (trigger), against which rule-book version, and the outcome.

    Not tied to the feeder by a foreign key: the audit trail outlives deleted or renamed feeders.
    """

    __tablename__ = "validation_run"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    feeder_code: Mapped[str] = mapped_column(Text)
    trigger: Mapped[str] = mapped_column(String(16))  # create | edit | import | manual | agent
    actor: Mapped[str] = mapped_column(Text, default="system")
    thread_id: Mapped[str | None] = mapped_column(Text)
    rulebook_version: Mapped[str] = mapped_column(String(32))
    passed: Mapped[bool] = mapped_column(Boolean)
    counts: Mapped[dict[str, Any]] = mapped_column(default=dict)
    rules_run: Mapped[list[str]] = mapped_column(default=list)
    created_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), server_default=func.now())

    __table_args__ = (Index("ix_validation_run_feeder_created", "feeder_code", "created_at"),)


class ValidationFindingRow(Base):
    __tablename__ = "validation_finding"

    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("validation_run.id", ondelete="CASCADE"), primary_key=True
    )
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    rule_id: Mapped[str] = mapped_column(String(16), index=True)
    severity: Mapped[str] = mapped_column(String(8))
    title: Mapped[str] = mapped_column(Text)
    message: Mapped[str] = mapped_column(Text)
    element_ids: Mapped[list[str]] = mapped_column(default=list)
    suggestion: Mapped[str | None] = mapped_column(Text)
    fix: Mapped[list[Any] | None] = mapped_column(JSONDoc)


# --------------------------------------------------------------------------- LLM usage
class LlmCallRow(Base):
    """One completion request through the LLM gateway (model, tokens, latency, outcome)."""

    __tablename__ = "llm_call"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    created_at: Mapped[dt.datetime] = mapped_column(UTCDateTime(), server_default=func.now(), index=True)
    model: Mapped[str] = mapped_column(Text, index=True)
    purpose: Mapped[str | None] = mapped_column(Text)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), default="ok")
    error: Mapped[str | None] = mapped_column(Text)


# --------------------------------------------------------------------------- hand-drawn SLD import (sketches)
class SketchJobRow(Base):
    """One hand-drawn SLD being turned into a network: file, status, recognition metadata, outcome.

    ``feeder_code`` is not a foreign key: the import history outlives a deleted feeder.
    """

    __tablename__ = "sketch_job"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), index=True)
    file_name: Mapped[str] = mapped_column(Text)
    media_type: Mapped[str] = mapped_column(String(64))
    size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    page: Mapped[int] = mapped_column(Integer, default=1)
    pages: Mapped[int] = mapped_column(Integer, default=1)
    attachment_id: Mapped[str | None] = mapped_column(String(64))
    substation_code: Mapped[str | None] = mapped_column(Text)
    feeder_name: Mapped[str | None] = mapped_column(Text)
    voltage_kv: Mapped[float | None] = mapped_column(Float)
    feeder_code: Mapped[str | None] = mapped_column(Text, index=True)
    actor: Mapped[str] = mapped_column(Text, default="user")
    thread_id: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    detector: Mapped[str | None] = mapped_column(String(32))
    model: Mapped[str | None] = mapped_column(Text)
    prompt_version: Mapped[str | None] = mapped_column(String(64))
    usage: Mapped[dict[str, Any]] = mapped_column(default=dict)
    timings: Mapped[dict[str, Any]] = mapped_column(default=dict)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    review_policy: Mapped[dict[str, Any] | None] = mapped_column()
    created_at: Mapped[dt.datetime] = mapped_column(UTCDateTime())
    updated_at: Mapped[dt.datetime] = mapped_column(UTCDateTime())


class SketchFileRow(Base):
    """The original upload and the preprocessed image of a sketch job (kept for traceability)."""

    __tablename__ = "sketch_file"

    job_id: Mapped[str] = mapped_column(ForeignKey("sketch_job.id", ondelete="CASCADE"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), primary_key=True)  # original | processed
    media_type: Mapped[str] = mapped_column(String(64))
    data: Mapped[bytes] = mapped_column(LargeBinary)


class SketchRevisionRow(Base):
    """One revision of the intermediate representation (recognition result or after planner corrections)."""

    __tablename__ = "sketch_revision"

    job_id: Mapped[str] = mapped_column(ForeignKey("sketch_job.id", ondelete="CASCADE"), primary_key=True)
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    ir: Mapped[dict[str, Any]] = mapped_column()
    created_by: Mapped[str] = mapped_column(String(16))
    summary: Mapped[dict[str, Any]] = mapped_column(default=dict)
    created_at: Mapped[dt.datetime] = mapped_column(UTCDateTime())


class SketchCorrectionRow(Base):
    """A batch of planner corrections (audit trail and training feedback)."""

    __tablename__ = "sketch_correction"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("sketch_job.id", ondelete="CASCADE"), index=True)
    revision: Mapped[int] = mapped_column(Integer)
    corrections: Mapped[list[Any]] = mapped_column(JSONDoc)
    actor: Mapped[str] = mapped_column(Text, default="user")
    created_at: Mapped[dt.datetime] = mapped_column(UTCDateTime())
