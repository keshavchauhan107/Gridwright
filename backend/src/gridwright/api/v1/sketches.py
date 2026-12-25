"""Hand-drawn SLD import endpoints (docs/sld-sketch-import.md, step 7).

Upload -> background processing (poll ``GET /sketches/{id}``) -> review and corrections -> approve.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, File, Form, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from gridwright.api.deps import ServicesDep
from gridwright.core.errors import DependencyUnavailableError, ValidationFailedError
from gridwright.services.container import Services
from gridwright.sketch.service import (
    ApproveResult,
    AutoCompleteResult,
    ExactImport,
    SketchService,
    SketchView,
)
from gridwright.sketch.store import CorrectionRecord, SketchJob

router = APIRouter(prefix="/sketches", tags=["sketches"])


class NotExactError(ValidationFailedError):
    code = "not_exact"


def _sketches(services: Services) -> SketchService:
    service = services.extras.get("sketches")
    if service is None:
        raise DependencyUnavailableError("Sketch import is not available")
    return service


class FromAttachment(BaseModel):
    attachment_id: str = Field(min_length=1, max_length=64)
    substation: str | None = Field(default=None, max_length=120)
    feeder_name: str | None = Field(default=None, max_length=120)
    voltage_kv: float | None = Field(default=None, gt=0, le=800)
    page: int = Field(default=1, ge=1, le=50)


class Corrections(BaseModel):
    corrections: list[dict[str, Any]] = Field(min_length=1, max_length=200)


class Approval(BaseModel):
    accept_warnings: bool = False


class AutoCompletion(BaseModel):
    approve: bool = Field(
        default=True, description="Create the feeder when no error remains (warnings accepted)"
    )
    length_m: float | None = Field(
        default=None, gt=0, le=30_000, description="Assumed length of unlabelled lines"
    )
    load_kva: float | None = Field(
        default=None, gt=0, le=100_000, description="Assumed kVA of unlabelled loads"
    )


@router.get("/catalogue")
async def catalogue(services: ServicesDep) -> dict[str, Any]:
    """Symbol types a sketch may contain (with their CIM class and required attributes)."""
    cat = _sketches(services).catalogue
    return {
        "version": cat.version,
        "symbols": [s.model_dump(mode="json") for s in cat.symbols.values()],
    }


@router.get("", response_model=list[SketchJob])
async def list_jobs(
    services: ServicesDep, limit: Annotated[int, Query(ge=1, le=200)] = 50
) -> list[SketchJob]:
    return await _sketches(services).store.list_jobs(limit)


@router.post("", response_model=SketchJob, status_code=202)
async def upload(
    services: ServicesDep,
    file: Annotated[UploadFile, File(description="PNG, JPEG, WebP or PDF of a hand-drawn SLD")],
    substation: Annotated[str | None, Form()] = None,
    feeder_name: Annotated[str | None, Form()] = None,
    voltage_kv: Annotated[float | None, Form(gt=0, le=800)] = None,
    page: Annotated[int, Form(ge=1, le=50)] = 1,
) -> SketchJob:
    """Upload a drawing; it is read in the background. Uploading the same file again returns its job."""
    sketches = _sketches(services)
    limit = services.settings.sketch_max_file_mb * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise ValidationFailedError(f"Files may be at most {services.settings.sketch_max_file_mb} MB")
    job = await sketches.create(
        data,
        file.content_type or "",
        file.filename or "sketch",
        substation_code=substation or None,
        feeder_name=feeder_name,
        voltage_kv=voltage_kv,
        page=page,
    )
    if job.revision == 0 and job.status.working:
        sketches.start(job.id)
    return job


@router.post("/exact", response_model=ExactImport, status_code=201)
async def upload_exact(
    services: ServicesDep,
    file: Annotated[
        UploadFile, File(description="A drawing the platform made: its PNG or SVG export, or a screenshot")
    ],
    substation: Annotated[str | None, Form()] = None,
    feeder_name: Annotated[str | None, Form()] = None,
    voltage_kv: Annotated[float | None, Form(gt=0, le=800)] = None,
) -> ExactImport:
    """Read a drawing exactly with the gridwright-vision service and create the feeder at once. 422 ``not_exact``: it is not
    a drawing of the platform's symbol catalogue (upload it as a sketch); 503: the service is not configured or
    not reachable."""
    from gridwright.sketch.vision import NotExactDrawingError

    limit = services.settings.sketch_max_file_mb * 1024 * 1024
    data = await file.read(limit + 1)
    try:
        return await _sketches(services).import_exact(
            data, file.content_type or "", file.filename or "sld", substation_code=substation or None,
            feeder_name=feeder_name, voltage_kv=voltage_kv,
        )  # fmt: skip
    except NotExactDrawingError as exc:
        raise NotExactError(str(exc)) from exc


@router.post("/from-attachment", response_model=SketchJob, status_code=202)
async def from_attachment(services: ServicesDep, body: FromAttachment) -> SketchJob:
    """Read a photo already uploaded to the chat."""
    sketches = _sketches(services)
    chat = services.extras.get("chat")
    if chat is None:
        raise DependencyUnavailableError("Chat attachments are not available")
    attachment, data = await chat.attachments.get(body.attachment_id)
    job = await sketches.create(
        data,
        attachment.media_type,
        attachment.name,
        substation_code=body.substation,
        feeder_name=body.feeder_name,
        voltage_kv=body.voltage_kv,
        page=body.page,
        attachment_id=attachment.id,
    )
    if job.revision == 0 and job.status.working:
        sketches.start(job.id)
    return job


@router.get("/{job_id}", response_model=SketchView)
async def get_job(
    services: ServicesDep, job_id: str, revision: Annotated[int | None, Query(ge=1)] = None
) -> SketchView:
    """Status; once read: the IR, the proposed network (schematic GeoJSON) and every finding."""
    return await _sketches(services).view(job_id, revision)


@router.get("/{job_id}/files/{kind}")
async def get_file(services: ServicesDep, job_id: str, kind: str) -> Response:
    if kind not in ("original", "processed"):
        raise ValidationFailedError("kind is original or processed")
    media_type, data = await _sketches(services).store.get_file(job_id, kind)
    return Response(
        data,
        media_type=media_type,
        headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"},
    )


@router.post("/{job_id}/process", response_model=SketchJob, status_code=202)
async def reprocess(services: ServicesDep, job_id: str) -> SketchJob:
    """Read the drawing again (the stored corrections are re-applied where they still fit)."""
    sketches = _sketches(services)
    job = await sketches.store.get_job(job_id)
    if not job.status.working:
        sketches.start(job_id, reprocess=True)
    return job


@router.post("/{job_id}/corrections", response_model=SketchView)
async def correct(services: ServicesDep, job_id: str, body: Corrections) -> SketchView:
    return await _sketches(services).correct(job_id, body.corrections)


@router.get("/{job_id}/corrections", response_model=list[CorrectionRecord])
async def corrections(services: ServicesDep, job_id: str) -> list[CorrectionRecord]:
    return await _sketches(services).store.corrections(job_id)


@router.post("/{job_id}/approve", response_model=ApproveResult)
async def approve(services: ServicesDep, job_id: str, body: Approval) -> ApproveResult:
    """Create (or update) the feeder. Refused while errors remain, or warnings without ``accept_warnings``."""
    return await _sketches(services).approve(job_id, accept_warnings=body.accept_warnings)


@router.post("/{job_id}/auto-complete", response_model=AutoCompleteResult)
async def auto_complete(services: ServicesDep, job_id: str, body: AutoCompletion) -> AutoCompleteResult:
    """Settle the review with stated assumptions and (with ``approve``) create the feeder when nothing blocks."""
    return await _sketches(services).auto_complete(
        job_id,
        approve=body.approve,
        length_m=body.length_m,
        load_kva=body.load_kva,
    )


@router.post("/{job_id}/reject", response_model=SketchJob)
async def reject(services: ServicesDep, job_id: str) -> SketchJob:
    return await _sketches(services).reject(job_id)


@router.get("/{job_id}/cim.xml")
async def cim_xml(services: ServicesDep, job_id: str) -> Response:
    """The proposed network as CIM RDF/XML."""
    xml = await _sketches(services).cim_xml(job_id)
    return Response(
        xml,
        media_type="application/rdf+xml",
        headers={"Content-Disposition": f'attachment; filename="sketch-{job_id[:8]}.xml"'},
    )
