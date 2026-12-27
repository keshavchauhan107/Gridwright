"""CIM hierarchy levels and the grid around the feeders (ADR 0017).

* ``circle`` becomes ``region`` and ``division`` becomes ``sub_region``; ``sub_division`` is folded into the
  division it belonged to, because IEC CIM has two region levels.
* New columns: ``feeder.power_transformer_id``, ``node.structure_id``, ``customer_load.customers`` and
  ``customer_load.energy_kwh_year``.
* New tables: ``structure``, ``power_transformer``, ``substation_equipment``, ``hv_line``, ``hv_segment``,
  ``lv_segment``, ``lv_load``, ``load_profile``.

Works on PostgreSQL and SQLite. On SQLite the caller switches foreign keys off while tables are rebuilt
(``gridwright.db.session.migrate``). The downgrade restores the old tables with one sub-division per division (same code);
the names of the original sub-divisions are not kept.

Revision ID: 0008_cim_hierarchy_grid
Revises: 0007_sld_document
Create Date: 2026-12-25
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008_cim_hierarchy_grid"
down_revision: str | None = "0007_sld_document"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
TEXTS = sa.JSON().with_variant(postgresql.ARRAY(sa.Text()), "postgresql")
GRID_TABLES = (
    "load_profile", "lv_load", "lv_segment", "hv_segment", "hv_line", "substation_equipment",
    "power_transformer", "structure",
)  # fmt: skip


def _schema() -> str | None:
    """None on SQLite, which has no schemas."""
    return op.get_context().version_table_schema


def _q(table: str) -> str:
    schema = _schema()
    return f'"{schema}"."{table}"' if schema else f'"{table}"'


def _ref(target: str) -> str:
    schema = _schema()
    return f"{schema}.{target}" if schema else target


def _text(name: str, **kw: Any) -> sa.Column[Any]:
    return sa.Column(name, sa.Text(), nullable=kw.pop("nullable", True), **kw)


def _num(name: str, nullable: bool = True) -> sa.Column[Any]:
    return sa.Column(name, sa.Float(), nullable=nullable)


def _attributes() -> sa.Column[Any]:
    return sa.Column("attributes", JSON, nullable=False)


def _hierarchy_table(name: str, parent: tuple[str, str] | None) -> None:
    now = sa.func.now()
    columns: list[Any] = [
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("aliases", TEXTS, nullable=False),
    ]
    if parent:
        column, table = parent
        columns += [
            sa.Column(column, sa.String(64), nullable=False),
            sa.ForeignKeyConstraint(
                [column], [_ref(f"{table}.code")], name=f"fk_{name}_{column}_{table}", onupdate="CASCADE"
            ),
        ]
    columns += [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
        sa.PrimaryKeyConstraint("code", name=f"pk_{name}"),
    ]
    op.create_table(name, *columns, schema=_schema())
    if parent:
        op.create_index(f"ix_{name}_{parent[0]}", name, [parent[0]], schema=_schema())


def _move_substations(old: tuple[str, str], new: tuple[str, str], mapping: str) -> None:
    """Point ``substation`` at another parent table: ``(column, table)`` pairs; ``mapping`` gives the new code."""
    schema = _schema()
    with op.batch_alter_table("substation", schema=schema) as batch:
        batch.add_column(sa.Column(new[0], sa.String(64), nullable=True))
    op.execute(f"UPDATE {_q('substation')} SET {new[0]} = {mapping}")  # noqa: S608 - fixed identifiers
    op.drop_index(f"ix_substation_{old[0]}", "substation", schema=schema)
    with op.batch_alter_table("substation", schema=schema) as batch:
        batch.drop_constraint(f"fk_substation_{old[0]}_{old[1]}", type_="foreignkey")
        batch.drop_column(old[0])
        batch.alter_column(new[0], existing_type=sa.String(64), nullable=False)
        batch.create_foreign_key(
            f"fk_substation_{new[0]}_{new[1]}", new[1], [new[0]], ["code"],
            referent_schema=schema, onupdate="CASCADE",
        )  # fmt: skip
    op.create_index(f"ix_substation_{new[0]}", "substation", [new[0]], schema=schema)


def _copy(source: str, target: str, parent: tuple[str, str] | None = None) -> None:
    extra_to = f", {parent[0]}" if parent else ""
    extra_from = f", {parent[1]}" if parent else ""
    op.execute(
        f"INSERT INTO {_q(target)} (code, name, aliases{extra_to}, created_at, updated_at) "  # noqa: S608
        f"SELECT code, name, aliases{extra_from}, created_at, updated_at FROM {_q(source)}"
    )


def _owner(column: str, table: str) -> list[Any]:
    return [
        sa.Column(column, sa.String(64), nullable=False),
        sa.ForeignKeyConstraint(
            [column], [_ref(f"{table}.code")], ondelete="CASCADE", onupdate="CASCADE",
        ),
    ]  # fmt: skip


def _span() -> list[Any]:
    return [
        _text("from_node", nullable=False),
        _text("to_node", nullable=False),
        _text("from_structure"),
        _text("to_structure"),
        sa.Column("phase", sa.String(4), nullable=False),
        _text("equipment_id"),
        _num("length_m", nullable=False),
        sa.Column("underground", sa.Boolean(), nullable=False),
        sa.Column("path", JSON, nullable=False),
        _attributes(),
    ]


def _create_grid_tables() -> None:
    schema = _schema()

    def table(name: str, key: list[str], *columns: Any) -> None:
        columns = tuple(c if not isinstance(c, sa.ForeignKeyConstraint) else _named(name, c) for c in columns)
        op.create_table(name, *columns, sa.PrimaryKeyConstraint(*key, name=f"pk_{name}"), schema=schema)

    def _named(name: str, c: sa.ForeignKeyConstraint) -> sa.ForeignKeyConstraint:
        column = c.column_keys[0]
        c.name = f"fk_{name}_{column}_{next(iter(c.elements)).target_fullname.split('.')[-2]}"
        return c

    table(
        "structure", ["id"],
        _text("id", nullable=False), sa.Column("kind", sa.String(16), nullable=False),
        _num("lon", nullable=False), _num("lat", nullable=False),
        _num("ground_elevation_m"), _num("height_m"),
        sa.Column("material", sa.String(32)), sa.Column("shape", sa.String(32)),
        _num("strength_dan"), _attributes(),
    )  # fmt: skip
    op.create_index("ix_structure_lon_lat", "structure", ["lon", "lat"], schema=schema)
    table(
        "power_transformer", ["id"],
        _text("id", nullable=False), *_owner("substation_code", "substation"),
        _text("name"), _text("equipment_id"), _num("lon"), _num("lat"),
        _num("primary_kv", nullable=False), _num("secondary_kv", nullable=False), _num("tertiary_kv"),
        _num("rated_mva", nullable=False), sa.Column("forced_mva", JSON, nullable=False),
        sa.Column("vector_group", sa.String(16)), _num("r_pct"), _num("x_pct"), _num("no_load_loss_kw"),
        _text("primary_bus"), _text("secondary_bus"), _text("primary_node"), _text("secondary_node"),
        sa.Column("in_service", sa.Boolean(), nullable=False), _attributes(),
    )  # fmt: skip
    table(
        "substation_equipment", ["id"],
        _text("id", nullable=False), *_owner("substation_code", "substation"),
        sa.Column("kind", sa.String(16), nullable=False), _text("name"), _num("nominal_kv"),
        _num("lon"), _num("lat"), _text("from_node"), _text("to_node"),
        sa.Column("state", sa.String(8), nullable=False), _num("rated_current_a"), _attributes(),
    )  # fmt: skip
    for name in ("power_transformer", "substation_equipment"):
        op.create_index(f"ix_{name}_substation_code", name, ["substation_code"], schema=schema)
    table(
        "hv_line", ["id"],
        _text("id", nullable=False), _text("name", nullable=False), _num("nominal_kv", nullable=False),
        sa.Column("substation_codes", TEXTS, nullable=False), _attributes(),
    )  # fmt: skip
    table(
        "hv_segment", ["id"],
        _text("id", nullable=False), _text("line_id", nullable=False),
        sa.ForeignKeyConstraint(["line_id"], [_ref("hv_line.id")], ondelete="CASCADE", onupdate="CASCADE"),
        *_span(),
    )  # fmt: skip
    op.create_index("ix_hv_segment_line_id", "hv_segment", ["line_id"], schema=schema)
    table(
        "lv_segment", ["id"],
        _text("id", nullable=False), *_owner("feeder_code", "feeder"), _text("transformer_id", nullable=False),
        *_span(),
    )  # fmt: skip
    op.create_index(
        "ix_lv_segment_feeder_transformer", "lv_segment", ["feeder_code", "transformer_id"], schema=schema
    )
    table(
        "lv_load", ["feeder_code", "transformer_id", "node", "consumer_class", "phase"],
        *_owner("feeder_code", "feeder"), _text("transformer_id", nullable=False), _text("node", nullable=False),
        sa.Column("consumer_class", sa.String(64), nullable=False), sa.Column("phase", sa.String(4), nullable=False),
        sa.Column("customers", sa.Integer(), nullable=False), _num("energy_kwh_year", nullable=False),
        _num("kva", nullable=False), _num("generation_kw", nullable=False), _text("structure_id"), _attributes(),
    )  # fmt: skip
    table(
        "load_profile", ["owner_kind", "owner", "day_type"],
        sa.Column("owner_kind", sa.String(16), nullable=False), sa.Column("owner", sa.String(64), nullable=False),
        sa.Column("day_type", sa.String(16), nullable=False), sa.Column("values", JSON, nullable=False),
        _attributes(),
    )  # fmt: skip


def upgrade() -> None:
    schema = _schema()
    _hierarchy_table("region", None)
    _copy("circle", "region")
    _hierarchy_table("sub_region", ("region_code", "region"))
    _copy("division", "sub_region", ("region_code", "circle_code"))
    _move_substations(
        ("sub_division_code", "sub_division"),
        ("sub_region_code", "sub_region"),
        f"(SELECT division_code FROM {_q('sub_division')} d "  # noqa: S608
        f"WHERE d.code = {_q('substation')}.sub_division_code)",
    )
    for table in ("sub_division", "division", "circle"):
        op.drop_table(table, schema=schema)

    op.add_column("feeder", sa.Column("power_transformer_id", sa.Text()), schema=schema)
    op.add_column("node", sa.Column("structure_id", sa.Text()), schema=schema)
    op.add_column("customer_load", sa.Column("customers", sa.Integer()), schema=schema)
    op.add_column("customer_load", sa.Column("energy_kwh_year", sa.Float()), schema=schema)
    _create_grid_tables()


def downgrade() -> None:
    schema = _schema()
    for table in GRID_TABLES:
        op.drop_table(table, schema=schema)
    for table, column in (
        ("customer_load", "energy_kwh_year"), ("customer_load", "customers"),
        ("node", "structure_id"), ("feeder", "power_transformer_id"),
    ):  # fmt: skip
        op.drop_column(table, column, schema=schema)
    _hierarchy_table("circle", None)
    _copy("region", "circle")
    _hierarchy_table("division", ("circle_code", "circle"))
    _copy("sub_region", "division", ("circle_code", "region_code"))
    _hierarchy_table("sub_division", ("division_code", "division"))
    _copy("sub_region", "sub_division", ("division_code", "code"))
    _move_substations(
        ("sub_region_code", "sub_region"), ("sub_division_code", "sub_division"), "sub_region_code"
    )
    for table in ("sub_region", "region"):
        op.drop_table(table, schema=schema)
