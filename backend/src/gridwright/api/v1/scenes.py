"""Scenes of the 3D view, from the Gridwright 3D service: proxied, so the browser talks only to this app."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Path, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from gridwright.api.deps import ServicesDep
from gridwright.services.container import Services
from gridwright.services.gridwright_3d_client import PASSED_ON, element_path, scene_client

router = APIRouter(tags=["3d"])

SceneId = Annotated[str, Path(pattern=r"^[0-9a-f]{20}$")]
Wait = Annotated[float, Query(ge=0, le=30, description="Seconds to wait for a scene that is being built")]
MAX_FEEDERS = 50


class SceneOrder(BaseModel):
    feeders: list[str] = Field(min_length=1, max_length=MAX_FEEDERS)


@router.post("/scenes")
async def open_scene(services: ServicesDep, order: SceneOrder, wait: Wait = 0) -> dict[str, Any]:
    """The scene of some feeders: its id, status, bounds and content. Ask again until ``status`` is done."""
    client = scene_client(services)
    client.shown = sorted(set(order.feeders))
    return await client.open(services, client.shown, wait)


@router.get("/scenes/credits")
async def credits(services: ServicesDep) -> list[dict[str, Any]]:
    """Whom to name for elevation, models and construction rules."""
    found: list[dict[str, Any]] = await scene_client(services).get("/v1/credits")
    return found


@router.get("/scenes/{scene_id}")
async def get_scene(services: ServicesDep, scene_id: SceneId, wait: Wait = 0) -> dict[str, Any]:
    found: dict[str, Any] = await scene_client(services).get(f"/v1/scenes/{scene_id}", wait=wait)
    return found


async def passed_on(services: Services, request: Request, path: str, **params: Any) -> StreamingResponse:
    """A file of the 3D service, as it sends it."""
    upstream = await scene_client(services).file(path, request.headers, **params)
    headers = {k: v for k in PASSED_ON if (v := upstream.headers.get(k))}
    return StreamingResponse(
        upstream.aiter_raw(), upstream.status_code, headers, background=BackgroundTask(upstream.aclose)
    )


@router.get("/scenes/{scene_id}/tileset.json")
async def tileset(services: ServicesDep, request: Request, scene_id: SceneId) -> StreamingResponse:
    """The scene as 3D Tiles 1.1, which other viewers can open too."""
    return await passed_on(services, request, f"/v1/scenes/{scene_id}/tileset.json")


@router.get("/scenes/{scene_id}/parts.bin")
async def parts(services: ServicesDep, request: Request, scene_id: SceneId) -> StreamingResponse:
    """The shapes all tiles share."""
    return await passed_on(services, request, f"/v1/scenes/{scene_id}/parts.bin")


@router.get("/scenes/{scene_id}/t/{name}")
async def tile(
    services: ServicesDep,
    request: Request,
    scene_id: SceneId,
    name: Annotated[str, Path(pattern=r"^[0-9-]{1,40}\.glb$")],
) -> StreamingResponse:
    return await passed_on(services, request, f"/v1/scenes/{scene_id}/t/{name}")


@router.get("/scenes/{scene_id}/elements/{kind}/{element_id:path}")
async def element(
    services: ServicesDep, scene_id: SceneId, kind: str, element_id: str, feeder: str | None = None
) -> dict[str, Any]:
    """Place and sizes of an element in the scene, and which of them were derived by which rule."""
    path = element_path(scene_id, kind, element_id)
    found: dict[str, Any] = await scene_client(services).get(path, feeder=feeder)
    return found


@router.get("/scenes/{scene_id}/assumptions")
async def assumptions(services: ServicesDep, scene_id: SceneId) -> list[dict[str, Any]]:
    """Every rule that filled a gap in the data, and for how many elements."""
    found: list[dict[str, Any]] = await scene_client(services).get(f"/v1/scenes/{scene_id}/assumptions")
    return found


@router.get("/scenes/{scene_id}/assumptions/{rule}")
async def derived(
    services: ServicesDep,
    scene_id: SceneId,
    rule: Annotated[str, Path(pattern=r"^[a-z0-9_.]{1,60}$")],
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> dict[str, Any]:
    """The elements a rule was used for."""
    path = f"/v1/scenes/{scene_id}/assumptions/{rule}"
    found: dict[str, Any] = await scene_client(services).get(path, offset=offset, limit=limit)
    return found


@router.get("/scenes/{scene_id}/clearances")
async def clearances(
    services: ServicesDep,
    scene_id: SceneId,
    feeder: str | None = None,
    rule: Annotated[str | None, Query(pattern=r"^[a-z_]{1,40}$")] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=0, le=1000)] = 100,
) -> dict[str, Any]:
    """Conductors that are too close to the ground, to a street or to a building when they are hottest, and what would
    help. The first question about a scene takes some seconds."""
    return await scene_client(services).clearances(
        scene_id, feeder=feeder, rule=rule, offset=offset, limit=limit
    )


# ---------------------------------------------------------------------- ground
@router.get("/terrain")
async def terrain(services: ServicesDep, request: Request) -> dict[str, Any]:
    """The elevation model as TileJSON; 404 when the 3D service has none (scenes then stand on flat ground)."""
    found: dict[str, Any] = await scene_client(services).get("/v1/terrain")
    here = request.url.path.removesuffix("/terrain")
    return found | {"tiles": [f"{here}/{t.removeprefix('v1/')}" for t in found["tiles"]]}


@router.get("/terrain/{z}/{x}/{y}.png")
async def terrain_tile(
    services: ServicesDep, request: Request, z: int, x: int, y: int, v: str | None = None
) -> StreamingResponse:
    return await passed_on(services, request, f"/v1/terrain/{z}/{x}/{y}.png", v=v)
