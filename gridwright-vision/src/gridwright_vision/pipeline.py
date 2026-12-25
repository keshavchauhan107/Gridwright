"""End to end: image -> network.schema.json + report.

hybrid (default): preprocess -> ink marks -> ensemble mark reading (vision models and/or the local
detector + OCR reader) -> wire tracing + fusion -> critic rounds -> rule checks -> build -> validate. direct: the model's netlist alone. Hybrid falls back to direct when the ink yields no marks.
"""

from __future__ import annotations

import hashlib
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from gridwright_vision import __version__
from gridwright_vision.build import build_network
from gridwright_vision.checks import check
from gridwright_vision.config import Settings
from gridwright_vision.diagram import Diagram
from gridwright_vision.direct import read_direct
from gridwright_vision.image import Prepared, load, prepare
from gridwright_vision.ink import InkLayers, analyse, draw_marks
from gridwright_vision.recognise import read_marks
from gridwright_vision.render import render_diagram
from gridwright_vision.sld import SCALE, build_sld, drawn_pins, overlay_error, validate_sld
from gridwright_vision.topology import assemble
from gridwright_vision.validate import validate
from gridwright_vision.verify import critique
from gridwright_vision.vlm.client import VisionClient, make_client
from gridwright_vision.vlm.prompts import PROMPT_VERSION

log = logging.getLogger(__name__)


def local_info(client: VisionClient) -> dict[str, Any] | None:
    """OCR backend and detector of the local reader, when the ensemble uses it."""
    local = getattr(client, "local", None)
    if local is None:
        return None
    det = local.detector
    return {"ocr": local.ocr.name, "detector": str(det.weights) if det else "shape rules"}


@dataclass
class Result:
    network: dict[str, Any]
    report: dict[str, Any]
    diagram: Diagram
    prepared: Prepared
    layers: InkLayers | None = None
    images: dict[str, np.ndarray] = field(default_factory=dict)
    sld: dict[str, Any] = field(default_factory=dict)  # SLD document 2.0 (DiagramFile), over the prepared image

    @property
    def ok(self) -> bool:
        return not self.report["schema_errors"]


def convert(
    source: str | Path | bytes,
    *,
    settings: Settings | None = None,
    client: VisionClient | None = None,
    feeder_code: str = "SLD",
    mode: str = "hybrid",
    default_kv: float = 11.0,
    page: int = 0,
    underlay_href: str | None = None,
) -> Result:
    """Read one drawing. ``underlay_href``: where the prepared image (``images['underlay']``) will be saved,
    relative to the SLD document; it is drawn beneath the diagram."""
    s = settings or Settings.from_env()
    client = client or make_client(s)
    data = source if isinstance(source, bytes) else Path(source).read_bytes()
    t: dict[str, float] = {}
    t0 = time.monotonic()
    prep = prepare(load(data, page=page))
    t["preprocess"] = time.monotonic() - t0
    layers: InkLayers | None = None
    patches: list[dict[str, Any]] = []
    images: dict[str, np.ndarray] = {}
    if mode == "hybrid":
        t0 = time.monotonic()
        layers = analyse(prep)
        t["ink"] = time.monotonic() - t0
        if not any(m.kind == "symbol" for m in layers.marks):
            log.warning("no symbol marks found; falling back to vision-only mode")
            mode = "direct"
    if mode == "hybrid":
        assert layers is not None
        t0 = time.monotonic()
        reading = read_marks(prep, layers, client, s)
        t["recognise"] = time.monotonic() - t0
        t0 = time.monotonic()
        diagram, _ = assemble(prep, layers, reading)
        t["topology"] = time.monotonic() - t0
        for rnd in range(1, s.verify_rounds + 1):
            t0 = time.monotonic()
            applied, critic_issues = critique(prep, layers, diagram, reading, client, s, rnd)
            patches += applied
            t[f"critic{rnd}"] = time.monotonic() - t0
            if not applied:
                diagram.issues += critic_issues
                break
            diagram, _ = assemble(prep, layers, reading)
            diagram.issues += critic_issues
        diagram.mode = "hybrid"
        images["marks"] = draw_marks(prep.color, layers.marks)
        failures = reading.failures
        calls = reading.calls
    else:
        t0 = time.monotonic()
        diagram = read_direct(prep, client, s)
        t["recognise"] = time.monotonic() - t0
        failures, calls = [], 1
    diagram.issues += check(diagram)  # engineering rule checks, for the reviewer
    points: dict[str, Any] = {}
    network, notes = build_network(diagram, feeder_code=feeder_code, default_kv=default_kv, points=points)
    images["reconstruction"] = render_diagram(diagram)
    errors = validate(network)
    w, h = prep.size
    underlay = (
        {"kind": "image", "href": underlay_href, "width": w, "height": h, "at": [0.0, 0.0], "scale": SCALE,
         "opacity": 0.35, "ref": "gridwright_vision:prepared"}
        if underlay_href else None
    )  # fmt: skip
    sld = build_sld(network, diagram, points, underlay=underlay)
    sld_errors = validate_sld(sld, network)
    images["underlay"] = prep.color
    confs = [c.confidence for c in diagram.components]
    report = {
        "gridwright_vision": __version__,
        "prompt_version": PROMPT_VERSION,
        "input_sha256": hashlib.sha256(data).hexdigest(),
        "mode": diagram.mode,
        "models": s.models,
        "local_reader": local_info(client),
        "votes": s.votes,
        "verify_rounds": s.verify_rounds,
        "preprocess": prep.steps,
        "image_size": list(prep.size),
        "marks": len(layers.marks) if layers else 0,
        "title": diagram.title,
        "voltages_kv": diagram.voltages_kv,
        "summary": {
            "components": len(diagram.components),
            "drawing_only": len(diagram.extras),
            "nodes": len(network["nodes"]),
            "sections": len(network["sections"]),
            "devices": len(network["devices"]),
            "mean_confidence": round(float(np.mean(confs)), 3) if confs else None,
            "low_confidence": sorted(c.id for c in diagram.components if c.confidence < 0.67),
            "errors": sum(1 for i in diagram.issues if i.severity == "error"),
            "warnings": sum(1 for i in diagram.issues if i.severity == "warning"),
        },
        "issues": [i.__dict__ for i in diagram.issues],
        "assumptions": notes,
        "critic_patches": patches,
        "schema_errors": errors,
        "sld_errors": sld_errors,
        "sld_overlay": overlay_error(sld, drawn_pins(network, diagram)),
        "vision_calls": calls,
        "vision_failures": failures,
        "usage": list(getattr(client, "usage", [])),
        "timings_s": {k: round(v, 2) for k, v in t.items()},
        "diagram": diagram.to_dict(),
    }
    return Result(network=network, report=report, diagram=diagram, prepared=prep, layers=layers, images=images, sld=sld)
