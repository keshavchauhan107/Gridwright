"""Batch conversion of SLD images into .nahb files, without the review step or a database.

Each drawing goes through the same pipeline as an upload (preprocess -> vision reading -> traced wires
-> IR -> library matching -> interpretation) and is written as ``<name>.nahb`` (network plus its SLD, laid
out as drawn) beside ``<name>.ir.json``.
The feeder hangs under the "Unassigned" placeholders, and the IR's open issues travel in the file's
provenance: these are unreviewed proposals for building a labelled set, not approved networks.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from gridwright.core.logging import get_logger
from gridwright.domain.equipment import EquipmentLibrary
from gridwright.domain.hierarchy import UNASSIGNED, Circle, Division, Hierarchy, SubDivision, Substation
from gridwright.formats.nahb.codec import write_nahb
from gridwright.formats.nahb.models import Manifest, NahbDocument
from gridwright.sketch.catalogue import Catalogue
from gridwright.sketch.detect import SymbolDetector
from gridwright.sketch.diagram import sketch_diagram
from gridwright.sketch.equipment import enrich
from gridwright.sketch.interpret import interpret
from gridwright.sketch.ir import SketchSource
from gridwright.sketch.preprocess import validate_upload
from gridwright.sketch.service import prepare_drawing, recognise

log = get_logger(__name__)

IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".pdf")
_STATION = Substation(code=UNASSIGNED, name="Unassigned substation", sub_division_code=UNASSIGNED)
_PLACEHOLDERS = Hierarchy(
    circles=[Circle(code=UNASSIGNED, name="Unassigned circle")],
    divisions=[Division(code=UNASSIGNED, name="Unassigned division", circle_code=UNASSIGNED)],
    sub_divisions=[SubDivision(code=UNASSIGNED, name="Unassigned sub-division", division_code=UNASSIGNED)],
    substations=[_STATION],
)


@dataclass
class Converted:
    file: str
    nahb: str | None = None
    stats: dict[str, Any] = field(default_factory=dict)
    issues: int = 0
    error: str | None = None


def _write(target: Path, ir_json: str, document: NahbDocument) -> Manifest:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.with_suffix(".ir.json").write_text(ir_json, encoding="utf-8")
    return write_nahb(document, target)


def feeder_code_for(path: Path) -> str:
    return ("SLD-" + re.sub(r"[^A-Z0-9]+", "-", path.stem.upper()).strip("-"))[:64]


async def convert_drawing(
    path: Path,
    detector: SymbolDetector,
    catalogue: Catalogue,
    library: EquipmentLibrary,
    out_dir: Path,
    *,
    provenance: dict[str, Any] | None = None,
) -> Converted:
    data = await asyncio.to_thread(path.read_bytes)
    media_type = validate_upload("", data)
    started = time.monotonic()
    prepared = await prepare_drawing(data, media_type)
    width, height = prepared.size
    source = SketchSource(
        file_name=path.name, media_type=media_type, sha256=hashlib.sha256(data).hexdigest(),
        width=width, height=height, preprocessing=prepared.steps,
    )  # fmt: skip
    ir, detections, timings = await recognise(prepared, detector, catalogue, source=source)
    enrich(ir, library, catalogue)
    ir.recognition["timings"] = timings

    code = feeder_code_for(path)
    result = interpret(
        ir, catalogue, feeder_code=code, feeder_name=ir.meta.feeder_name or path.stem[:200],
        substation=_STATION, voltage_kv=ir.meta.voltage_kv,
    )  # fmt: skip
    network = result.network
    issues = ir.open_issues()
    document = NahbDocument(
        title=f"SLD import: {path.name} (unreviewed)",
        hierarchy=_PLACEHOLDERS.model_copy(update={"feeders": [result.feeder]}),
        networks=[network],
        diagrams=[sketch_diagram(ir, result, catalogue, None, library)],
        equipment=library,
        provenance={
            "source": "sld-batch-import",
            "drawing": source.model_dump(mode="json"),
            **(provenance or {}),
            "model": detections.model,
            "usage": detections.usage,
            "ir": ir.stats(),
            "assumptions": result.assumptions,
            "open_issues": [i.model_dump(mode="json") for i in issues],
            "seconds": round(time.monotonic() - started, 1),
        },
    )
    target = out_dir / f"{path.stem}.nahb"
    manifest = await asyncio.to_thread(_write, target, ir.model_dump_json(indent=1), document)
    log.info("sld_converted", file=path.name, nahb=target.name, **manifest.stats)
    return Converted(file=path.name, nahb=target.name, stats=manifest.stats, issues=len(issues))
