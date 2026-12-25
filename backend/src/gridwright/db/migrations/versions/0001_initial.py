"""Initial schema without database extensions.

Every table goes into the configured schema (``GRIDWRIGHT_DATABASE_SCHEMA``), read from the version-table
schema of the migration context. Coordinates are lon/lat columns and embeddings real[] arrays, so neither
PostGIS nor pgvector is required.

Revision ID: 0001_initial
Revises:
Create Date: 2026-10-12
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _schema() -> str:
    return op.get_context().version_table_schema or "gridplan"


def upgrade() -> None:
    schema = _schema()
    op.create_table(
        "chat_thread",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("summarised_until", sa.Integer(), nullable=False),
        sa.Column("entities", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("pending", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_chat_thread")),
        schema=schema,
    )
    op.create_index(
        op.f("ix_chat_thread_updated_at"), "chat_thread", ["updated_at"], unique=False, schema=schema
    )
    op.create_table(
        "circle",
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("aliases", sa.ARRAY(sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("code", name=op.f("pk_circle")),
        schema=schema,
    )
    op.create_table(
        "edit_command",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("feeder_code", sa.Text(), nullable=True),
        sa.Column("thread_id", sa.Text(), nullable=True),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("command", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("inverse", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_edit_command")),
        schema=schema,
    )
    op.create_index(
        op.f("ix_edit_command_feeder_code"), "edit_command", ["feeder_code"], unique=False, schema=schema
    )
    op.create_index(
        op.f("ix_edit_command_thread_id"), "edit_command", ["thread_id"], unique=False, schema=schema
    )
    op.create_table(
        "equipment",
        sa.Column("type", sa.String(length=32), nullable=False),
        sa.Column("id", sa.String(length=128), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("rated_kv", sa.Float(), nullable=True),
        sa.Column("phases", sa.Integer(), nullable=True),
        sa.Column("rated_current_a", sa.Float(), nullable=True),
        sa.Column("rated_kva", sa.Float(), nullable=True),
        sa.Column("params", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("raw", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("type", "id", name=op.f("pk_equipment")),
        schema=schema,
    )
    op.create_index("ix_equipment_type_kv", "equipment", ["type", "rated_kv"], unique=False, schema=schema)
    op.create_table(
        "import_job",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("counts", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("report", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_import_job")),
        schema=schema,
    )
    op.create_table(
        "kb_chunk",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("refs", sa.ARRAY(sa.Text()), nullable=False),
        sa.Column("metadata", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("embedder", sa.Text(), nullable=False),
        sa.Column("embedding", sa.ARRAY(sa.REAL()), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_kb_chunk")),
        schema=schema,
    )
    op.create_index(op.f("ix_kb_chunk_kind"), "kb_chunk", ["kind"], unique=False, schema=schema)
    op.create_table(
        "kb_document",
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("content", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_kb_document")),
        schema=schema,
    )
    op.create_table(
        "kb_edge",
        sa.Column("src", sa.Text(), nullable=False),
        sa.Column("dst", sa.Text(), nullable=False),
        sa.Column("relation", sa.String(length=48), nullable=False),
        sa.Column("properties", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.PrimaryKeyConstraint("src", "dst", "relation", name=op.f("pk_kb_edge")),
        schema=schema,
    )
    op.create_index("ix_kb_edge_dst", "kb_edge", ["dst"], unique=False, schema=schema)
    op.create_table(
        "kb_node",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("label", sa.Text(), nullable=True),
        sa.Column("properties", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_kb_node")),
        schema=schema,
    )
    op.create_index(op.f("ix_kb_node_kind"), "kb_node", ["kind"], unique=False, schema=schema)
    op.create_table(
        "memory_item",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("scope", sa.String(length=16), nullable=False),
        sa.Column("thread_id", sa.Text(), nullable=True),
        sa.Column("feeder_code", sa.Text(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("embedder", sa.Text(), nullable=False),
        sa.Column("embedding", sa.ARRAY(sa.REAL()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_memory_item")),
        schema=schema,
    )
    op.create_index(
        op.f("ix_memory_item_feeder_code"), "memory_item", ["feeder_code"], unique=False, schema=schema
    )
    op.create_index(
        op.f("ix_memory_item_thread_id"), "memory_item", ["thread_id"], unique=False, schema=schema
    )
    op.create_table(
        "chat_message",
        sa.Column("thread_id", sa.String(length=64), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("agent", sa.Text(), nullable=True),
        sa.Column("steps", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("actions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("suggestions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("ui", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(
            ["thread_id"],
            [f"{schema}.chat_thread.id"],
            name=op.f("fk_chat_message_thread_id_chat_thread"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("thread_id", "seq", name=op.f("pk_chat_message")),
        schema=schema,
    )
    op.create_table(
        "division",
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("aliases", sa.ARRAY(sa.Text()), nullable=False),
        sa.Column("circle_code", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["circle_code"],
            [f"{schema}.circle.code"],
            name=op.f("fk_division_circle_code_circle"),
            onupdate="CASCADE",
        ),
        sa.PrimaryKeyConstraint("code", name=op.f("pk_division")),
        schema=schema,
    )
    op.create_index(op.f("ix_division_circle_code"), "division", ["circle_code"], unique=False, schema=schema)
    op.create_table(
        "sub_division",
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("aliases", sa.ARRAY(sa.Text()), nullable=False),
        sa.Column("division_code", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["division_code"],
            [f"{schema}.division.code"],
            name=op.f("fk_sub_division_division_code_division"),
            onupdate="CASCADE",
        ),
        sa.PrimaryKeyConstraint("code", name=op.f("pk_sub_division")),
        schema=schema,
    )
    op.create_index(
        op.f("ix_sub_division_division_code"), "sub_division", ["division_code"], unique=False, schema=schema
    )
    op.create_table(
        "substation",
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("aliases", sa.ARRAY(sa.Text()), nullable=False),
        sa.Column("sub_division_code", sa.String(length=64), nullable=False),
        sa.Column("voltage_primary_kv", sa.Float(), nullable=True),
        sa.Column("voltage_secondary_kv", sa.Float(), nullable=False),
        sa.Column("lon", sa.Float(), nullable=True),
        sa.Column("lat", sa.Float(), nullable=True),
        sa.Column("source_equipment_ids", sa.ARRAY(sa.Text()), nullable=False),
        sa.Column("capacity_mva", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["sub_division_code"],
            [f"{schema}.sub_division.code"],
            name=op.f("fk_substation_sub_division_code_sub_division"),
            onupdate="CASCADE",
        ),
        sa.PrimaryKeyConstraint("code", name=op.f("pk_substation")),
        schema=schema,
    )
    op.create_index(
        op.f("ix_substation_sub_division_code"),
        "substation",
        ["sub_division_code"],
        unique=False,
        schema=schema,
    )
    op.create_table(
        "feeder",
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("aliases", sa.ARRAY(sa.Text()), nullable=False),
        sa.Column("substation_code", sa.String(length=64), nullable=False),
        sa.Column("voltage_kv", sa.Float(), nullable=False),
        sa.Column("mode", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("head_node_id", sa.Text(), nullable=True),
        sa.Column("source", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["substation_code"],
            [f"{schema}.substation.code"],
            name=op.f("fk_feeder_substation_code_substation"),
            onupdate="CASCADE",
        ),
        sa.PrimaryKeyConstraint("code", name=op.f("pk_feeder")),
        schema=schema,
    )
    op.create_index(
        op.f("ix_feeder_substation_code"), "feeder", ["substation_code"], unique=False, schema=schema
    )
    op.create_table(
        "customer_load",
        sa.Column("feeder_code", sa.String(), nullable=False),
        sa.Column("device_id", sa.Text(), nullable=False),
        sa.Column("customer_id", sa.Text(), nullable=False),
        sa.Column("consumer_class", sa.String(length=64), nullable=False),
        sa.Column("kva", sa.Float(), nullable=False),
        sa.Column("power_factor_pct", sa.Float(), nullable=False),
        sa.Column("phase", sa.String(length=4), nullable=False),
        sa.Column("load_year", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["feeder_code"],
            [f"{schema}.feeder.code"],
            name=op.f("fk_customer_load_feeder_code_feeder"),
            onupdate="CASCADE",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "feeder_code", "device_id", "customer_id", "phase", name=op.f("pk_customer_load")
        ),
        schema=schema,
    )
    op.create_table(
        "node",
        sa.Column("feeder_code", sa.String(length=64), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("lon", sa.Float(), nullable=True),
        sa.Column("lat", sa.Float(), nullable=True),
        sa.Column("schematic_x", sa.Float(), nullable=True),
        sa.Column("schematic_y", sa.Float(), nullable=True),
        sa.Column("label", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["feeder_code"],
            [f"{schema}.feeder.code"],
            name=op.f("fk_node_feeder_code_feeder"),
            onupdate="CASCADE",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("feeder_code", "id", name=op.f("pk_node")),
        schema=schema,
    )
    op.create_index("ix_node_id", "node", ["id"], unique=False, schema=schema)
    op.create_table(
        "section",
        sa.Column("feeder_code", sa.String(), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("from_node", sa.Text(), nullable=False),
        sa.Column("to_node", sa.Text(), nullable=False),
        sa.Column("phase", sa.String(length=4), nullable=False),
        sa.Column("vertices", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.ForeignKeyConstraint(
            ["feeder_code", "from_node"],
            [f"{schema}.node.feeder_code", f"{schema}.node.id"],
            name="fk_section_from_node",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["feeder_code", "to_node"],
            [f"{schema}.node.feeder_code", f"{schema}.node.id"],
            name="fk_section_to_node",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["feeder_code"],
            [f"{schema}.feeder.code"],
            name=op.f("fk_section_feeder_code_feeder"),
            onupdate="CASCADE",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("feeder_code", "id", name=op.f("pk_section")),
        schema=schema,
    )
    op.create_index("ix_section_from", "section", ["feeder_code", "from_node"], unique=False, schema=schema)
    op.create_index("ix_section_to", "section", ["feeder_code", "to_node"], unique=False, schema=schema)
    op.create_table(
        "device",
        sa.Column("feeder_code", sa.String(), nullable=False),
        sa.Column("type", sa.String(length=32), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("section_id", sa.Text(), nullable=False),
        sa.Column("location", sa.String(length=8), nullable=False),
        sa.Column("equipment_id", sa.Text(), nullable=True),
        sa.Column("phase", sa.String(length=4), nullable=True),
        sa.Column("state", sa.String(length=8), nullable=False),
        sa.Column("length_m", sa.Float(), nullable=True),
        sa.Column("normal_feeding_node", sa.Text(), nullable=True),
        sa.Column("label", sa.Text(), nullable=True),
        sa.Column("attributes", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(
            ["feeder_code", "section_id"],
            [f"{schema}.section.feeder_code", f"{schema}.section.id"],
            name="fk_device_section",
            onupdate="CASCADE",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("feeder_code", "type", "id", name=op.f("pk_device")),
        schema=schema,
    )
    op.create_index("ix_device_equipment", "device", ["type", "equipment_id"], unique=False, schema=schema)
    op.create_index("ix_device_section", "device", ["feeder_code", "section_id"], unique=False, schema=schema)


def downgrade() -> None:
    schema = _schema()
    op.drop_index("ix_device_section", table_name="device", schema=schema)
    op.drop_index("ix_device_equipment", table_name="device", schema=schema)
    op.drop_table("device", schema=schema)
    op.drop_index("ix_section_to", table_name="section", schema=schema)
    op.drop_index("ix_section_from", table_name="section", schema=schema)
    op.drop_table("section", schema=schema)
    op.drop_index("ix_node_id", table_name="node", schema=schema)
    op.drop_table("node", schema=schema)
    op.drop_table("customer_load", schema=schema)
    op.drop_index(op.f("ix_feeder_substation_code"), table_name="feeder", schema=schema)
    op.drop_table("feeder", schema=schema)
    op.drop_index(op.f("ix_substation_sub_division_code"), table_name="substation", schema=schema)
    op.drop_table("substation", schema=schema)
    op.drop_index(op.f("ix_sub_division_division_code"), table_name="sub_division", schema=schema)
    op.drop_table("sub_division", schema=schema)
    op.drop_index(op.f("ix_division_circle_code"), table_name="division", schema=schema)
    op.drop_table("division", schema=schema)
    op.drop_table("chat_message", schema=schema)
    op.drop_index(op.f("ix_memory_item_thread_id"), table_name="memory_item", schema=schema)
    op.drop_index(op.f("ix_memory_item_feeder_code"), table_name="memory_item", schema=schema)
    op.drop_table("memory_item", schema=schema)
    op.drop_index(op.f("ix_kb_node_kind"), table_name="kb_node", schema=schema)
    op.drop_table("kb_node", schema=schema)
    op.drop_index("ix_kb_edge_dst", table_name="kb_edge", schema=schema)
    op.drop_table("kb_edge", schema=schema)
    op.drop_table("kb_document", schema=schema)
    op.drop_index(op.f("ix_kb_chunk_kind"), table_name="kb_chunk", schema=schema)
    op.drop_table("kb_chunk", schema=schema)
    op.drop_table("import_job", schema=schema)
    op.drop_index("ix_equipment_type_kv", table_name="equipment", schema=schema)
    op.drop_table("equipment", schema=schema)
    op.drop_index(op.f("ix_edit_command_thread_id"), table_name="edit_command", schema=schema)
    op.drop_index(op.f("ix_edit_command_feeder_code"), table_name="edit_command", schema=schema)
    op.drop_table("edit_command", schema=schema)
    op.drop_table("circle", schema=schema)
    op.drop_index(op.f("ix_chat_thread_updated_at"), table_name="chat_thread", schema=schema)
    op.drop_table("chat_thread", schema=schema)
