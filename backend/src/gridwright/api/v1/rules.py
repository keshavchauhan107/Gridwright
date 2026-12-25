"""Rule book and validation history.

Operators tune the effective rule book here (disable a rule, change its severity, override its parameters);
every change is audited, and the next validation uses it.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel

from gridwright.api.deps import ServicesDep
from gridwright.core.errors import NotFoundError
from gridwright.rules.engine import RuleInfo
from gridwright.rules.repository import RuleChange, RulePatch, ValidationRun
from gridwright.rules.rulebook import ParameterInfo

router = APIRouter(tags=["rules"])


class RulebookInfo(BaseModel):
    id: str
    version: str
    title: str
    description: str
    parameters: dict[str, ParameterInfo]
    rules: int
    enabled: int
    customised: list[str]


@router.get("/rulebook", response_model=RulebookInfo)
async def rulebook(services: ServicesDep) -> RulebookInfo:
    book = await services.rulebook.active()
    return RulebookInfo(
        id=book.id,
        version=book.version,
        title=book.title,
        description=book.description,
        parameters=book.parameters,
        rules=len(book.rules),
        enabled=sum(1 for r in book.rules if r.enabled),
        customised=[r.id for r in book.rules if r.customised],
    )


@router.get("/rules", response_model=list[RuleInfo])
async def rules(services: ServicesDep, category: str | None = None) -> list[RuleInfo]:
    found = await services.rulebook.catalogue(services.networks.params)
    return [r for r in found if category is None or r.category == category]


@router.get("/rules/{rule_id}", response_model=RuleInfo)
async def rule(services: ServicesDep, rule_id: str) -> RuleInfo:
    found = await services.rulebook.rule(rule_id, services.networks.params)
    if found is None:
        raise NotFoundError(f"Rule {rule_id!r} does not exist")
    return found


@router.patch("/rules/{rule_id}", response_model=RuleInfo)
async def update_rule(services: ServicesDep, rule_id: str, patch: RulePatch) -> RuleInfo:
    await services.rulebook.update_rule(rule_id, patch, actor="api")
    return await rule(services, rule_id)


@router.get("/rules/{rule_id}/changes", response_model=list[RuleChange])
async def rule_changes(
    services: ServicesDep, rule_id: str, limit: Annotated[int, Query(ge=1, le=500)] = 50
) -> list[RuleChange]:
    return await services.rulebook.changes(rule_id, limit)


@router.get("/feeders/{code}/validations", response_model=list[ValidationRun])
async def validation_runs(
    services: ServicesDep, code: str, limit: Annotated[int, Query(ge=1, le=200)] = 20
) -> list[ValidationRun]:
    return await services.rulebook.history(code, limit)


@router.get("/validations/{run_id}", response_model=ValidationRun)
async def validation_run(services: ServicesDep, run_id: uuid.UUID) -> ValidationRun:
    return await services.rulebook.run(run_id)
