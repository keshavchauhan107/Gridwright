"""Symbol recognition without a language model.

* ``YoloDetector``: an object detector (Ultralytics YOLOv8/YOLO11 weights) fine-tuned on the synthetic sheets
  of ``dataset.py`` and, best, on corrected real drawings. Its class names must be catalogue class names (the
  ``data.yaml`` written by ``gridwright-vision dataset`` makes sure of that).
* ``classify_shape``: a rule-based fallback on the ink of one mark (holes, parallel bars, slanted blades, filled
  triangles), for when no trained weights are available. It knows the common shapes only and reports modest
  confidences, so its readings are flagged for review rather than trusted.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from gridwright_vision import catalogue
from gridwright_vision.diagram import Box

log = logging.getLogger(__name__)


@dataclass
class Detection:
    cls: str
    box: Box
    score: float


class YoloDetector:
    def __init__(self, weights: str | Path, *, conf: float = 0.25, imgsz: int = 1280) -> None:
        try:
            from ultralytics import YOLO
        except ImportError as exc:  # pragma: no cover - optional extra
            raise RuntimeError("the YOLO detector needs the 'detect' extra: uv sync --extra detect") from exc
        self.weights = weights
        self.model = YOLO(str(weights))
        self.conf, self.imgsz = conf, imgsz
        names = self.model.names if isinstance(self.model.names, dict) else dict(enumerate(self.model.names))
        self.names = {int(k): str(v) for k, v in names.items()}
        unknown = sorted(v for v in self.names.values() if v not in catalogue.SYMBOLS)
        if unknown:
            log.warning("detector classes not in the catalogue are ignored: %s", ", ".join(unknown))

    def detect(self, img: np.ndarray) -> list[Detection]:
        size = int(min(self.imgsz, max(320, round(max(img.shape[:2]) / 32) * 32)))
        res = self.model.predict(img, conf=self.conf, imgsz=size, verbose=False)[0]
        out: list[Detection] = []
        for xyxy, k, score in zip(res.boxes.xyxy.tolist(), res.boxes.cls.tolist(), res.boxes.conf.tolist(), strict=False):
            name = self.names.get(int(k), "")
            if name in catalogue.SYMBOLS:
                out.append(Detection(name, tuple(int(round(v)) for v in xyxy), float(score)))  # type: ignore[arg-type]
        return out


# ------------------------------------------------------------------------------------------------ shape rules
@dataclass
class Shape:
    cls: str  # catalogue class, "unknown", or "other" (not a symbol: a junction dot, a stray mark)
    confidence: float
    inner_ink: bool = False  # writing or a sine inside a closed outline (a letter may decide the class)
    why: str = ""


def _holes(mask: np.ndarray, min_area: float) -> list[tuple[Box, float, float, int]]:
    """Enclosed background regions: (box, area, extent = area / box area, corners of the hull)."""
    contours, hier = cv2.findContours(mask.astype(np.uint8), cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    out = []
    if hier is None:
        return out
    for c, h in zip(contours, hier[0], strict=False):
        if h[3] < 0:  # an outer contour, not a hole
            continue
        area = cv2.contourArea(c)
        if area < min_area:
            continue
        x, y, w, hh = cv2.boundingRect(c)
        corners = len(cv2.approxPolyDP(cv2.convexHull(c), 0.1 * cv2.arcLength(c, True), True))
        out.append(((x, y, x + w, y + hh), area, area / max(1, w * hh), corners))
    return out


def _bars(mask: np.ndarray, stroke: float) -> list[tuple[int, int]]:
    """Horizontal bars (row bands where one run covers most of the width): (row, length)."""
    h, w = mask.shape
    rows = []
    for y in range(h):
        r = mask[y]
        if not r.any():
            rows.append(0)
            continue
        # longest run of ink in this row
        d = np.diff(np.concatenate(([0], r.astype(np.int8), [0])))
        starts, ends = np.nonzero(d == 1)[0], np.nonzero(d == -1)[0]
        rows.append(int((ends - starts).max()))
    bars, y = [], 0
    while y < h:
        if rows[y] >= max(0.15 * w, 2.5 * stroke + 1):
            y0 = y
            while y < h and rows[y] >= 0.45 * rows[y0]:
                y += 1
            if y - y0 <= 2.5 * stroke + 2:
                bars.append(((y0 + y) // 2, max(rows[y0:y])))
        y += 1
    return bars


def _diagonal(mask: np.ndarray, stroke: float) -> bool:
    """A long straight slanted stroke (a switch blade) on the one-pixel skeleton of the ink."""
    from skimage.morphology import skeletonize

    h, w = mask.shape
    if not mask.any():
        return False
    skel = skeletonize(mask).astype(np.uint8) * 255
    need = max(8, int(0.5 * max(h, w)))
    lines = cv2.HoughLinesP(skel, 1, np.pi / 180, threshold=max(6, need // 2), minLineLength=need, maxLineGap=2)
    for x0, y0, x1, y1 in [] if lines is None else lines.reshape(-1, 4):
        a = abs(np.degrees(np.arctan2(y1 - y0, x1 - x0))) % 180
        a = min(a, 180 - a)
        if 18 < a < 72:
            return True
    return _slanted_stroke(mask, stroke, need)


def _slanted_stroke(mask: np.ndarray, stroke: float, need: int) -> bool:
    """The ink is one thick straight slanted stroke (a hand-drawn blade): the skeleton of a stroke as thick as the
    blade is a staircase the Hough transform misses, so the ink's own principal axis is measured instead. One
    connected piece, long (at least ``need``), thin (spread across the axis about a stroke) and at 18-72 degrees."""
    n, _ = cv2.connectedComponents(mask.astype(np.uint8), connectivity=8)
    if n != 2:  # background + exactly one piece
        return False
    ys, xs = np.nonzero(mask)
    pts = np.stack([xs, ys], axis=1).astype(float)
    pts -= pts.mean(axis=0)
    evals, evecs = np.linalg.eigh(np.cov(pts.T))
    minor, major = float(np.sqrt(max(evals[0], 0))), float(np.sqrt(max(evals[1], 0)))
    length = major * np.sqrt(12)  # a uniform bar of length L has std L / sqrt(12)
    thick = minor * np.sqrt(12)
    vx, vy = evecs[:, 1]
    a = abs(np.degrees(np.arctan2(vy, vx))) % 180
    a = min(a, 180 - a)
    return length >= need and thick <= 2.0 * stroke + 2 and length >= 3 * thick and 18 < a < 72


def _outline_holes(holes: list[tuple[Box, float, float, int]], margin: int = 1) -> list[tuple[Box, float, float, int]]:
    """Drop holes nested inside another hole's box (the loop of an R written inside a breaker square)."""

    def inside(a: Box, b: Box) -> bool:
        return a != b and a[0] >= b[0] - margin and a[1] >= b[1] - margin and a[2] <= b[2] + margin and a[3] <= b[3] + margin

    return [h for h in holes if not any(inside(h[0], o[0]) and o[1] > h[1] for o in holes)]


