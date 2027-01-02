"""Provider request mapping and opt-in, route-scoped model discovery."""

import asyncio
import os
from time import monotonic
from typing import Any

import httpx
from fastapi import HTTPException
from pydantic import BaseModel

from .config import Config, Profile, Route
from .ledger import Ledger
from .scheduler import Scheduler

TTL = 900


class Metadata(BaseModel):
    listed: bool
    context: int | None = None
    max_output: int | None = None
    inputs: list[str] | None = None
    tools: bool | None = None


class RouteInfo(BaseModel):
    provider: str
    model: str
    remote: bool
    streaming: bool
    images: bool
    audio: bool
    discovered: Metadata | None = None
    stale: bool = False


def positive(value: object) -> int | None:
    return value if type(value) is int and value > 0 else None


def metadata(route: Route, data: Any) -> Metadata:
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        raise ValueError("Invalid model list")
    for record in data["data"]:
        if not isinstance(record, dict) or not isinstance(record.get("id"), str):
            continue
        model = record["id"]
        if route.provider == "gemini":
            model = model.removeprefix("models/")
        if model != route.model:
            continue
        result = Metadata(listed=True, context=positive(record.get("context_window")))
        if route.provider == "groq":
            result.max_output = positive(record.get("max_completion_tokens"))
        if route.provider == "openrouter":
            result.context = positive(record.get("context_length"))
            architecture = record.get("architecture")
            if isinstance(architecture, dict):
                inputs = architecture.get("input_modalities")
                if isinstance(inputs, list) and inputs and all(isinstance(v, str) for v in inputs):
                    result.inputs = sorted(set(inputs) & {"text", "image", "audio", "video", "file"})
            params = record.get("supported_parameters")
            if isinstance(params, list):
                result.tools = "tools" in params
        return result
    # An incomplete or paginated list is not proof that the selected model is unavailable.
    return Metadata(listed=False)


def headers(key: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + os.environ[key]} if key else {}


def completion_request(
    client: httpx.AsyncClient, route: Route, key: str, payload: dict[str, Any]
) -> httpx.Request:
    if route.provider == "groq":
        payload["max_completion_tokens"] = payload.pop("max_tokens")
    if route.provider == "openrouter":
        # Keep provider-side parameter fallback from silently dropping request features.
        payload["provider"] = {"require_parameters": True}
    return client.build_request(
        "POST", str(route.url).rstrip("/") + "/chat/completions", headers=headers(key), json=payload
    )


class Catalog:
    def __init__(
        self, cfg: Config, ledger: Ledger, http: httpx.AsyncClient, schedulers: dict[str, Scheduler]
    ):
        self.cfg = cfg
        self.ledger = ledger
        self.http = http
        self.schedulers = schedulers
        self.entries: dict[str, tuple[float, Metadata]] = {}
        self.locks = {name: asyncio.Lock() for name in cfg.routes}

    def info(self, name: str) -> RouteInfo:
        route = self.cfg.routes[name]
        cached = self.entries.get(name)
        stale = bool(cached and monotonic() - cached[0] >= TTL)
        meta = cached[1] if cached else None
        inputs = meta.inputs if meta and not stale else None
        return RouteInfo(
            provider=route.provider,
            model=route.model,
            remote=route.remote,
            streaming=route.streaming,
            images=route.images and (inputs is None or "image" in inputs),
            audio=route.audio and (inputs is None or "audio" in inputs),
            discovered=meta,
            stale=stale,
        )

    async def refresh(
        self, name: str, local_only: bool, free_only: bool, disabled: set[str], cooldown: dict[str, float]
    ) -> RouteInfo:
        route = self.cfg.routes.get(name)
        if route is None:
            raise HTTPException(404, "Unknown route")
        if route.remote and (local_only or ((free_only or self.cfg.free_only) and not route.free)):
            raise HTTPException(403, "Route restricted")
        async with self.locks[name]:
            previous = self.info(name)
            if previous.discovered and not previous.stale:
                return previous
            key = next((k for k in route.keys if k not in disabled and os.getenv(k)), "")
            if route.keys and not key:
                raise HTTPException(503, "No eligible credential")
            pool = route.pool
            async with self.schedulers[pool].slot(Profile(routes=[name])) as admitted:
                if not admitted or cooldown.get(pool, 0) > monotonic():
                    raise HTTPException(429, "Route capacity unavailable")
                row = await self.ledger.admit("@catalog", name, pool, self.cfg.pools[pool], 0)
                if row is None:
                    raise HTTPException(429, "Route capacity unavailable")
                status = "interrupted"
                try:
                    async with asyncio.timeout(8):
                        response = await self.http.get(
                            str(route.url).rstrip("/") + "/models", headers=headers(key)
                        )
                    status = str(response.status_code)
                    if response.status_code == 429:
                        cooldown[pool] = monotonic() + retry_seconds(response)
                        raise HTTPException(429, "Catalog rate limited")
                    if response.status_code == 401 and key:
                        disabled.add(key)
                    if response.status_code != 200:
                        raise HTTPException(502, "Catalog unavailable")
                    self.entries[name] = (monotonic(), metadata(route, response.json()))
                    return self.info(name)
                except (httpx.HTTPError, TimeoutError, ValueError):
                    status = "upstream_error"
                    raise HTTPException(502, "Catalog unavailable") from None
                finally:
                    await self.ledger.release(row, pool, status, 0)


def retry_seconds(response: httpx.Response) -> int:
    delay = response.headers.get("retry-after", "")
    if delay.isascii() and delay.isdigit() and len(delay) < 10:
        return max(1, int(delay))
    return 60
