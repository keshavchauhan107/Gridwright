"""Exact import of drawings made by the platform, through the gridwright-vision service (``gridwright-vision/``).

A drawing the platform drew (the SLD editor's PNG export, which carries its diagram; an SVG export; a clean
screenshot of the editor) is not a sketch: gridwright-vision reads it exactly, without a language model, and returns the
FeederNetwork and the SLD document 2.0. The backend calls it over HTTP (``GRIDWRIGHT_VISION_URL``, e.g.
``http://127.0.0.1:8090`` for ``gridwright-vision serve --port 8090``) with ``reader=exact``: the service answers 422
``not_exact`` for anything else (a hand drawing, a photo), and the caller goes on with the sketch import.

gridwright-vision stays a separate project: the contract is ``network.schema.json`` and the SLD document (both
drift-tested on its side).
"""

from __future__ import annotations

from typing import Any

import httpx

from gridwright.config import Settings
from gridwright.core.errors import DependencyUnavailableError, ValidationFailedError
from gridwright.core.logging import get_logger

log = get_logger(__name__)


class NotExactDrawingError(Exception):
    """gridwright-vision read the file and found it is not a drawing of the platform's symbol catalogue."""


async def read_exact(
    settings: Settings, data: bytes, file_name: str, media_type: str, *, feeder_code: str, default_kv: float,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:  # fmt: skip
    """``{network, sld, report}`` from gridwright-vision; raises ``NotExactDrawingError`` when the file is no platform drawing and
    ``DependencyUnavailableError`` when the service is not configured or not reachable."""
    url = (settings.vision_url or "").rstrip("/")
    if not url:
        raise DependencyUnavailableError(
            "The gridwright-vision service is not configured (GRIDWRIGHT_VISION_URL)"
        )
    form = {"feeder_code": feeder_code, "reader": "exact", "default_kv": str(default_kv)}
    try:
        async with httpx.AsyncClient(timeout=settings.vision_timeout_seconds, transport=transport) as client:
            r = await client.post(
                f"{url}/convert",
                data=form,
                files={"file": (file_name, data, media_type or "application/octet-stream")},
            )
    except httpx.HTTPError as exc:
        log.warning("gridwright-vision unreachable", error=str(exc)[:200])
        raise DependencyUnavailableError(f"The gridwright-vision service is not reachable at {url}") from exc
    if r.status_code == 422:
        detail = (r.json() if r.headers.get("content-type", "").startswith("application/json") else {}).get(
            "detail"
        )
        if isinstance(detail, dict) and detail.get("code") == "not_exact":
            raise NotExactDrawingError(detail.get("message") or "not a platform drawing")
        raise ValidationFailedError(f"gridwright-vision could not read the drawing: {detail or r.text[:200]}")
    if r.status_code != 200:
        raise DependencyUnavailableError(f"gridwright-vision answered {r.status_code}: {r.text[:200]}")
    body = r.json()
    if not isinstance(body, dict) or "network" not in body or "sld" not in body:
        raise DependencyUnavailableError("gridwright-vision returned no network")
    return body
