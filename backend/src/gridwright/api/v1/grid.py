"""The grid around the feeders: substations, HV lines, LV networks, structures and load curves."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query, Response

from gridwright.api.deps import ServicesDep
from gridwright.cim.export_rdf import feeder_to_rdf
from gridwright.cim.grid import grid_to_cim
from gridwright.core.errors import NotFoundError, ValidationFailedError
from gridwright.domain.grid import GridModel
from gridwright.services.geojson import grid_collection

router = APIRouter(prefix="/grid", tags=["grid"])


@router.get("", response_model=GridModel)
async def get_grid(
    services: ServicesDep,
    substation: Annotated[str | None, Query(description="Equipment of a substation and its HV lines")] = None,
    feeder: Annotated[
        str | None, Query(description="LV network, structures and load curves of a feeder")
    ] = None,
) -> GridModel:
    """Part of the grid model. Without a filter: every substation's equipment and every HV line."""
    if substation and feeder:
        raise ValidationFailedError("Give a substation or a feeder, not both")
    h = await services.hierarchy.get()
    if substation and h.substation(substation) is None:
        raise NotFoundError(f"Substation {substation!r} does not exist")
    if feeder and h.feeder(feeder) is None:
        raise NotFoundError(f"Feeder {feeder!r} does not exist")
    return await services.store.grid(substation=substation, feeder=feeder)


@router.get("/cim.xml")
async def cim_xml(
    services: ServicesDep, substation: str | None = None, feeder: str | None = None
) -> Response:
    """The hierarchy and a part of the grid as IEC CIM RDF/XML (same filters as ``GET /grid``)."""
    grid = await get_grid(services, substation, feeder)
    name = substation or feeder or "GRID"
    model = grid_to_cim(await services.hierarchy.get(), grid, await services.store.library(), name)
    xml, report = feeder_to_rdf(model, description=f"{name}: grid model exported by Gridwright")
    return Response(
        xml,
        media_type="application/rdf+xml",
        headers={
            "Content-Disposition": f'attachment; filename="{name}-grid.xml"',
            "X-CIM-Problems": str(len(report.problems)),
        },
    )


@router.get("/overview")
async def overview(services: ServicesDep) -> dict[str, Any]:
    """HV lines, power transformers and substations as GeoJSON (map context layer)."""
    h = await services.hierarchy.get()
    return grid_collection(await services.store.grid(), h.substations)
