"""Separate coordinate systems for the map and the single-line diagram.

* ``coordinate_system``: the systems positions are stored in, seeded with ``EPSG:4326`` (map: node lon/lat and
  section vertices) and ``SLD-GRID`` (single-line diagram units, y down, 20-unit snap grid).
* ``feeder.map_crs``: the map coordinate system of the feeder's nodes and sections (``EPSG:4326``).
* ``sld_diagram``: one single-line diagram per feeder (symbols, busbars, junctions, wires, underlay image) in
  ``SLD-GRID``.
* ``node.schematic_x`` / ``node.schematic_y`` are dropped: a point per node cannot describe an SLD, and the
  positions were the generated tree layout (or, for imported drawings, are rebuilt from the sketch job on the
  first view).

Revision ID: 0006_sld_diagram
Revises: 0005_network_read_indexes
Create Date: 2026-10-28
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006_sld_diagram"
down_revision: str | None = "0005_network_read_indexes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = postgresql.JSONB(astext_type=sa.Text())


def _schema() -> str:
    return op.get_context().version_table_schema or "gridplan"


def upgrade() -> None:
    schema = _schema()
    systems = op.create_table(
        "coordinate_system",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("units", sa.String(length=16), nullable=False),
        sa.Column("axis_order", sa.String(length=16), nullable=False),
        sa.Column("y_axis", sa.String(length=8), nullable=False),
        sa.Column("epsg", sa.Integer(), nullable=True),
        sa.Column("grid", sa.Float(), nullable=True),
        sa.Column("definition", JSONB, nullable=False),
        sa.CheckConstraint("kind IN ('geographic', 'diagram')", name=op.f("ck_coordinate_system_kind")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_coordinate_system")),
        schema=schema,
    )
    op.bulk_insert(
        systems,
        [
            {
                "id": "EPSG:4326", "kind": "geographic", "name": "WGS 84 longitude/latitude (map)",
                "units": "degree", "axis_order": "lon,lat", "y_axis": "north", "epsg": 4326, "grid": None,
                "definition": {"datum": "WGS84", "used_by": ["node.lon/lat", "section.vertices", "substation"]},
            },
            {
                "id": "SLD-GRID", "kind": "diagram", "name": "Single-line diagram units",
                "units": "diagram", "axis_order": "x,y", "y_axis": "down", "epsg": None, "grid": 20.0,
                "definition": {"origin": "free", "symbol_box": 40, "used_by": ["sld_diagram"]},
            },
        ],
    )  # fmt: skip

    op.add_column(
        "feeder",
        sa.Column("map_crs", sa.String(length=32), server_default=sa.text("'EPSG:4326'"), nullable=False),
        schema=schema,
    )
    op.create_foreign_key(
        op.f("fk_feeder_map_crs_coordinate_system"), "feeder", "coordinate_system", ["map_crs"], ["id"],
        source_schema=schema, referent_schema=schema,
    )  # fmt: skip

    op.create_table(
        "sld_diagram",
        sa.Column("feeder_code", sa.String(length=64), nullable=False),
        sa.Column(
            "coordinate_system_id", sa.String(length=32), server_default=sa.text("'SLD-GRID'"), nullable=False
        ),
        sa.Column("format_version", sa.String(length=16), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("elements", JSONB, nullable=False),
        sa.Column("buses", JSONB, nullable=False),
        sa.Column("junctions", JSONB, nullable=False),
        sa.Column("wires", JSONB, nullable=False),
        sa.Column("underlay", JSONB, nullable=True),
        sa.Column("updated_by", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["feeder_code"], [f"{schema}.feeder.code"], name=op.f("fk_sld_diagram_feeder_code_feeder"),
            ondelete="CASCADE", onupdate="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["coordinate_system_id"], [f"{schema}.coordinate_system.id"],
            name=op.f("fk_sld_diagram_coordinate_system_id_coordinate_system"),
        ),
        sa.PrimaryKeyConstraint("feeder_code", name=op.f("pk_sld_diagram")),
        schema=schema,
    )  # fmt: skip

    op.drop_column("node", "schematic_x", schema=schema)
    op.drop_column("node", "schematic_y", schema=schema)


def downgrade() -> None:
    schema = _schema()
    op.add_column("node", sa.Column("schematic_y", sa.Float(), nullable=True), schema=schema)
    op.add_column("node", sa.Column("schematic_x", sa.Float(), nullable=True), schema=schema)
    op.drop_table("sld_diagram", schema=schema)
    op.drop_constraint(
        op.f("fk_feeder_map_crs_coordinate_system"), "feeder", schema=schema, type_="foreignkey"
    )
    op.drop_column("feeder", "map_crs", schema=schema)
    op.drop_table("coordinate_system", schema=schema)
