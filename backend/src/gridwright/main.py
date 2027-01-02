"""FastAPI application factory."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response

from gridwright import __version__
from gridwright.api.errors import install_error_handlers
from gridwright.api.middleware import request_context
from gridwright.api.security import security_middleware
from gridwright.api.v1 import (
    captures,
    equipment,
    feeders,
    files,
    grid,
    hierarchy,
    rules,
    scenes,
    sld,
    studies,
    system,
    voice,
)
from gridwright.config import Settings, get_settings
from gridwright.core.logging import configure_logging, get_logger
from gridwright.services.bootstrap import ensure_cim_reference, ensure_seed_data
from gridwright.services.container import Services, build_services
from gridwright.services.database import load_database_profile, prepare_database
from gridwright.store.base import Store

log = get_logger(__name__)
API_PREFIX = "/api/v1"


def _attach_optional(app: FastAPI, services: Services, llm: Any = None) -> None:
    """Attach geo services, knowledge, agents and chat."""
    from gridwright.services.extensions import attach_extensions

    attach_extensions(app, services, llm)


def create_app(
    settings: Settings | None = None, store: Store | None = None, *, seed: bool = True, llm: Any = None
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        services = build_services(settings, store)
        await prepare_database(services)
        await services.rulebook.sync()
        if seed:
            await ensure_seed_data(services)
        await load_database_profile(services)
        if seed:
            await ensure_cim_reference(services)
        _attach_optional(app, services, llm)
        app.state.services = services
        log.info("startup", version=__version__, database=settings.database_enabled, llm=settings.llm_enabled)
        try:
            yield
        finally:
            warmup = services.extras.get("warmup")
            if warmup is not None and not warmup.done():
                warmup.cancel()
                with suppress(asyncio.CancelledError):  # let it unwind before the engine closes
                    await warmup
            for closer in services.extras.get("closers", []):
                await closer()
            await services.close()

    app = FastAPI(
        title="Gridwright API",
        version=__version__,
        lifespan=lifespan,
        description="Conversational distribution-network planning platform",
    )
    app.state.settings = settings
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID", "Content-Disposition"],
    )
    # Network GeoJSON compresses ~10x; Starlette leaves text/event-stream (chat streaming) uncompressed.
    app.add_middleware(GZipMiddleware, minimum_size=2048, compresslevel=5)
    app.middleware("http")(security_middleware(settings))
    app.middleware("http")(request_context)
    install_error_handlers(app)
    app.include_router(system.health_router)
    for module in (
        system,
        hierarchy,
        feeders,
        grid,
        equipment,
        files,
        rules,
        scenes,
        captures,
        sld,
        studies,
        voice,
    ):
        app.include_router(module.router, prefix=API_PREFIX)
    from gridwright.api.v1 import extensions_router

    for router in extensions_router.routers():
        app.include_router(router, prefix=API_PREFIX)
    _mount_frontend(app, settings.static_dir)
    return app


def _mount_frontend(app: FastAPI, static_dir: Path) -> None:
    """Serve the built Angular app (single-page fallback to index.html)."""
    index = static_dir / "index.html"
    if not index.is_file():

        @app.get("/", include_in_schema=False)
        def not_built() -> Response:  # a fresh clone before the frontend build: say what to do, not just 404
            return HTMLResponse(
                "<h1>Gridwright</h1><p>The API is running, but the web app has not been built yet. Run "
                "<code>cd frontend &amp;&amp; npm ci &amp;&amp; npx ng build</code>, then reload this page.</p>"
                '<p>API documentation: <a href="/docs">/docs</a></p>',
                status_code=503,
                headers={"Cache-Control": "no-store"},
            )

        return

    root = static_dir.resolve()

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str) -> Response:
        candidate = (static_dir / path).resolve()
        if path and candidate.is_file() and root in candidate.parents:
            return FileResponse(candidate)
        if not index.is_file():  # `ng build` empties the folder while it rebuilds
            return HTMLResponse(
                "<p>The app is being rebuilt. Reload the page in a few seconds.</p>",
                status_code=503,
                headers={"Retry-After": "5", "Cache-Control": "no-store"},
            )
        return FileResponse(index)
