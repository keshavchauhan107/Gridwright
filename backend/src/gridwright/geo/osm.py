"""OpenStreetMap services: Nominatim (geocoding), OSRM (road routing) and Overpass (roads).

Public endpoints are rate-limited community services, so this client:

* identifies itself with a User-Agent (Nominatim policy) and spaces Nominatim calls by 1 s;
* caches results in memory;
* falls back gracefully (local gazetteer for geocoding, straight lines for routing) and says so.

Endpoints are configurable so self-hosted instances can replace the public ones.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from pydantic import BaseModel, Field

from gridwright.config import Settings
from gridwright.core.logging import get_logger
from gridwright.domain.geometry import haversine_m

log = get_logger(__name__)

Gazetteer = Callable[[str], Awaitable[list["Place"]]]


class Place(BaseModel):
    name: str
    lonlat: tuple[float, float]
    kind: str = "place"
    source: str = "nominatim"
    bbox: tuple[float, float, float, float] | None = None
    ref: str | None = Field(default=None, description="Hierarchy code when the place is a Gridwright element")


class Route(BaseModel):
    coordinates: list[tuple[float, float]]
    distance_m: float
    duration_s: float | None = None
    source: str = "osrm"
    warning: str | None = None


class _TTLCache:
    def __init__(self, ttl_s: float = 3600, size: int = 512) -> None:
        self.ttl, self.size = ttl_s, size
        self.data: dict[str, tuple[float, Any]] = {}

    def get(self, key: str) -> Any | None:
        hit = self.data.get(key)
        if hit and time.monotonic() - hit[0] < self.ttl:
            return hit[1]
        return None

    def put(self, key: str, value: Any) -> None:
        if len(self.data) >= self.size:
            self.data.pop(next(iter(self.data)))
        self.data[key] = (time.monotonic(), value)


class GeoService:
    def __init__(
        self,
        settings: Settings,
        gazetteer: Gazetteer | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self.gazetteer = gazetteer
        self.client = httpx.AsyncClient(
            timeout=settings.http_timeout_seconds,
            transport=transport,
            headers={"User-Agent": settings.osm_user_agent, "Accept-Language": "en"},
        )
        self.cache = _TTLCache()
        self._nominatim_lock = asyncio.Lock()
        self._last_nominatim = 0.0

    async def close(self) -> None:
        await self.client.aclose()

    @property
    def online(self) -> bool:
        return not self.settings.geo_offline

    # ------------------------------------------------------------------ geocoding
    async def geocode(
        self, query: str, *, near: tuple[float, float] | None = None, limit: int = 5
    ) -> list[Place]:
        query = query.strip()
        if not query:
            return []
        local = await self.gazetteer(query) if self.gazetteer else []
        if local and local[0].kind == "substation" and _strong(query, local[0].name):
            return local[:limit]
        remote: list[Place] = []
        if self.online:
            try:
                remote = await self._nominatim(query, near, limit)
            except httpx.HTTPError as exc:
                log.warning("nominatim failed", error=str(exc))
            if not remote and self.settings.photon_url:
                try:
                    remote = await self._photon(query, near, limit)
                except (httpx.HTTPError, KeyError, ValueError) as exc:
                    log.warning("photon failed", error=str(exc))
        places = local + remote
        if near is not None:
            places.sort(key=lambda p: (p.source != "gridplan", haversine_m(p.lonlat, near)))
        return places[:limit]

    async def _nominatim(self, query: str, near: tuple[float, float] | None, limit: int) -> list[Place]:
        params: dict[str, Any] = {"q": query, "format": "jsonv2", "limit": limit}
        if countries := self.settings.geocode_countries.replace(" ", "").lower():
            params["countrycodes"] = countries
        if near is not None:
            lon, lat = near
            params |= {"viewbox": f"{lon - 0.15},{lat + 0.15},{lon + 0.15},{lat - 0.15}", "bounded": 0}
        key = f"geo:{sorted(params.items())}"
        if (cached := self.cache.get(key)) is not None:
            return cached
        async with self._nominatim_lock:
            wait = 1.0 - (time.monotonic() - self._last_nominatim)
            if wait > 0:
                await asyncio.sleep(wait)
            response = await self.client.get(f"{self.settings.nominatim_url}/search", params=params)
            self._last_nominatim = time.monotonic()
        response.raise_for_status()
        places = []
        for item in response.json():
            bb = item.get("boundingbox")
            places.append(
                Place(
                    name=item.get("display_name", query),
                    lonlat=(float(item["lon"]), float(item["lat"])),
                    kind=item.get("type") or item.get("category") or "place",
                    bbox=(float(bb[2]), float(bb[0]), float(bb[3]), float(bb[1])) if bb else None,
                )
            )
        self.cache.put(key, places)
        return places

    async def _photon(self, query: str, near: tuple[float, float] | None, limit: int) -> list[Place]:
        params: dict[str, Any] = {"q": query, "limit": limit}
        if near is not None:
            params |= {"lon": near[0], "lat": near[1]}
        key = f"photon:{sorted(params.items())}"
        if (cached := self.cache.get(key)) is not None:
            return cached
        response = await self.client.get(f"{self.settings.photon_url}/api/", params=params)
        response.raise_for_status()
        places = []
        for feature in response.json().get("features", []):
            props = feature.get("properties", {})
            lon, lat = feature["geometry"]["coordinates"][:2]
            label = ", ".join(str(props[k]) for k in ("name", "city", "state", "country") if props.get(k))
            places.append(
                Place(
                    name=label or query,
                    lonlat=(float(lon), float(lat)),
                    kind=props.get("osm_value") or "place",
                    source="photon",
                )
            )
        self.cache.put(key, places)
        return places

    async def reverse(self, lonlat: tuple[float, float]) -> Place | None:
        if not self.online:
            return None
        key = f"rev:{lonlat[0]:.5f},{lonlat[1]:.5f}"
        if (cached := self.cache.get(key)) is not None:
            return cached
        try:
            async with self._nominatim_lock:
                response = await self.client.get(
                    f"{self.settings.nominatim_url}/reverse",
                    params={"lon": lonlat[0], "lat": lonlat[1], "format": "jsonv2"},
                )
                self._last_nominatim = time.monotonic()
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPError:
            return None
        place = Place(name=data.get("display_name", ""), lonlat=lonlat, kind=data.get("type", "place"))
        self.cache.put(key, place)
        return place

    # ------------------------------------------------------------------ routing
    async def route(self, points: list[tuple[float, float]], profile: str = "driving") -> Route:
        """Road-following route through the points; straight lines when routing is unavailable."""
        if len(points) < 2:
            raise ValueError("A route needs at least two points")
        straight = Route(
            coordinates=list(points),
            source="straight",
            distance_m=sum(haversine_m(points[i], points[i + 1]) for i in range(len(points) - 1)),
        )
        if not self.online:
            return straight.model_copy(update={"warning": "Routing is offline; straight lines were used"})
        coords = ";".join(f"{lon:.6f},{lat:.6f}" for lon, lat in points)
        key = f"route:{profile}:{coords}"
        if (cached := self.cache.get(key)) is not None:
            return cached
        try:
            response = await self.client.get(
                f"{self.settings.osrm_url}/route/v1/{profile}/{coords}",
                params={"overview": "full", "geometries": "geojson"},
            )
            response.raise_for_status()
            data = response.json()
            best = data["routes"][0]
        except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
            log.warning("osrm failed", error=str(exc))
            return straight.model_copy(update={"warning": "Road routing failed; straight lines were used"})
        route = Route(
            coordinates=[(round(x, 7), round(y, 7)) for x, y in best["geometry"]["coordinates"]],
            distance_m=float(best["distance"]),
            duration_s=float(best.get("duration", 0)),
        )
        # OSRM snaps to the road; keep the exact start (substation) and end points.
        route.coordinates = [points[0], *route.coordinates, points[-1]]
        self.cache.put(key, route)
        return route

    # ------------------------------------------------------------------ roads
    async def roads(self, bbox: tuple[float, float, float, float], *, max_ways: int = 500) -> dict[str, Any]:
        """Road centrelines in a bounding box (west, south, east, north) as GeoJSON."""
        empty: dict[str, Any] = {"type": "FeatureCollection", "features": []}
        if not self.online:
            return empty
        w, s, e, n = bbox
        query = f'[out:json][timeout:25];way["highway"]({s},{w},{n},{e});out geom {max_ways};'
        key = f"roads:{query}"
        if (cached := self.cache.get(key)) is not None:
            return cached
        try:
            response = await self.client.post(self.settings.overpass_url, data={"data": query})
            response.raise_for_status()
            elements = response.json().get("elements", [])
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("overpass failed", error=str(exc))
            return empty
        features = [
            {
                "type": "Feature",
                "id": f"way/{el['id']}",
                "geometry": {
                    "type": "LineString",
                    "coordinates": [[p["lon"], p["lat"]] for p in el.get("geometry", [])],
                },
                "properties": {
                    "highway": el.get("tags", {}).get("highway"),
                    "name": el.get("tags", {}).get("name"),
                },
            }
            for el in elements
            if el.get("type") == "way" and el.get("geometry")
        ]
        result = {"type": "FeatureCollection", "features": features}
        self.cache.put(key, result)
        return result


def _strong(query: str, name: str) -> bool:
    q, n = query.upper(), name.upper()
    return q in n or n in q
