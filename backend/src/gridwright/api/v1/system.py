"""Health, readiness and metadata."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel

from gridwright import __version__
from gridwright.api.deps import ServicesDep
from gridwright.domain.enums import (
    DeviceLocation,
    DeviceType,
    EquipmentType,
    HierarchyLevel,
    NetworkMode,
    Phase,
)
from gridwright.formats.nahb import FORMAT_VERSION

health_router = APIRouter(tags=["health"])
router = APIRouter(tags=["meta"])


class Health(BaseModel):
    status: str
    version: str


class Readiness(BaseModel):
    status: str
    database: str
    llm: str
    feeders: int


@health_router.get("/health", response_model=Health)
async def health() -> Health:
    return Health(status="ok", version=__version__)


@health_router.get("/ready", response_model=Readiness)
async def ready(request: Request) -> Readiness:
    services = getattr(request.app.state, "services", None)
    if services is None:
        return Readiness(status="starting", database="unknown", llm="unknown", feeders=0)
    settings = services.settings
    status, database = "ok", "workspace"
    if settings.database_enabled:
        try:
            from gridwright.db.session import ping

            await ping(services.store.engine)
            database = "ok"
        except Exception:
            status, database = "degraded", "unreachable"
    h = await services.hierarchy.get()
    return Readiness(
        status=status,
        database=database,
        llm="+".join(settings.llm_providers) if settings.llm_enabled else "rule-based",
        feeders=len(h.feeders),
    )


@router.get("/meta")
async def meta(services: ServicesDep) -> dict[str, Any]:
    """Enumerations, rules and defaults the frontend needs."""
    settings = services.settings
    return {
        "version": __version__,
        "nahb_format_version": FORMAT_VERSION,
        "database": settings.database_enabled,
        "llm": {
            "enabled": settings.llm_enabled,
            "planner": settings.llm_model_planner,
            "keys": len(settings.gemini_api_keys)
            + len(settings.openrouter_api_keys)
            + len(settings.huggingface_api_keys),
            "providers": settings.llm_providers,  # in the order they are tried
        },
        "scenes": bool(settings.scene_url),  # there is a 3D view
        "typical_equipment": services.equipment.typical,
        "nominal_kv": services.networks.params.nominal_kv,
        "enums": {
            "device_type": {d.value: d.cyme_code for d in DeviceType},
            "phase": [p.value for p in Phase],
            "device_location": [loc.value for loc in DeviceLocation],
            "equipment_type": [e.value for e in EquipmentType],
            "network_mode": [m.value for m in NetworkMode],
            "hierarchy_level": [lv.value for lv in HierarchyLevel],
        },
    }
