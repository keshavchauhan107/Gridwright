"""RFC 9457 problem-details error handling."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from gridwright.core.errors import GridPlanError
from gridwright.core.logging import get_logger

log = get_logger(__name__)
PROBLEM = "application/problem+json"


def problem(
    status: int,
    title: str,
    detail: str | None = None,
    code: str | None = None,
    instance: str | None = None,
    **extra: object,
) -> JSONResponse:
    body: dict[str, object] = {
        "type": f"https://gridplan.local/problems/{code or status}",
        "title": title,
        "status": status,
    }
    if detail:
        body["detail"] = detail
    if instance:
        body["instance"] = instance
    body.update({k: v for k, v in extra.items() if v is not None})
    return JSONResponse(body, status_code=status, media_type=PROBLEM)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(GridPlanError)
    async def _app_error(request: Request, exc: GridPlanError) -> JSONResponse:
        return problem(
            exc.status_code,
            exc.code.replace("_", " ").capitalize(),
            exc.message,
            exc.code,
            str(request.url.path),
            details=exc.details or None,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        return problem(
            422,
            "Request validation failed",
            code="request_validation",
            instance=str(request.url.path),
            errors=[{"loc": e.get("loc"), "msg": e.get("msg")} for e in exc.errors()],
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        return problem(exc.status_code, str(exc.detail), instance=str(request.url.path))

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error", path=str(request.url.path))
        return problem(500, "Internal server error", code="internal_error", instance=str(request.url.path))
