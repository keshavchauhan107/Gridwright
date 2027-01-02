"""Earlier studies against the network as it is now: which results still describe it, and running one again.

A Gridwright Study result carries the ``input_revision`` of the network it was solved on
(gridwright-study/docs/contracts/study-result.schema.json). The service computes the same revision for the network
stored today, so the two can be compared without solving anything. Results are never changed: running a study again
makes a new one and the earlier one stays in the service's store.
"""

from __future__ import annotations

from typing import Any, Literal

from gridwright.core.errors import NotFoundError
from gridwright.services.container import Services
from gridwright.services.gridwright_study_client import GridStudyClient

#: ``current``: solved on the network as it is now. ``changed``: the network was edited since. ``unknown``: cannot tell.
NetworkState = Literal["current", "changed", "unknown"]


def _feeders(result: dict[str, Any]) -> tuple[str, ...]:
    return tuple(result.get("feeders") or [result["feeder"]])


async def _inputs(services: Services, feeders: tuple[str, ...]) -> dict[str, Any]:
    """Today's network and equipment of a study's feeders, in the service's request shape."""
    if len(feeders) == 1:
        return await GridStudyClient.payload(services, feeders[0])
    h = await services.hierarchy.get()
    sub = next((f.substation_code for f in h.feeders if f.code in feeders), None)
    if sub is None:
        raise NotFoundError("The feeders of this study no longer exist")
    return await GridStudyClient.payload_substation(services, sub)


async def _state(
    services: Services,
    client: GridStudyClient,
    result: dict[str, Any],
    seen: dict[tuple[str, ...], str | None],
) -> NetworkState:
    """``seen``: the revisions of feeders already asked for; those of a whole substation take seconds."""
    stored = result.get("input_revision")
    if not stored or not result.get("feeder"):
        return "unknown"
    feeders = _feeders(result)
    if feeders not in seen:
        try:
            seen[feeders] = await client.revision(await _inputs(services, feeders))
        except NotFoundError:
            seen[feeders] = ""  # the feeder was deleted or renamed: equal to no revision
    now = seen[feeders]
    return "unknown" if now is None else "current" if now == stored else "changed"


async def with_states(
    services: Services, client: GridStudyClient, results: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Results, the finished ones with their ``network_state``: do they still describe the stored network?"""
    seen: dict[tuple[str, ...], str | None] = {}
    return [
        r | {"network_state": await _state(services, client, r, seen)} if r.get("status") == "done" else r
        for r in results
    ]


async def with_state(services: Services, client: GridStudyClient, result: dict[str, Any]) -> dict[str, Any]:
    return (await with_states(services, client, [result]))[0]


async def history(
    services: Services, client: GridStudyClient, feeder: str, limit: int
) -> list[dict[str, Any]]:
    """The finished studies of one feeder, newest first, each with its ``network_state``."""
    return await with_states(
        services, client, [r for r in await client.runs(feeder, limit) if r["status"] == "done"]
    )


def just_run(result: dict[str, Any]) -> dict[str, Any]:
    """The answer to a study sent a moment ago: it was solved on the network as it is now."""
    return result | {"network_state": "current"} if result.get("status") == "done" else result


async def rerun(services: Services, client: GridStudyClient, study_id: str) -> dict[str, Any]:
    """The same study (options, scenario, limits) on the network as it is now, as a new study."""
    earlier = await client.get(study_id)
    if not earlier.get("feeder"):
        raise NotFoundError(f"Study {study_id} does not say which feeder it belongs to")
    return just_run(await client.rerun(study_id, await _inputs(services, _feeders(earlier))))
