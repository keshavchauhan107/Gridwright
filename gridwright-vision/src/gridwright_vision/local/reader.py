"""A mark reader with no language model: detector or shape rules + OCR + geometric text association.

It answers the same ``classify`` request a vision model answers (see ``recognise.read_marks``), so the voting,
wire tracing, fusion and build stages are unchanged, and it can sit in an ensemble next to vision models
(``SLDV_MODELS=local::detector,anthropic::claude-opus-5-5``). Per request:

1. **Symbols**: detections of the trained detector whose centre falls in a mark (several = several symbols in one
   mark). Without weights, or when nothing is detected, the shape rules classify the mark's ink.
2. **Writing**: every text group found by the ink stage is recognised by OCR (upscaled when small).
3. **Association**: each text goes to the nearest symbol mark (box gap, like the geometric label matching of KIEP);
   bus labels go to the nearest long line.
4. **Fusion**: shape class, designation keyword (``VCB-3`` -> breaker, ``PT`` -> voltage transformer) and a letter
   inside the outline (``G``, ``M``, ``R``, ``kWh``) are voted; the agreement becomes the reported confidence.

It never claims wiring (``connections`` is empty): wires are traced from the ink.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections import defaultdict
from typing import Any

import cv2
import numpy as np

from gridwright_vision import catalogue
from gridwright_vision.config import Settings
from gridwright_vision.diagram import Box
from gridwright_vision.labels import designation, family, keyword_class
from gridwright_vision.local.detector import Detection, Shape, YoloDetector, classify_shape, letter_class
from gridwright_vision.local.ocr import make_ocr
from gridwright_vision.ratings import parse
from gridwright_vision.vlm.client import Request, VisionError

log = logging.getLogger(__name__)

def _gap(a: Box, b: Box) -> float:
    dx = max(0, max(a[0], b[0]) - min(a[2], b[2]))
    dy = max(0, max(a[1], b[1]) - min(a[3], b[3]))
    return float(np.hypot(dx, dy))


def _line_thickness(ink: np.ndarray, box: Box) -> int:
    x0, y0, x1, y1 = box
    crop = ink[y0:y1, x0:x1]
    if crop.size == 0:
        return 0
    prof = crop.sum(axis=1 if (x1 - x0) >= (y1 - y0) else 0).astype(float)
    if prof.max() <= 0:
        return 0
    k = int(prof.argmax())
    thr = 0.5 * prof[k]
    a = b = k
    while a > 0 and prof[a - 1] >= thr:
        a -= 1
    while b < len(prof) - 1 and prof[b + 1] >= thr:
        b += 1
    return b - a + 1


def _groups(ink: np.ndarray, b: Box, stroke: float) -> list[Box]:
    """Ink of one mark split into groups with a tighter gap than the ink stage used (job pixels)."""
    from gridwright_vision.ink import _cluster, _components

    x0, y0, x1, y1 = b
    comps = [c for c, area in _components(ink[y0:y1, x0:x1]) if area >= max(4, stroke * stroke)]
    gap = max(2.0, 1.5 * stroke)
    near = lambda p, q: _gap(p, q) <= gap  # noqa: E731
    boxes = _cluster(comps, near)

    def nested(c: Box) -> bool:  # a sine inside a source circle, a letter inside a box: part of the outline
        return any(o != c and o[0] <= c[0] and o[1] <= c[1] and c[2] <= o[2] and c[3] <= o[3] for o in boxes)

    return [(x0 + c[0], y0 + c[1], x0 + c[2], y0 + c[3]) for c in boxes if not nested(c)]


def _text_hint(text: str) -> set[str]:
    """Classes a line of writing can belong to: the class its designation names, or its rating's equipment."""
    kw = keyword_class(text)
    if kw and catalogue.get(kw) and catalogue.SYMBOLS[kw].model != "bus":
        return {kw}
    r = parse(text)
    if r.get("kvar"):
        return {"capacitor"}
    if r.get("kva"):
        return {"transformer", "generator"}
    return set()


