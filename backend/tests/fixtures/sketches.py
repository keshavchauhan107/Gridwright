"""Synthetic hand-drawn SLDs with known symbols and topology (tests and the sketch evaluation).

``feeder_sketch()`` draws, in black ink on white paper::

    GRID --CB1-- | BUS |--[300 sq mm 450 m cable]--FU--DT-1 (250 kVA)--LOAD (150 kVA)
                 |     |
                 |     |--SW (NOP)------+----------- (open end)
                                        |   <- crosses without a dot: not connected
                                      CAP 600 kVAr

and returns the PNG bytes with the detector result a perfect detector would give (boxes in pixels).
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from gridwright.sketch.detect import DetectedLink, DetectedSymbol, DetectedText, DetectionResult
from gridwright.sketch.ir import BBox

INK = 0
STROKE = 3


@dataclass
class Sketch:
    png: bytes
    detections: DetectionResult
    image: np.ndarray


def _box(x0: float, y0: float, x1: float, y1: float) -> BBox:
    return BBox(x0=x0, y0=y0, x1=x1, y1=y1)


def feeder_sketch(*, dot_at_crossing: bool = False, gap_before_fuse: int = 0, jitter: int = 0) -> Sketch:
    rng = np.random.default_rng(7)
    img = np.full((800, 1200), 255, np.uint8)

    def line(p: tuple[int, int], q: tuple[int, int], thickness: int = STROKE) -> None:
        if jitter:
            p = (p[0] + int(rng.integers(-jitter, jitter + 1)), p[1] + int(rng.integers(-jitter, jitter + 1)))
        cv2.line(img, p, q, INK, thickness)

    # source: circle with a sine wave
    cv2.circle(img, (100, 400), 30, INK, STROKE)
    cv2.putText(img, "~", (88, 410), cv2.FONT_HERSHEY_SIMPLEX, 0.9, INK, 2)
    line((130, 400), (220, 400))
    # breaker
    cv2.rectangle(img, (220, 385), (260, 415), INK, STROKE)
    line((260, 400), (395, 400))
    # busbar
    cv2.line(img, (400, 250), (400, 550), INK, 9)
    # branch 1: cable, fuse, transformer, load
    line((405, 300), (520, 300))
    cv2.line(img, (520, 300), (680, 300), INK, STROKE)  # the cable (labelled line)
    cv2.putText(img, "300 sq mm 450 m", (525, 285), cv2.FONT_HERSHEY_SIMPLEX, 0.45, INK, 1)
    line((680, 300), (760 - gap_before_fuse, 300))
    cv2.rectangle(img, (760, 290), (800, 310), INK, STROKE)
    cv2.line(img, (760, 300), (800, 300), INK, 1)
    line((800, 300), (880, 300))
    cv2.circle(img, (902, 300), 20, INK, STROKE)
    cv2.circle(img, (928, 300), 20, INK, STROKE)
    line((950, 300), (1030, 300))
    pts = np.array([[1030, 285], [1070, 300], [1030, 315]], np.int32)
    cv2.polylines(img, [pts], True, INK, STROKE)
    # branch 2: normally-open switch, then an open end
    line((405, 500), (560, 500))
    cv2.line(img, (560, 500), (600, 485), INK, STROKE)  # switch blade
    cv2.circle(img, (600, 500), 4, INK, -1)
    line((604, 500), (800, 500))
    # capacitor below, its wire crossing branch 2 at x=720
    if dot_at_crossing:
        cv2.circle(img, (720, 500), 9, INK, -1)
    line((720, 430), (720, 580))
    cv2.line(img, (700, 580), (740, 580), INK, STROKE)
    cv2.line(img, (700, 592), (740, 592), INK, STROKE)
    ok, buffer = cv2.imencode(".png", cv2.cvtColor(img, cv2.COLOR_GRAY2BGR))
    assert ok

    symbols = [
        DetectedSymbol(id="S1", symbol="source", bbox=_box(68, 368, 132, 432), confidence=0.9, label="GRID", text="11 kV"),
        DetectedSymbol(id="S2", symbol="breaker", bbox=_box(218, 383, 262, 417), confidence=0.9, label="CB1", text="630 A"),
        DetectedSymbol(id="S3", symbol="busbar", bbox=_box(395, 250, 405, 550), confidence=0.95, label="BUS-1"),
        DetectedSymbol(id="S4", symbol="cable", bbox=_box(520, 280, 680, 306), confidence=0.8, label=None, text="300 sq mm 450 m"),
        DetectedSymbol(id="S5", symbol="fuse", bbox=_box(758, 288, 802, 312), confidence=0.85, label="FU1"),
        DetectedSymbol(id="S6", symbol="transformer", bbox=_box(880, 278, 950, 322), confidence=0.9, label="DT-1", text="250 kVA 11/0.433 kV"),
        DetectedSymbol(id="S7", symbol="load", bbox=_box(1028, 283, 1072, 317), confidence=0.8, label="LOAD", text="150 kVA"),
        DetectedSymbol(id="S8", symbol="load_break_switch", bbox=_box(558, 483, 606, 506), confidence=0.75, label="SW1", text="NOP"),
        DetectedSymbol(id="S9", symbol="capacitor", bbox=_box(698, 576, 742, 596), confidence=0.7, label="CAP", text="600 kVAr"),
    ]  # fmt: skip
    links = [
        DetectedLink(a="S1", b="S2", confidence=0.9),
        DetectedLink(a="S2", b="S3", confidence=0.9),
        DetectedLink(a="S5", b="S6", confidence=0.8),
    ]
    detections = DetectionResult(
        symbols=symbols,
        links=links,
        texts=[DetectedText(text="RIVERSIDE SKETCH", bbox=_box(900, 700, 1150, 740), confidence=0.9)],
        feeder_name="SKETCH FEEDER",
        voltage_kv=11.0,
        detector="static",
    )
    return Sketch(bytes(buffer), detections, img)
