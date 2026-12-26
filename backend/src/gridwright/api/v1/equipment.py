"""Equipment library endpoints."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query

from gridwright.api.deps import ServicesDep
from gridwright.core.errors import NotFoundError
from gridwright.domain.enums import EquipmentType
from gridwright.domain.equipment import Equipment
from gridwright.domain.properties import registry_json
from gridwright.services.equipment_service import Recommendation

router = APIRouter(prefix="/equipment", tags=["equipment"])


@router.get("", response_model=list[Equipment], response_model_exclude={"__all__": {"raw"}})
async def list_equipment(
    services: ServicesDep,
    type: EquipmentType | None = None,
    q: Annotated[str | None, Query(max_length=64)] = None,
    kv: float | None = None,
    phases: Annotated[int | None, Query(ge=1, le=3)] = None,
    placeholders: bool = False,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[Equipment]:
    return await services.equipment.search(
        type, q, kv=kv, phases=phases, include_placeholders=placeholders, limit=limit, offset=offset
    )


@router.get("/properties")
async def properties() -> dict[str, list[dict[str, Any]]]:
    """The property registry: per equipment type, the nameplate values (read-only, from the library record)
    and the settings (editable per device) with their types, units, defaults and ranges."""
    return registry_json()


@router.get("/stats")
async def stats(services: ServicesDep) -> dict[str, Any]:
    return await services.equipment.stats()


@router.get("/recommend", response_model=list[Recommendation])
async def recommend(
    services: ServicesDep,
    type: EquipmentType,
    load_kva: float | None = None,
    kv: float | None = None,
    phases: Annotated[int | None, Query(ge=1, le=3)] = None,
) -> list[Recommendation]:
    return await services.equipment.recommend(type, load_kva=load_kva, kv=kv, phases=phases)


@router.get("/{type}/{equipment_id:path}", response_model=Equipment)
async def get_equipment(services: ServicesDep, type: EquipmentType, equipment_id: str) -> Equipment:
    item = await services.equipment.get(type, equipment_id)
    if item is None:
        raise NotFoundError(f"Equipment {type.value} {equipment_id!r} does not exist")
    return item