class LocalReader:
    """``VisionClient`` that reads marks with a detector/shape rules and OCR. Deterministic."""

    def __init__(self, settings: Settings | None = None, *, detector: YoloDetector | None = None, ocr=None) -> None:
        s = settings or Settings()
        self.usage: list[dict[str, Any]] = []
        self.ocr = ocr if ocr is not None else make_ocr(s.ocr)
        if detector is None and s.detector_weights:
            detector = YoloDetector(s.detector_weights, conf=s.detector_conf)
        self.detector = detector
        self._ocr_cache: dict[bytes, tuple[str, float]] = {}

    def _read(self, crop: np.ndarray) -> tuple[str, float]:
        key = hashlib.sha1(np.ascontiguousarray(crop).tobytes() + repr(crop.shape).encode()).digest()
        if key not in self._ocr_cache:
            self._ocr_cache[key] = self.ocr.read(crop)
        return self._ocr_cache[key]

    def ask(self, req: Request) -> dict[str, Any]:
        self.usage.append({"name": req.name, "model": req.model, "cached": False, "local": True})
        if req.name == "critic":
            return {"patches": []}
        if req.name != "classify":
            raise VisionError("the local reader works in hybrid mode only (no marks were found: use a vision model)")
        return self.classify(req)

    def _shape(self, img: np.ndarray, ink: np.ndarray, b: Box, stroke: float, *, loose: bool = False,
               text_h: float | None = None) -> Shape:  # fmt: skip
        """Shape rules on one box, with OCR to tell writing from symbols and to read a letter inside an outline."""
        x0, y0, x1, y1 = b
        shape = classify_shape(ink[y0:y1, x0:x1], stroke)
        wordlike = text_h is not None and (y1 - y0) <= 1.6 * text_h and (x1 - x0) >= 1.2 * (y1 - y0)
        if self.ocr.name != "none" and (loose or wordlike or shape.cls in ("unknown", "other")):
            text, conf = self._read(img[max(0, y0 - 2) : y1 + 2, max(0, x0 - 2) : x1 + 2])
            if conf >= 0.7 and sum(ch.isalnum() for ch in text) >= 2 and keyword_class(text) != shape.cls:
                return Shape("text", conf, why=f"writing: {text}")
        if shape.inner_ink and self.ocr.name != "none":
            m = max(2, int(stroke * 2))
            if x1 - x0 > 2 * m and y1 - y0 > 2 * m:
                text, conf = self._read(img[y0 + m : y1 - m, x0 + m : x1 - m])
                lc = letter_class(shape, text) if conf >= 0.4 else None
                if lc:
                    return Shape(lc, 0.7, True, why=f"{shape.why}; letter {text!r}")
        return shape

    @staticmethod
    def _fuse(shape: Shape, name: str | None, text: str) -> tuple[str, float]:
        """Vote the shape (or detection) against the designation keyword."""
        votes: dict[str, float] = defaultdict(float)
        if shape.cls not in ("unknown", "other", "text"):
            votes[shape.cls] += shape.confidence
        kw = keyword_class(name or "") or keyword_class(text)
        if kw and catalogue.get(kw) and catalogue.SYMBOLS[kw].model != "bus":
            votes[kw] += 0.9 if family(kw, shape.cls) else 0.7
        if not votes:
            return "unknown", 0.3
        cls, top = max(votes.items(), key=lambda t: t[1])
        return cls, min(0.95, top / max(1.0, sum(votes.values())))

    # ------------------------------------------------------------------------------------------------ classify
    def classify(self, req: Request) -> dict[str, Any]:
        meta = req.meta
        marks: dict[str, tuple[str, Box]] = meta["marks"]
        img = req.images[-1]  # the clean image (no numbered boxes drawn on it)
        stroke = float(meta.get("stroke", 3.0))
        ink = meta.get("ink")
        if ink is None:
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
            ink = cv2.threshold(gray, 0, 1, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1].astype(bool)
        loose = set(meta.get("loose", ()))

        # 1. symbols: per mark, its parts (sub-box in job pixels, shape)
        dets: list[Detection] = self.detector.detect(img) if self.detector else []
        text_h = float(np.median([t[3] - t[1] for t in meta.get("texts", [])])) if meta.get("texts") else 20.0
        parts: dict[str, list[tuple[Box, Shape]]] = {}
        inner_text: dict[str, list[tuple[Box, str]]] = defaultdict(list)  # writing found inside a mark
        pad = int(2 * stroke)
        for mid, (kind, b) in marks.items():
            if kind != "symbol":
                continue
            inside = [d for d in dets if b[0] - pad <= (d.box[0] + d.box[2]) / 2 <= b[2] + pad
                      and b[1] - pad <= (d.box[1] + d.box[3]) / 2 <= b[3] + pad]  # fmt: skip
            if inside:
                parts[mid] = [(d.box, Shape(d.cls, d.score, why="detector")) for d in inside]
                continue
            whole = self._shape(img, ink, b, stroke, loose=mid in loose)
            groups = _groups(ink, b, stroke)
            if len(groups) < 2:
                parts[mid] = [(b, whole)]
                continue
            # a mark holding several things (symbols drawn close together, writing inside the cluster)
            found = []
            for g in groups:
                sh = self._shape(img, ink, g, stroke, loose=True, text_h=text_h)
                if sh.cls == "text":
                    inner_text[mid].append((g, sh.why.removeprefix("writing: ")))
                elif sh.cls not in ("unknown", "other"):
                    found.append((g, sh))
            if len(found) >= 1 and not (len(found) == 1 and whole.cls not in ("unknown", "other")
                                        and whole.cls != "text" and not inner_text[mid]):  # fmt: skip
                parts[mid] = found
            else:
                parts[mid] = [(b, whole)]

        # 2. writing
        texts: list[tuple[Box, str, float]] = []
        for tb in meta.get("texts", []):
            x0, y0, x1, y1 = tb
            if x1 - x0 < 3 or y1 - y0 < 3:
                continue
            text, conf = self._read(img[max(0, y0 - 2) : y1 + 2, max(0, x0 - 2) : x1 + 2])
            if text and conf >= 0.3:
                texts.append((tb, text, conf))

        # 3. association: each line of writing goes to the nearest symbol part. Writing that names a class (a
        #    designation keyword such as DT/VCB/CAP, or a rating unit such as kVAr/kVA) goes to the nearest part
        #    whose shape fits it, when one is within reach: on a dense sheet a transformer's label can touch the
        #    capacitor drawn beside it, and must not rename that capacitor.
        targets = [(mid, k, box) for mid, ps in parts.items() for k, (box, sh) in enumerate(ps)
                   if sh.cls not in ("other", "text")]  # fmt: skip
        line_ids = [mid for mid in marks if marks[mid][0] == "line"]
        owned: dict[tuple[str, int], list[tuple[Box, str]]] = defaultdict(list)
        line_text: dict[str, list[tuple[Box, str]]] = defaultdict(list)
        free: list[tuple[Box, str]] = []
        for tb, text in [(tb, t) for tb, t, _ in texts] + [(g, t) for ts in inner_text.values() for g, t in ts]:
            th = tb[3] - tb[1]
            limit = max(4.0 * th, 10 * stroke)
            if line_ids and re.search(r"\b(BUS|B/B|BUSBAR)\b", text.upper()):
                line_text[min(line_ids, key=lambda i: _gap(tb, marks[i][1]))].append((tb, text))
                continue
            near = [t for t in targets if _gap(tb, t[2]) <= limit]
            best = min(near, key=lambda t: _gap(tb, t[2]), default=None)
            hint = _text_hint(text)
            if best is not None and hint:
                fitting = [t for t in near if any(family(c, parts[t[0]][t[1]][1].cls) for c in hint)]
                if fitting:
                    best = min(fitting, key=lambda t: _gap(tb, t[2]))
            if best is not None:
                owned[(best[0], best[1])].append((tb, text))
            else:
                free.append((tb, text))

        # 4. fusion
        out_marks: list[dict[str, Any]] = []
        for mid, (kind, b) in marks.items():
            if kind != "symbol":
                continue
            ps = parts[mid]
            if all(sh.cls in ("other", "text") for _, sh in ps):
                sh = ps[0][1]
                out_marks.append({"id": mid, "kind": sh.cls, "symbols": [], "confidence": sh.confidence})
                continue
            vertical = (b[3] - b[1]) >= (b[2] - b[0])
            order = sorted(range(len(ps)), key=lambda k: (ps[k][0][1] + ps[k][0][3]) if vertical else (ps[k][0][0] + ps[k][0][2]))
            syms, confs = [], []
            for k in order:
                box, sh = ps[k]
                own = sorted(owned.get((mid, k), []), key=lambda t: (t[0][1], t[0][0]))
                text = " ".join(t for _, t in own)
                name = designation(own[0][1]) if own else None
                cls, conf = self._fuse(sh, name, text)
                syms.append({"class": cls, "name": name, "text": text, "normally_open": False})
                confs.append(conf)
            out_marks.append({"id": mid, "kind": "symbol", "symbols": syms, "confidence": round(min(confs), 3)})

        lines = []
        for lid in line_ids:
            b = marks[lid][1]
            label = " ".join(t for _, t in sorted(line_text.get(lid, []), key=lambda t: t[0][1])) or None
            thick = _line_thickness(ink, b)
            is_bus = bool(label and re.search(r"\b(BUS|B/B|BUSBAR)\b", label.upper())) or thick >= 1.8 * stroke
            lines.append({"id": lid, "is_busbar": is_bus, "label": label, "kv": parse(label or "").get("kv")})

        volts: set[float] = set()
        for _, text, _ in texts:
            r = parse(text)
            volts.update(v for v in [r.get("kv"), *(r.get("kv_ratio") or [])] if v)
        title = next((t for _, t in free if re.search(r"(?i)\b(SLD|SINGLE[ -]LINE|DIAGRAM|SCHEME|LAYOUT)\b", t)), None)
        return {"title": title, "voltages_kv": sorted(volts, reverse=True), "marks": out_marks, "lines": lines,
                "connections": [], "missed": []}  # fmt: skip

