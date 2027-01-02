"""Captures of real places under the 3D view (Gaussian splats), from the Gridwright 3D service: passed on as they are."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Path, Query, Request
from fastapi.responses import Response, StreamingResponse

from gridwright.api.deps import ServicesDep
from gridwright.api.v1.scenes import passed_on
from gridwright.services.gridwright_3d_client import scene_client

router = APIRouter(tags=["3d"])

CaptureId = Annotated[str, Path(pattern=r"^[0-9a-f]{20}$")]
Wait = Annotated[
    float, Query(ge=0, le=30, description="Seconds to wait for a capture that is being prepared")
]


@router.get("/captures")
async def list_captures(services: ServicesDep) -> list[dict[str, Any]]:
    """All captures: name, credit, progress of the import, place, outline."""
    found: list[dict[str, Any]] = await scene_client(services).get("/v1/captures")
    return found


@router.get("/captures/room")
async def room(services: ServicesDep, bytes: Annotated[int, Query(ge=0)]) -> dict[str, Any]:
    """Whether a file of this size can be taken: asked before it is sent."""
    found: dict[str, Any] = await scene_client(services).get("/v1/captures/room", bytes=bytes)
    return found


@router.post("/captures")
async def add_capture(services: ServicesDep, request: Request) -> dict[str, Any]:
    """Takes a file with splats (PLY, SPZ or SOG) as the body; its name, credit and place stand in the address. It is
    prepared in the background: ask for the capture until ``status`` is done."""
    params = {k: v for k, v in request.query_params.items() if k != "api_key"}  # which is for this app
    return await scene_client(services).upload(
        "/v1/captures", request.stream(), request.headers.get("content-length"), params
    )


@router.get("/captures/{capture_id}")
async def get_capture(services: ServicesDep, capture_id: CaptureId, wait: Wait = 0) -> dict[str, Any]:
    found: dict[str, Any] = await scene_client(services).get(f"/v1/captures/{capture_id}", wait=wait)
    return found


@router.patch("/captures/{capture_id}")
async def rename_capture(
    services: ServicesDep, capture_id: CaptureId, about: dict[str, Any]
) -> dict[str, Any]:
    """Changes the name, credit, licence or source."""
    found: dict[str, Any] = await scene_client(services).change("PATCH", f"/v1/captures/{capture_id}", about)
    return found


@router.put("/captures/{capture_id}/placement")
async def place_capture(
    services: ServicesDep, capture_id: CaptureId, place: dict[str, Any], save: bool = True
) -> dict[str, Any]:
    """Puts a capture where it belongs: from points found in it and in the network, with the error of each. With
    ``save=false`` it stays where it is, and the answer only tells how it would be."""
    path = f"/v1/captures/{capture_id}/placement?save={str(save).lower()}"
    found: dict[str, Any] = await scene_client(services).change("PUT", path, place)
    return found


@router.delete("/captures/{capture_id}", status_code=204)
async def delete_capture(services: ServicesDep, capture_id: CaptureId) -> Response:
    await scene_client(services).change("DELETE", f"/v1/captures/{capture_id}")
    return Response(status_code=204)


@router.get("/captures/{capture_id}/tileset.json")
async def tileset(services: ServicesDep, request: Request, capture_id: CaptureId) -> StreamingResponse:
    """The capture as 3D Tiles 1.1 with KHR_gaussian_splatting, which other viewers can open too."""
    return await passed_on(services, request, f"/v1/captures/{capture_id}/tileset.json")


@router.get("/captures/{capture_id}/t/{name}")
async def tile(
    services: ServicesDep,
    request: Request,
    capture_id: CaptureId,
    name: Annotated[str, Path(pattern=r"^[0-9]{1,20}\.glb$")],
) -> StreamingResponse:
    return await passed_on(services, request, f"/v1/captures/{capture_id}/t/{name}")
