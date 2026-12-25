"""Study results from the Gridwright Study service, proxied so the browser talks only to this app."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from gridwright.api.deps import ServicesDep
from gridwright.services.gridwright_study_client import GridStudyClient

router = APIRouter(prefix="/studies", tags=["studies"])


@router.get("/{study_id}")
async def get_study(services: ServicesDep, study_id: str) -> dict[str, Any]:
    """The full StudyResult (gridwright-study/docs/contracts/study-result.schema.json)."""
    return await GridStudyClient(services.settings).get(study_id)


@router.get("/{study_id}/overlays/{name}")
async def get_overlay(
    services: ServicesDep, study_id: str, name: str, level: float | None = None
) -> dict[str, Any]:
    """One map overlay: values keyed by node:/section:/device ids, a legend, and markers with geometry."""
    return await GridStudyClient(services.settings).overlay(study_id, name, level)
