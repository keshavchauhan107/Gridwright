"""HTTP API (docs/api.md)."""

from __future__ import annotations

import hashlib
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import lru_cache
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, ValidationError

from gridwright_3d import __version__
from gridwright_3d.captures.prepare import About, CaptureJobs, Options
from gridwright_3d.captures.store import CaptureStore, PlaceRequest
from gridwright_3d.config import Settings, get_settings
from gridwright_3d.errors import InvalidRequest, NotFound, SceneError
from gridwright_3d.jobs import Jobs
from gridwright_3d.library import assets, credits, load_library
from gridwright_3d.log import configure_logging
from gridwright_3d.reports import ClearanceReports
from gridwright_3d.rules import Rules
from gridwright_3d.store import SceneStore
from gridwright_3d.surroundings import TileSource
from gridwright_3d.terrain import MAX_ZOOM, TILE_SIZE, ElevationModel, Elevations, terrarium

FOREVER = "private, max-age=31536000, immutable"  # the files of a scene never change: its id is made from its content
GLB = "model/gltf-binary"
# A client's name for the data it orders a scene from, by which it finds the scene again without sending the data
Key = Annotated[str, Query(min_length=8, max_length=200)]


class _Unauthorised(Exception):
    pass


def _checked[Model: BaseModel](kind: type[Model], given: Any) -> Model:
    try:
        return kind.model_validate(given) if isinstance(given, dict) else kind.model_validate_json(given)
    except ValidationError as exc:
        found = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors(include_url=False)[:10]]
        said = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}".removeprefix(": ") for e in found[:3])
        raise InvalidRequest(f"The request is not valid ({said})", errors=found) from exc


