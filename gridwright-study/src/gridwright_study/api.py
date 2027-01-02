"""HTTP API (``docs/api.md``)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from gridwright_study import __version__
from gridwright_study.catalogue import catalogue
from gridwright_study.config import Settings, get_settings
from gridwright_study.core.engine import engine_version
from gridwright_study.core.export import export_feeder
from gridwright_study.core.feeder import build_feeder
from gridwright_study.core.revision import request_revision
from gridwright_study.errors import InvalidRequest, StudyError
from gridwright_study.jobs import Jobs
from gridwright_study.results import ResultStore


def create_app(settings: Settings | None = None, inline: bool = False) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):  # type: ignore[no-untyped-def]
        store = ResultStore(settings.results_dir)
        app.state.store = store
        app.state.jobs = Jobs(store, settings.workers, inline=inline)
        yield
        app.state.jobs.shutdown()

    app = FastAPI(title="Gridwright Study Service", version=__version__, lifespan=lifespan)

    @app.exception_handler(StudyError)
    async def _study_error(_: Request, exc: StudyError) -> JSONResponse:
        return JSONResponse(exc.to_dict(), status_code=exc.status)

    def auth(x_api_key: str | None = Header(default=None)) -> None:
        if settings.api_key and x_api_key != settings.api_key:
            raise _Unauthorised()

    @app.exception_handler(_Unauthorised)
    async def _unauth(_: Request, __: Exception) -> JSONResponse:
        return JSONResponse({"error": "unauthorised", "message": "Missing or wrong X-API-Key"}, status_code=401)

    deps = [Depends(auth)]

    def store(request: Request) -> ResultStore:
        return request.app.state.store

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"status": "ok", "version": __version__, "engine_version": engine_version(), "workers": settings.workers}

    @app.get("/catalogue", dependencies=deps)
    async def get_catalogue() -> dict[str, Any]:
        return catalogue()

    async def _submit(request: Request, body: dict[str, Any], wait: float) -> JSONResponse:
        jobs: Jobs = request.app.state.jobs
        study_id, reused = jobs.submit(body)
        return await _answer(request, study_id, wait, reused)

    async def _answer(request: Request, study_id: str, wait: float, reused: bool = False) -> JSONResponse:
        jobs: Jobs = request.app.state.jobs
        await jobs.wait(study_id, min(wait, settings.study_timeout_seconds))
        res = request.app.state.store.result(study_id)
        done = res.get("status") in ("done", "failed")
        payload = res if done else {"study_id": study_id, "status": res.get("status", "queued")}
        if reused:
            payload["reused"] = True
        return JSONResponse(payload, status_code=200 if done else 202)

    @app.post("/studies", dependencies=deps)
    async def post_study(request: Request, body: dict[str, Any], wait: float = Query(0, ge=0, le=600)) -> JSONResponse:
        if body.get("scenario") is not None:
            raise InvalidRequest("A request with a scenario goes to POST /what-if")
        return await _submit(request, body, wait)

    @app.post("/what-if", dependencies=deps)
    async def post_what_if(
        request: Request, body: dict[str, Any], wait: float = Query(0, ge=0, le=600)
    ) -> JSONResponse:
        if body.get("scenario") is None:
            raise InvalidRequest("A what-if needs a scenario")
        return await _submit(request, body, wait)

    @app.get("/studies", dependencies=deps)
    async def list_studies(
        request: Request, feeder: str | None = None, type: str | None = None, limit: int = Query(50, ge=1, le=500)
    ) -> list[dict[str, Any]]:
        return store(request).list(feeder, type, limit)

    @app.get("/studies/{study_id}", dependencies=deps)
    async def get_study(request: Request, study_id: str) -> dict[str, Any]:
        return store(request).result(study_id)

    @app.post("/studies/{study_id}/rerun", dependencies=deps)
    async def rerun_study(
        request: Request, study_id: str, body: dict[str, Any] | None = None, wait: float = Query(0, ge=0, le=600)
    ) -> JSONResponse:
        return await _answer(request, request.app.state.jobs.rerun(study_id, body), wait)

    @app.post("/revision", dependencies=deps)
    async def post_revision(body: dict[str, Any]) -> dict[str, str]:
        """The ``input_revision`` a study of this network would have: compare it with a stored result's."""
        if not body.get("network") and not body.get("networks"):
            raise InvalidRequest("Give network or networks, and equipment")
        return {"input_revision": request_revision(body)}

    @app.get("/studies/{study_id}/overlays/{name}", dependencies=deps)
    async def get_overlay(
        request: Request,
        study_id: str,
        name: str,
        level: float | None = None,
        if_none_match: str | None = Header(default=None),
    ) -> Response:
        ov = store(request).overlay(study_id, name, level)
        etag = f'"{study_id}-{name}-{ov.get("level")}"'
        if if_none_match == etag:
            return Response(status_code=304)
        return JSONResponse(ov, headers={"ETag": etag, "Cache-Control": "private, max-age=3600"})

    @app.get("/studies/{study_id}/elements", dependencies=deps)
    async def get_elements(
        request: Request,
        study_id: str,
        kind: str = "sections",
        level: float | None = None,
        case: str | None = None,
        sort: str | None = None,
        order: str | None = None,
        top: int = Query(10, ge=1, le=200),
        ids: str | None = Query(None, description="comma-separated ids or labels"),
        where: Annotated[list[str] | None, Query(description="column:value, may be repeated")] = None,
        at_least: float | None = None,
        at_most: float | None = None,
    ) -> dict[str, Any]:
        """Rows of the results table: every section, transformer, node, load, device or lateral of a solve."""
        pairs = [w.split(":", 1) for w in where or []]
        if any(len(p) != 2 for p in pairs):
            raise InvalidRequest("where takes column:value")
        return store(request).elements(
            study_id,
            kind,
            level,
            case=case,
            sort=sort,
            order=order,
            top=top,
            ids=[x.strip() for x in ids.split(",") if x.strip()] if ids else None,
            where=dict(pairs),
            at_least=at_least,
            at_most=at_most,
        )

    @app.get("/studies/{study_id}/artifacts/{name}", dependencies=deps)
    async def get_artifact(request: Request, study_id: str, name: str) -> FileResponse:
        return FileResponse(store(request).artifact(study_id, name))

    @app.delete("/studies/{study_id}", dependencies=deps, status_code=204)
    async def delete_study(request: Request, study_id: str) -> Response:
        store(request).delete(study_id)
        return Response(status_code=204)

    @app.post("/export", dependencies=deps)
    async def post_export(body: dict[str, Any]) -> dict[str, Any]:
        if "network" not in body:
            raise InvalidRequest("Give network and equipment")
        feeder = build_feeder(body["network"], body.get("equipment") or [])
        ex = export_feeder(feeder, float(body["frequency_hz"]) if body.get("frequency_hz") else None)
        out: dict[str, Any] = {
            "feeder": feeder.code,
            "input_revision": request_revision(body),
            "dss": ex.script,
            "counts": ex.counts,
            "assumptions": [a.to_dict() for a in feeder.assumptions],
        }
        if body.get("check", True):
            from gridwright_study.core.engine import Engine

            eng = Engine(ex)
            eng.compile()
            snap = eng.solve()
            out["check"] = {
                "converged": snap.converged,
                "dead_nodes": snap.dead_nodes[:50],
                "unreachable_sections": feeder.unreachable_sections[:50],
            }
        return out

    return app


class _Unauthorised(Exception):
    pass
