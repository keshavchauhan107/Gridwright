"""Chat attachments: photos uploaded in the chat and the ``attachments`` list on each message.

Revision ID: 0002_chat_attachments
Revises: 0001_initial
Create Date: 2026-10-14
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_chat_attachments"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _schema() -> str:
    return op.get_context().version_table_schema or "gridplan"


def upgrade() -> None:
    schema = _schema()
    op.add_column(
        "chat_message",
        sa.Column(
            "attachments",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        schema=schema,
    )
    op.create_table(
        "chat_attachment",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("thread_id", sa.String(length=64), nullable=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("media_type", sa.String(length=64), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["thread_id"],
            [f"{schema}.chat_thread.id"],
            name=op.f("fk_chat_attachment_thread_id_chat_thread"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_chat_attachment")),
        schema=schema,
    )
    op.create_index(
        op.f("ix_chat_attachment_thread_id"), "chat_attachment", ["thread_id"], unique=False, schema=schema
    )


def downgrade() -> None:
    schema = _schema()
    op.drop_index(op.f("ix_chat_attachment_thread_id"), table_name="chat_attachment", schema=schema)
    op.drop_table("chat_attachment", schema=schema)
    op.drop_column("chat_message", "attachments", schema=schema)
