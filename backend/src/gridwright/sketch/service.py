"""Hand-drawn SLD import service: upload -> preprocess -> recognise -> IR -> review -> approved feeder.

Processing states are explicit (``uploaded``, ``preprocessing``, ``recognising``, ``needs_review``,
``approved``, ``rejected``, ``failed``). Every IR revision, correction batch and the recorded review policy are
stored (docs/sld-sketch-import.md, steps 2-7). Uploading the same file again returns the existing job;
approving a job twice updates its feeder instead of creating another.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import time
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterable
from typing import Any

from pydantic import BaseModel, Field

from gridwright.cim.export_rdf import feeder_to_rdf
from gridwright.cim.mapping import feeder_to_cim
from gridwright.core.errors import (
    DependencyUnavailableError,
    GridPlanError,
    NotFoundError,
    ValidationFailedError,
)
from gridwright.core.logging import get_logger
from gridwright.design.builder import next_feeder_code
from gridwright.domain.enums import HierarchyLevel
from gridwright.domain.hierarchy import UNASSIGNED, Feeder, Substation
from gridwright.rules.base import Finding, Severity
from gridwright.rules.engine import ValidationReport
from gridwright.services.container import Services
from gridwright.services.geojson import View, feeder_to_geojson
from gridwright.sketch.catalogue import Catalogue, builtin_catalogue
from gridwright.sketch.corrections import (
    AutoComplete,
    accept_suggestions,
    apply_corrections,
    leave_out_unbuildable,
    parse_corrections,
)
from gridwright.sketch.detect import DetectedSymbol, DetectionResult, SymbolDetector, VlmDetector, refine_bbox
from gridwright.sketch.diagram import sketch_diagram
from gridwright.sketch.equipment import enrich, enrich_equipment
from gridwright.sketch.fuse import fuse, wire_masks
from gridwright.sketch.geometry import build_wire_graph
from gridwright.sketch.interpret import InterpretResult, interpret
from gridwright.sketch.ir import AttrStatus, IrIssue, IssueKind, SketchIR, SketchSource
from gridwright.sketch.live import LiveSymbol, Progress, ProgressSink, SketchLive
from gridwright.sketch.preprocess import (
    Prepared,
    decode_pages,
    encode_png,
    page_count,
    preprocess,
    validate_upload,
)
from gridwright.sketch.store import CorrectionRecord, JobStatus, SketchJob, SketchRevision, SketchStore
from gridwright.sketch.validate import validate_sketch
from gridwright.sld import auto_layout
from gridwright.store.base import CommandRecord

log = get_logger(__name__)
DetectorFactory = Callable[[], SymbolDetector | None]


async def prepare_drawing(data: bytes, media_type: str, page: int = 1) -> Prepared:
    """Decode the upload (one page of a PDF) and preprocess it (step 2)."""
    pages = await asyncio.to_thread(decode_pages, data, media_type, page)
    return await asyncio.to_thread(preprocess, pages[page - 1])


def tally(symbols: Iterable[str], catalogue: Catalogue, limit: int = 6) -> str:
    """'4 breakers, 2 transformers, 1 busbar' (most common first)."""
    counts = Counter(symbols)
    parts = []
    for key, n in counts.most_common(limit):
        sym = catalogue.get(key)
        name = (sym.label if sym else "unclassified symbol").lower()
        parts.append(f"{n} {name if n == 1 else _plural(name)}")
    if len(counts) > limit:
        parts.append(f"{sum(n for _, n in counts.most_common()[limit:])} other")
    return ", ".join(parts)


def _plural(name: str) -> str:
    return name + ("es" if name.endswith(("s", "sh", "ch", "x")) else "s")


async def recognise(
    prepared: Prepared,
    detector: SymbolDetector,
    catalogue: Catalogue,
    *,
    source: SketchSource | None = None,
    progress: Progress | None = None,
) -> tuple[SketchIR, DetectionResult, dict[str, float]]:
    """Symbols and text (detector), wires (geometry), fused into the IR (step 3). No library matching.

    With ``progress`` every symbol is published as the model names it, then the traced wires.
    """
    timings: dict[str, float] = {}
    live = progress.live if progress else None
    seen: list[str] = []
    last_note = 0.0

    async def on_symbol(s: DetectedSymbol) -> None:
        nonlocal last_note
        assert progress is not None
        assert live is not None
        live.symbols.append(
            LiveSymbol(id=s.id, symbol=s.symbol, label=s.label, bbox=s.bbox, confidence=s.confidence)
        )
        seen.append(s.symbol)
        now = time.monotonic()
        tell = (
            now - last_note >= 1.5
        )  # the chat hears at most one update per 1.5 s; the panel polls the live state
        if tell:
            last_note = now
        await progress.note("detect", f"{len(seen)} found so far: {tally(seen, catalogue)}", tell=tell)

    if progress:
        await progress.start("detect", "The vision model is looking at the drawing")
    started = time.monotonic()
    detections = await detector.detect(prepared.gray, catalogue, on_symbol if progress else None)
    timings["detect_s"] = round(time.monotonic() - started, 3)
    if progress and live is not None:
        live.symbols = [  # the final list (duplicates from overlapping tiles removed)
            LiveSymbol(id=s.id, symbol=s.symbol, label=s.label, bbox=s.bbox, confidence=s.confidence)
            for s in detections.symbols
        ]
        texts = f" and {len(detections.texts)} other labels" if detections.texts else ""
        found = tally((s.symbol for s in detections.symbols), catalogue) or "nothing"
        await progress.finish("detect", f"{len(detections.symbols)} symbols ({found}){texts}")
        await progress.start("wires", "Following the ink between the symbols")
    started = time.monotonic()
    for s in detections.symbols:
        s.bbox = refine_bbox(prepared.ink, s.bbox, prepared.stroke_px)
    masks = wire_masks(detections, catalogue)
    wires = await asyncio.to_thread(build_wire_graph, prepared.ink, masks, prepared.stroke_px)
    if progress and live is not None:
        for s, ls in zip(detections.symbols, live.symbols, strict=False):
            ls.bbox = s.bbox  # tightened against the ink
        live.wires = [seg.polyline(max(1.0, prepared.stroke_px / 2)) for seg in wires.segments.values()]
        crossings = f"; {len(wires.crossings)} crossings to look at" if wires.crossings else ""
        await progress.finish(
            "wires",
            f"{len(wires.segments)} wire segments forming {len(wires.nets)} separate wires{crossings}",
        )
        await progress.start("connect", "Deciding which symbol terminals each wire reaches")
    ir = fuse(detections, wires, catalogue, source=source, stroke_px=prepared.stroke_px)
    timings["fuse_s"] = round(time.monotonic() - started, 3)
    if progress:
        stats = ir.stats()["connections"]
        parts = [f"{stats[k]} {k}" for k in ("confirmed", "proposed", "ambiguous") if stats.get(k)]
        issues = len(ir.open_issues())
        await progress.finish(
            "connect",
            f"{len(ir.nodes)} connection points; connections: {', '.join(parts) or 'none'}"
            + (f"; {issues} unclear spots for you to check" if issues else ""),
        )
    return ir, detections, timings


def _ratings_detail(ir: SketchIR) -> str:
    counts: Counter[str] = Counter()
    for eq in ir.equipment:
        for a in eq.attributes.values():
            counts[a.status.value] += 1
    parts = [
        f"{counts[AttrStatus.READ.value]} values read from the drawing",
        f"{counts[AttrStatus.SUGGESTED.value]} suggested from the library",
    ]
    if counts[AttrStatus.MISSING.value]:
        parts.append(f"{counts[AttrStatus.MISSING.value]} still missing")
    return ", ".join(parts)


class SketchView(BaseModel):
    """Everything the review screen needs for one revision."""

    job: SketchJob
    revision: int
    ir: SketchIR | None = None
    findings: list[Finding] = Field(default_factory=list)
    counts: dict[str, int] = Field(default_factory=dict)
    can_approve: bool = False
    needs_warning_acceptance: bool = False
    preview: dict[str, Any] | None = Field(
        default=None, description="Schematic GeoJSON of the proposed network (node positions from ``sld``)"
    )
    sld: dict[str, Any] | None = Field(
        default=None,
        description="Single-line diagram of the proposed network (SLD document 2.0, the editor's DiagramFile), "
        "aligned with the drawing: the drawing is ``meta.gridplan.underlay``",
    )
    summary: dict[str, Any] = Field(default_factory=dict)
    assumptions: list[str] = Field(default_factory=list)
    bill_of_quantities: dict[str, Any] = Field(default_factory=dict)
    element_map: dict[str, list[str]] = Field(default_factory=dict)
    node_map: dict[str, str] = Field(default_factory=dict)
    images: dict[str, str] = Field(default_factory=dict)
    live: SketchLive | None = Field(
        default=None, description="Progress of the latest reading (stages, symbols and wires so far)"
    )


class ExactImport(BaseModel):
    """A drawing made by the platform, read exactly by gridwright-vision and saved as a feeder (no review needed)."""

    feeder_code: str
    feeder_name: str
    substation_code: str
    mode: str = Field(
        description="how gridwright-vision read it: embedded (PNG export), vector (SVG) or render (pixels)"
    )
    devices: int
    symbols: int
    issues: list[dict[str, Any]] = Field(default_factory=list)


class ApproveResult(BaseModel):
    job: SketchJob
    feeder: Feeder
    summary: dict[str, Any]
    validation: dict[str, Any]
    replaced: bool = False


class AutoCompleteResult(BaseModel):
    view: SketchView = Field(description="The sketch after auto-complete (the review, if it is still needed)")
    approved: ApproveResult | None = Field(default=None, description="Set when the feeder was created")
    remaining: list[Finding] = Field(
        default_factory=list, description="Errors auto-complete could not settle (they block approval)"
    )


class SketchService:
    def __init__(
        self,
        services: Services,
        store: SketchStore,
        detector: DetectorFactory | SymbolDetector | None = None,
        *,
        catalogue: Catalogue | None = None,
    ) -> None:
        self.services = services
        self.store = store
        self.catalogue = catalogue or builtin_catalogue()
        self._detector = detector
        self._tasks: set[asyncio.Task[Any]] = set()
        self._live: OrderedDict[str, SketchLive] = OrderedDict()  # latest readings, in this process only

    def live(self, job_id: str) -> SketchLive | None:
        return self._live.get(job_id)

    def _new_live(self, job_id: str) -> SketchLive:
        live = self._live[job_id] = SketchLive()
        self._live.move_to_end(job_id)
        while len(self._live) > 50:
            self._live.popitem(last=False)
        return live

    # ------------------------------------------------------------------ detector
    def detector(self) -> SymbolDetector | None:
        d = self._detector
        if d is None:
            llm = self.services.extras.get("llm")
            settings = self.services.settings
            return (
                VlmDetector(
                    llm, tile_px=settings.sketch_vlm_tile_px, max_tokens=settings.sketch_vlm_max_tokens
                )
                if llm is not None
                else None
            )
        if callable(d) and not hasattr(d, "detect"):
            return d()
        return d  # type: ignore[return-value]

    # ------------------------------------------------------------------ create
    async def create(
        self,
        data: bytes,
        media_type: str,
        file_name: str = "sketch",
        *,
        substation_code: str | None = None,
        feeder_name: str | None = None,
        voltage_kv: float | None = None,
        page: int = 1,
        attachment_id: str | None = None,
        actor: str = "user",
        thread_id: str | None = None,
        reuse: bool = True,
    ) -> SketchJob:
        """Store the upload as a new job (or return the job that already holds this file and page)."""
        max_bytes = self.services.settings.sketch_max_file_mb * 1024 * 1024
        media_type = validate_upload(media_type, data, max_bytes)
        digest = hashlib.sha256(data).hexdigest()
        if reuse and (existing := await self.store.find_job(digest, page)) is not None:
            return existing
        pages = await asyncio.to_thread(page_count, data, media_type)
        if not 1 <= page <= pages:
            raise ValidationFailedError(f"The file has {pages} page(s); page {page} does not exist")
        if substation_code:
            substation_code = (await self._substation(substation_code)).code
        job = SketchJob(
            file_name=(file_name or "sketch")[:200],
            media_type=media_type,
            size=len(data),
            sha256=digest,
            page=page,
            pages=pages,
            attachment_id=attachment_id,
            substation_code=substation_code,
            feeder_name=(feeder_name or "").strip()[:120] or None,
            voltage_kv=voltage_kv,
            actor=actor,
            thread_id=thread_id,
        )
        job = await self.store.save_job(job)
        await self.store.put_file(job.id, "original", media_type, data)
        return job

    def start(self, job_id: str, *, reprocess: bool = False) -> None:
        """Process a job in the background (the API returns at once; the UI polls the status)."""
        task = asyncio.create_task(self.run(job_id, reprocess=reprocess))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def run(
        self, job_id: str, *, reprocess: bool = False, on_progress: ProgressSink | None = None
    ) -> SketchJob:
        """Process a job; failures are stored on the job with a readable reason, never raised."""
        try:
            return await (
                self.reprocess(job_id, on_progress=on_progress)
                if reprocess
                else self.process(job_id, on_progress=on_progress)
            )
        except Exception as exc:
            if isinstance(exc, GridPlanError):
                reason = exc.message
                log.warning("sketch processing failed", job=job_id, reason=reason)
            else:
                reason = f"{type(exc).__name__}: {exc}"
                log.exception("sketch processing failed", job=job_id)
            if (live := self._live.get(job_id)) is not None:
                await Progress(live, on_progress).fail(reason)
            job = await self.store.get_job(job_id)
            return await self.store.save_job(
                job.model_copy(update={"status": JobStatus.FAILED, "error": reason})
            )

    # ------------------------------------------------------------------ processing
    async def process(self, job_id: str, *, on_progress: ProgressSink | None = None) -> SketchJob:
        job = await self.store.get_job(job_id)
        if job.status in (JobStatus.APPROVED, JobStatus.REJECTED):
            raise ValidationFailedError(
                f"Sketch {job_id} is {job.status.value}; upload it again to re-read it"
            )
        progress = Progress(self._new_live(job.id), on_progress)
        timings: dict[str, float] = {}
        job = await self.store.save_job(
            job.model_copy(update={"status": JobStatus.PREPROCESSING, "error": None})
        )
        await progress.start(
            "preprocess", "Straightening the page, evening out the light, separating the ink"
        )
        media_type, data = await self.store.get_file(job.id, "original")
        started = time.monotonic()
        prepared = await prepare_drawing(data, media_type, job.page)
        await self.store.put_file(
            job.id, "processed", "image/png", await asyncio.to_thread(encode_png, prepared.gray)
        )
        timings["preprocess_s"] = round(time.monotonic() - started, 3)
        width, height = prepared.size
        progress.live.width, progress.live.height = width, height
        await progress.finish("preprocess", f"{width} x {height} px; " + "; ".join(prepared.steps))

        detector = self.detector()
        if detector is None:
            await progress.start("detect")
            raise DependencyUnavailableError(
                "Reading a drawing needs the AI vision model; set GRIDWRIGHT_OPENROUTER_API_KEYS"
            )
        job = await self.store.save_job(job.model_copy(update={"status": JobStatus.RECOGNISING}))
        source = SketchSource(
            file_name=job.file_name, media_type=job.media_type, sha256=job.sha256, page=job.page, pages=job.pages,
            width=width, height=height, preprocessing=prepared.steps,
        )  # fmt: skip
        ir, detections, steps = await recognise(
            prepared, detector, self.catalogue, source=source, progress=progress
        )
        timings |= steps
        await progress.start("ratings", "Reading kVA, kV, sizes and lengths; choosing library equipment")
        started = time.monotonic()
        ir.meta.feeder_name = job.feeder_name or ir.meta.feeder_name
        ir.meta.substation_code = job.substation_code
        ir.meta.voltage_kv = job.voltage_kv or ir.meta.voltage_kv
        networks = self.services.networks
        enrich(
            ir,
            await self.services.store.library(),
            self.catalogue,
            networks.defaults,
            networks.params.nominal_kv,
        )
        timings["enrich_s"] = round(time.monotonic() - started, 3)
        await progress.finish("ratings", _ratings_detail(ir))
        if self.services.settings.sketch_verify_pass and isinstance(detector, VlmDetector):
            await progress.start("check", "Comparing the reading with the drawing")
            started = time.monotonic()
            before = len(ir.issues)
            await self._check_pass(detector, prepared.gray, ir)
            timings["check_s"] = round(time.monotonic() - started, 3)
            added = len(ir.issues) - before
            await progress.finish("check", f"{added} remarks added" if added else "No further remarks")
        else:
            await progress.finish("check", "Not enabled", "skipped")
        ir.recognition["timings"] = timings
        await self._preview_stages(ir, job, progress)
        number = job.revision + 1
        revision = SketchRevision(
            job_id=job.id, number=number, ir=ir, created_by="system", summary=ir.stats()
        )
        await self.store.add_revision(revision)
        return await self.store.save_job(
            job.model_copy(
                update={
                    "status": JobStatus.NEEDS_REVIEW,
                    "revision": number,
                    "detector": detections.detector,
                    "model": detections.model,
                    "prompt_version": detections.prompt_version,
                    "usage": detections.usage,
                    "timings": timings,
                }
            )
        )

    async def _preview_stages(self, ir: SketchIR, job: SketchJob, progress: Progress) -> None:
        """Build and check the proposed network once, to report it (the review recomputes it per revision)."""
        await progress.start("build", "Turning symbols and connections into nodes, sections and devices")
        try:
            result = await self._interpret(ir, job, job.feeder_code or f"SKETCH-{job.id[:8].upper()}")
        except GridPlanError as exc:
            await progress.finish("build", f"Not possible yet: {exc.message}", "error")
            await progress.finish("validate", "Waits for a network", "skipped")
            return
        s = result.network.summary()
        devices = ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in s["devices"].items()) or "no devices"
        await progress.finish("build", f"{s['nodes']} nodes, {s['sections']} sections; {devices}")
        await progress.start("validate", "Sketch rules and every feeder planning rule")
        sketch_findings, report = await self._validate(result, ir)
        findings = sketch_findings + report.findings
        errors = sum(1 for f in findings if f.severity is Severity.ERROR)
        warnings = sum(1 for f in findings if f.severity is Severity.WARNING)
        await progress.finish(
            "validate",
            f"{errors} to resolve, {warnings} to check before approval"
            if errors or warnings
            else "No problems found",
        )

    async def _check_pass(self, detector: VlmDetector, image: Any, ir: SketchIR) -> None:
        summary = {
            "equipment": [
                {"id": e.id, "type": e.symbol, "name": e.name, "box": e.bbox.model_dump() if e.bbox else None,
                 "attributes": {k: a.value for k, a in e.attributes.items() if a.known}}
                for e in ir.equipment
            ],
            "connections": [
                {"terminal": c.terminal_id, "node": c.node_id, "status": c.status.value} for c in ir.connections
            ],
        }  # fmt: skip
        try:
            remarks = await detector.review(image, summary)
        except DependencyUnavailableError as exc:
            ir.meta.notes.append(f"Check pass skipped: {exc.message}")
            return
        for remark in remarks:
            ir.issues.append(
                IrIssue(
                    id=ir.next_id("I"), kind=IssueKind.REVIEW_NOTE, severity=remark.severity,
                    element_ids=[e for e in remark.element_ids if e in ir.equipment_by_id()],
                    message=f"Second look: {remark.message}",
                )
            )  # fmt: skip

    # ------------------------------------------------------------------ review
    async def _substation(self, code: str) -> Substation:
        h = await self.services.hierarchy.get()
        text = code.strip().upper()
        for s in h.substations:
            if text in (s.code.upper(), s.name.upper(), *(a.upper() for a in s.aliases)):
                return s
        raise NotFoundError(f"Substation {code!r} does not exist")

    async def _resolve_substation(self, ir: SketchIR, job: SketchJob) -> Substation | None:
        code = ir.meta.substation_code or job.substation_code
        if not code:
            return None
        try:
            return await self._substation(code)
        except NotFoundError:
            return None

    def _name(self, ir: SketchIR, job: SketchJob) -> str:
        # no name given in the upload: the date and time of the import (rename the feeder later)
        return ir.meta.feeder_name or job.feeder_name or f"SLD {dt.datetime.now(dt.UTC):%Y-%m-%d %H:%M} UTC"

    async def _interpret(self, ir: SketchIR, job: SketchJob, code: str) -> InterpretResult:
        station = await self._resolve_substation(ir, job)
        return interpret(
            ir, self.catalogue, feeder_code=code, feeder_name=self._name(ir, job), substation=station,
            voltage_kv=ir.meta.voltage_kv,
        )  # fmt: skip

    async def _validate(
        self, result: InterpretResult, ir: SketchIR
    ) -> tuple[list[Finding], ValidationReport]:
        networks = self.services.networks
        book = await self.services.rulebook.active()
        params = networks.params.model_copy(update={"nominal_kv": result.feeder.voltage_kv})
        sketch_findings = validate_sketch(
            ir, self.catalogue, feeder_code=result.feeder.code, rulebook=book, params=params
        )
        report = await networks.validate(result.feeder.code, net=result.network, feeder=result.feeder)
        return sketch_findings, report

    async def view(self, job_id: str, revision: int | None = None) -> SketchView:
        job = await self.store.get_job(job_id)
        live = self._live.get(job.id)
        images = {"original": f"/api/v1/sketches/{job.id}/files/original"}
        if live is not None and live.width:
            images["processed"] = f"/api/v1/sketches/{job.id}/files/processed"
        if job.revision == 0 or job.status.working:  # still reading: progress only (polled often)
            return SketchView(job=job, revision=job.revision, images=images, live=live)
        rev = await self.store.get_revision(job.id, revision)
        images["processed"] = f"/api/v1/sketches/{job.id}/files/processed"
        code = job.feeder_code or f"SKETCH-{job.id[:8].upper()}"
        try:
            result = await self._interpret(rev.ir, job, code)
            sketch_findings, report = await self._validate(result, rev.ir)
        except GridPlanError as exc:
            # The drawing could not become a network: show the IR so it can be corrected, never a 422.
            log.warning("sketch interpretation failed", job=job.id, reason=exc.message)
            finding = Finding(
                rule_id="SKETCH-INTERPRET", severity=Severity.ERROR, title="Network could not be built",
                message=f"The drawing could not be turned into a network: {exc.message}", feeder_code=code,
                suggestion="Correct the connections in the drawing, then check again",
            )  # fmt: skip
            return SketchView(
                job=job, revision=rev.number, ir=rev.ir, findings=[finding], counts={"error": 1, "warning": 0, "info": 0},
                images=images, live=live,
            )  # fmt: skip
        findings = sketch_findings + report.findings
        counts = {s.value: sum(1 for f in findings if f.severity is s) for s in Severity}
        library = await self.services.store.library()
        diagram = sketch_diagram(rev.ir, result, self.catalogue, job.id, library)
        return SketchView(
            job=job,
            revision=rev.number,
            ir=rev.ir,
            findings=findings,
            counts=counts,
            can_approve=counts["error"] == 0 and job.status in (JobStatus.NEEDS_REVIEW, JobStatus.APPROVED),
            needs_warning_acceptance=counts["warning"] > 0,
            preview=feeder_to_geojson(result.network, View.SCHEMATIC, diagram=diagram),
            sld=diagram.dump(),
            summary=result.network.summary(),
            assumptions=result.assumptions,
            bill_of_quantities=result.bill_of_quantities,
            element_map=result.element_map,
            node_map=result.node_map,
            images=images,
            live=live,
        )

    async def correct(
        self, job_id: str, corrections: list[dict[str, Any]], *, actor: str = "user"
    ) -> SketchView:
        job = await self.store.get_job(job_id)
        if job.status not in (JobStatus.NEEDS_REVIEW, JobStatus.APPROVED):
            raise ValidationFailedError(f"Sketch {job_id} is {job.status.value}; it cannot be corrected now")
        if not corrections:
            raise ValidationFailedError("No corrections to apply")
        ops = parse_corrections(corrections)
        current = await self.store.get_revision(job.id)
        nominal_kv = self.services.networks.params.nominal_kv
        ir, changed = apply_corrections(current.ir, ops, self.catalogue, nominal_kv)
        library = await self.services.store.library()
        auto = any(isinstance(op, AutoComplete) for op in ops)
        for eq in ir.equipment:
            if eq.id in changed or any(a.status is AttrStatus.MISSING for a in eq.attributes.values()):
                enrich_equipment(
                    eq, library, self.catalogue, self.services.networks.defaults, ir.meta.voltage_kv,
                    assume=auto, nominal_kv=nominal_kv,
                )  # fmt: skip
        if auto:
            accept_suggestions(ir, None)  # the library items chosen just now
            leave_out_unbuildable(ir, self.catalogue)
        number = job.revision + 1
        await self.store.add_revision(
            SketchRevision(job_id=job.id, number=number, ir=ir, created_by="user", summary=ir.stats())
        )
        await self.store.add_corrections(
            CorrectionRecord(
                job_id=job.id,
                revision=number,
                corrections=[op.model_dump(mode="json") for op in ops],
                actor=actor,
            )
        )
        await self.store.save_job(
            job.model_copy(update={"revision": number, "status": JobStatus.NEEDS_REVIEW})
        )
        return await self.view(job.id)

    async def auto_complete(
        self,
        job_id: str,
        *,
        approve: bool = True,
        length_m: float | None = None,
        load_kva: float | None = None,
        actor: str = "user",
    ) -> AutoCompleteResult:
        """Settle the review with stated assumptions; with ``approve``, create the feeder when nothing blocks."""
        op: dict[str, Any] = {"op": "auto_complete"}
        if length_m is not None:
            op["length_m"] = length_m
        if load_kva is not None:
            op["load_kva"] = load_kva
        view = await self.correct(job_id, [op], actor=actor)
        remaining = [f for f in view.findings if f.severity is Severity.ERROR]
        if not approve or not view.can_approve:
            return AutoCompleteResult(view=view, remaining=remaining)
        approved = await self.approve(job_id, accept_warnings=True, actor=actor)
        return AutoCompleteResult(view=view.model_copy(update={"job": approved.job}), approved=approved)

    async def import_exact(
        self,
        data: bytes,
        media_type: str,
        file_name: str = "sld",
        *,
        substation_code: str | None = None,
        feeder_name: str | None = None,
        voltage_kv: float | None = None,
        actor: str = "user",
        thread_id: str | None = None,
    ) -> ExactImport:
        """Read a drawing the platform made (its PNG or SVG export, a screenshot of the SLD editor) with the gridwright-vision
        service and save it as a new feeder: network and SLD exactly as drawn. Raises ``NotExactDrawingError`` for anything else
        (read it as a sketch then) and ``DependencyUnavailableError`` when the service is not there."""
        from gridwright.domain.enums import DesignStatus, NetworkMode
        from gridwright.domain.network import FeederNetwork
        from gridwright.sketch.vision import read_exact
        from gridwright.sld.document import DiagramFile, SldSource

        max_bytes = self.services.settings.sketch_max_file_mb * 1024 * 1024
        if len(data) > max_bytes:
            raise ValidationFailedError(
                f"Files may be at most {self.services.settings.sketch_max_file_mb} MB"
            )
        hierarchy = self.services.hierarchy
        station: Substation | None = await self._substation(substation_code) if substation_code else None
        if station is None:
            code = await hierarchy.ensure_placeholder(HierarchyLevel.SUBSTATION)
            found = await hierarchy.find(HierarchyLevel.SUBSTATION, code)
            assert isinstance(found, Substation)
            station = found
        kv = voltage_kv or station.voltage_secondary_kv
        existing = {f.code for f in (await hierarchy.get()).feeders}
        prefix = (
            "FDR"
            if station.code == UNASSIGNED
            else ("".join(c for c in station.code.upper() if c.isalnum())[:6] or "FDR")
        )
        code = next_feeder_code(prefix, existing, kv)
        body = await read_exact(
            self.services.settings, data, file_name, media_type, feeder_code=code, default_kv=kv
        )
        report = body.get("report") or {}
        network = FeederNetwork.model_validate(body["network"])
        diagram = DiagramFile.model_validate(body["sld"]).stamp(
            feeder_code=code, revision=0, source=SldSource.VISION
        )
        title = ((body["sld"].get("meta") or {}).get("title") or "").strip()
        name = (feeder_name or "").strip() or (title if title and title.upper() not in ("SLD", code) else "")
        name = name or f"SLD {dt.datetime.now(dt.UTC):%Y-%m-%d %H:%M} UTC"
        kvll = (body["network"].get("source") or {}).get("kvll") or kv
        feeder = Feeder(code=code, name=name.upper()[:120], substation_code=station.code, voltage_kv=float(kvll),
                        mode=NetworkMode.SCHEMATIC, status=DesignStatus.DRAFT)  # fmt: skip
        await self.services.store.save_entity(feeder)
        await self.services.store.save_network(network)
        await self.services.store.save_diagram(diagram)
        mode = str(report.get("mode") or "exact")
        await self.services.store.append_commands(
            CommandRecord(
                id=0, feeder_code=code, thread_id=thread_id, actor=actor,
                summary=f"Imported SLD drawing {file_name} (read exactly by gridwright-vision, {mode})",
                commands=[{"op": "import_sld_drawing", "file": file_name, "reader": mode,
                           "sha256": hashlib.sha256(data).hexdigest()}],
            )
        )  # fmt: skip
        log.info("exact SLD import", feeder=code, mode=mode, devices=len(network.devices))
        issues = [i for i in report.get("issues") or [] if i.get("severity") in ("warning", "error")]
        return ExactImport(feeder_code=code, feeder_name=feeder.name, substation_code=station.code, mode=mode,
                           devices=len(network.devices), symbols=len(diagram.elements), issues=issues[:50])  # fmt: skip

    async def approve(
        self, job_id: str, *, accept_warnings: bool = False, actor: str = "user"
    ) -> ApproveResult:
        job = await self.store.get_job(job_id)
        if job.status not in (JobStatus.NEEDS_REVIEW, JobStatus.APPROVED):
            raise ValidationFailedError(
                f"Sketch {job_id} is {job.status.value}; only a reviewed sketch can be approved"
            )
        rev = await self.store.get_revision(job.id)
        networks, hierarchy = self.services.networks, self.services.hierarchy
        h = await hierarchy.get()
        existing_codes = {f.code for f in h.feeders}
        replaced = bool(job.feeder_code and job.feeder_code in existing_codes)
        station = await self._resolve_substation(rev.ir, job)
        if station is None:
            code = await hierarchy.ensure_placeholder(HierarchyLevel.SUBSTATION)
            found = await hierarchy.find(HierarchyLevel.SUBSTATION, code)
            assert isinstance(found, Substation)
            station = found
        if replaced:
            assert job.feeder_code is not None
            code = job.feeder_code
        else:
            prefix = (
                "FDR"
                if station.code == UNASSIGNED
                else ("".join(c for c in station.code.upper() if c.isalnum())[:6] or "FDR")
            )
            kv = rev.ir.meta.voltage_kv or station.voltage_secondary_kv
            code = next_feeder_code(prefix, existing_codes, kv)
        result = interpret(
            rev.ir, self.catalogue, feeder_code=code, feeder_name=self._name(rev.ir, job), substation=station,
            voltage_kv=rev.ir.meta.voltage_kv,
        )  # fmt: skip
        sketch_findings, report = await self._validate(result, rev.ir)
        findings = sketch_findings + report.findings
        errors = [f for f in findings if f.severity is Severity.ERROR]
        warnings = [f for f in findings if f.severity is Severity.WARNING]
        if errors:
            raise ValidationFailedError(
                f"{len(errors)} error(s) must be resolved before approval",
                details={"errors": [f.model_dump(mode="json") for f in errors[:20]]},
            )
        if warnings and not accept_warnings:
            raise ValidationFailedError(
                f"{len(warnings)} warning(s): review them and approve with accept_warnings",
                details={"warnings": [f.model_dump(mode="json") for f in warnings[:20]]},
            )
        network = result.network
        # The feeder's SLD is a clean diagram; the drawing (and the SLD over it) stays in the review.
        diagram = auto_layout(network, await self.services.store.library())
        feeder = result.feeder
        if replaced:
            previous = await networks.feeder(code)
            feeder = feeder.model_copy(update={"status": previous.status, "name": previous.name})
        await self.services.store.save_entity(feeder)
        await self.services.store.save_network(network)
        previous_diagram = await self.services.store.get_diagram(code) if replaced else None
        if previous_diagram is not None:
            diagram.stamp(revision=previous_diagram.revision + 1)
        await self.services.store.save_diagram(diagram)
        await self.services.store.append_commands(
            CommandRecord(
                id=0,
                feeder_code=code,
                thread_id=job.thread_id,
                actor=actor,
                summary=f"{'Re-approved' if replaced else 'Imported'} hand-drawn SLD {job.file_name} "
                f"(sketch {job.id[:8]}, revision {rev.number})",
                commands=[
                    {"op": "import_sketch", "job": job.id, "revision": rev.number, "file": job.file_name}
                ],
            )
        )
        final = await networks.validate(
            code, net=network, feeder=feeder, trigger="sketch", actor=actor, thread_id=job.thread_id
        )
        policy = {
            "accept_warnings": accept_warnings,
            "warnings": len(warnings),
            "errors": 0,
            "revision": rev.number,
            "approved_by": actor,
            "rulebook_version": final.rulebook_version,
            "warning_rules": sorted({f.rule_id for f in warnings}),
        }
        job = await self.store.save_job(
            job.model_copy(
                update={"status": JobStatus.APPROVED, "feeder_code": code, "review_policy": policy}
            )
        )
        return ApproveResult(
            job=job, feeder=feeder, summary=network.summary(), validation=final.summary(), replaced=replaced
        )

    async def reject(self, job_id: str, *, actor: str = "user") -> SketchJob:
        job = await self.store.get_job(job_id)
        if job.status is JobStatus.APPROVED:
            raise ValidationFailedError("An approved sketch cannot be rejected; delete its feeder instead")
        return await self.store.save_job(
            job.model_copy(update={"status": JobStatus.REJECTED, "review_policy": {"rejected_by": actor}})
        )

    async def reprocess(self, job_id: str, *, on_progress: ProgressSink | None = None) -> SketchJob:
        """Read the drawing again (e.g. after a model upgrade), then re-apply the stored corrections."""
        job = await self.store.get_job(job_id)
        if job.status is JobStatus.APPROVED:
            raise ValidationFailedError("An approved sketch cannot be re-read; upload it again")
        job = await self.store.save_job(job.model_copy(update={"status": JobStatus.UPLOADED}))
        job = await self.process(job.id, on_progress=on_progress)
        replayed = skipped = 0
        for record in await self.store.corrections(job.id):
            try:
                await self.correct(job.id, record.corrections, actor=f"replay:{record.actor}")
                replayed += 1
            except GridPlanError:
                skipped += 1
        if replayed or skipped:
            log.info("sketch corrections replayed", job=job.id, replayed=replayed, skipped=skipped)
        return await self.store.get_job(job.id)

    async def cim_xml(self, job_id: str) -> str:
        """CIM RDF/XML of the proposed network of the latest revision."""
        job = await self.store.get_job(job_id)
        rev = await self.store.get_revision(job.id)
        result = await self._interpret(rev.ir, job, job.feeder_code or f"SKETCH-{job.id[:8].upper()}")
        model = feeder_to_cim(result.network, await self.services.store.library(), result.feeder)
        station = await self._resolve_substation(rev.ir, job)
        named = (
            (station.code, station.name)
            if station
            else (result.feeder.substation_code, result.feeder.substation_code)
        )
        xml, _ = feeder_to_rdf(model, substation=named)
        return xml