def create_app(settings: Settings | None = None, *, inline: bool = False) -> FastAPI:
    settings = settings or get_settings()
    store = SceneStore(settings.scenes_dir, settings.scenes_keep)
    rules = Rules(settings.rules_file)
    captures = CaptureStore(settings.captures_dir)
    capture_jobs = CaptureJobs(captures, settings, inline=inline)
    placing = threading.Lock()
    elevations = Elevations(settings.terrain_dir, captures.grounds)
    jobs = Jobs(store, settings, inline=inline)
    around = TileSource(settings.surroundings_url, settings.tiles_dir) if settings.surroundings_url else None
    clearances = ClearanceReports(store, rules, elevations, around)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        configure_logging(settings.log_level)
        yield
        jobs.shutdown()
        capture_jobs.shutdown()

    app = FastAPI(title="Gridwright 3D", version=__version__, lifespan=lifespan)
    app.add_middleware(GZipMiddleware, minimum_size=2048, compresslevel=5)

    @app.exception_handler(SceneError)
    async def _scene_error(_: Request, exc: SceneError) -> JSONResponse:
        return JSONResponse(exc.to_dict(), status_code=exc.status)

    @app.exception_handler(_Unauthorised)
    async def _unauthorised(_: Request, __: Exception) -> JSONResponse:
        return JSONResponse({"error": "unauthorised", "message": "Missing or wrong X-API-Key"}, status_code=401)

    def auth(x_api_key: Annotated[str | None, Header()] = None) -> None:
        if settings.api_key and x_api_key != settings.api_key:
            raise _Unauthorised

    deps = [Depends(auth)]

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "version": __version__, "terrain": elevations.now()[0] is not None}

    # ------------------------------------------------------------------ scenes
    @app.post("/v1/scenes", dependencies=deps)
    async def post_scene(
        request: Request, wait: Annotated[float, Query(ge=0, le=300)] = 0, key: Key | None = None
    ) -> JSONResponse:
        scene_id, reused = await run_in_threadpool(jobs.submit, await request.body(), key)
        await jobs.wait(scene_id, wait)
        found = jobs.status(scene_id) | {"reused": reused}
        return JSONResponse(found, status_code=200 if found["status"] in ("done", "failed") else 202)

    @app.get("/v1/scenes", dependencies=deps)
    def find_scene(key: Key) -> dict[str, Any]:
        return jobs.find(key)

    @app.get("/v1/scenes/{scene_id}", dependencies=deps)
    async def get_scene(scene_id: str, wait: Annotated[float, Query(ge=0, le=60)] = 0) -> dict[str, Any]:
        await jobs.wait(scene_id, wait)
        return jobs.status(scene_id)

    @app.delete("/v1/scenes/{scene_id}", dependencies=deps, status_code=204)
    def delete_scene(scene_id: str) -> Response:
        store.delete(scene_id)
        return Response(status_code=204)

    @app.get("/v1/scenes/{scene_id}/tileset.json", dependencies=deps)
    def get_tileset(scene_id: str) -> FileResponse:
        path = store.file(scene_id, "tileset.json")
        return FileResponse(path, media_type="application/json", headers={"Cache-Control": FOREVER})

    @app.get("/v1/scenes/{scene_id}/parts.bin", dependencies=deps)
    def get_parts(scene_id: str) -> FileResponse:
        path = store.file(scene_id, "parts.bin")
        return FileResponse(path, media_type="application/octet-stream", headers={"Cache-Control": FOREVER})

    @app.get("/v1/scenes/{scene_id}/t/{name}", dependencies=deps)
    def get_tile(scene_id: str, name: str) -> FileResponse:
        return FileResponse(store.file(scene_id, name), media_type=GLB, headers={"Cache-Control": FOREVER})

    @app.get("/v1/scenes/{scene_id}/elements/{kind}/{element_id:path}", dependencies=deps)
    def get_element(scene_id: str, kind: str, element_id: str, feeder: str | None = None) -> dict[str, Any]:
        return store.element(scene_id, kind, element_id, feeder, rules)

    @app.get("/v1/scenes/{scene_id}/assumptions", dependencies=deps)
    def get_assumptions(scene_id: str) -> list[dict[str, Any]]:
        return store.assumptions(scene_id, rules)

    @app.get("/v1/scenes/{scene_id}/assumptions/{rule}", dependencies=deps)
    def get_derived(
        scene_id: str,
        rule: str,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    ) -> dict[str, Any]:
        return store.derived(scene_id, rule, offset, limit)

    @app.get("/v1/scenes/{scene_id}/clearances", dependencies=deps)
    def get_clearances(
        scene_id: str,
        feeder: str | None = None,
        rule: str | None = None,
        online: bool = True,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=0, le=1000)] = 100,
    ) -> dict[str, Any]:
        return clearances.page(scene_id, online=online, feeder=feeder, rule=rule, offset=offset, limit=limit)

    # ------------------------------------------------------------------ captures
    @app.post("/v1/captures", dependencies=deps)
    async def post_capture(request: Request) -> JSONResponse:
        """The body is the file; what is known about it stands in the address (see ``Options``), and ``wait``."""
        given = dict(request.query_params)
        wait = min(max(float(w), 0), 300) if (w := given.pop("wait", "0")).replace(".", "", 1).isdigit() else 0
        options = _checked(Options, given)
        size = request.headers.get("content-length", "")
        path, digest = await capture_jobs.receive(request.stream(), int(size) if size.isdigit() else 0)
        capture_id, reused = await run_in_threadpool(capture_jobs.submit, path, digest, options)
        await capture_jobs.wait(capture_id, wait)
        found = capture_jobs.status(capture_id) | {"reused": reused}
        return JSONResponse(found, status_code=200 if found["status"] in ("done", "failed") else 202)

    @app.get("/v1/captures", dependencies=deps)
    def list_captures() -> list[dict[str, Any]]:
        return capture_jobs.all()

    @app.get("/v1/captures/room", dependencies=deps)
    def get_room(bytes: Annotated[int, Query(ge=0)]) -> dict[str, Any]:
        """An error if a file of this size cannot be taken: to be asked before it is sent."""
        capture_jobs.room_for(bytes)
        return {"bytes": bytes, "largest": settings.capture_mb * 1_000_000}

    @app.get("/v1/captures/{capture_id}", dependencies=deps)
    async def get_capture(capture_id: str, wait: Annotated[float, Query(ge=0, le=60)] = 0) -> dict[str, Any]:
        await capture_jobs.wait(capture_id, wait)
        return capture_jobs.status(capture_id)

    @app.patch("/v1/captures/{capture_id}", dependencies=deps)
    async def patch_capture(capture_id: str, request: Request) -> dict[str, Any]:
        captures.status(capture_id)
        return capture_jobs.rename(capture_id, _checked(About, await request.body()))

    @app.put("/v1/captures/{capture_id}/placement", dependencies=deps)
    async def put_placement(capture_id: str, request: Request, save: bool = True) -> dict[str, Any]:
        """``save=false`` moves nothing and only tells how it would be."""
        wanted = _checked(PlaceRequest, await request.body())

        def work() -> dict[str, Any]:
            with placing:
                found = captures.place(capture_id, wanted, ElevationModel(settings.terrain_dir) or None, save=save)
            return capture_jobs.now(found)

        return await run_in_threadpool(work)

    @app.delete("/v1/captures/{capture_id}", dependencies=deps, status_code=204)
    def delete_capture(capture_id: str) -> Response:
        capture_jobs.delete(capture_id)
        return Response(status_code=204)

    @app.get("/v1/captures/{capture_id}/tileset.json", dependencies=deps)
    def get_capture_tileset(capture_id: str) -> FileResponse:
        """Changes when the capture is placed: for viewers of 3D Tiles it says where the capture lies."""
        path = captures.file(capture_id, "tileset.json")
        return FileResponse(path, media_type="application/json", headers={"Cache-Control": "no-cache"})

    @app.get("/v1/captures/{capture_id}/t/{name}", dependencies=deps)
    def get_capture_tile(capture_id: str, name: str) -> FileResponse:
        return FileResponse(captures.file(capture_id, name), media_type=GLB, headers={"Cache-Control": FOREVER})

    # ------------------------------------------------------------------ ground
    @lru_cache(maxsize=512)
    def elevation_png(signature: str, z: int, x: int, y: int) -> bytes:
        ground, now = elevations.now()
        if ground is None or now != signature:
            raise NotFound("There is no elevation model")
        return terrarium(ground.tile(z, x, y))

    @app.get("/v1/terrain", dependencies=deps)
    def get_terrain() -> dict[str, Any]:
        ground, signature = elevations.now()
        if not ground:
            raise NotFound("There is no elevation model (GRIDWRIGHT_3D_TERRAIN_DIR)")
        return {
            "tilejson": "3.0.0",
            "tiles": [f"v1/terrain/{{z}}/{{x}}/{{y}}.png?v={signature}"],
            "encoding": "terrarium",
            "tileSize": TILE_SIZE,
            "minzoom": 0,
            "maxzoom": MAX_ZOOM,
            "bounds": ground.bounds,
            "attribution": settings.terrain_credit if ground.wide else "",
        }

    @app.get("/v1/terrain/{z}/{x}/{y}.png", dependencies=deps)
    def get_terrain_tile(z: int, x: int, y: int, if_none_match: Annotated[str | None, Header()] = None) -> Response:
        if not 0 <= z <= MAX_ZOOM or not 0 <= x < 2**z or not 0 <= y < 2**z:
            raise NotFound("No such tile")
        _, signature = elevations.now()
        etag = f'"{hashlib.sha256(f"{signature}/{z}/{x}/{y}".encode()).hexdigest()[:16]}"'
        headers = {"Cache-Control": "private, max-age=86400", "ETag": etag}
        if if_none_match == etag:
            return Response(status_code=304, headers=headers)
        return Response(elevation_png(signature, z, x, y), media_type="image/png", headers=headers)

    # ------------------------------------------------------------------ about
    @app.get("/v1/assets", dependencies=deps)
    def get_assets() -> list[dict[str, Any]]:
        return assets(load_library(settings.library_file))

    @app.get("/v1/credits", dependencies=deps)
    def get_credits() -> list[dict[str, Any]]:
        ground, _ = elevations.now()
        return credits(settings, rules, terrain=ground is not None and ground.wide, captures=captures.all())

    return app
