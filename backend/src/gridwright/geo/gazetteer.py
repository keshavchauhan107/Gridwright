"""Local gazetteer: places known from the Gridwright data itself (substations and the areas existing feeders serve).

It answers offline and is preferred for names the utility uses ("RIVERSIDE GRID", "ELM GROVE"), which
public geocoders often miss or place ambiguously.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable

from gridwright.domain.enums import HierarchyLevel
from gridwright.geo.osm import Place
from gridwright.services.container import Services


def make_gazetteer(services: Services, cache_s: float = 300.0) -> Callable[[str], Awaitable[list[Place]]]:
    centroids: dict[str, tuple[float, float]] = {}
    built = {"at": 0.0}

    async def feeder_centroid(code: str) -> tuple[float, float] | None:
        if code in centroids and time.monotonic() - built["at"] < cache_s:
            return centroids[code]
        net = await services.store.get_network(code)
        pts = [n.lonlat for n in net.nodes if n.lonlat]
        if not pts:
            return None
        centroids[code] = (
            round(sum(p[0] for p in pts) / len(pts), 7),
            round(sum(p[1] for p in pts) / len(pts), 7),
        )
        built["at"] = time.monotonic()
        return centroids[code]

    async def lookup(query: str) -> list[Place]:
        places: list[Place] = []
        h = await services.hierarchy.get()
        for hit in await services.hierarchy.search(query, limit=6):
            if hit.score < 0.6:
                continue
            if hit.level is HierarchyLevel.SUBSTATION:
                station = h.substation(hit.code)
                if station and station.location:
                    places.append(
                        Place(
                            name=station.name,
                            lonlat=station.location,
                            kind="substation",
                            source="gridplan",
                            ref=station.code,
                        )
                    )
            elif hit.level is HierarchyLevel.FEEDER:
                point = await feeder_centroid(hit.code)
                if point:
                    places.append(
                        Place(
                            name=f"{hit.name} (area of feeder {hit.code})",
                            lonlat=point,
                            kind="feeder_area",
                            source="gridplan",
                            ref=hit.code,
                        )
                    )
        return places

    return lookup
