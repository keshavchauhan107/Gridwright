"""Rule book, validation history and LLM call log in PostgreSQL.

``PostgresRulebookRepository.sync`` is idempotent and cheap when nothing changed (it compares the rule book's
content hash first), so it runs on every startup.
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridwright.core.errors import NotFoundError
from gridwright.db.dialect import insert_for
from gridwright.db.models import (
    LlmCallRow,
    RulebookRow,
    RuleChangeRow,
    RuleDefinitionRow,
    ValidationFindingRow,
    ValidationRunRow,
)
from gridwright.db.session import transaction
from gridwright.llm.usage import Call
from gridwright.rules.base import Finding, Severity
from gridwright.rules.repository import RuleChange, RulePatch, ValidationRun, apply_patch, merge
from gridwright.rules.rulebook import ParameterInfo, Reference, Rulebook, RuleDefinition

SYNC_ACTOR = "rulebook-sync"


def _definition(row: RuleDefinitionRow) -> RuleDefinition:
    return RuleDefinition(
        id=row.id,
        title=row.title,
        category=row.category,
        scope=row.scope,
        severity=Severity(row.severity),
        default_severity=Severity(row.default_severity),
        enabled=row.enabled,
        statement=row.statement,
        rationale=row.rationale,
        evidence=row.evidence,
        references=tuple(Reference.model_validate(r) for r in row.references or []),
        cim_classes=tuple(row.cim_classes or ()),
        equipment_types=tuple(row.equipment_types or ()),
        parameters=tuple(row.parameters or ()),
        param_overrides=row.param_overrides or {},
        revision=row.revision,
    )


def _values(d: RuleDefinition, rulebook_id: str, actor: str) -> dict[str, Any]:
    return {
        "id": d.id,
        "rulebook_id": rulebook_id,
        "category": d.category,
        "scope": d.scope,
        "title": d.title,
        "statement": d.statement,
        "rationale": d.rationale,
        "evidence": d.evidence,
        "references": [r.model_dump(mode="json") for r in d.references],
        "cim_classes": list(d.cim_classes),
        "equipment_types": list(d.equipment_types),
        "parameters": list(d.parameters),
        "default_severity": (d.default_severity or d.severity).value,
        "severity": d.severity.value,
        "enabled": d.enabled,
        "param_overrides": d.param_overrides,
        "revision": d.revision,
        "updated_by": actor,
        "updated_at": func.now(),
        "retired_at": None,
    }


class PostgresRulebookRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def sync(self, builtin: Rulebook) -> list[str]:
        digest = builtin.content_hash()
        async with transaction(self.sessions) as session:
            book = await session.get(RulebookRow, builtin.id)
            if book is not None and book.content_hash == digest:
                return []
            stored = {
                r.id: r
                for r in (
                    await session.scalars(
                        select(RuleDefinitionRow).where(RuleDefinitionRow.retired_at.is_(None))
                    )
                ).all()
            }
            book_values = {
                "id": builtin.id,
                "version": builtin.version,
                "title": builtin.title,
                "description": builtin.description,
                "parameters": {k: v.model_dump() for k, v in builtin.parameters.items()},
                "content_hash": digest,
                "synced_at": func.now(),
            }
            stmt = insert_for(session, RulebookRow).values(book_values)
            await session.execute(
                stmt.on_conflict_do_update(
                    index_elements=["id"], set_={k: stmt.excluded[k] for k in book_values}
                )
            )
            changed: list[str] = []
            for rule in builtin.rules:
                row = stored.pop(rule.id, None)
                merged, did_change = merge(rule, _definition(row) if row else None)
                if not did_change:
                    continue
                values = _values(merged, builtin.id, SYNC_ACTOR)
                stmt = insert_for(session, RuleDefinitionRow).values(values)
                await session.execute(
                    stmt.on_conflict_do_update(
                        index_elements=["id"], set_={k: stmt.excluded[k] for k in values if k != "id"}
                    )
                )
                session.add(
                    RuleChangeRow(
                        rule_id=rule.id,
                        actor=SYNC_ACTOR,
                        change={"rulebook_version": builtin.version, "revision": merged.revision},
                    )
                )
                changed.append(rule.id)
            for rule_id in stored:  # left the rule book: retire, keep the history
                await session.execute(
                    update(RuleDefinitionRow)
                    .where(RuleDefinitionRow.id == rule_id)
                    .values(retired_at=func.now())
                )
                session.add(RuleChangeRow(rule_id=rule_id, actor=SYNC_ACTOR, change={"retired": True}))
                changed.append(rule_id)
            return changed

    async def load(self) -> Rulebook:
        async with self.sessions() as session:
            books = (await session.scalars(select(RulebookRow))).all()
            if not books:
                raise NotFoundError("The rule book has not been synchronised into the database")
            book = max(books, key=lambda b: b.synced_at)
            rows = (
                await session.scalars(
                    select(RuleDefinitionRow)
                    .where(RuleDefinitionRow.rulebook_id == book.id, RuleDefinitionRow.retired_at.is_(None))
                    .order_by(RuleDefinitionRow.id)
                )
            ).all()
        return Rulebook(
            id=book.id,
            version=book.version,
            title=book.title,
            description=book.description,
            parameters={k: ParameterInfo(**v) for k, v in (book.parameters or {}).items()},
            rules=tuple(_definition(r) for r in rows),
        )

    async def update(self, rule_id: str, patch: RulePatch, actor: str) -> RuleDefinition:
        async with transaction(self.sessions) as session:
            row = await session.get(RuleDefinitionRow, rule_id, with_for_update=True)
            if row is None or row.retired_at is not None:
                raise NotFoundError(f"Rule {rule_id!r} does not exist")
            patched = apply_patch(_definition(row), patch)
            row.enabled = patched.enabled
            row.severity = patched.severity.value
            row.param_overrides = patched.param_overrides
            row.revision = patched.revision
            row.updated_by = actor
            row.updated_at = dt.datetime.now(dt.UTC)
            session.add(
                RuleChangeRow(rule_id=rule_id, actor=actor, change=patch.model_dump(exclude_none=True))
            )
        return patched

    async def changes(self, rule_id: str, limit: int = 50) -> list[RuleChange]:
        async with self.sessions() as session:
            rows = (
                await session.scalars(
                    select(RuleChangeRow)
                    .where(RuleChangeRow.rule_id == rule_id)
                    .order_by(RuleChangeRow.id.desc())
                    .limit(limit)
                )
            ).all()
        return [
            RuleChange(rule_id=r.rule_id, actor=r.actor, change=r.change, created_at=r.created_at)
            for r in rows
        ]


def _run(row: ValidationRunRow, findings: list[Finding] | None = None) -> ValidationRun:
    return ValidationRun(
        id=row.id,
        feeder_code=row.feeder_code,
        trigger=row.trigger,
        actor=row.actor,
        thread_id=row.thread_id,
        rulebook_version=row.rulebook_version,
        passed=row.passed,
        counts=row.counts or {},
        rules_run=list(row.rules_run or []),
        created_at=row.created_at,
        findings=findings,
    )


class PostgresValidationRunRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def record(self, run: ValidationRun) -> ValidationRun:
        async with transaction(self.sessions) as session:
            row = ValidationRunRow(**run.model_dump(exclude={"findings", "created_at"}))
            session.add(row)
            await session.flush()
            findings = [
                {
                    "run_id": row.id,
                    "seq": i,
                    "rule_id": f.rule_id,
                    "severity": f.severity.value,
                    "title": f.title,
                    "message": f.message,
                    "element_ids": f.element_ids,
                    "suggestion": f.suggestion,
                    "fix": f.fix,
                }
                for i, f in enumerate(run.findings or [])
            ]
            for start in range(0, len(findings), 2_000):
                await session.execute(insert(ValidationFindingRow), findings[start : start + 2_000])
            await session.refresh(row)
            return _run(row, run.findings)

    async def runs(self, feeder_code: str, limit: int = 20) -> list[ValidationRun]:
        async with self.sessions() as session:
            rows = (
                await session.scalars(
                    select(ValidationRunRow)
                    .where(ValidationRunRow.feeder_code == feeder_code)
                    .order_by(ValidationRunRow.created_at.desc())
                    .limit(limit)
                )
            ).all()
        return [_run(r) for r in rows]

    async def get(self, run_id: uuid.UUID) -> ValidationRun:
        async with self.sessions() as session:
            row = await session.get(ValidationRunRow, run_id)
            if row is None:
                raise NotFoundError(f"Validation run {run_id} does not exist")
            rows = (
                await session.scalars(
                    select(ValidationFindingRow)
                    .where(ValidationFindingRow.run_id == run_id)
                    .order_by(ValidationFindingRow.seq)
                )
            ).all()
        findings = [
            Finding(
                rule_id=f.rule_id,
                severity=Severity(f.severity),
                title=f.title,
                message=f.message,
                feeder_code=row.feeder_code,
                element_ids=list(f.element_ids or []),
                suggestion=f.suggestion,
                fix=f.fix,
            )
            for f in rows
        ]
        return _run(row, findings)


class PostgresLlmCallLog:
    """Writes one ``llm_call`` row per completion (the gateway's usage sink)."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def __call__(self, call: dict[str, Any]) -> None:
        async with transaction(self.sessions) as session:
            session.add(LlmCallRow(**call))

    async def calls(self, since: dt.datetime | None, limit: int) -> list[Call]:
        """The newest calls since ``since``, newest first (``llm.usage.History``)."""
        r = LlmCallRow
        stmt = select(
            r.created_at, r.model, r.purpose, r.prompt_tokens, r.completion_tokens, r.total_tokens,
            r.latency_ms, r.status, r.error,
        ).order_by(r.created_at.desc(), r.id.desc()).limit(limit)  # fmt: skip
        if since is not None:
            stmt = stmt.where(r.created_at >= since)
        async with self.sessions() as session:
            rows = (await session.execute(stmt)).all()
        return [
            Call(at, model, purpose or "other", prompt, completion, total, ms, status == "ok", error)
            for at, model, purpose, prompt, completion, total, ms, status, error in rows
        ]

    async def summary(self, since: dt.datetime | None = None) -> list[dict[str, Any]]:
        stmt = select(
            LlmCallRow.model,
            func.count(),
            func.sum(LlmCallRow.total_tokens),
            func.avg(LlmCallRow.latency_ms),
        ).group_by(LlmCallRow.model)
        if since is not None:
            stmt = stmt.where(LlmCallRow.created_at >= since)
        async with self.sessions() as session:
            rows = (await session.execute(stmt)).all()
        return [
            {"model": m, "calls": int(n), "tokens": int(t or 0), "avg_latency_ms": round(float(a or 0))}
            for m, n, t, a in rows
        ]
