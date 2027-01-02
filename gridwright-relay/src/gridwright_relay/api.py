import asyncio
import secrets
from collections.abc import AsyncIterator, Coroutine
from contextlib import aclosing, asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.types import Receive, Scope, Send

from .config import Config
from .ledger import Ledger
from .providers import RouteInfo
from .router import Chat, Chunk, Completion, Router


async def while_connected[T](receive: Receive, work: Coroutine[Any, Any, T]) -> T | None:
    """Cancel both queued and active work when its client leaves."""

    async def disconnected() -> None:
        while (await receive())["type"] != "http.disconnect":
            pass

    worker = asyncio.create_task(work)
    watcher = asyncio.create_task(disconnected())
    try:
        await asyncio.wait([worker, watcher], return_when=asyncio.FIRST_COMPLETED)
        if worker.done():
            return await worker
        return None
    finally:
        for task in (worker, watcher):
            if not task.done():
                task.cancel()
        await asyncio.gather(worker, watcher, return_exceptions=True)


class EventStream(Response):
    """Defer HTTP 200 until a valid chunk arrives. Cancel even during upstream silence."""

    def __init__(self, router: Router, chat: Chat, local: bool, free: bool):
        super().__init__(
            media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
        )
        del self.headers["content-length"]
        self.replies = router.dispatch(chat, local, free)
        self.deadline = router.cfg.profiles[chat.model].deadline

    async def write(self, send: Send) -> None:
        started = False
        try:
            async with asyncio.timeout(self.deadline), aclosing(self.replies):
                async for chunk in self.replies:
                    assert isinstance(chunk, Chunk)
                    if not started:
                        await send(
                            {"type": "http.response.start", "status": 200, "headers": self.raw_headers}
                        )
                        started = True
                    body = b"data: " + chunk.model_dump_json(exclude_none=True).encode() + b"\n\n"
                    await send({"type": "http.response.body", "body": body, "more_body": True})
            final = b"data: [DONE]\n\n"
        except (HTTPException, TimeoutError) as exc:
            if not started:
                if isinstance(exc, TimeoutError):
                    raise HTTPException(504, "Deadline exceeded") from None
                raise
            final = b'data: {"error":{"message":"Stream interrupted"}}\n\n'
        await send({"type": "http.response.body", "body": final})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await while_connected(receive, self.write(send))


def create_app(
    cfg: Config, token: str, path: Path, transport: httpx.AsyncBaseTransport | None = None
) -> FastAPI:
    if not token.isascii() or len(token.strip()) < 24 or not token.isprintable():
        raise ValueError("Set GRIDWRIGHT_RELAY_API_KEY to a random ASCII token of at least 24 characters")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        ledger = Ledger(path)
        try:
            async with httpx.AsyncClient(
                transport=transport, trust_env=False, timeout=httpx.Timeout(None, connect=3)
            ) as client:
                app.state.router = Router(cfg, ledger, client)
                yield
        finally:
            ledger.close()

    app = FastAPI(title="Gridwright Relay", lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse({"detail": "Invalid request"}, status_code=422)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    async def authorize(authorization: str = Header("")) -> None:
        if not secrets.compare_digest(authorization.encode(), ("Bearer " + token).encode()):
            raise HTTPException(401, "Invalid credentials")

    api = APIRouter(prefix="/v1", dependencies=[Depends(authorize)])

    @api.post(
        "/chat/completions",
        response_model=Completion,
        response_model_exclude_none=True,
        responses={200: {"content": {"text/event-stream": {}}}},
    )
    async def complete(
        request: Request, chat: Chat, x_local_only: bool = Header(False), x_free_only: bool = Header(False)
    ) -> Completion | Response:
        router: Router = app.state.router
        if chat.stream:
            if chat.model not in cfg.profiles:
                raise HTTPException(404, "Unknown profile")
            return EventStream(router, chat, x_local_only, x_free_only)
        result = await while_connected(request.receive, router.complete(chat, x_local_only, x_free_only))
        return result if result is not None else Response(status_code=499)

    @api.get("/queues")
    async def queues() -> dict[str, dict[str, object]]:
        router: Router = app.state.router
        return {pool: scheduler.snapshot() for pool, scheduler in router.schedulers.items()}

    @api.get("/routes")
    async def routes() -> dict[str, RouteInfo]:
        router: Router = app.state.router
        return {name: router.catalog.info(name) for name in cfg.routes}

    @api.post("/routes/{name}/refresh")
    async def refresh(
        name: str, x_local_only: bool = Header(False), x_free_only: bool = Header(False)
    ) -> RouteInfo:
        router: Router = app.state.router
        return await router.refresh(name, x_local_only, x_free_only)

    @api.get("/usage")
    async def usage() -> list[dict[str, object]]:
        ledger: Ledger = app.state.router.ledger
        return await ledger.report()

    app.include_router(api)
    return app
