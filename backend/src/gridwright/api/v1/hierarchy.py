"""Hierarchy endpoints: circle, division, sub-division, substation, feeder."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Query

from gridwright.api.deps import ServicesDep
from gridwright.domain.enums import HierarchyLevel
from gridwright.domain.hierarchy import Hierarchy
from gridwright.services.hierarchy_service import SearchHit

router = APIRouter(prefix="/hierarchy", tags=["hierarchy"])


@router.get("", response_model=Hierarchy)
async def get_hierarchy(services: ServicesDep) -> Hierarchy:
    return await services.hierarchy.get()


@router.get("/tree")
async def tree(services: ServicesDep) -> list[dict[str, Any]]:
    return await services.hierarchy.tree()


@router.get("/search", response_model=list[SearchHit])
async def search(
    services: ServicesDep,
    q: Annotated[str, Query(min_length=1, max_length=100)],
    level: HierarchyLevel | None = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> list[SearchHit]:
    return await services.hierarchy.search(q, level, limit)


@router.post("/{level}", status_code=201)
async def create(
    services: ServicesDep, level: HierarchyLevel, data: Annotated[dict[str, Any], Body()]
) -> dict[str, Any]:
    entity = await services.hierarchy.create(level, data)
    return entity.model_dump(mode="json")


@router.patch("/{level}/{code}")
async def update(
    services: ServicesDep, level: HierarchyLevel, code: str, changes: Annotated[dict[str, Any], Body()]
) -> dict[str, Any]:
    entity = await services.hierarchy.update(level, code, changes)
    return entity.model_dump(mode="json")


@router.delete("/{level}/{code}")
async def delete(
    services: ServicesDep, level: HierarchyLevel, code: str, cascade: bool = False
) -> dict[str, Any]:
    return {"deleted": await services.hierarchy.delete(level, code, cascade=cascade)}
