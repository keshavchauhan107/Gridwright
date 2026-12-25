"""Persistence ports for the rule book and the validation history, with in-memory adapters.

The PostgreSQL adapters live in ``gridwright.store.postgres_rules``. Synchronisation semantics are the same for
both: built-in fields (texts, references, default severity) follow ``rulebook.yaml``; the operator's fields
(enabled, severity, parameter overrides) survive. A rule whose severity the operator never changed follows a
new default severity.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections import defaultdict, deque
from typing import Any, Protocol

from pydantic import BaseModel, Field

from gridwright.core.errors import NotFoundError, ValidationFailedError
from gridwright.rules.base import Finding, Severity
from gridwright.rules.engine import ValidationReport
from gridwright.rules.rulebook import Rulebook, RuleDefinition


class RulePatch(BaseModel):
    """An operator's change to a rule. ``param_overrides`` replaces the previous overrides."""

    enabled: bool | None = None
    severity: Severity | None = None
    param_overrides: dict[str, Any] | None = None
    reset: bool = Field(default=False, description="Return to the built-in settings first")


class RuleChange(BaseModel):
    rule_id: str
    actor: str
    change: dict[str, Any]
    created_at: dt.datetime = Field(default_factory=lambda: dt.datetime.now(dt.UTC))


class ValidationRun(BaseModel):
    id: uuid.UUID = Field(default_factory=uuid.uuid4)
    feeder_code: str
    trigger: str
    actor: str = "system"
    thread_id: str | None = None
    rulebook_version: str
    passed: bool
    counts: dict[str, int] = Field(default_factory=dict)
    rules_run: list[str] = Field(default_factory=list)
    created_at: dt.datetime = Field(default_factory=lambda: dt.datetime.now(dt.UTC))
    findings: list[Finding] | None = Field(default=None, description="Present when a single run is read")

    @classmethod
    def of(
        cls, report: ValidationReport, trigger: str, actor: str = "system", thread_id: str | None = None
    ) -> ValidationRun:
        return cls(
            feeder_code=report.feeder_code,
            trigger=trigger,
            actor=actor,
            thread_id=thread_id,
            rulebook_version=report.rulebook_version,
            passed=report.passed,
            counts=report.counts,
            rules_run=report.rules_run,
            findings=report.findings,
        )


class RulebookRepository(Protocol):
    async def sync(self, builtin: Rulebook) -> list[str]:
        """Bring stored rules in line with ``builtin``; return the ids that changed."""
        ...

    async def load(self) -> Rulebook: ...

    async def update(self, rule_id: str, patch: RulePatch, actor: str) -> RuleDefinition: ...

    async def changes(self, rule_id: str, limit: int = 50) -> list[RuleChange]: ...


class ValidationRunRepository(Protocol):
    async def record(self, run: ValidationRun) -> ValidationRun: ...

    async def runs(self, feeder_code: str, limit: int = 20) -> list[ValidationRun]: ...

    async def get(self, run_id: uuid.UUID) -> ValidationRun: ...


def merge(builtin: RuleDefinition, stored: RuleDefinition | None) -> tuple[RuleDefinition, bool]:
    """The stored rule updated to ``builtin`` (keeping operator settings) and whether anything changed."""
    if stored is None:
        return builtin.model_copy(update={"default_severity": builtin.severity}), True
    default = stored.default_severity or stored.severity
    customised_severity = stored.severity != default
    updated = builtin.model_copy(
        update={
            "default_severity": builtin.severity,
            "severity": stored.severity if customised_severity else builtin.severity,
            "enabled": stored.enabled,
            "param_overrides": {k: v for k, v in stored.param_overrides.items() if k in builtin.parameters},
            "revision": stored.revision,
        }
    )
    changed = updated.model_dump(exclude={"revision"}) != stored.model_dump(exclude={"revision"})
    if changed:
        updated = updated.model_copy(update={"revision": stored.revision + 1})
    return updated, changed


def apply_patch(rule: RuleDefinition, patch: RulePatch) -> RuleDefinition:
    if patch.reset:
        rule = rule.model_copy(
            update={
                "enabled": True,
                "severity": rule.default_severity or rule.severity,
                "param_overrides": {},
            }
        )
    update: dict[str, Any] = {}
    if patch.enabled is not None:
        update["enabled"] = patch.enabled
    if patch.severity is not None:
        update["severity"] = patch.severity
    if patch.param_overrides is not None:
        unknown = set(patch.param_overrides) - set(rule.parameters)
        if unknown:
            raise ValidationFailedError(
                f"{rule.id} has no parameters {sorted(unknown)}; it reads {list(rule.parameters)}"
            )
        update["param_overrides"] = patch.param_overrides
    patched = rule.model_copy(update={**update, "revision": rule.revision + 1})
    return RuleDefinition.model_validate(patched.model_dump())  # re-validate the overrides' types


class InMemoryRulebookRepository:
    """Rule book without a database: the built-in rules plus operator changes for the process lifetime."""

    def __init__(self) -> None:
        self._book: Rulebook | None = None
        self._changes: defaultdict[str, list[RuleChange]] = defaultdict(list)

    async def sync(self, builtin: Rulebook) -> list[str]:
        stored = {r.id: r for r in self._book.rules} if self._book else {}
        rules, changed = [], []
        for r in builtin.rules:
            merged, did_change = merge(r, stored.get(r.id))
            rules.append(merged)
            if did_change:
                changed.append(r.id)
        self._book = builtin.model_copy(update={"rules": tuple(rules)})
        return changed

    async def load(self) -> Rulebook:
        if self._book is None:
            from gridwright.rules.rulebook import builtin_rulebook

            await self.sync(builtin_rulebook())
        assert self._book is not None
        return self._book

    async def update(self, rule_id: str, patch: RulePatch, actor: str) -> RuleDefinition:
        book = await self.load()
        rule = book.get(rule_id)
        if rule is None:
            raise NotFoundError(f"Rule {rule_id!r} does not exist")
        patched = apply_patch(rule, patch)
        self._book = book.model_copy(
            update={"rules": tuple(patched if r.id == rule_id else r for r in book.rules)}
        )
        self._changes[rule_id].append(
            RuleChange(rule_id=rule_id, actor=actor, change=patch.model_dump(exclude_none=True))
        )
        return patched

    async def changes(self, rule_id: str, limit: int = 50) -> list[RuleChange]:
        return list(reversed(self._changes.get(rule_id, [])))[:limit]


class InMemoryValidationRunRepository:
    """Recent validation runs per feeder (bounded) for the process lifetime."""

    def __init__(self, keep_per_feeder: int = 50) -> None:
        self._runs: defaultdict[str, deque[ValidationRun]] = defaultdict(
            lambda: deque(maxlen=keep_per_feeder)
        )
        self._by_id: dict[uuid.UUID, ValidationRun] = {}

    async def record(self, run: ValidationRun) -> ValidationRun:
        runs = self._runs[run.feeder_code]
        if len(runs) == runs.maxlen:
            self._by_id.pop(runs[0].id, None)
        runs.append(run)
        self._by_id[run.id] = run
        return run

    async def runs(self, feeder_code: str, limit: int = 20) -> list[ValidationRun]:
        return [r.model_copy(update={"findings": None}) for r in reversed(self._runs.get(feeder_code, []))][
            :limit
        ]

    async def get(self, run_id: uuid.UUID) -> ValidationRun:
        run = self._by_id.get(run_id)
        if run is None:
            raise NotFoundError(f"Validation run {run_id} does not exist")
        return run
