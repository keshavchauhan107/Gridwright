"""Study results from the Gridwright Study service, proxied so the browser talks only to this app."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query

from gridwright.api.deps import ServicesDep
from gridwright.services import study_history
from gridwright.services.gridwright_study_client import GridStudyClient

router = APIRouter(prefix="/studies", tags=["studies"])


@router.get("")
async def list_studies(
    services: ServicesDep, feeder: str, limit: int = Query(20, ge=1, le=100)
) -> list[dict[str, Any]]:
    """The finished studies of a feeder, newest first, each with ``network_state``."""
    return await study_history.history(services, GridStudyClient(services.settings), feeder, limit)


@router.get("/{study_id}")
async def get_study(services: ServicesDep, study_id: str) -> dict[str, Any]:
    """The full StudyResult (gridwright-study/docs/contracts/study-result.schema.json) and ``network_state``:
    ``current`` when it was solved on the network as it is now, ``changed`` or ``unknown``."""
    client = GridStudyClient(services.settings)
    return await study_history.with_state(services, client, await client.get(study_id))


@router.post("/{study_id}/rerun")
async def rerun_study(services: ServicesDep, study_id: str) -> dict[str, Any]:
    """The same study on the network as it is now. A new study: its result, or ``{study_id, status}`` while it runs."""
    return await study_history.rerun(services, GridStudyClient(services.settings), study_id)


@router.get("/{study_id}/overlays/{name}")
async def get_overlay(
    services: ServicesDep, study_id: str, name: str, level: float | None = None
) -> dict[str, Any]:
    """One map overlay: values keyed by node:/section:/device ids, a legend, and markers with geometry."""
    return await GridStudyClient(services.settings).overlay(study_id, name, level)
