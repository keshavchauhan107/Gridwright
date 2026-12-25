"""API-key authentication and a per-client rate limiter (Phase 8 hardening)."""

from __future__ import annotations

import hmac
import time
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable

from fastapi import Request, Response

from gridwright.api.errors import problem
from gridwright.config import Settings

API_KEY_HEADER = "X-API-Key"
OPEN_PATHS = ("/health", "/ready", "/docs", "/openapi.json", "/redoc")


class RateLimiter:
    """Sliding-window limiter keyed by client (API key or IP)."""

    def __init__(self, per_minute: int) -> None:
        self.per_minute = per_minute
        self.hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str, now: float | None = None) -> bool:
        if self.per_minute <= 0:
            return True
        now = now or time.monotonic()
        window = self.hits[key]
        while window and now - window[0] > 60:
            window.popleft()
        if len(window) >= self.per_minute:
            return False
        window.append(now)
        return True


def security_middleware(
    settings: Settings,
) -> Callable[[Request, Callable[[Request], Awaitable[Response]]], Awaitable[Response]]:
    keys = [k.get_secret_value() for k in settings.api_keys]
    limiter = RateLimiter(settings.rate_limit_per_minute)

    async def middleware(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        path = request.url.path
        if not path.startswith("/api/") or request.method == "OPTIONS":
            return await call_next(request)
        supplied = request.headers.get(API_KEY_HEADER) or request.query_params.get("api_key") or ""
        if keys and not any(hmac.compare_digest(supplied, k) for k in keys):
            return problem(401, "Missing or invalid API key", code="unauthorized", instance=path)
        client = supplied or (request.client.host if request.client else "anonymous")
        if not limiter.allow(client):
            return problem(429, "Too many requests", code="rate_limited", instance=path)
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    return middleware
