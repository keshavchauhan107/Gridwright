"""Rule book, validation history and LLM call log.

* ``rulebook``, ``rule_definition``: the network creation rule book; validation reads the effective rules
  (enabled flag, severity, parameter overrides) from here. Rows are filled by the rule-book synchronisation
  on startup (``gridwright rulebook sync``), not by this migration, so the schema stays independent of the rule
  book's version.
* ``rule_change``: audit trail of operator edits and synchronisations.
* ``validation_run``, ``validation_finding``: every validation on create, edit, import and on request.
* ``llm_call``: model, tokens, latency and outcome of every LLM completion.

Revision ID: 0003_rulebook_validation_llm
Revises: 0002_chat_attachments
Create Date: 2026-10-14
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_rulebook_validation_llm"
down_revision: str | None = "0002_chat_attachments"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = postgresql.JSONB(astext_type=sa.Text())


def _schema() -> str:
    return op.get_context().version_table_schema or "gridplan"


def _now() -> sa.Column[Any]:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def upgrade() -> None:
    schema = _schema()
    op.create_table(
        "rulebook",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("version", sa.String(length=32), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("parameters", JSONB, nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("synced_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rulebook")),
        schema=schema,
    )
    op.create_table(
        "rule_definition",
        sa.Column("id", sa.String(length=16), nullable=False),
        sa.Column("rulebook_id", sa.String(length=64), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("scope", sa.String(length=16), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("statement", sa.Text(), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("evidence", sa.Text(), nullable=False),
        sa.Column("references", JSONB, nullable=False),
        sa.Column("cim_classes", sa.ARRAY(sa.Text()), nullable=False),
        sa.Column("equipment_types", sa.ARRAY(sa.Text()), nullable=False),
        sa.Column("parameters", sa.ARRAY(sa.Text()), nullable=False),
        sa.Column("default_severity", sa.String(length=8), nullable=False),
        sa.Column("severity", sa.String(length=8), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("param_overrides", JSONB, nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("updated_by", sa.Text(), nullable=False),
        _now(),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["rulebook_id"],
            [f"{schema}.rulebook.id"],
            name=op.f("fk_rule_definition_rulebook_id_rulebook"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rule_definition")),
        sa.CheckConstraint(
            "severity IN ('error', 'warning', 'info')", name=op.f("ck_rule_definition_severity")
        ),
        schema=schema,
    )
    op.create_index(
        op.f("ix_rule_definition_rulebook_id"),
        "rule_definition",
        ["rulebook_id"],
        unique=False,
        schema=schema,
    )
    op.create_index(
        op.f("ix_rule_definition_category"), "rule_definition", ["category"], unique=False, schema=schema
    )
    op.create_table(
        "rule_change",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("rule_id", sa.String(length=16), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("change", JSONB, nullable=False),
        _now(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rule_change")),
        schema=schema,
    )
    op.create_index(op.f("ix_rule_change_rule_id"), "rule_change", ["rule_id"], unique=False, schema=schema)
    op.create_table(
        "validation_run",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("feeder_code", sa.Text(), nullable=False),
        sa.Column("trigger", sa.String(length=16), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("thread_id", sa.Text(), nullable=True),
        sa.Column("rulebook_version", sa.String(length=32), nullable=False),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column("counts", JSONB, nullable=False),
        sa.Column("rules_run", sa.ARRAY(sa.Text()), nullable=False),
        _now(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_validation_run")),
        schema=schema,
    )
    op.create_index(
        "ix_validation_run_feeder_created",
        "validation_run",
        ["feeder_code", "created_at"],
        unique=False,
        schema=schema,
    )
    op.create_table(
        "validation_finding",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("rule_id", sa.String(length=16), nullable=False),
        sa.Column("severity", sa.String(length=8), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("element_ids", sa.ARRAY(sa.Text()), nullable=False),
        sa.Column("suggestion", sa.Text(), nullable=True),
        sa.Column("fix", JSONB, nullable=True),
        sa.ForeignKeyConstraint(
            ["run_id"],
            [f"{schema}.validation_run.id"],
            name=op.f("fk_validation_finding_run_id_validation_run"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("run_id", "seq", name=op.f("pk_validation_finding")),
        schema=schema,
    )
    op.create_index(
        op.f("ix_validation_finding_rule_id"), "validation_finding", ["rule_id"], unique=False, schema=schema
    )
    op.create_table(
        "llm_call",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        _now(),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=True),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False),
        sa.Column("completion_tokens", sa.Integer(), nullable=False),
        sa.Column("total_tokens", sa.Integer(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_llm_call")),
        schema=schema,
    )
    op.create_index(op.f("ix_llm_call_created_at"), "llm_call", ["created_at"], unique=False, schema=schema)
    op.create_index(op.f("ix_llm_call_model"), "llm_call", ["model"], unique=False, schema=schema)


def downgrade() -> None:
    schema = _schema()
    op.drop_index(op.f("ix_llm_call_model"), table_name="llm_call", schema=schema)
    op.drop_index(op.f("ix_llm_call_created_at"), table_name="llm_call", schema=schema)
    op.drop_table("llm_call", schema=schema)
    op.drop_index(op.f("ix_validation_finding_rule_id"), table_name="validation_finding", schema=schema)
    op.drop_table("validation_finding", schema=schema)
    op.drop_index("ix_validation_run_feeder_created", table_name="validation_run", schema=schema)
    op.drop_table("validation_run", schema=schema)
    op.drop_index(op.f("ix_rule_change_rule_id"), table_name="rule_change", schema=schema)
    op.drop_table("rule_change", schema=schema)
    op.drop_index(op.f("ix_rule_definition_category"), table_name="rule_definition", schema=schema)
    op.drop_index(op.f("ix_rule_definition_rulebook_id"), table_name="rule_definition", schema=schema)
    op.drop_table("rule_definition", schema=schema)
    op.drop_table("rulebook", schema=schema)
