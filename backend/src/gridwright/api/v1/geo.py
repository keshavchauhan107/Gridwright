"""Map services (geocoding, routing, roads) and knowledge search."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from gridwright.api.deps import ServicesDep
from gridwright.core.errors import DependencyUnavailableError, ValidationFailedError
from gridwright.geo.osm import GeoService, Place, Route
from gridwright.knowledge.service import Hit, KnowledgeService
from gridwright.services.container import Services

router = APIRouter(prefix="/geo", tags=["geo"])
knowledge_router = APIRouter(prefix="/knowledge", tags=["knowledge"])


def _geo(services: Services) -> GeoService:
    geo = services.extras.get("geo")
    if geo is None:
        raise DependencyUnavailableError("Map services are not available")
    return geo


def _knowledge(services: Services) -> KnowledgeService:
    knowledge = services.extras.get("knowledge")
    if knowledge is None:
        raise DependencyUnavailableError("Knowledge service is not available")
    return knowledge


@router.get("/search", response_model=list[Place])
async def search(
    services: ServicesDep,
    q: Annotated[str, Query(min_length=2, max_length=200)],
    lon: float | None = None,
    lat: float | None = None,
) -> list[Place]:
    near = (lon, lat) if lon is not None and lat is not None else await services.hierarchy.centre()
    return await _geo(services).geocode(q, near=near, limit=8)


class RouteRequest(BaseModel):
    points: list[tuple[float, float]] = Field(min_length=2, max_length=25)
    profile: str = "driving"


@router.post("/route", response_model=Route)
async def route(services: ServicesDep, body: RouteRequest) -> Route:
    if body.profile not in {"driving", "walking", "cycling", "foot", "bike"}:
        raise ValidationFailedError("Unsupported routing profile")
    return await _geo(services).route(body.points, body.profile)


@router.get("/roads")
async def roads(
    services: ServicesDep, west: float, south: float, east: float, north: float
) -> dict[str, Any]:
    if (east - west) * (north - south) > 0.01:
        raise ValidationFailedError("Bounding box too large (max ~0.1 x 0.1 degrees)")
    return await _geo(services).roads((west, south, east, north))


@knowledge_router.get("/search", response_model=list[Hit])
async def knowledge_search(
    services: ServicesDep,
    q: Annotated[str, Query(min_length=2, max_length=300)],
    k: Annotated[int, Query(ge=1, le=20)] = 6,
    kind: str | None = None,
) -> list[Hit]:
    return await _knowledge(services).search(q, k=k, kinds={kind} if kind else None)


@knowledge_router.post("/rebuild")
async def rebuild(services: ServicesDep) -> dict[str, int]:
    return {"chunks": await _knowledge(services).build()}


@knowledge_router.get("/graph/{node:path}")
async def neighbourhood(
    services: ServicesDep, node: str, depth: Annotated[int, Query(ge=1, le=2)] = 1
) -> dict[str, Any]:
    await _knowledge(services).ensure_built()
    return {"node": node, "neighbours": _knowledge(services).neighbourhood(node, depth)}
