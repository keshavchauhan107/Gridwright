"""Feeder endpoints: network content, edits, creation, validation, single-line diagram and analysis."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from gridwright.api.deps import ServicesDep
from gridwright.cim.export_rdf import feeder_to_rdf
from gridwright.cim.mapping import feeder_to_cim
from gridwright.core.errors import NotFoundError
from gridwright.design.spec import FeederDesignSpec
from gridwright.domain.enums import DesignStatus, DeviceType, EquipmentType, NetworkMode
from gridwright.domain.properties import SETTINGS_KEY, resolve
from gridwright.rules.engine import ValidationReport
from gridwright.services.geojson import View, feeder_to_geojson
from gridwright.services.network_service import ChangeResult, CreateResult
from gridwright.services.sld_service import SldSaveResult, SldService, SldView
from gridwright.sld.document import DiagramFile
from gridwright.store.base import CommandRecord

router = APIRouter(prefix="/feeders", tags=["feeders"])


class CommandBatch(BaseModel):
    commands: list[dict[str, Any]]
    summary: str = ""


class DiagramSave(BaseModel):
    diagram: DiagramFile
    base_revision: int | None = Field(
        default=None, ge=0, description="Revision the edit started from (409 if the diagram changed since)"
    )


def _sld(services: Any) -> SldService:
    assert services.sld is not None
    return services.sld


class FeederPatch(BaseModel):
    status: DesignStatus | None = None
    mode: NetworkMode | None = None
    name: str | None = Field(default=None, min_length=1, max_length=200, description="Rename the feeder")


@router.post("", response_model=CreateResult, status_code=201)
async def create_feeder(services: ServicesDep, spec: FeederDesignSpec) -> CreateResult:
    return await services.networks.create_feeder(spec)


@router.post("/preview")
async def preview_feeder(
    services: ServicesDep, spec: FeederDesignSpec, view: View = View.GEO
) -> dict[str, Any]:
    """Build a feeder from a spec without saving it (for the approval card in the UI)."""
    result = await services.networks.build(spec)
    return {
        "feeder": result.feeder.model_dump(mode="json"),
        "geojson": feeder_to_geojson(result.network, view),
        "bill_of_quantities": result.bill_of_quantities,
        "warnings": result.warnings,
    }


@router.get("/overview/geojson")
async def overview(services: ServicesDep, request: Request) -> Response:
    """Sections and sources of every georeferenced feeder in one collection (map context layer).

    Built set-based and cached by the store; the ETag lets the browser revalidate without downloading
    the (multi-megabyte) collection again while no feeder has changed.
    """
    etag, collection = await services.store.overview()
    headers = {"Cache-Control": "no-cache"}
    if etag:
        headers["ETag"] = f'"{etag}"'
        if request.headers.get("if-none-match") == headers["ETag"]:
            return Response(status_code=304, headers=headers)
    return JSONResponse(collection, headers=headers)


@router.get("/{code}")
async def get_feeder(services: ServicesDep, code: str) -> dict[str, Any]:
    feeder = await services.networks.feeder(code)
    net = await services.networks.get(code)
    return {"feeder": feeder.model_dump(mode="json"), "summary": net.summary()}


@router.patch("/{code}")
async def patch_feeder(services: ServicesDep, code: str, patch: FeederPatch) -> dict[str, Any]:
    feeder = await services.networks.feeder(code)
    if patch.status is not None:
        feeder = await services.networks.set_status(code, patch.status)
    if patch.mode is not None:
        feeder = await services.networks.set_mode(code, patch.mode)
    if patch.name is not None:
        feeder = await services.networks.rename(code, patch.name)
    return feeder.model_dump(mode="json")


@router.get("/{code}/network")
async def network(services: ServicesDep, code: str) -> dict[str, Any]:
    return (await services.networks.get(code)).model_dump(mode="json")


@router.get("/{code}/cim")
async def cim(
    services: ServicesDep,
    code: str,
    cls: Annotated[list[str] | None, Query(description="Only these CIM classes, e.g. ACLineSegment")] = None,
) -> dict[str, Any]:
    """The feeder in IEC CIM terms (IEC 61970-301 / IEC 61968-11): objects with mRIDs, attributes, associations."""
    model = feeder_to_cim(
        await services.networks.get(code),
        await services.store.library(),
        await services.networks.feeder(code),
        (await _sld(services).get(code)).diagram,
    )
    objects = model.of_class(*cls) if cls else model.objects
    return {
        "feeder": code,
        "standard": ["IEC 61970-301", "IEC 61968-11"],
        "counts": model.counts(),
        "objects": [o.model_dump(mode="json") for o in objects],
    }


@router.get("/{code}/cim.xml")
async def cim_xml(services: ServicesDep, code: str) -> Response:
    """The feeder as IEC CIM RDF/XML (CIMXML conventions, SI units), with its energising substation."""
    feeder = await services.networks.feeder(code)
    model = feeder_to_cim(
        await services.networks.get(code),
        await services.store.library(),
        feeder,
        (await _sld(services).get(code)).diagram,
    )
    station = next(
        (s for s in (await services.hierarchy.get()).substations if s.code == feeder.substation_code), None
    )
    named = (station.code, station.name) if station else (feeder.substation_code, feeder.substation_code)
    xml, report = feeder_to_rdf(model, substation=named)
    return Response(
        xml,
        media_type="application/rdf+xml",
        headers={
            "Content-Disposition": f'attachment; filename="{code}.xml"',
            "X-CIM-Problems": str(len(report.problems)),
        },
    )


@router.get("/{code}/geojson")
async def geojson(
    services: ServicesDep, code: str, view: View = View.GEO, nodes: Annotated[bool, Query()] = True
) -> dict[str, Any]:
    return feeder_to_geojson(await services.networks.get(code), view, include_nodes=nodes)


@router.get("/{code}/devices/{type}/{device_id:path}")
async def device_detail(services: ServicesDep, code: str, type: DeviceType, device_id: str) -> dict[str, Any]:
    """Everything the properties panel shows for one device: the device, its section, the other
    devices on that section, its loads (spot loads), the resolved library record and its ``properties``:
    the nameplate values of the library record (read-only) and the device's settings (editable)."""
    net = await services.networks.get(code)
    device = next((d for d in net.devices if d.type is type and d.id == device_id), None)
    if device is None:
        raise NotFoundError(f"Device {type.value}:{device_id} does not exist on {code}")
    section = next((s for s in net.sections if s.id == device.section_id), None)
    etype = EquipmentType.for_device(type)
    equipment = (
        await services.equipment.get(etype, device.equipment_id) if etype and device.equipment_id else None
    )
    return {
        "feeder": code,
        "device": device.model_dump(mode="json"),
        "section": section.model_dump(mode="json") if section else None,
        "siblings": [
            d.model_dump(mode="json", include={"type", "id", "equipment_id", "state"})
            for d in net.devices
            if d.section_id == device.section_id and d.uid != device.uid
        ],
        "loads": [
            ld.model_dump(mode="json")
            for ld in net.loads
            if type is DeviceType.SPOT_LOAD and ld.device_id == device_id
        ],
        "equipment_type": etype.value if etype else None,
        "equipment": equipment.model_dump(mode="json", exclude={"raw"}) if equipment else None,
        "equipment_missing": bool(device.equipment_id) and equipment is None,
        "properties": resolve(etype, equipment, device.attributes.get(SETTINGS_KEY)),
    }


