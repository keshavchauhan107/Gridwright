"""Client of the Gridwright 3D service (``gridwright-3d/``, ``gridwright-3d serve``): scenes and ground of the 3D view.

The service has no access to the platform store, so a scene request carries the networks, the poles and low-voltage
lines around them and the equipment they reference. The same content gives the same scene, which is then not built again.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import AsyncIterable, Iterable, Mapping
from typing import Any
from urllib.parse import quote

import httpx

from gridwright.config import Settings
from gridwright.core.errors import (
    ConflictError,
    DependencyUnavailableError,
    NotFoundError,
    ValidationFailedError,
)
from gridwright.core.logging import get_logger
from gridwright.formats.nahb.codec import referenced_equipment
from gridwright.services.container import Services

log = get_logger(__name__)

#: Headers of a scene's file that are for the browser too. The files stay compressed as the service sent them.
PASSED_ON = (
    "content-type",
    "content-encoding",
    "content-length",
    "cache-control",
    "etag",
    "last-modified",
    "vary",
)
#: The first clearance check of a scene measures all its conductors: seconds for a feeder, a minute for very many.
CHECK_TIMEOUT = httpx.Timeout(300.0, connect=3.0)
#: A capture is a large file: the time counts for each piece of it, and for the answer when all of it is written.
UPLOAD_TIMEOUT = httpx.Timeout(300.0, connect=3.0)
#: The service closes a connection that was idle for some seconds, maybe while the next request is on its way. Then it is
#: sent again, which is safe: the same order gives the same scene.
BROKEN = (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError)
#: Of a network and of the grid around it, what a scene shows. Loads and customers stay here.
NETWORK_FIELDS = {"feeder_code", "head_node_id", "source", "nodes", "sections", "devices"}
GRID_FIELDS = {
    "structures",
    "lv_segments",
    "power_transformers",
    "substation_equipment",
    "hv_lines",
    "hv_segments",
}


class SceneClient:
    def __init__(self, settings: Settings) -> None:
        if not settings.scene_url:
            raise DependencyUnavailableError(
                "The 3D service is not configured (set GRIDWRIGHT_SCENE_URL, e.g. http://localhost:8097)"
            )
        self.base = settings.scene_url.rstrip("/")
        self.online = not settings.geo_offline
        self.shown: list[str] = []  # the feeders of the scene that a 3D view opened last
        key = settings.scene_api_key
        self.http = httpx.AsyncClient(
            base_url=self.base,
            timeout=httpx.Timeout(settings.scene_timeout_seconds, connect=3.0),
            headers={"X-API-Key": key.get_secret_value()} if key else {},
        )

    async def close(self) -> None:
        await self.http.aclose()

    # ------------------------------------------------------------------ requests
    async def _send(
        self, request: httpx.Request, *, stream: bool = False, again: bool = True
    ) -> httpx.Response:
        try:
            try:
                response = await self.http.send(request, stream=stream)
            except BROKEN:
                if not again:
                    raise
                response = await self.http.send(request, stream=stream)
            if response.status_code >= 400:
                await response.aread()
        except httpx.HTTPError as exc:
            raise DependencyUnavailableError(f"The 3D service is not reachable at {self.base}") from exc
        if response.status_code < 400:
            return response
        try:
            body = response.json()
        except ValueError:
            body = {}
        message = body.get("message") or f"The 3D service answered {response.status_code}"
        if response.status_code == 404:
            raise NotFoundError(message)
        if response.status_code == 409:
            raise ConflictError(message)
        if response.status_code in (413, 422, 507):  # too large, not valid, no room on the disk
            raise ValidationFailedError(message, details=body.get("details"))
        raise DependencyUnavailableError(message)

    async def get(self, path: str, **params: Any) -> Any:
        given = {k: v for k, v in params.items() if v is not None}
        return (await self._send(self.http.build_request("GET", path, params=given))).json()

    async def change(self, method: str, path: str, content: dict[str, Any] | None = None) -> Any:
        """Changes something in the service; the same change twice does no harm."""
        response = await self._send(self.http.build_request(method, path, json=content))
        return response.json() if response.content else None

    async def upload(
        self, path: str, body: AsyncIterable[bytes], length: str | None, params: Mapping[str, str]
    ) -> dict[str, Any]:
        """Passes a file on while it arrives, so that it never lies in memory as a whole."""
        headers = {"content-type": "application/octet-stream"} | (
            {"content-length": length} if length else {}
        )
        request = self.http.build_request(
            "POST", path, content=body, params=dict(params), headers=headers, timeout=UPLOAD_TIMEOUT
        )
        found: dict[str, Any] = (await self._send(request, again=False)).json()
        return found

    async def file(self, path: str, headers: Mapping[str, str], **params: Any) -> httpx.Response:
        """A file as the service sends it, not read yet: the caller passes ``aiter_raw()`` on and closes it."""
        wanted = {k: v for k in ("accept-encoding", "if-none-match") if (v := headers.get(k))}
        wanted.setdefault("accept-encoding", "identity")
        given = {k: v for k, v in params.items() if v is not None}
        request = self.http.build_request("GET", path, params=given, headers=wanted)
        return await self._send(request, stream=True)

    # ------------------------------------------------------------------ scenes
    @staticmethod
    async def payload(services: Services, feeders: list[str]) -> bytes:
        """The JSON text of what the scene of some feeders is made from. A substation has some 20 MB of it, so it is
        written beside the event loop."""
        networks, grid = await services.store.surroundings(feeders)
        library = await services.store.library()

        def write() -> bytes:
            keys = referenced_equipment(networks, grid)
            feeder_texts = _array(
                n.model_dump_json(include=NETWORK_FIELDS, exclude_none=True) for n in networks
            )
            around = grid.model_dump_json(include=GRID_FIELDS, exclude_none=True)
            used = _array(e.model_dump_json(exclude={"raw"}) for e in library.items if e.key in keys)
            return f'{{"networks":{feeder_texts},"grid":{around},"equipment":{used}}}'.encode()

        return await asyncio.to_thread(write)

    async def open(self, services: Services, feeders: list[str], wait: float) -> dict[str, Any]:
        """The status of the scene of these feeders, which is built if there is none yet."""
        order = sorted(set(feeders))  # in any order, they are the same scene
        key = await self._key(services, order)
        started = time.perf_counter()
        if found := await self._ordered(key):
            return found
        body = await self.payload(services, order)
        read = time.perf_counter()
        request = self.http.build_request(
            "POST",
            "/v1/scenes",
            content=body,
            params={"wait": wait, "key": key},
            headers={"content-type": "application/json"},
        )
        found = (await self._send(request)).json()
        log.info(
            "3d scene",
            scene_id=found.get("id"),
            status=found.get("status"),
            reused=found.get("reused"),
            feeders=len(order),
            read_s=round(read - started, 2),
            service_s=round(time.perf_counter() - read, 2),
        )
        return found

    async def around(self, services: Services, feeder: str, wait: float) -> dict[str, Any]:
        """A scene of a feeder and all others on its poles, as their lines decide how high its own ones hang: the one in
        the 3D view if it holds them, else one of its own once it is built, or its status after so many seconds."""
        needed = {feeder, *await services.store.sharing_poles(feeder)}
        if needed.issubset(self.shown):
            shown = await self._ordered(await self._key(services, self.shown))
            if shown and shown["status"] == "done":
                return shown
        found = await self.open(services, [*needed], wait)
        if found["status"] in ("queued", "building"):  # ordered by somebody else before
            found = await self.get(f"/v1/scenes/{found['id']}", wait=wait)
        return found

    async def clearances(self, scene_id: str, **choice: Any) -> dict[str, Any]:
        """Where the conductors of a scene are too close to the ground or to a building. The service looks at map tiles
        for that, unless this installation is to stay offline."""
        params = {k: v for k, v in choice.items() if v is not None} | {"online": self.online}
        path = f"/v1/scenes/{scene_id}/clearances"
        request = self.http.build_request("GET", path, params=params, timeout=CHECK_TIMEOUT)
        found: dict[str, Any] = (await self._send(request)).json()
        return found

    @staticmethod
    async def _key(services: Services, feeders: list[str]) -> str:
        """Stands for the data that a scene of these feeders would be made from now, without reading all of it."""
        found = hashlib.sha256(json.dumps([await services.store.revision(), feeders]).encode())
        library = await services.store.library()  # as the store has read it, which may be some time ago
        for item in library.items:
            found.update(item.model_dump_json(exclude={"raw"}).encode())
        return found.hexdigest()

    async def _ordered(self, key: str) -> dict[str, Any] | None:
        """The scene that was ordered with the same data before, unless the service has deleted it or would build it
        in another way by now."""
        try:
            found: dict[str, Any] = await self.get("/v1/scenes", key=key)
        except NotFoundError:
            return None
        return found | {"reused": True}


def _array(items: Iterable[str]) -> str:
    return f"[{','.join(items)}]"


def scene_client(services: Services) -> SceneClient:
    """One client for the whole app: a view loads hundreds of small files, over connections that stay open."""
    client: SceneClient | None = services.extras.get("scenes")
    if client is None:
        client = services.extras["scenes"] = SceneClient(services.settings)
        services.extras.setdefault("closers", []).append(client.close)
    return client


def element_path(scene_id: str, kind: str, element_id: str) -> str:
    return f"/v1/scenes/{scene_id}/elements/{quote(kind, safe='')}/{quote(element_id)}"
