"""Hand-drawn SLD import: text, geometry, preprocessing, fusion, matching, rules, corrections, service."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
from pydantic import ValidationError as PydanticValidationError

from gridwright.cim.export_rdf import check_export, feeder_to_rdf
from gridwright.cim.mapping import feeder_to_cim
from gridwright.core.errors import ValidationFailedError
from gridwright.design.builder import BuildResult
from gridwright.llm.gateway import LLMResponse, ScriptedLLM
from gridwright.services.container import Services
from gridwright.sketch.catalogue import builtin_catalogue
from gridwright.sketch.corrections import apply_corrections, parse_corrections
from gridwright.sketch.detect import (
    DetectedLink,
    DetectedSymbol,
    DetectedText,
    DetectionResult,
    StaticDetector,
    VlmDetector,
    parse_vlm_result,
    refine_bbox,
)
from gridwright.sketch.equipment import enrich
from gridwright.sketch.fuse import fuse, wire_masks
from gridwright.sketch.geometry import build_wire_graph, stroke_width
from gridwright.sketch.interpret import interpret
from gridwright.sketch.ir import AttrStatus, BBox, ConnStatus, IssueKind, SketchIR
from gridwright.sketch.preprocess import decode_pages, preprocess, validate_upload
from gridwright.sketch.service import SketchService
from gridwright.sketch.store import FileSketchStore, JobStatus
from gridwright.sketch.text import parse_ratings
from gridwright.sketch.validate import validate_sketch
from tests.fixtures.sketches import feeder_sketch

CATALOGUE = builtin_catalogue()


# ------------------------------------------------------------------------------------------ text
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("DT-3 25 KVA 11/0.433 kV", {"name": "DT-3", "kva": 25.0, "kv": 11.0, "kv_secondary": 0.433}),
        ("300 sq mm XLPE 450 m", {"size_sqmm": 300.0, "length_m": 450.0, "material": "XLPE"}),
        ("VCB 630A", {"rated_a": 630.0}),
        ("NOP", {"normal_open": True}),
        ("1.2 km DOG", {"length_m": 1200.0, "material": "DOG"}),
        ("CAP 600 kVAr", {"kvar": 600.0}),
        ("2.5 MVA", {"kva": 2500.0}),
        ("1P 25kVA", {"kva": 25.0, "phases": 1}),
    ],
)
def test_parse_ratings(text: str, expected: dict[str, Any]) -> None:
    assert parse_ratings(text) == expected


def test_kw_is_read_as_kva_with_a_flag() -> None:
    assert parse_ratings("HT consumer 500 kW") == {"kva": 500.0, "kva_from_kw": True}
    assert parse_ratings(None) == {}


# ------------------------------------------------------------------------------------------ geometry
def _canvas() -> np.ndarray:
    return np.zeros((600, 900), np.uint8)


class TestGeometry:
    def test_t_junction_joins_and_plain_crossing_does_not(self) -> None:
        img = _canvas()
        cv2.line(img, (50, 100), (400, 100), 255, 3)
        cv2.line(img, (200, 100), (200, 250), 255, 3)  # T
        cv2.line(img, (500, 50), (500, 250), 255, 3)
        cv2.line(img, (420, 150), (600, 150), 255, 3)  # crossing, no dot
        g = build_wire_graph(img, [])
        sizes = sorted(len(n.ends) for n in g.nets)
        assert sizes == [2, 2, 3]  # the T is one net with three ends; the crossing is two nets
        assert [c.kind for c in g.crossings] == ["crossing"]

    def test_dot_makes_a_junction(self) -> None:
        img = _canvas()
        cv2.line(img, (500, 50), (500, 250), 255, 3)
        cv2.line(img, (420, 150), (600, 150), 255, 3)
        cv2.circle(img, (500, 150), 8, 255, -1)
        g = build_wire_graph(img, [])
        assert len(g.nets) == 1 and not g.crossings

    def test_near_miss_is_found_not_joined(self) -> None:
        img = _canvas()
        cv2.line(img, (100, 400), (400, 400), 255, 3)
        cv2.line(img, (250, 500), (250, 407), 255, 3)
        g = build_wire_graph(img, [])
        assert len(g.nets) == 2
        vertical = next(n for n in g.nets if any(abs(e[1] - 498) < 3 for e in n.ends))
        top = min(vertical.ends, key=lambda e: e[1])
        near = g.nearest_net(top, 12, exclude=vertical.id)
        assert near is not None and near[1] < 12

    def test_masks_cut_wires_at_symbols(self) -> None:
        img = _canvas()
        cv2.line(img, (50, 300), (850, 300), 255, 3)
        g = build_wire_graph(img, [BBox(x0=400, y0=280, x1=450, y1=320)])
        assert len(g.nets) == 2

    def test_stroke_width(self) -> None:
        img = _canvas()
        cv2.line(img, (50, 300), (850, 300), 255, 5)
        assert 4 <= stroke_width(img) <= 7


# ------------------------------------------------------------------------------------------ input
def _minimal_pdf() -> bytes:
    """A one-page PDF with a drawn line (written by hand: offsets computed)."""
    stream = b"4 w 72 300 m 500 300 l S 300 300 m 300 100 l S"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 420] /Contents 4 0 R >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for i, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


class TestInput:
    def test_types_are_checked_against_the_content(self) -> None:
        sketch = feeder_sketch()
        assert validate_upload("image/png", sketch.png) == "image/png"
        assert validate_upload("application/octet-stream", sketch.png) == "image/png"
        with pytest.raises(ValidationFailedError):
            validate_upload("image/jpeg", sketch.png)
        with pytest.raises(ValidationFailedError):
            validate_upload("image/svg+xml", b"<svg/>")
        with pytest.raises(ValidationFailedError):
            validate_upload("image/png", sketch.png, max_bytes=100)

    def test_pdf_pages_are_rasterised(self) -> None:
        pdf = _minimal_pdf()
        assert validate_upload("application/pdf", pdf) == "application/pdf"
        pages = decode_pages(pdf, "application/pdf")
        assert len(pages) == 1 and pages[0].ndim == 3
        prepared = preprocess(pages[0])
        assert prepared.ink.any()

    def test_rotation_is_corrected(self) -> None:
        img = np.full((900, 1300), 255, np.uint8)
        for y in (200, 400, 600):
            cv2.line(img, (100, y), (1200, y), 0, 4)
        cv2.line(img, (650, 150), (650, 750), 0, 4)
        matrix = cv2.getRotationMatrix2D((650, 450), 4.0, 1.0)
        rotated = cv2.warpAffine(img, matrix, (1300, 900), borderValue=255)
        prepared = preprocess(cv2.cvtColor(rotated, cv2.COLOR_GRAY2BGR))
        assert abs(prepared.rotation_deg + 4.0) < 1.0 or abs(prepared.rotation_deg - 4.0) < 1.0
        assert any("deskewed" in s for s in prepared.steps)


# ------------------------------------------------------------------------------------------ recognition
def _ir(**kwargs: Any) -> SketchIR:
    sketch = feeder_sketch(**kwargs)
    prepared = preprocess(cv2.cvtColor(sketch.image, cv2.COLOR_GRAY2BGR))
    det = sketch.detections.model_copy(deep=True)
    for s in det.symbols:
        s.bbox = refine_bbox(prepared.ink, s.bbox, prepared.stroke_px)
    wires = build_wire_graph(prepared.ink, wire_masks(det, CATALOGUE), prepared.stroke_px)
    return fuse(det, wires, CATALOGUE, stroke_px=prepared.stroke_px)


def _node_of(ir: SketchIR, terminal: str) -> str | None:
    c = ir.terminal_nodes().get(terminal)
    return c.node_id if c else None


class TestFusion:
    def test_topology_of_the_reference_sketch(self) -> None:
        ir = _ir()
        assert len(ir.equipment) == 9
        # source - breaker - bus; bus - cable, bus - switch; cable - fuse - DT - load
        assert _node_of(ir, "E1.T1") == _node_of(ir, "E2.T1")
        bus = _node_of(ir, "E3.T1")
        assert bus == _node_of(ir, "E2.T2") == _node_of(ir, "E4.T1") == _node_of(ir, "E8.T1")
        assert _node_of(ir, "E4.T2") == _node_of(ir, "E5.T1")
        assert _node_of(ir, "E5.T2") == _node_of(ir, "E6.T1")
        assert _node_of(ir, "E6.T2") == _node_of(ir, "E7.T1")
        assert all(c.status is ConnStatus.CONFIRMED for c in ir.connections)
        # the capacitor's wire crosses the switch branch without a dot: not connected
        assert _node_of(ir, "E9.T1") != _node_of(ir, "E8.T2")
        crossing = next(i for i in ir.issues if i.kind is IssueKind.CROSSING)
        assert crossing.resolved and crossing.severity == "info"

    def test_ratings_are_read_from_the_labels(self) -> None:
        eq = _ir().equipment_by_id()
        assert eq["E6"].attr("kva") == 250 and eq["E6"].name == "DT-1"
        assert eq["E4"].attr("length_m") == 450 and eq["E4"].attr("size_sqmm") == 300
        assert eq["E8"].attr("normal_open") is True

    def test_a_dot_joins_the_capacitor(self) -> None:
        ir = _ir(dot_at_crossing=True)
        assert _node_of(ir, "E9.T1") == _node_of(ir, "E8.T2")

    def test_a_near_miss_is_proposed_not_confirmed(self) -> None:
        ir = _ir(gap_before_fuse=16)
        conn = ir.terminal_nodes()["E5.T1"]
        assert conn.status is ConnStatus.PROPOSED and conn.confidence < 0.95

    def test_model_links_without_geometry_are_only_proposals(self) -> None:
        det = feeder_sketch().detections
        ir = fuse(det, None, CATALOGUE)
        assert ir.connections and all(
            c.status is ConnStatus.PROPOSED and c.source == "vlm" for c in ir.connections
        )
        assert all(c.confidence <= 0.7 for c in ir.connections)
        findings = validate_sketch(ir, CATALOGUE)
        assert any(f.rule_id == "SKETCH-002" for f in findings)

    def test_model_and_geometry_disagreeing_is_an_issue(self) -> None:
        sketch = feeder_sketch()
        det = sketch.detections.model_copy(deep=True)
        det.links.append(DetectedLink(a="S9", b="S7", confidence=0.9))  # capacitor-load: not drawn
        prepared = preprocess(cv2.cvtColor(sketch.image, cv2.COLOR_GRAY2BGR))
        wires = build_wire_graph(prepared.ink, wire_masks(det, CATALOGUE), prepared.stroke_px)
        ir = fuse(det, wires, CATALOGUE, stroke_px=prepared.stroke_px)
        assert any(i.kind is IssueKind.MODEL_DISAGREES for i in ir.issues)

    def test_unknown_symbols_must_be_classified(self) -> None:
        det = DetectionResult(
            symbols=[DetectedSymbol(id="S1", symbol="unknown", bbox=BBox(x0=0, y0=0, x1=20, y1=20))]
        )
        ir = fuse(det, None, CATALOGUE)
        assert {f.rule_id for f in validate_sketch(ir, CATALOGUE)} >= {"SKETCH-004", "SKETCH-006"}


class TestVlm:
    def test_grid_boxes_become_pixels_and_bad_items_are_dropped(self) -> None:
        data = {
            "symbols": [
                {"id": "S1", "symbol": "breaker", "box": [100, 200, 150, 260], "confidence": 0.8, "label": "CB1", "text": None},
                {"id": "S2", "symbol": "teapot", "box": [0, 0, 10, 10], "confidence": 2, "label": None, "text": None},
                {"id": "S3", "symbol": "fuse", "box": [1, 2], "confidence": 0.5},
            ],
            "links": [{"a": "S1", "b": "S2", "confidence": 0.7}, {"a": "S1", "b": "S9", "confidence": 1}],
            "texts": [{"text": "FEEDER 7", "box": None, "confidence": 0.9}],
            "feeder_name": "FEEDER 7",
            "voltage_kv": 11,
            "notes": ["smudge near DT"],
        }  # fmt: skip
        r = parse_vlm_result(data, CATALOGUE, 2000, 1000)
        assert [s.id for s in r.symbols] == ["S1", "S2"]
        assert r.symbols[0].bbox == BBox(x0=200, y0=200, x1=300, y1=260)
        assert r.symbols[1].symbol == "unknown" and r.symbols[1].confidence == 1.0
        assert len(r.links) == 1 and r.feeder_name == "FEEDER 7" and r.voltage_kv == 11

    async def test_detector_sends_the_image_and_a_schema(self) -> None:
        payload = {"symbols": [{"id": "S1", "symbol": "source", "box": [10, 10, 60, 60], "confidence": 0.9,
                                "label": "GRID", "text": "11 kV"}], "links": [], "texts": [],
                   "feeder_name": None, "voltage_kv": None, "notes": []}  # fmt: skip
        llm = ScriptedLLM(
            [LLMResponse(content="```json\n" + json.dumps(payload) + "\n```", model="vision-x")]
        )
        result = await VlmDetector(llm).detect(np.full((500, 800), 255, np.uint8), CATALOGUE)
        assert result.symbols[0].symbol == "source" and result.model == "vision-x"
        user = llm.calls[0][-1]["content"]
        assert user[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")

    async def test_tiles_are_merged(self) -> None:
        def answer(messages: Any, tools: Any) -> LLMResponse:
            return LLMResponse(content=json.dumps({"symbols": [{"id": "S1", "symbol": "fuse", "box": [400, 400, 600, 600],
                "confidence": 0.7, "label": None, "text": None}], "links": [], "texts": [], "feeder_name": None,
                "voltage_kv": None, "notes": []}))  # fmt: skip

        llm = ScriptedLLM([answer] * 9)
        result = await VlmDetector(llm, tile_px=800).detect(np.full((1200, 1200), 255, np.uint8), CATALOGUE)
        assert len(llm.calls) == 4 and [s.id for s in result.symbols] == ["t1.S1", "t2.S1", "t3.S1", "t4.S1"]
        # each tile's box is placed at that tile's offset
        assert len({(round(s.bbox.x0), round(s.bbox.y0)) for s in result.symbols}) == 4

    def test_duplicates_from_overlapping_tiles_are_suppressed(self) -> None:
        from gridwright.sketch.detect import _suppress_duplicates

        box = BBox(x0=100, y0=100, x1=140, y1=130)
        merged = _suppress_duplicates(
            DetectionResult(
                symbols=[
                    DetectedSymbol(id="t1.S1", symbol="fuse", bbox=box, confidence=0.6),
                    DetectedSymbol(id="t2.S4", symbol="fuse", bbox=box.expand(1), confidence=0.9),
                    DetectedSymbol(id="t2.S5", symbol="breaker", bbox=BBox(x0=300, y0=100, x1=340, y1=130)),
                ],
                links=[DetectedLink(a="t1.S1", b="t2.S5")],
            )
        )
        assert [s.id for s in merged.symbols] == ["t2.S4", "t2.S5"]
        assert merged.links[0].a == "t2.S4"

    def test_a_symbol_cut_by_a_tile_edge_is_one_symbol(self) -> None:
        from gridwright.sketch.detect import _suppress_duplicates

        whole = BBox(x0=100, y0=100, x1=140, y1=160)
        cut = BBox(x0=100, y0=100, x1=140, y1=125)  # the part visible in the neighbouring tile
        merged = _suppress_duplicates(
            DetectionResult(
                symbols=[
                    DetectedSymbol(id="t1.S1", symbol="breaker", bbox=whole, confidence=0.9),
                    DetectedSymbol(id="t3.S2", symbol="breaker", bbox=cut, confidence=0.5),
                ]
            )
        )
        assert [s.id for s in merged.symbols] == ["t1.S1"]

    def test_busbar_pieces_from_neighbouring_tiles_become_one_bar(self) -> None:
        from gridwright.sketch.detect import _suppress_duplicates

        def bar(sid: str, x0: float, x1: float, y: float = 300) -> DetectedSymbol:
            return DetectedSymbol(
                id=sid, symbol="busbar", bbox=BBox(x0=x0, y0=y - 5, x1=x1, y1=y + 5), confidence=0.8
            )

        merged = _suppress_duplicates(
            DetectionResult(
                symbols=[
                    bar("t1.S1", 100, 1010),
                    bar("t2.S1", 990, 1800),
                    bar("t2.S2", 990, 1800, y=340),  # a second, parallel bus: stays apart
                    bar("t1.S3", 100, 400, y=900),  # two sections in one tile (a coupler between): stay apart
                    bar("t1.S4", 430, 800, y=900),
                ]
            )
        )
        bars = sorted((round(s.bbox.x0), round(s.bbox.x1), round(s.bbox.center[1])) for s in merged.symbols)
        assert bars == [(100, 400, 900), (100, 1800, 300), (430, 800, 900), (990, 1800, 340)]


# ------------------------------------------------------------------------------------------ boards and photos
def _symbol(sid: str, symbol: str, x0: float, y0: float, x1: float, y1: float) -> DetectedSymbol:
    return DetectedSymbol(id=sid, symbol=symbol, bbox=BBox(x0=x0, y0=y0, x1=x1, y1=y1), confidence=0.9)


def _fused(
    img: np.ndarray, symbols: list[DetectedSymbol], texts: list[DetectedText] | None = None
) -> SketchIR:
    det = DetectionResult(symbols=symbols, texts=texts or [])
    wires = build_wire_graph(img, wire_masks(det, CATALOGUE), 3.0)
    return fuse(det, wires, CATALOGUE, stroke_px=3.0)


class TestBoards:
    """Printed SLDs and photographed boards: busbars, inline CTs, labels and background on the sheet."""

    def test_a_straight_line_through_a_knot_stays_one_wire(self) -> None:
        img = _canvas()
        cv2.line(img, (300, 50), (300, 350), 255, 3)  # the line
        cv2.line(img, (300, 200), (360, 160), 255, 3)  # side strokes from one point (an unrecognised CT)
        cv2.line(img, (300, 200), (360, 240), 255, 3)
        cv2.line(img, (300, 200), (250, 200), 255, 3)
        g = build_wire_graph(img, [])
        assert len(g.nets) == 1 and not g.crossings

    def test_stray_strokes_are_left_out(self) -> None:
        img = _canvas()
        cv2.line(img, (140, 100), (600, 100), 255, 3)  # the wire between two breakers
        cv2.putText(img, "HVPN BOARD", (100, 400), cv2.FONT_HERSHEY_SIMPLEX, 2, 255, 3)  # title
        cv2.rectangle(img, (20, 20), (880, 580), 255, 3)  # the frame of the board
        cv2.line(img, (100, 120), (100, 160), 255, 3)  # a short label stroke under the first breaker
        ir = _fused(
            img, [_symbol("S1", "breaker", 60, 80, 140, 120), _symbol("S2", "breaker", 600, 80, 680, 120)]
        )
        assert _node_of(ir, "E1.T2") == _node_of(ir, "E2.T1") is not None
        assert len(ir.nodes) == 1
        assert not ir.open_issues()
        assert not any(i.kind is IssueKind.AMBIGUOUS_TERMINAL for i in ir.issues)
        stray = next(i for i in ir.issues if "reach no symbol" in i.message)
        assert stray.resolved and stray.severity == "info"

    def test_a_short_gap_between_circuit_wires_is_joined(self) -> None:
        img = _canvas()
        cv2.line(img, (140, 100), (360, 100), 255, 3)
        cv2.line(img, (367, 100), (600, 100), 255, 3)  # a pen lift of 6 px
        ir = _fused(
            img, [_symbol("S1", "breaker", 60, 80, 140, 120), _symbol("S2", "breaker", 600, 80, 680, 120)]
        )
        assert _node_of(ir, "E1.T2") == _node_of(ir, "E2.T1") is not None
        joined = next(i for i in ir.issues if i.resolution == "joined automatically")
        assert joined.kind is IssueKind.DANGLING_WIRE and joined.resolved

    def test_a_wire_under_a_label_stays_one_wire(self) -> None:
        img = _canvas()
        cv2.line(img, (140, 100), (600, 100), 255, 3)
        ir = _fused(
            img,
            [_symbol("S1", "breaker", 60, 80, 140, 120), _symbol("S2", "breaker", 600, 80, 680, 120)],
            [DetectedText(text="ISOLATOR", bbox=BBox(x0=300, y0=85, x1=400, y1=115))],  # masked with the text
        )
        assert _node_of(ir, "E1.T2") == _node_of(ir, "E2.T1") is not None
        assert any("under the label 'ISOLATOR'" in i.message for i in ir.issues)

    def test_a_busbar_is_its_traced_line_and_a_coupler_splits_it(self) -> None:
        img = _canvas()
        cv2.line(img, (100, 300), (800, 300), 255, 4)  # the bus, with a coupler in the middle
        cv2.line(img, (200, 300), (200, 420), 255, 3)  # bay on the left section
        cv2.line(img, (700, 300), (700, 420), 255, 3)  # bay on the right section
        ir = _fused(
            img,
            [
                # the model's box is only roughly on the bar
                _symbol("S1", "busbar", 90, 285, 810, 330),
                _symbol("S2", "disconnector", 430, 285, 470, 315),
                _symbol("S3", "breaker", 180, 420, 220, 480),
                _symbol("S4", "breaker", 680, 420, 720, 480),
            ],
        )
        left, right = _node_of(ir, "E3.T1"), _node_of(ir, "E4.T1")
        assert left is not None and right is not None and left != right  # two bus sections
        assert {_node_of(ir, "E2.T1"), _node_of(ir, "E2.T2")} == {left, right}  # joined by the coupler
        assert _node_of(ir, "E1.T1") in (left, right)  # the bar is one of its traced sections
        assert not ir.open_issues()

    def test_a_current_transformer_passes_the_line_through(self) -> None:
        img = _canvas()
        cv2.line(img, (140, 100), (300, 100), 255, 3)
        cv2.line(img, (340, 100), (600, 100), 255, 3)
        ir = _fused(
            img,
            [
                _symbol("S1", "breaker", 60, 80, 140, 120),
                _symbol("S2", "current_transformer", 300, 85, 340, 115),
                _symbol("S3", "breaker", 600, 80, 680, 120),
            ],
        )
        assert _node_of(ir, "E1.T2") == _node_of(ir, "E3.T1") is not None


# ------------------------------------------------------------------------------------------ matching, rules
class TestEquipmentAndRules:
    def test_written_ratings_match_the_library(self, library: Any) -> None:
        ir = enrich(_ir(), library, CATALOGUE)
        eq = ir.equipment_by_id()
        assert eq["E4"].attributes["equipment_id"].value == "11KV_3P_300_AL_XLPE"
        assert eq["E4"].attributes["equipment_id"].status is AttrStatus.READ
        assert eq["E5"].attributes["equipment_id"].status is AttrStatus.SUGGESTED  # nothing written
        dt = eq["E6"].attributes["equipment_id"]  # 250 kVA: nothing close in the test library
        assert dt.status is AttrStatus.MISSING and "closest" in (dt.reason or "")

    def test_lengths_are_never_suggested(self, library: Any) -> None:
        ir = _ir()
        ir.equipment_by_id()["E4"].attributes.pop("length_m")
        enrich(ir, library, CATALOGUE)
        assert ir.equipment_by_id()["E4"].attributes["length_m"].status is AttrStatus.MISSING

    def test_sketch_rules(self, library: Any) -> None:
        ir = enrich(_ir(), library, CATALOGUE)
        findings = validate_sketch(ir, CATALOGUE, feeder_code="X")
        by_rule = {f.rule_id for f in findings if f.severity.value == "error"}
        assert by_rule == {"SKETCH-003", "SKETCH-005"}  # DT and capacitor ratings; capacitor not connected
        assert all(e.startswith("sketch:") for f in findings for e in f.element_ids)

    def test_disabled_rules_do_not_run(self, library: Any) -> None:
        from gridwright.rules.rulebook import builtin_rulebook

        book = builtin_rulebook()
        rules = tuple(
            r.model_copy(update={"enabled": False}) if r.scope == "sketch" else r for r in book.rules
        )
        findings = validate_sketch(
            enrich(_ir(), library, CATALOGUE), CATALOGUE, rulebook=book.model_copy(update={"rules": rules})
        )
        assert findings == []


# ------------------------------------------------------------------------------------------ corrections
class TestCorrections:
    def test_join_crossing_remove_and_rate(self, library: Any) -> None:
        ir = enrich(_ir(), library, CATALOGUE)
        crossing = next(i for i in ir.issues if i.kind is IssueKind.CROSSING)
        ops = parse_corrections(
            [
                {"op": "resolve_issue", "issue_id": crossing.id, "join": True},
                {"op": "set_attribute", "equipment_id": "E6", "key": "kva", "value": 630},
                {"op": "mark_intended", "equipment_id": "E9"},
            ]
        )
        new, changed = apply_corrections(ir, ops, CATALOGUE)
        assert _node_of(new, "E9.T1") == _node_of(new, "E8.T2")
        assert "equipment_id" not in new.equipment_by_id()["E6"].attributes and "E6" in changed
        enrich(new, library, CATALOGUE)
        assert new.equipment_by_id()["E6"].attributes["equipment_id"].value == "3P_11/0.415KV_630KVA"
        assert ir.equipment_by_id()["E6"].attr("kva") == 250  # the input revision is untouched

    def test_connect_disconnect_and_symbol_change(self) -> None:
        ir = _ir()
        new, _ = apply_corrections(
            ir,
            parse_corrections(
                [
                    {"op": "connect", "terminal_id": "E9.T1", "other_terminal_id": "E7.T1"},
                    {"op": "set_symbol", "equipment_id": "E9", "symbol": "breaker"},
                    {"op": "disconnect", "terminal_id": "E8.T2"},
                ]
            ),
            CATALOGUE,
        )
        e9 = new.equipment_by_id()["E9"]
        assert e9.symbol == "breaker" and len(e9.terminals) == 2 and e9.cim_class == "Breaker"
        assert _node_of(new, "E9.T1") == _node_of(new, "E7.T1")
        assert _node_of(new, "E8.T2") is None

    def test_bad_corrections_name_the_failing_one(self) -> None:
        with pytest.raises(ValidationFailedError) as err:
            apply_corrections(
                _ir(), parse_corrections([{"op": "mark_intended", "equipment_id": "E99"}]), CATALOGUE
            )
        assert "Correction 0" in err.value.message
        with pytest.raises(PydanticValidationError):
            parse_corrections([{"op": "explode"}])


# ------------------------------------------------------------------------------------------ interpretation
def test_interpretation_follows_cyme_conventions(library: Any) -> None:
    ir = enrich(_ir(dot_at_crossing=True), library, CATALOGUE)
    result = interpret(ir, CATALOGUE, feeder_code="SK-1", feeder_name="Sketch")
    net = result.network
    assert net.source is not None and net.source.kvll == 11
    by_type = {d.type.value: d for d in net.devices}
    sections = {s.id: s for s in net.sections}
    assert by_type["breaker"].location.value == "from"
    assert by_type["transformer"].location.value == "to"
    assert by_type["switch"].state.value == "open"
    assert by_type["cable"].length_m == 450
    # every section points away from the source
    cb = sections[by_type["breaker"].section_id]
    assert cb.from_node == net.head_node_id
    assert all(d.attributes.get("sketch_ref") for d in net.devices)
    assert sum(ld.kva for ld in net.loads) == 150
    assert set(result.positions) == {n.id for n in net.nodes} and all(result.positions.values())


def test_device_with_both_ends_on_one_node_is_left_open() -> None:
    ir = _ir()
    new, _ = apply_corrections(
        ir,
        parse_corrections([{"op": "connect", "terminal_id": "E8.T2", "other_terminal_id": "E8.T1"}]),
        CATALOGUE,
    )
    assert _node_of(new, "E8.T1") == _node_of(new, "E8.T2")
    result = interpret(new, CATALOGUE, feeder_code="SK-3", feeder_name="Sketch")
    assert all(s.from_node != s.to_node for s in result.network.sections)
    assert any("same node" in a for a in result.assumptions)


def test_disconnector_keeps_its_cim_class(library: Any) -> None:
    ir = _ir()
    new, _ = apply_corrections(
        ir,
        parse_corrections([{"op": "set_symbol", "equipment_id": "E8", "symbol": "disconnector"}]),
        CATALOGUE,
    )
    result = interpret(new, CATALOGUE, feeder_code="SK-2", feeder_name="Sketch")
    model = feeder_to_cim(result.network, library, result.feeder)
    assert model.of_class("Disconnector") and not model.of_class("LoadBreakSwitch")


# ------------------------------------------------------------------------------------------ CIM XML
def test_cim_rdf_export(built: BuildResult, library: Any) -> None:
    model = feeder_to_cim(built.network, library, built.feeder)
    xml, report = feeder_to_rdf(model, substation=("RVSD", "RIVERSIDE GRID"))
    assert report.valid, report.problems
    assert report.counts["Terminal"] == len(model.of_class("Terminal"))
    assert "<cim:BaseVoltage.nominalVoltage>11000</cim:BaseVoltage.nominalVoltage>" in xml
    assert 'rdf:resource="http://iec.ch/TC57/CIM100#PhaseCode.ABC"' in xml
    broken = xml.replace(f'rdf:ID="_{model.of_class("Feeder")[0].mrid}"', 'rdf:ID="_gone"')
    assert any("refers to missing" in p for p in check_export(broken).problems)


# ------------------------------------------------------------------------------------------ service
@pytest.fixture
def sketch_service(services: Services) -> SketchService:
    return SketchService(services, FileSketchStore(None), StaticDetector(feeder_sketch().detections))


class TestService:
    async def test_lifecycle(self, sketch_service: SketchService, services: Services) -> None:
        png = feeder_sketch().png
        job = await sketch_service.create(png, "image/png", "sld.png", feeder_name="Sketch One")
        assert job.status is JobStatus.UPLOADED
        job = await sketch_service.run(job.id)
        assert job.status is JobStatus.NEEDS_REVIEW and job.revision == 1 and "preprocess_s" in job.timings
        assert (await sketch_service.create(png, "image/png", "again.png")).id == job.id  # idempotent

        view = await sketch_service.view(job.id)
        assert not view.can_approve and view.preview and view.preview["features"]
        with pytest.raises(ValidationFailedError):
            await sketch_service.approve(job.id)

        crossing = next(i for i in view.ir.issues if i.kind is IssueKind.CROSSING)  # type: ignore[union-attr]
        view = await sketch_service.correct(
            job.id,
            [
                {"op": "resolve_issue", "issue_id": crossing.id, "join": True},
                {"op": "remove_equipment", "equipment_id": "E9"},
                {"op": "set_attribute", "equipment_id": "E6", "key": "kva", "value": 630},
                {"op": "accept_suggestions"},
            ],
        )
        assert view.revision == 2 and view.counts["error"] == 0 and view.can_approve
        with pytest.raises(ValidationFailedError, match="accept_warnings"):
            await sketch_service.approve(job.id)
        result = await sketch_service.approve(job.id, accept_warnings=True)
        assert result.job.status is JobStatus.APPROVED and result.feeder.code.endswith("-900001")
        assert result.job.review_policy and result.job.review_policy["accept_warnings"] is True
        net = await services.networks.get(result.feeder.code)
        assert net.summary()["transformers"] == 1
        history = await services.networks.history(result.feeder.code)
        assert history[0].commands[0]["op"] == "import_sketch"
        with pytest.raises(ValidationFailedError):
            await services.networks.undo(result.feeder.code)

        again = await sketch_service.approve(job.id, accept_warnings=True)
        assert again.replaced and again.feeder.code == result.feeder.code
        assert len(await sketch_service.store.corrections(job.id)) == 1
        with pytest.raises(ValidationFailedError):
            await sketch_service.reject(job.id)

    async def test_auto_complete_creates_the_feeder_without_review(
        self, sketch_service: SketchService, services: Services
    ) -> None:
        job = await sketch_service.run((await sketch_service.create(feeder_sketch().png, "image/png")).id)
        assert not (await sketch_service.view(job.id)).can_approve

        result = await sketch_service.auto_complete(job.id, load_kva=40)
        assert result.approved is not None and not result.remaining, [f.message for f in result.remaining]
        assert result.approved.job.status is JobStatus.APPROVED
        ir = result.view.ir
        assert ir is not None and not ir.open_issues()
        assert all(c.status.value in ("confirmed", "rejected") for c in ir.connections)
        attrs = [a for e in ir.equipment for a in e.attributes.values()]
        assert all(a.status.value != "suggested" and a.known for a in attrs if a.status.value != "read")
        e6 = ir.equipment_by_id()["E6"].attributes  # 250 kVA written; no library DT within 25 %
        assert e6["kva"].value == 250 and e6["kva"].status.value == "read"
        assert e6["equipment_id"].known and "auto-complete" in (e6["equipment_id"].reason or "")
        assert any(n.startswith("Auto-complete: joined") for n in ir.meta.notes)  # E9 was drawn apart
        assert any("left out" in n for n in ir.meta.notes)  # the capacitor: no library item of its type
        records = await sketch_service.store.corrections(job.id)
        assert records[-1].corrections[0]["op"] == "auto_complete"  # replayable and audited
        assert (await services.networks.get(result.approved.feeder.code)).summary()["transformers"] == 1

    def test_auto_complete_assumes_missing_lengths_and_loads(self) -> None:
        from gridwright.sketch.catalogue import builtin_catalogue
        from gridwright.sketch.corrections import apply_corrections, parse_corrections
        from gridwright.sketch.ir import Attribute, AttrStatus, IrEquipment, IrTerminal, SketchIR

        ir = SketchIR(
            equipment=[
                IrEquipment(id="L1", symbol="load", terminals=[IrTerminal(id="L1.T1", equipment_id="L1", sequence=1)],
                            attributes={"kva": Attribute(status=AttrStatus.MISSING)}),
                IrEquipment(id="W1", symbol="cable", attributes={"length_m": Attribute(value=80, status=AttrStatus.READ)}),
                IrEquipment(id="W2", symbol="cable"),
            ]
        )  # fmt: skip
        out, _ = apply_corrections(
            ir, parse_corrections([{"op": "auto_complete", "load_kva": 40}]), builtin_catalogue()
        )
        eq = out.equipment_by_id()
        assert eq["L1"].attributes["kva"].value == 40 and "assumed" in (
            eq["L1"].attributes["kva"].reason or ""
        )
        assert eq["W1"].attributes["length_m"].value == 80  # a written length is kept
        assert eq["W2"].attributes["length_m"].value == 50

    def test_auto_complete_joins_an_island_at_the_shortest_gap(self) -> None:
        from gridwright.sketch.catalogue import builtin_catalogue
        from gridwright.sketch.corrections import apply_corrections, parse_corrections
        from gridwright.sketch.ir import (
            BBox,
            IrConnection,
            IrConnectivityNode,
            IrEquipment,
            IrTerminal,
            SketchIR,
        )

        def eq(eid: str, symbol: str, x: float, n: int) -> IrEquipment:
            return IrEquipment(
                id=eid, symbol=symbol, bbox=BBox(x0=x, y0=0, x1=x + 10, y1=10),
                terminals=[IrTerminal(id=f"{eid}.T{i}", equipment_id=eid, sequence=i) for i in range(1, n + 1)],
            )  # fmt: skip

        ir = SketchIR(
            equipment=[eq("S", "source", 0, 1), eq("B", "breaker", 20, 2), eq("L", "load", 300, 1)],
            nodes=[IrConnectivityNode(id="N1", point=(15, 5)), IrConnectivityNode(id="N2", point=(35, 5))],
            connections=[
                IrConnection(id="C1", terminal_id="S.T1", node_id="N1"),
                IrConnection(id="C2", terminal_id="B.T1", node_id="N1"),
                IrConnection(id="C3", terminal_id="B.T2", node_id="N2"),
            ],
        )
        out, _ = apply_corrections(ir, parse_corrections([{"op": "auto_complete"}]), builtin_catalogue())
        assert out.terminal_nodes()["L.T1"].node_id == "N2"  # the nearer of the two connected nodes

    def test_auto_complete_repairs_the_head_and_protects_transformers(self) -> None:
        """Breaker read shorted on the source node, 66/11 kV source on an 11 kV feeder, a DT without a fuse."""
        from gridwright.sketch.catalogue import builtin_catalogue
        from gridwright.sketch.corrections import apply_corrections, parse_corrections
        from gridwright.sketch.ir import (
            Attribute,
            BBox,
            IrConnection,
            IrConnectivityNode,
            IrEquipment,
            IrTerminal,
            SketchIR,
            SketchMeta,
        )  # fmt: skip

        def eq(eid: str, symbol: str, x: float, n: int, **attrs: float) -> IrEquipment:
            return IrEquipment(
                id=eid, symbol=symbol, bbox=BBox(x0=x, y0=0, x1=x + 10, y1=10),
                terminals=[IrTerminal(id=f"{eid}.T{i}", equipment_id=eid, sequence=i, point=(x + 10 * (i - 1), 5))
                           for i in range(1, n + 1)],
                attributes={k: Attribute(value=v) for k, v in attrs.items()},
            )  # fmt: skip

        ir = SketchIR(
            meta=SketchMeta(voltage_kv=11),
            equipment=[
                eq("S", "source", 0, 1, kv=66, kv_secondary=11), eq("B", "breaker", 20, 2),
                eq("T", "transformer", 60, 2, kva=100), eq("L", "load", 90, 1, kva=40),
                eq("W", "overhead_line", 40, 2, length_m=100),  # a branch: the breaker is not the DT's own device
            ],
            nodes=[IrConnectivityNode(id=n, point=(x, 5)) for n, x in (("N1", 15), ("N2", 75), ("N3", 55))],
            connections=[
                IrConnection(id=f"C{i}", terminal_id=t, node_id=n)
                for i, (t, n) in enumerate(
                    [("S.T1", "N1"), ("B.T1", "N1"), ("B.T2", "N1"), ("T.T1", "N1"), ("T.T2", "N2"), ("L.T1", "N2"),
                     ("W.T1", "N1"), ("W.T2", "N3")]
                )
            ],
        )  # fmt: skip
        out, changed = apply_corrections(
            ir, parse_corrections([{"op": "auto_complete"}]), builtin_catalogue()
        )
        nodes = out.terminal_nodes()
        assert nodes["B.T1"].node_id == nodes["S.T1"].node_id != nodes["B.T2"].node_id  # breaker in series
        fuse = next(e for e in out.equipment if e.symbol == "fuse")
        assert fuse.id in changed  # its library item is chosen by the service
        assert nodes[f"{fuse.id}.T1"].node_id == nodes["B.T2"].node_id  # supplied through the breaker
        assert nodes[f"{fuse.id}.T2"].node_id == nodes["T.T1"].node_id  # and feeding only the transformer
        assert out.equipment_by_id()["S"].attr("kv") == 11

    def test_auto_complete_on_a_substation_diagram(self) -> None:
        """No source; 132 kV and 33 kV busbars; a loop between two feeders closed through a disconnector."""
        from gridwright.sketch.catalogue import builtin_catalogue
        from gridwright.sketch.corrections import apply_corrections, parse_corrections
        from gridwright.sketch.ir import (
            Attribute,
            BBox,
            IrConnection,
            IrConnectivityNode,
            IrEquipment,
            IrTerminal,
            SketchIR,
            SketchMeta,
        )  # fmt: skip

        def eq(eid: str, symbol: str, y: float, n: int, **attrs: float) -> IrEquipment:
            return IrEquipment(
                id=eid, symbol=symbol, bbox=BBox(x0=0, y0=y, x1=10, y1=y + 10),
                terminals=[IrTerminal(id=f"{eid}.T{i}", equipment_id=eid, sequence=i) for i in range(1, n + 1)],
                attributes={k: Attribute(value=v) for k, v in attrs.items()},
            )  # fmt: skip

        links = [  # terminal -> node
            ("HV.T1", "N132"),
            ("IN.T1", "N132"),
            ("IN.T2", "Nline"),  # 132 kV bus and incoming line
            ("TX.T1", "N132"),
            ("TX.T2", "Ntx"),
            ("CB0.T1", "Ntx"),
            ("CB0.T2", "N33"),  # 132/33 kV transformer
            ("MV.T1", "N33"),
            ("CB1.T1", "N33"),
            ("CB1.T2", "Na"),
            ("CB2.T1", "N33"),
            ("CB2.T2", "Nb"),
            ("D1.T1", "Na"),
            ("D1.T2", "Nb"),  # a tie between the two feeders: closes a loop
        ]
        ir = SketchIR(
            meta=SketchMeta(voltage_kv=11),  # the form's default; the drawing has no 11 kV busbar
            equipment=[
                eq("HV", "busbar", 0, 1, kv=132),
                eq("IN", "overhead_line", -50, 2, kv=132, length_m=1000),
                eq("TX", "transformer", 50, 2, kv=132, kv_secondary=33, kva=25000),
                eq("CB0", "breaker", 80, 2),
                eq("MV", "busbar", 100, 1, kv=33),
                eq("CB1", "breaker", 120, 2),
                eq("CB2", "breaker", 120, 2),
                eq("D1", "disconnector", 150, 2),
            ],
            nodes=[IrConnectivityNode(id=n) for n in {n for _, n in links}],
            connections=[
                IrConnection(id=f"C{i}", terminal_id=t, node_id=n) for i, (t, n) in enumerate(links)
            ],
        )
        out, _ = apply_corrections(ir, parse_corrections([{"op": "auto_complete"}]), builtin_catalogue())
        kept = out.equipment_by_id()
        assert out.meta.voltage_kv == 33  # the lowest busbar voltage on the drawing
        source = next(e for e in out.equipment if e.symbol == "source")
        assert out.terminal_nodes()[source.terminals[0].id].node_id == "N33" and source.attr("kv") == 33
        assert not {"HV", "IN", "TX"} & kept.keys()  # upstream of the 33 kV bus
        assert {"MV", "CB1", "CB2", "D1"} <= kept.keys()
        assert kept["D1"].attr("normal_open") is True  # the open point is on the switch, not a breaker

    def test_auto_complete_rematches_accepted_transformer_items(self) -> None:
        from gridwright.sketch.catalogue import builtin_catalogue
        from gridwright.sketch.corrections import apply_corrections, parse_corrections
        from gridwright.sketch.ir import Attribute, AttrStatus, IrEquipment, SketchIR

        def dt(eid: str, reason: str | None) -> IrEquipment:
            return IrEquipment(
                id=eid, symbol="transformer",
                attributes={"equipment_id": Attribute(value="3P_11/0.415KV_100KVA", status=AttrStatus.USER, reason=reason)},
            )  # fmt: skip

        ir = SketchIR(equipment=[dt("A", "accepted suggestion (typical utility equipment)"), dt("P", None)])
        out, changed = apply_corrections(
            ir, parse_corrections([{"op": "auto_complete"}]), builtin_catalogue()
        )
        assert "equipment_id" not in out.equipment_by_id()["A"].attributes and "A" in changed  # re-matched
        assert out.equipment_by_id()["P"].attr("equipment_id") == "3P_11/0.415KV_100KVA"  # typed: kept

    async def test_auto_complete_without_approve_only_settles_the_review(
        self, sketch_service: SketchService
    ) -> None:
        job = await sketch_service.run((await sketch_service.create(feeder_sketch().png, "image/png")).id)
        result = await sketch_service.auto_complete(job.id, approve=False)
        assert result.approved is None and result.view.can_approve
        assert result.view.job.status is JobStatus.NEEDS_REVIEW

    async def test_without_a_vision_model_the_job_fails_with_a_reason(self, services: Services) -> None:
        service = SketchService(services, FileSketchStore(None))
        job = await service.create(feeder_sketch().png, "image/png")
        job = await service.run(job.id)
        assert job.status is JobStatus.FAILED and "vision model" in (job.error or "")

    async def test_reprocess_replays_corrections(self, sketch_service: SketchService) -> None:
        job = await sketch_service.run((await sketch_service.create(feeder_sketch().png, "image/png")).id)
        await sketch_service.correct(job.id, [{"op": "mark_intended", "equipment_id": "E9"}])
        job = await sketch_service.reprocess(job.id)
        rev = await sketch_service.store.get_revision(job.id)
        assert rev.created_by == "user" and rev.ir.equipment_by_id()["E9"].intended_isolated

    async def test_cim_xml_of_a_sketch(self, sketch_service: SketchService) -> None:
        job = await sketch_service.run((await sketch_service.create(feeder_sketch().png, "image/png")).id)
        xml = await sketch_service.cim_xml(job.id)
        assert check_export(xml).valid


async def test_file_store_survives_a_restart(tmp_path: Path) -> None:
    from gridwright.sketch.store import CorrectionRecord, SketchJob, SketchRevision

    store = FileSketchStore(tmp_path / "sketches")
    job = await store.save_job(SketchJob(media_type="image/png", size=3, sha256="abc"))
    await store.put_file(job.id, "original", "image/png", b"png")
    await store.add_revision(SketchRevision(job_id=job.id, number=1, ir=SketchIR()))
    await store.add_corrections(CorrectionRecord(job_id=job.id, revision=1, corrections=[{"op": "x"}]))
    again = FileSketchStore(tmp_path / "sketches")
    assert (await again.get_job(job.id)).sha256 == "abc"
    assert await again.get_file(job.id, "original") == ("image/png", b"png")
    assert (await again.get_revision(job.id, 1)).number == 1
    assert (await again.corrections(job.id))[0].id == 1
    assert (await again.find_job("abc", 1)) is not None


def test_symbol_catalogue_is_consistent() -> None:
    from gridwright.cim.ontology import cim_classes

    known = set(cim_classes())
    for s in CATALOGUE.symbols.values():
        assert s.platform == "none" or s.cim_class in known or s.cim_class == "SynchronousMachine", s.key
    assert CATALOGUE.match_word("VCB 630 A") == "breaker"
    assert math.isclose(CATALOGUE.get("busbar").terminal_count, 1)  # type: ignore[union-attr]


# ------------------------------------------------------------------------------------------ evaluation
def test_evaluation_scores_symbols_and_connections(tmp_path: Path) -> None:
    from gridwright.sketch.evaluate import Golden, load_dataset, score

    sketch = feeder_sketch()
    golden = Golden.model_validate(
        {
            "symbols": [
                {
                    "id": s.label or s.id,
                    "symbol": s.symbol,
                    "box": [s.bbox.x0, s.bbox.y0, s.bbox.x1, s.bbox.y1],
                }
                for s in sketch.detections.symbols
            ],
            "connections": [
                ["GRID", "CB1"],
                ["CB1", "BUS-1"],
                ["FU1", "DT-1"],
                ["DT-1", "LOAD"],
                ["BUS-1", "SW1"],
            ],
        }
    )
    result = score(golden, _ir(), "reference")
    assert result.symbol_precision == 1.0 and result.symbol_recall == 1.0
    assert (
        result.connection_recall == 1.0 and result.connection_precision < 1.0
    )  # bus pairs not in the golden list
    (tmp_path / "a.png").write_bytes(sketch.png)
    (tmp_path / "a.golden.json").write_text(golden.model_dump_json(), encoding="utf-8")
    assert [p.name for p, _ in load_dataset(tmp_path)] == ["a.png"]
