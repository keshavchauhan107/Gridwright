"""The effective rule book and the validation history, for services, agents and the API."""

from __future__ import annotations

import asyncio
import uuid

from gridwright.core.errors import NotFoundError
from gridwright.core.logging import get_logger
from gridwright.rules.base import RuleParams
from gridwright.rules.engine import RuleInfo, ValidationReport, catalogue
from gridwright.rules.repository import (
    InMemoryRulebookRepository,
    InMemoryValidationRunRepository,
    RulebookRepository,
    RuleChange,
    RulePatch,
    ValidationRun,
    ValidationRunRepository,
)
from gridwright.rules.rulebook import Rulebook, builtin_rulebook

log = get_logger(__name__)


class RulebookService:
    def __init__(
        self,
        rules: RulebookRepository | None = None,
        runs: ValidationRunRepository | None = None,
    ) -> None:
        self.rules: RulebookRepository = rules or InMemoryRulebookRepository()
        self.runs: ValidationRunRepository = runs or InMemoryValidationRunRepository()
        self._active: Rulebook | None = None
        self._lock = asyncio.Lock()

    async def sync(self) -> list[str]:
        """Load the built-in rule book into the repository (startup, ``gridwright rulebook sync``)."""
        changed = await self.rules.sync(builtin_rulebook())
        self._active = None
        if changed:
            log.info("rule book synchronised", version=builtin_rulebook().version, changed=len(changed))
        return changed

    async def active(self) -> Rulebook:
        """The effective rule book (cached until a rule changes); synchronised first if it was never stored."""
        if self._active is None:
            async with self._lock:
                if self._active is None:
                    try:
                        self._active = await self.rules.load()
                    except NotFoundError:
                        await self.rules.sync(builtin_rulebook())
                        self._active = await self.rules.load()
        return self._active

    async def catalogue(self, base: RuleParams | None = None) -> list[RuleInfo]:
        return catalogue(await self.active(), base)

    async def rule(self, rule_id: str, base: RuleParams | None = None) -> RuleInfo | None:
        return next((r for r in await self.catalogue(base) if r.id == rule_id), None)

    async def update_rule(self, rule_id: str, patch: RulePatch, actor: str) -> None:
        await self.rules.update(rule_id, patch, actor)
        self._active = None

    async def changes(self, rule_id: str, limit: int = 50) -> list[RuleChange]:
        return await self.rules.changes(rule_id, limit)

    async def record(
        self, report: ValidationReport, trigger: str, actor: str = "system", thread_id: str | None = None
    ) -> ValidationRun:
        return await self.runs.record(ValidationRun.of(report, trigger, actor, thread_id))

    async def history(self, feeder_code: str, limit: int = 20) -> list[ValidationRun]:
        return await self.runs.runs(feeder_code, limit)

    async def run(self, run_id: uuid.UUID) -> ValidationRun:
        return await self.runs.get(run_id)
