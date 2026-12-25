"""File import/export: .nahb documents."""

from __future__ import annotations

import io
from typing import Annotated, Any

from fastapi import APIRouter, File, Query, UploadFile
from fastapi.responses import Response

from gridwright.api.deps import ServicesDep
from gridwright.core.errors import FileFormatError, NotFoundError
from gridwright.formats.nahb import (
    MEDIA_TYPE,
    NahbDocument,
    NahbKeyring,
    nahb_bytes,
    read_manifest,
    read_nahb,
)
from gridwright.store.base import hierarchy_entities

router = APIRouter(prefix="/files", tags=["files"])


async def _read_upload(file: UploadFile, max_mb: int) -> bytes:
    limit = max_mb * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise FileFormatError(f"File exceeds {max_mb} MB")
    return data


@router.post("/nahb/validate")
async def validate_nahb(services: ServicesDep, file: Annotated[UploadFile, File()]) -> dict[str, Any]:
    """Validate an uploaded .nahb file and return its manifest and per-feeder summary."""
    data = await _read_upload(file, services.settings.max_upload_mb)
    keyring = NahbKeyring.from_settings(services.settings)
    manifest = read_manifest(io.BytesIO(data), keyring=keyring)
    doc = read_nahb(io.BytesIO(data), keyring=keyring)
    return {
        "manifest": manifest.model_dump(mode="json", exclude={"entries"}),
        "hierarchy_errors": doc.hierarchy.integrity_errors(),
        "feeders": [{**n.summary(), "reference_errors": n.reference_errors()[:20]} for n in doc.networks],
    }


@router.post("/nahb/import")
async def import_nahb(
    services: ServicesDep, file: Annotated[UploadFile, File()], overwrite: bool = False
) -> dict[str, Any]:
    """Merge a .nahb file into the workspace (hierarchy, equipment, networks and their single-line diagrams)."""
    data = await _read_upload(file, services.settings.max_upload_mb)
    doc = read_nahb(io.BytesIO(data), keyring=NahbKeyring.from_settings(services.settings))
    if errors := doc.hierarchy.integrity_errors():
        raise FileFormatError("The file's hierarchy is inconsistent", details={"errors": errors[:20]})
    existing = {f.code for f in (await services.hierarchy.get()).feeders}
    clashes = sorted(existing & {f.code for f in doc.hierarchy.feeders})
    if clashes and not overwrite:
        raise FileFormatError(
            f"{len(clashes)} feeder(s) already exist; pass overwrite=true", details={"feeders": clashes[:50]}
        )
    await services.store.save_equipment(doc.equipment)
    h = doc.hierarchy
    for entity in hierarchy_entities(h):
        await services.store.save_entity(entity)
    for net in doc.networks:
        await services.store.save_network(net)
    imported = {net.feeder_code for net in doc.networks}
    diagrams = [d for d in doc.diagrams if d.feeder_code in imported]
    for diagram in diagrams:
        await services.store.save_diagram(diagram)
    return {
        "feeders": len(doc.networks),
        "diagrams": len(diagrams),
        "overwritten": clashes if overwrite else [],
        "equipment": len(doc.equipment),
    }


@router.get("/nahb/export")
async def export_nahb(
    services: ServicesDep,
    feeders: Annotated[str | None, Query(description="Comma-separated codes; all when empty")] = None,
    substation: str | None = None,
) -> Response:
    h = await services.hierarchy.get()
    codes = [c.strip() for c in feeders.split(",")] if feeders else [f.code for f in h.feeders]
    if substation:
        codes = [f.code for f in h.feeders if f.substation_code == substation and f.code in codes]
    if not codes:
        raise NotFoundError("No feeders selected")
    selected = set(codes)
    stations = {f.substation_code for f in h.feeders if f.code in selected}
    subdivs = {s.sub_division_code for s in h.substations if s.code in stations}
    divisions = {s.division_code for s in h.sub_divisions if s.code in subdivs}
    circles = {d.circle_code for d in h.divisions if d.code in divisions}
    sub_h = h.model_copy(
        update={
            "circles": [c for c in h.circles if c.code in circles],
            "divisions": [d for d in h.divisions if d.code in divisions],
            "sub_divisions": [s for s in h.sub_divisions if s.code in subdivs],
            "substations": [s for s in h.substations if s.code in stations],
            "feeders": [f for f in h.feeders if f.code in selected],
        }
    )
    networks = [await services.networks.get(c) for c in codes]
    stored = [await services.store.get_diagram(c) for c in codes]  # as stored; feeders never viewed have none
    doc = NahbDocument(
        title=f"Gridwright export ({len(codes)} feeders)",
        hierarchy=sub_h,
        networks=networks,
        diagrams=[d for d in stored if d is not None],
        equipment=await services.store.library(),
    )
    name = (substation or (codes[0] if len(codes) == 1 else "network")).replace("/", "_")
    return Response(
        nahb_bytes(doc, keyring=NahbKeyring.from_settings(services.settings)),
        media_type=MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{name}.nahb"'},
    )
