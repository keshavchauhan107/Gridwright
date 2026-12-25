"""Indexes for the set-based network reads (map overview, edit history).

* ``ix_device_open_switch``: partial index on the few open switching devices, so the overview query's
  "is this section open?" test is an index probe instead of a scan of every device.
* ``ix_edit_command_feeder_id``: history and undo read one feeder's commands newest first.

Revision ID: 0005_network_read_indexes
Revises: 0004_sketch_import
Create Date: 2026-10-17
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_network_read_indexes"
down_revision: str | None = "0004_sketch_import"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _schema() -> str:
    return op.get_context().version_table_schema or "gridplan"


def upgrade() -> None:
    schema = _schema()
    op.create_index(
        "ix_device_open_switch",
        "device",
        ["feeder_code", "section_id"],
        unique=False,
        schema=schema,
        postgresql_where=sa.text("state = 'open'"),
    )
    op.create_index(
        "ix_edit_command_feeder_id", "edit_command", ["feeder_code", "id"], unique=False, schema=schema
    )


def downgrade() -> None:
    schema = _schema()
    op.drop_index("ix_edit_command_feeder_id", table_name="edit_command", schema=schema)
    op.drop_index("ix_device_open_switch", table_name="device", schema=schema)