@router.post("/{code}/commands", response_model=ChangeResult)
async def apply_commands(services: ServicesDep, code: str, batch: CommandBatch) -> ChangeResult:
    return await services.networks.apply(code, batch.commands, summary=batch.summary)


@router.post("/{code}/undo", response_model=ChangeResult)
async def undo(services: ServicesDep, code: str) -> ChangeResult:
    return await services.networks.undo(code)


@router.get("/{code}/history", response_model=list[CommandRecord])
async def history(
    services: ServicesDep, code: str, limit: Annotated[int, Query(ge=1, le=500)] = 50
) -> list[CommandRecord]:
    return await services.networks.history(code, limit)


@router.post("/{code}/validate", response_model=ValidationReport)
async def validate(
    services: ServicesDep, code: str, rule_ids: Annotated[list[str] | None, Body(embed=True)] = None
) -> ValidationReport:
    return await services.networks.validate(code, rule_ids=rule_ids, trigger="manual", actor="user")


@router.post("/{code}/fix")
async def fix(
    services: ServicesDep, code: str, rule_ids: Annotated[list[str] | None, Body(embed=True)] = None
) -> dict[str, Any]:
    result = await services.networks.auto_fix(code, rule_ids, actor="user")
    return {"applied": result is not None, "result": result.model_dump(mode="json") if result else None}


@router.get("/{code}/sld", response_model=SldView, response_model_exclude_none=True)
async def sld(services: ServicesDep, code: str) -> SldView:
    """The feeder's single-line diagram (SLD document 2.0: the SLD editor's ``DiagramFile``, coordinate system
    SLD-GRID), reconciled with the network and stored when it changed."""
    return await _sld(services).get(code)


@router.put("/{code}/sld", response_model=SldSaveResult, response_model_exclude_none=True)
async def save_sld(services: ServicesDep, code: str, body: DiagramSave) -> SldSaveResult:
    """Store a diagram edited in the SLD editor and apply what it changes in the network (409 when
    ``base_revision`` is stale, 422 with ``details.problems`` when the diagram cannot be mapped)."""
    return await _sld(services).save(code, body.diagram, base_revision=body.base_revision)


@router.post("/{code}/sld/layout", response_model=SldView, response_model_exclude_none=True)
async def sld_layout(services: ServicesDep, code: str) -> SldView:
    """Replace the diagram with the automatic layout (drawing-only items and annotations are kept)."""
    return await _sld(services).relayout(code)


@router.get("/{code}/loadflow")
async def loadflow(services: ServicesDep, code: str, detail: bool = False) -> dict[str, Any]:
    result = await services.networks.load_flow(code)
    body: dict[str, Any] = {"summary": result.summary()}
    if detail:
        body["voltage_pu"] = result.min_voltage_pu
        body["current_a"] = {sid: round(result.section_current_a(sid), 2) for sid in result.current_a}
    return body


@router.get("/{code}/boq")
async def boq(services: ServicesDep, code: str) -> dict[str, Any]:
    return await services.networks.bill_of_quantities(code)


@router.delete("/{code}")
async def delete_feeder(services: ServicesDep, code: str) -> dict[str, Any]:
    from gridwright.domain.enums import HierarchyLevel

    return {"deleted": await services.hierarchy.delete(HierarchyLevel.FEEDER, code)}