def classify_shape(ink: np.ndarray, stroke: float) -> Shape:
    """Classify the ink of one mark (bool crop, tight around the mark)."""
    mask = ink.astype(bool)
    h, w = mask.shape
    if not mask.any() or min(h, w) < 2:
        return Shape("other", 0.6, why="empty")
    holes = _outline_holes(_holes(mask, max(6.0, 0.6 * stroke**2)))
    cnts, _ = cv2.findContours(mask.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    outer = max(cnts, key=cv2.contourArea)
    hull = cv2.convexHull(outer)
    solid = mask.sum() / max(1.0, cv2.contourArea(hull))  # ink over hull area: ~1 for a filled shape
    if solid > 0.7 and len(cv2.approxPolyDP(hull, 0.1 * cv2.arcLength(hull, True), True)) == 3:
        return Shape("load", 0.65, why="filled triangle (arrow)")

    if not holes:
        fill = mask.mean()
        if fill > 0.35:
            cnts, _ = cv2.findContours(mask.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            c = max(cnts, key=cv2.contourArea)
            area = cv2.contourArea(c)
            solidity = area / max(1.0, cv2.contourArea(cv2.convexHull(c)))
            approx = cv2.approxPolyDP(cv2.convexHull(c), 0.1 * cv2.arcLength(c, True), True)
            if solidity > 0.85 and len(approx) == 3:
                return Shape("load", 0.65, why="filled triangle (arrow)")
            circularity = 4 * np.pi * area / max(1.0, cv2.arcLength(c, True) ** 2)
            if max(h, w) <= 7 * stroke and circularity > 0.7:
                return Shape("other", 0.7, why="junction dot")
        bars = sorted(_bars(mask, stroke))
        if len(bars) >= 3 and bars[0][1] > bars[1][1] > bars[2][1]:
            return Shape("earth", 0.65, why="three shrinking bars")
        if len(bars) >= 3 and bars[0][1] < bars[1][1] < bars[2][1]:
            return Shape("earth", 0.55, why="three shrinking bars (upwards)")
        if len(bars) == 2 and min(b[1] for b in bars) >= 0.7 * max(b[1] for b in bars):
            return Shape("capacitor", 0.6, why="two parallel plates")
        if _diagonal(mask, stroke):
            return Shape("disconnector", 0.6, why="slanted blade, no closed shape")
        return Shape("unknown", 0.3, why="no rule matched")

    ux0, uy0 = min(b[0][0] for b in holes), min(b[0][1] for b in holes)
    ux1, uy1 = max(b[0][2] for b in holes), max(b[0][3] for b in holes)
    uw, uh = ux1 - ux0, uy1 - uy0
    aspect = max(uw, uh) / max(1, min(uw, uh))
    ring = max(2, int(stroke * 1.5))
    # ink inside the outline (writing, a sine, an arrow)
    core = mask[uy0 + ring : uy1 - ring, ux0 + ring : ux1 - ring]
    inner_ink = core.size > 0 and core.mean() > 0.03
    # ink outside the outline: a blade, earth bars
    outside = mask.copy()
    pad = ring + int(stroke)
    outside[max(0, uy0 - pad) : uy1 + pad, max(0, ux0 - pad) : ux1 + pad] = False
    small = max(uw, uh) <= 5 * stroke + 4
    below = mask[min(h, uy1 + pad) :, :]
    if below.shape[0] > stroke and len(_bars(below, stroke)) >= 1 and below.mean() > 0.02 and not small:
        return Shape("surge_arrester", 0.5, why="box over earth bars")
    if small and _diagonal(outside, stroke):
        return Shape("load_break_switch", 0.6, why="slanted blade with a small contact circle")
    if _diagonal(outside, stroke):
        return Shape("disconnector", 0.45, why="slanted blade beside a closed shape")
    exts = [hh[2] for hh in holes]
    rect = all(e > 0.86 for e in exts[:2])
    def tall(b: Box) -> bool:
        return (b[3] - b[1]) >= 2.5 * max(1, b[2] - b[0])

    if len(holes) == 2 and all(tall(hh[0]) for hh in holes) and aspect >= 2.0:
        return Shape("fuse", 0.6, why="narrow rectangle with the line through it")
    if len(holes) == 1 and aspect >= 2.2 and uw < uh and not inner_ink:
        return Shape("fuse", 0.55, why="narrow rectangle")
    if len(holes) >= 2:
        if rect and aspect >= 2.0:
            return Shape("fuse", 0.6, why="narrow rectangle with the line through it")
        if 1.4 <= aspect <= 3.0:
            return Shape("transformer", 0.65, why="two overlapping circles")
        if aspect < 1.4 and not rect:
            return Shape("current_transformer", 0.5, why="circle threaded on the line")
        return Shape("breaker" if rect else "unknown", 0.35, inner_ink, why=f"{len(holes)} holes")
    if holes[0][3] == 3 and not inner_ink:
        return Shape("load", 0.6, why="triangle (arrow) drawn in outline")
    if exts[0] < 0.8:
        return Shape("source", 0.5 if inner_ink else 0.35, inner_ink, why="circle" + (" with a mark inside" if inner_ink else ""))
    if aspect >= 2.0 and inner_ink:
        return Shape("rmu", 0.4, inner_ink, why="wide box with writing")
    return Shape("breaker", 0.6 if not inner_ink else 0.45, inner_ink, why="square box" + (" with a mark inside" if inner_ink else ""))


# a letter written inside a closed outline decides between look-alike symbols
INNER_LETTERS = {
    "circle": {"G": "generator", "M": "motor", "~": "source", "S": "source"},
    "box": {"R": "recloser", "S": "sectionaliser", "KWH": "meter", "M": "meter", "RMU": "rmu", "CSS": "rmu"},
}


def letter_class(shape: Shape, letters: str) -> str | None:
    t = "".join(ch for ch in letters.upper() if ch.isalnum() or ch == "~")
    if not t:
        return None
    if shape.cls in ("source", "generator", "motor", "relay"):
        if t.isdigit():
            return "relay"
        return INNER_LETTERS["circle"].get(t)
    if shape.cls in ("breaker", "rmu", "recloser", "meter"):
        return INNER_LETTERS["box"].get(t)
    return None
