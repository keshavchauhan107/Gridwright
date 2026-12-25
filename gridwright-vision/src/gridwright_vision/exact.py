"""Exact readers: drawings whose geometry is known exactly (a vector file; a clean render of the catalogue).

``read_vector`` reads an SVG stroke by stroke. The outputs are those of ``pipeline.convert``: the FeederNetwork,
the SLD document 2.0 and a report.
"""

from __future__ import annotations

import hashlib
import time
from typing import Any

from gridwright_vision import __version__
from gridwright_vision.checks import check
from gridwright_vision.scene import Scene, network_of, to_document
from gridwright_vision.sld import validate_sld
from gridwright_vision.validate import validate

Outputs = tuple[dict[str, Any], dict[str, Any], dict[str, Any]]


def finish(scene: Scene, data: bytes, *, code: str, default_kv: float, mode: str, timings: dict[str, float],
           extra: dict[str, Any] | None = None) -> Outputs:  # fmt: skip
    """(network, SLD document, report) of a scene."""
    t0 = time.monotonic()
    doc = to_document(scene, code=code)
    network, notes, diagram = network_of(doc, code=code, default_kv=default_kv)
    diagram.issues = [*scene.issues, *diagram.issues]
    diagram.issues += check(diagram)
    timings["build"] = time.monotonic() - t0
    t0 = time.monotonic()
    schema_errors = validate(network)
    sld_errors = validate_sld(doc, network)
    timings["validate"] = time.monotonic() - t0
    confs = [s.confidence for s in scene.symbols]
    report: dict[str, Any] = {
        "gridwright_vision": __version__,
        "input_sha256": hashlib.sha256(data).hexdigest(),
        "mode": mode,
        "models": [],
        "title": scene.title,
        "summary": {
            "components": len(diagram.components),
            "drawing_only": len(diagram.extras),
            "nodes": len(network["nodes"]),
            "sections": len(network["sections"]),
            "devices": len(network["devices"]),
            "mean_confidence": round(sum(confs) / len(confs), 3) if confs else None,
            "low_confidence": [],
            "errors": sum(1 for i in diagram.issues if i.severity == "error"),
            "warnings": sum(1 for i in diagram.issues if i.severity == "warning"),
        },
        "issues": [i.__dict__ for i in diagram.issues],
        "assumptions": notes,
        "schema_errors": schema_errors,
        "sld_errors": sld_errors,
        "timings_s": {k: round(v, 2) for k, v in timings.items()},
    }
    report.update(extra or {})
    return network, doc, report


def read_vector(data: bytes, *, code: str = "SLD", default_kv: float = 11.0) -> Outputs:
    from gridwright_vision.vector import read_scene, summary

    t: dict[str, float] = {}
    t0 = time.monotonic()
    scene = read_scene(data)
    t["read"] = time.monotonic() - t0
    return finish(scene, data, code=code, default_kv=default_kv, mode="vector", timings=t, extra={"scene": summary(scene)})


def read_render(data: bytes, *, code: str = "SLD", default_kv: float = 11.0, kinds: list[str] | None = None,
                ocr: str = "auto", scale: float | None = None, force: bool = False) -> tuple[Outputs | None, dict[str, Any]]:  # fmt: skip
    """A clean raster render of the catalogue (an exported PNG, a screenshot of the editor). Returns
    (outputs, facts); outputs is None when the image is not such a render (use the sketch pipeline then)."""
    from gridwright_vision.cad import read_cad
    from gridwright_vision.image import load
    from gridwright_vision.local.ocr import make_ocr

    t: dict[str, float] = {}
    t0 = time.monotonic()
    image = load(data)
    scene, facts = read_cad(image, kinds=kinds, ocr=make_ocr(ocr), scale=scale, force=force)
    t["read"] = time.monotonic() - t0
    if not facts.get("usable"):
        return None, facts
    return finish(scene, data, code=code, default_kv=default_kv, mode="render", timings=t, extra={"render": facts}), facts


PNG_DIAGRAM_KEYWORD = b"gridplan.sld"  # the SLD editor's PNG export keeps its DiagramFile here (png-embed.ts)


def embedded_diagram(data: bytes) -> dict[str, Any] | None:
    """The SLD document a PNG exported by the SLD editor carries (an ``iTXt`` chunk), or None."""
    import json
    import struct
    import zlib

    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return None
    at = 8
    while at + 12 <= len(data):
        (length,) = struct.unpack(">I", data[at : at + 4])
        kind = data[at + 4 : at + 8]
        body = data[at + 8 : at + 8 + length]
        if kind == b"iTXt" and body.split(b"\0", 1)[0] == PNG_DIAGRAM_KEYWORD:
            rest = body[len(PNG_DIAGRAM_KEYWORD) + 1 :]
            compressed = rest[0] == 1
            rest = rest[2:]
            rest = rest.split(b"\0", 2)[2]  # language tag, translated keyword
            text = zlib.decompress(rest) if compressed else rest
            doc = json.loads(text.decode("utf-8"))
            return doc if isinstance(doc, dict) and "elements" in doc else None
        if kind == b"IEND":
            break
        at += 12 + length
    return None


def read_embedded(data: bytes, *, code: str = "SLD", default_kv: float = 11.0) -> Outputs | None:
    """A PNG exported by the SLD editor carries its diagram: read that, not the pixels. The document is taken as
    drawn (ids, names, parameters, states, places, wires); the network is derived from it like for any drawing,
    so it says exactly what the picture says."""
    import copy

    t0 = time.monotonic()
    doc = embedded_diagram(data)
    if doc is None:
        return None
    doc = copy.deepcopy(doc)
    meta = doc.setdefault("meta", {})
    gp = meta.setdefault("gridplan", {})
    gp.update({"format": "gridplan.sld", "format_version": gp.get("format_version") or "2.0.0", "feeder_code": code,
               "revision": 0, "source": "vision"})  # fmt: skip
    doc.setdefault("version", "1")
    for key in ("buses", "junctions", "wires"):
        doc.setdefault(key, [])
    doc.setdefault("layout", {})
    for e in doc["elements"]:  # the equipment chosen in the platform is not on the drawing
        e.pop("equipment", None)
    timings = {"read": time.monotonic() - t0}
    t0 = time.monotonic()
    network, notes, diagram = network_of(doc, code=code, default_kv=default_kv)
    diagram.issues += check(diagram)
    timings["build"] = time.monotonic() - t0
    report: dict[str, Any] = {
        "gridwright_vision": __version__,
        "input_sha256": hashlib.sha256(data).hexdigest(),
        "mode": "embedded",
        "models": [],
        "title": meta.get("title"),
        "summary": {
            "components": len(diagram.components),
            "drawing_only": len(diagram.extras),
            "nodes": len(network["nodes"]),
            "sections": len(network["sections"]),
            "devices": len(network["devices"]),
            "mean_confidence": 1.0,
            "low_confidence": [],
            "errors": sum(1 for i in diagram.issues if i.severity == "error"),
            "warnings": sum(1 for i in diagram.issues if i.severity == "warning"),
        },
        "issues": [i.__dict__ for i in diagram.issues],
        "assumptions": notes,
        "schema_errors": validate(network),
        "sld_errors": validate_sld(doc, network),
        "timings_s": {k: round(v, 2) for k, v in timings.items()},
    }
    return network, doc, report
