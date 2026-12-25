"""SLD document 2.0: the single-line diagram is stored as one document, the SLD editor's ``DiagramFile``.

* ``sld_diagram.document`` (JSONB): the whole document (docs/sld-document.md). ``format_version`` is ``2.0.0``
  for rows that have it.
* The 1.0 part columns (``elements``, ``buses``, ``junctions``, ``wires``; ``underlay`` already was) become
  nullable. They are read only to convert a row that has no ``document`` yet, which happens the first time
  the diagram is read after this migration; a later migration drops them.
* ``coordinate_system`` ``SLD-GRID``: snap grid 10 (was 20); positions are symbol hotspots, not box centres.

The downgrade removes ``document``. Rows written in 2.0 have no 1.0 parts any more: they are deleted, and
their feeders get the automatic layout again on the next view (planner placements made in 2.0 are lost).

Revision ID: 0007_sld_document
Revises: 0006_sld_diagram
Create Date: 2026-11-12
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007_sld_document"
down_revision: str | None = "0006_sld_diagram"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = postgresql.JSONB(astext_type=sa.Text())
_PARTS = ("elements", "buses", "junctions", "wires")


def _schema() -> str:
    return op.get_context().version_table_schema or "gridplan"


def _set_grid(schema: str, grid: float, definition: dict[str, object]) -> None:
    systems = sa.table(
        "coordinate_system", sa.column("id"), sa.column("grid"), sa.column("definition", JSONB), schema=schema
    )
    op.execute(systems.update().where(systems.c.id == "SLD-GRID").values(grid=grid, definition=definition))


def upgrade() -> None:
    schema = _schema()
    op.add_column("sld_diagram", sa.Column("document", JSONB, nullable=True), schema=schema)
    for part in _PARTS:
        op.alter_column("sld_diagram", part, existing_type=JSONB, nullable=True, schema=schema)
    _set_grid(schema, 10.0, {"origin": "free", "placement": "symbol hotspot", "used_by": ["sld_diagram"]})


def downgrade() -> None:
    schema = _schema()
    diagrams = sa.table("sld_diagram", sa.column("document", JSONB), schema=schema)
    op.execute(diagrams.delete().where(diagrams.c.document.is_not(None)))
    for part in _PARTS:
        op.alter_column("sld_diagram", part, existing_type=JSONB, nullable=False, schema=schema)
    op.drop_column("sld_diagram", "document", schema=schema)
    _set_grid(schema, 20.0, {"origin": "free", "symbol_box": 40, "used_by": ["sld_diagram"]})
