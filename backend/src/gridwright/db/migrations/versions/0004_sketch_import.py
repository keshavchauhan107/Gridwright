"""Hand-drawn SLD import: sketch jobs, their files, IR revisions and planner corrections.

* ``sketch_job``: one uploaded drawing (file metadata, SHA-256 for idempotent re-uploads, processing status,
  recognition model and usage, the feeder created on approval and the recorded review policy).
* ``sketch_file``: the original upload and the preprocessed image.
* ``sketch_revision``: the intermediate representation after recognition and after each correction batch.
* ``sketch_correction``: the planner's corrections (audit trail, training feedback).

Revision ID: 0004_sketch_import
Revises: 0003_rulebook_validation_llm
Create Date: 2026-10-15
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_sketch_import"
down_revision: str | None = "0003_rulebook_validation_llm"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = postgresql.JSONB(astext_type=sa.Text())


def _schema() -> str:
    return op.get_context().version_table_schema or "gridplan"


def _job_fk(schema: str, table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["job_id"],
        [f"{schema}.sketch_job.id"],
        name=op.f(f"fk_{table}_job_id_sketch_job"),
        ondelete="CASCADE",
    )


def upgrade() -> None:
    schema = _schema()
    op.create_table(
        "sketch_job",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("file_name", sa.Text(), nullable=False),
        sa.Column("media_type", sa.String(length=64), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("page", sa.Integer(), nullable=False),
        sa.Column("pages", sa.Integer(), nullable=False),
        sa.Column("attachment_id", sa.String(length=64), nullable=True),
        sa.Column("substation_code", sa.Text(), nullable=True),
        sa.Column("feeder_name", sa.Text(), nullable=True),
        sa.Column("voltage_kv", sa.Float(), nullable=True),
        sa.Column("feeder_code", sa.Text(), nullable=True),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("thread_id", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("detector", sa.String(length=32), nullable=True),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("prompt_version", sa.String(length=64), nullable=True),
        sa.Column("usage", JSONB, nullable=False),
        sa.Column("timings", JSONB, nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("review_policy", JSONB, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sketch_job")),
        schema=schema,
    )
    op.create_index(op.f("ix_sketch_job_status"), "sketch_job", ["status"], unique=False, schema=schema)
    op.create_index(op.f("ix_sketch_job_sha256"), "sketch_job", ["sha256"], unique=False, schema=schema)
    op.create_index(
        op.f("ix_sketch_job_feeder_code"), "sketch_job", ["feeder_code"], unique=False, schema=schema
    )
    op.create_table(
        "sketch_file",
        sa.Column("job_id", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("media_type", sa.String(length=64), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        _job_fk(schema, "sketch_file"),
        sa.PrimaryKeyConstraint("job_id", "kind", name=op.f("pk_sketch_file")),
        schema=schema,
    )
    op.create_table(
        "sketch_revision",
        sa.Column("job_id", sa.String(length=64), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("ir", JSONB, nullable=False),
        sa.Column("created_by", sa.String(length=16), nullable=False),
        sa.Column("summary", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        _job_fk(schema, "sketch_revision"),
        sa.PrimaryKeyConstraint("job_id", "number", name=op.f("pk_sketch_revision")),
        schema=schema,
    )
    op.create_table(
        "sketch_correction",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("job_id", sa.String(length=64), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("corrections", JSONB, nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        _job_fk(schema, "sketch_correction"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sketch_correction")),
        schema=schema,
    )
    op.create_index(
        op.f("ix_sketch_correction_job_id"), "sketch_correction", ["job_id"], unique=False, schema=schema
    )


def downgrade() -> None:
    schema = _schema()
    op.drop_index(op.f("ix_sketch_correction_job_id"), table_name="sketch_correction", schema=schema)
    op.drop_table("sketch_correction", schema=schema)
    op.drop_table("sketch_revision", schema=schema)
    op.drop_table("sketch_file", schema=schema)
    op.drop_index(op.f("ix_sketch_job_feeder_code"), table_name="sketch_job", schema=schema)
    op.drop_index(op.f("ix_sketch_job_sha256"), table_name="sketch_job", schema=schema)
    op.drop_index(op.f("ix_sketch_job_status"), table_name="sketch_job", schema=schema)
    op.drop_table("sketch_job", schema=schema)
