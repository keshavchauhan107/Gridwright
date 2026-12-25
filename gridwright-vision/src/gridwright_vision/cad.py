"""Clean raster renders of the symbol catalogue (a PNG exported from the SLD editor, a screenshot of it, a
print-to-image): read by geometry, not by a model.

A render is not a sketch: every symbol is the catalogue's own drawing at one scale. So the reader

1. finds the scale (pixels per diagram unit) as the one at which the catalogue's symbols fit the ink best;
2. finds every symbol by matching the catalogue templates (each kind, each turn/mirror that looks different):
   the template's strokes must be covered by ink and the band just beside the strokes must be empty; writing
   drawn over a symbol (the labels' white halo cuts strokes) is tolerated where writing is;
3. removes the symbols and takes what is left apart: long thick straight runs are busbars, long thin ones wires
   (runs broken by a label drawn across them are joined again), filled discs junction dots, the rest writing;
4. reads the writing line by line with OCR and groups lines under each other into label blocks.

The result is a ``Scene`` in diagram units, finished by the same code as a vector drawing (``scene.py``).
"""

from __future__ import annotations

import logging
import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from functools import cache
from typing import Any

import cv2
import numpy as np

from gridwright_vision.diagram import Issue
from gridwright_vision.scene import Bar, Label, Placed, Scene
from gridwright_vision.sld import MAPPED, symbols, transform
from gridwright_vision.vector import IDENTITY, flatten

log = logging.getLogger(__name__)
XY = tuple[float, float]
_ORIENTATIONS = [(rot, mirror) for mirror in (False, True) for rot in (0, 90, 180, 270)]
MIN_COVER = 0.90  # of a template's strokes on ink
MIN_HIDDEN_COVER = 0.97  # ... counting strokes hidden under writing, for a symbol a label was drawn across
MIN_REAL_COVER = 0.62  # of them on ink itself
MIN_OCCLUDED_COVER = 0.80  # a symbol partly hidden by writing still shows this much of its strokes
MAX_SPILL = 0.30  # of the band beside the strokes that may hold ink
MIN_SCORE = 0.72
TILE = 3072
MIN_SCALE = 0.3  # pixels per unit below which symbols are a few pixels and cannot be told apart


# ---------------------------------------------------------------- catalogue templates
@cache
def _strokes(kind: str) -> tuple[tuple[tuple[XY, ...], bool, bool], ...]:
    """A symbol's strokes in its own coordinates: (points, closed, filled). Curves are polylines."""
    entry = symbols()[kind]
    root = ET.fromstring(f"<g>{entry['svg']}</g>")
    out: list[tuple[tuple[XY, ...], bool, bool]] = []
    for p in flatten(root, IDENTITY, {}):
        if True:
            if p.tag == "text":
                continue
            if p.tag == "ellipse":
                (x0, _), (x1, _), (_, y0), (_, y1) = p.pts
                cx, cy, rx, ry = (x0 + x1) / 2, (y0 + y1) / 2, abs(x1 - x0) / 2, abs(y1 - y0) / 2
                n = 72
                pts = tuple((cx + rx * math.cos(2 * math.pi * k / n), cy + ry * math.sin(2 * math.pi * k / n)) for k in range(n))
                out.append((pts, True, p.filled))
            elif p.tag in ("rect", "polygon"):
                out.append((tuple(p.pts), True, p.filled))
            else:
                out.append((tuple(p.pts), False, p.filled))
    return tuple(out)


@cache
def _letters(kind: str) -> tuple[tuple[XY, float, int], ...]:
    """A symbol's own letters: (middle of the text, font size, number of letters), in its own coordinates."""
    root = ET.fromstring(f"<g>{symbols()[kind]['svg']}</g>")
    out = []
    for p in flatten(root, IDENTITY, {}):
        if p.tag != "text":
            continue
        size = p.size or 9.0
        n = max(1, len(p.text))
        x, y = p.pts[0]
        mid_x = x if p.anchor == "middle" else x + 0.3 * size * n * (1 if p.anchor == "start" else -1)
        out.append(((mid_x, y - 0.35 * size), size, n))
    return tuple(out)


@dataclass
class Template:
    kind: str
    rot: int
    mirror: bool
    strokes: np.ndarray  # uint8 0/1: the symbol's ink
    band: np.ndarray  # uint8 0/1: just beside the strokes, must be (mostly) empty
    erase: np.ndarray  # uint8 0/1: strokes and the inside of closed shapes
    origin: XY  # pixel of the hotspot inside the template
    box: tuple[float, float, float, float]  # of the symbol, diagram units relative to the hotspot
    ink: int = 0
    band_px: int = 0


def template(kind: str, rot: int, mirror: bool, s: float) -> Template | None:
    placement = {"at": (0.0, 0.0), "rot": rot, "mirror": mirror, "scale": 1.0}
    polys = [([transform(q, placement) for q in pts], closed, filled) for pts, closed, filled in _strokes(kind)]
    if not polys:
        return None
    xs = [x for pts, _, _ in polys for x, _ in pts]
    ys = [y for pts, _, _ in polys for _, y in pts]
    x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
    reach = max(2, math.ceil(1.6 * s) + 2)  # the band's outer edge
    pad = reach + 2
    w = math.ceil((x1 - x0) * s) + 2 * pad + 1
    h = math.ceil((y1 - y0) * s) + 2 * pad + 1
    strokes = np.zeros((h, w), np.uint8)
    erase = np.zeros((h, w), np.uint8)
    th = max(1, round(s))
    for pts, closed, filled in polys:
        # a stroke centred on coordinate c covers [c - s/2, c + s/2): its middle pixel is c - 0.5
        arr = np.array([[((x - x0) * s + pad - 0.5) * 16, ((y - y0) * s + pad - 0.5) * 16] for x, y in pts]).round().astype(np.int32)
        if filled:
            cv2.fillPoly(strokes, [arr], 1, lineType=cv2.LINE_8, shift=4)
        cv2.polylines(strokes, [arr], closed, 1, thickness=th, lineType=cv2.LINE_8, shift=4)
    near = cv2.dilate(strokes, np.ones((3, 3), np.uint8))
    far = cv2.dilate(strokes, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * reach + 1, 2 * reach + 1)))
    band = (far & ~cv2.dilate(near, np.ones((3, 3), np.uint8)) & 1).astype(np.uint8)
    # what belongs to the symbol: its strokes (a little wider) and its own letters (~ in a source, G in a
    # generator). Not the whole inside of its outlines: a label of a neighbour may be written across it.
    erase = cv2.dilate(strokes, np.ones((5, 5), np.uint8))
    for (tx, ty), size, n in _letters(kind):
        p0 = transform((tx, ty), placement)
        cx, cy = (p0[0] - x0) * s + pad, (p0[1] - y0) * s + pad
        r = int(math.ceil(max(0.75 * size * s, 0.35 * size * s * n))) + 2
        cv2.rectangle(erase, (int(cx - r), int(cy - r)), (int(cx + r), int(cy + r)), 1, -1)
    erase = erase.astype(np.uint8)
    return Template(kind, rot, mirror, strokes, band, erase, ((0 - x0) * s + pad, (0 - y0) * s + pad), (x0, y0, x1, y1),
                    int(strokes.sum()), int(band.sum()))  # fmt: skip


def templates(kinds: list[str], s: float, turns: bool = True) -> list[Template]:
    """One template per kind and per turn/mirror that looks different."""
    out: list[Template] = []
    for kind in kinds:
        seen: list[np.ndarray] = []
        for rot, mirror in _ORIENTATIONS if turns else [(0, False)]:
            t = template(kind, rot, mirror, s)
            if t is None or t.ink < 12:
                continue
            if any(m.shape == t.strokes.shape and int(np.count_nonzero(m != t.strokes)) <= max(2, t.ink // 50) for m in seen):
                continue  # the same picture as a turn already kept (a fuse upside down is a fuse)
            seen.append(t.strokes)
            out.append(t)
    return out


# ---------------------------------------------------------------- ink
def binarise(gray: np.ndarray) -> np.ndarray:
    """Ink (uint8 0/1) of a clean render: anything clearly darker than the paper, thin grey lines included."""
    paper = int(np.percentile(gray[:: max(1, gray.shape[0] // 400), :: max(1, gray.shape[1] // 400)], 90))
    return (gray < max(60, paper - 70)).astype(np.uint8)


def looks_rendered(gray: np.ndarray) -> bool:
    """A computer render: flat paper and (almost) no mid tones apart from the edges of strokes."""
    sample = gray[:: max(1, gray.shape[0] // 600), :: max(1, gray.shape[1] // 600)]
    paper = float(np.percentile(sample, 90))
    flat = float(np.mean(np.abs(sample.astype(np.float32) - paper) < 6))
    dark = float(np.mean(sample < paper - 70))
    return paper > 200 and flat > 0.80 and flat + dark > 0.93


def stroke_px(ink: np.ndarray) -> float:
    """Width of the thin strokes: the most common short run of ink across a row or a column."""
    counts = np.zeros(40, np.int64)
    step = max(1, ink.shape[0] // 1500)
    for row in ink[::step]:
        d = np.diff(np.concatenate(([0], row, [0])).astype(np.int8))
        runs = np.flatnonzero(d == -1) - np.flatnonzero(d == 1)
        runs = runs[runs < 40]
        counts += np.bincount(runs, minlength=40)[:40]
    counts[0] = 0
    return float(np.argmax(counts)) if counts.any() else 1.0


def _busy_window(ink: np.ndarray, size: int = 1800) -> tuple[int, int, int, int]:
    """The window with the most ink (for finding the scale without scanning a huge sheet)."""
    h, w = ink.shape
    if h <= size and w <= size:
        return 0, 0, w, h
    small = cv2.resize(ink.astype(np.float32), (max(1, w // 16), max(1, h // 16)), interpolation=cv2.INTER_AREA)
    k = (max(1, min(size, w) // 16), max(1, min(size, h) // 16))
    box = cv2.boxFilter(small, -1, k, normalize=False, anchor=(0, 0))
    y, x = np.unravel_index(int(np.argmax(box)), box.shape)
    x0, y0 = min(x * 16, max(0, w - size)), min(y * 16, max(0, h - size))
    return int(x0), int(y0), int(min(w, x0 + size)), int(min(h, y0 + size))


def _scores(ink: np.ndarray, soft: np.ndarray, wide: np.ndarray | None, t: Template) -> tuple[np.ndarray, np.ndarray]:
    """(score, real cover) maps of a template over a tile; position = the template's top-left pixel.
    ``wide`` (ink plus where writing hides it) is None when strokes must be on ink itself."""
    th, tw = t.strokes.shape
    if ink.shape[0] < th or ink.shape[1] < tw:
        return np.zeros((1, 1), np.float32), np.zeros((1, 1), np.float32)
    real = cv2.matchTemplate(soft, t.strokes, cv2.TM_CCORR) / max(1, t.ink)
    if float(real.max()) < MIN_REAL_COVER:
        return np.zeros((1, 1), np.float32), np.zeros((1, 1), np.float32)
    cover = real if wide is None else cv2.matchTemplate(wide, t.strokes, cv2.TM_CCORR) / max(1, t.ink)
    spill = cv2.matchTemplate(ink, t.band, cv2.TM_CCORR) / max(1, t.band_px)
    score = cover - spill
    need = MIN_COVER if wide is None else MIN_HIDDEN_COVER
    score[(cover < need) | (real < MIN_REAL_COVER) | (spill > MAX_SPILL)] = 0.0
    return score, real


GRID = 10.0  # the editor snaps symbols, busbars and wires to this many diagram units


def grid_candidates(ink: np.ndarray, guess: float, lo: float, hi: float) -> list[tuple[float, float]]:
    """[(pixels per unit, fit 0..1)] between ``lo`` and ``hi`` from the grid, best fit first: wires and busbars
    are drawn on multiples of ``GRID`` units, so the positions of the straight runs repeat with one period. The
    whole drawing is the ruler, so a candidate is exact to a fraction of a percent. A period that fits also fits
    at a half and a third (and at the double when every line is on an even grid line): the caller keeps the range
    narrow where the stroke width allows, and lets the symbols decide otherwise."""
    long_px = max(8, round(8.5 * guess))
    xs = sorted({round(r[0], 1) for r in _runs(cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((long_px, 1), np.uint8)), False)})
    ys = sorted({round(r[0], 1) for r in _runs(cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((1, long_px), np.uint8)), True)})
    axes = [np.array(v[:: max(1, len(v) // 500)], np.float64) for v in (xs, ys) if len(v) >= 3]
    if not axes:
        return []
    cands = np.geomspace(lo, hi, max(600, int(math.log(hi / lo) / 0.0004)))
    total = np.zeros(len(cands))
    for pos in axes:
        for i in range(0, len(cands), 1500):  # in slices: thousands x 500 complex numbers at once is a lot
            phase = 2j * np.pi * pos[None, :] / (GRID * cands[i : i + 1500, None])
            total[i : i + 1500] += np.abs(np.exp(phase).sum(axis=1)) / len(pos)
    total /= len(axes)
    top = float(total.max())
    peaks: list[tuple[float, float]] = []
    for i in np.argsort(-total)[:4000]:
        v = float(total[i])
        if v < max(0.2, top - 0.3):
            break
        if (i > 0 and total[i - 1] > v) or (i + 1 < len(total) and total[i + 1] > v):
            continue  # not a local maximum
        sc = float(cands[i])
        if all(abs(sc / p - 1) > 0.012 for p, _ in peaks):
            peaks.append((sc, v))
        if len(peaks) >= 6:
            break
    return peaks


def find_scale(ink: np.ndarray, soft: np.ndarray, kinds: list[str], guess: float) -> tuple[float, float, str]:
    """(pixels per unit, evidence, how).

    A render's thin strokes are one unit wide, so two or more pixels of stroke pin the scale to that width give or
    take half a pixel, and the grid then gives it exactly. With one-pixel strokes the scale can be anything below
    1.5, the grid's candidates include halves and doubles, and the symbols decide: the scale at which whole
    catalogue symbols sit exactly on the most ink of the busiest part of the drawing."""
    x0, y0, x1, y1 = _busy_window(ink, 1400)
    win, wsoft = np.ascontiguousarray(ink[y0:y1, x0:x1]), np.ascontiguousarray(soft[y0:y1, x0:x1])
    tried: dict[float, float] = {}

    def at(sc: float) -> float:
        sc = round(sc, 4)
        if sc not in tried:
            total = 0.0
            for h in find_symbols(win, wsoft, None, templates(kinds, sc, turns=False)):
                if h.score < 0.93:
                    continue  # only whole symbols, cleanly
                th, tw = h.t.strokes.shape
                part = win[h.y : h.y + th, h.x : h.x + tw]
                total += float((part & h.t.strokes[: part.shape[0], : part.shape[1]]).sum())  # strokes exactly on ink
            tried[sc] = total
        return tried[sc]

    # a measured width of two pixels can be a one-unit stroke at any scale from 1 to 2.5 (grey edges count as ink)
    lo, hi = (max(MIN_SCALE, 0.48 * guess), guess + 0.6) if guess >= 2 else (MIN_SCALE, 1.6)
    cands: list[float] = []
    for sc, _fit in grid_candidates(ink, guess, lo, hi):
        snapped = round(sc * 4) / 4  # exports are made at whole and quarter scales
        cands.append(snapped if abs(snapped - sc) <= 0.004 * sc else sc)
    how = "grid"
    if guess >= 2 and guess not in cands:
        cands.append(guess)
    if not cands:
        cands, how = [guess * f for f in np.arange(0.7, 1.31, 0.05)], "symbols"
    top = max(cands, key=at)
    if at(top) <= 0:
        return (guess if guess >= 2 else float(cands[0])), 0.0, "stroke" if guess >= 2 else how
    # A half or a third of the true scale also fits the grid, and its small templates match in many places; the
    # true scale is the largest one with real evidence. Among scales within a few percent of it that fit about
    # as well, the stroke width (then a round scale) is the plain answer.
    best = max(sc for sc in cands if at(sc) >= 0.3 * at(top))
    close = [sc for sc in cands if abs(sc / best - 1) <= 0.03 and at(sc) >= 0.97 * at(best)]
    best = min(close, key=lambda sc: (abs(sc - guess) > 1e-6 if guess >= 2 else False, abs(sc * 4 - round(sc * 4)), -at(sc)))
    return float(best), float(at(best)), how


# ---------------------------------------------------------------- symbols
@dataclass
class Hit:
    t: Template
    x: int  # top-left pixel of the template in the image
    y: int
    score: float
    real: float


def find_symbols(ink: np.ndarray, soft: np.ndarray, wide: np.ndarray | None, tpls: list[Template]) -> list[Hit]:
    h, w = ink.shape
    hits: list[Hit] = []
    margin = max((max(t.strokes.shape) for t in tpls), default=0) + 4
    rows = np.flatnonzero(ink.any(axis=1))
    cols = np.flatnonzero(ink.any(axis=0))
    if not len(rows) or not tpls:
        return []
    for ty in range(max(0, int(rows[0]) - margin), min(h, int(rows[-1]) + margin), TILE):
        for tx in range(max(0, int(cols[0]) - margin), min(w, int(cols[-1]) + margin), TILE):
            y1, x1 = min(h, ty + TILE + margin), min(w, tx + TILE + margin)
            tile = ink[ty:y1, tx:x1]
            if not tile.any():
                continue
            tsoft, twide = soft[ty:y1, tx:x1], (None if wide is None else wide[ty:y1, tx:x1])
            for t in tpls:
                score, real = _scores(tile, tsoft, twide, t)
                if score.shape == (1, 1) or float(score.max()) < MIN_SCORE:
                    continue
                peak = (score >= MIN_SCORE) & (score >= cv2.dilate(score, np.ones((7, 7), np.uint8)) - 1e-6)
                for py, px in zip(*np.nonzero(peak), strict=True):
                    if py >= TILE or px >= TILE:  # the next tile owns it
                        continue
                    hits.append(Hit(t, tx + int(px), ty + int(py), float(score[py, px]), float(real[py, px])))
    return pick(hits)


def pick(hits: list[Hit], fixed: list[Hit] | None = None) -> list[Hit]:
    """Of candidates drawn over the same ink, keep one. Where candidates overlap, the better fit wins; of two that
    fit alike, the one that explains more ink (a load switch is a disconnector plus a ring: both fit a load
    switch, only the smaller fits a disconnector). ``fixed``: symbols already accepted; nothing may overlap them.
    Returns the newly kept ones."""
    most = max((k.t.ink for k in hits), default=1)
    hits = sorted(hits, key=lambda k: (-(k.score + 0.04 * k.t.ink / most), k.t.kind))
    kept: list[Hit] = []
    grid: dict[tuple[int, int], list[Hit]] = {}
    cell = max(32, max((max(k.t.strokes.shape) for k in [*hits, *(fixed or [])]), default=0) + 4)

    def put(k: Hit) -> None:
        th, tw = k.t.strokes.shape
        grid.setdefault(((k.x + tw // 2) // cell, (k.y + th // 2) // cell), []).append(k)

    for k in fixed or []:
        put(k)
    for k in hits:
        th, tw = k.t.strokes.shape
        box = (k.x, k.y, k.x + tw, k.y + th)
        clash = False
        for cx in range(box[0] // cell - 1, box[2] // cell + 2):
            for cy in range(box[1] // cell - 1, box[3] // cell + 2):
                for o in grid.get((cx, cy), ()):
                    oh, ow = o.t.strokes.shape
                    ix = min(box[2], o.x + ow) - max(box[0], o.x)
                    iy = min(box[3], o.y + oh) - max(box[1], o.y)
                    if ix > 0 and iy > 0:
                        # overlapping boxes are the same ink only when their strokes coincide
                        a = k.t.strokes[max(0, o.y - k.y) : max(0, o.y - k.y) + iy, max(0, o.x - k.x) : max(0, o.x - k.x) + ix]
                        b = o.t.erase[max(0, k.y - o.y) : max(0, k.y - o.y) + iy, max(0, k.x - o.x) : max(0, k.x - o.x) + ix]
                        hh, ww = min(a.shape[0], b.shape[0]), min(a.shape[1], b.shape[1])
                        if hh > 0 and ww > 0 and int((a[:hh, :ww] & b[:hh, :ww]).sum()) > 0.35 * k.t.ink:
                            clash = True
                            break
                if clash:
                    break
            if clash:
                break
        if clash:
            continue
        kept.append(k)
        put(k)
    return kept


# ---------------------------------------------------------------- lines, dots, writing
def _runs(mask: np.ndarray, horizontal: bool) -> list[tuple[float, float, float, float]]:
    """Straight runs of a mask as (position across, start, end, thickness), in pixels."""
    n, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    out = []
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        # thickness = ink per unit of length: a wire with a blob on it (a filled arrow, a dot) is still thin
        if horizontal:
            out.append((y + h / 2, float(x), float(x + w), min(float(h), area / max(1, w))))
        else:
            out.append((x + w / 2, float(y), float(y + h), min(float(w), area / max(1, h))))
    return out


def _join_runs(runs: list[tuple[float, float, float, float]], covered, max_gap: float) -> list[tuple[float, float, float, float]]:
    """Join runs on one line when the gap between them is short and hidden (``covered(pos, a, b)``)."""
    out: list[tuple[float, float, float, float]] = []
    open_runs: list[tuple[float, float, float, float]] = []  # the last run of each line still being built
    for r in sorted(runs, key=lambda r: (round(r[0]), r[1])):
        joined = False
        for i, cur in enumerate(open_runs):
            gap = r[1] - cur[2]
            if abs(r[0] - cur[0]) <= 1.0 and 0 <= gap <= max_gap and covered(cur[0], cur[2], r[1]):
                open_runs[i] = (cur[0], cur[1], r[2], max(cur[3], r[3]))
                joined = True
                break
        if not joined:
            # runs far above are finished
            done = [c for c in open_runs if r[0] - c[0] > 2.0]
            out += done
            open_runs = [c for c in open_runs if r[0] - c[0] <= 2.0]
            open_runs.append(r)
    return out + open_runs


def read_cad(image: np.ndarray, *, kinds: list[str] | None = None, ocr: Any = None, scale: float | None = None,
             force: bool = False, tolerant: bool = True, turns: bool = True) -> tuple[Scene, dict[str, Any]]:
    """(scene, facts) of a clean render. ``kinds``: the catalogue kinds to look for (default: the kinds the
    platform draws network devices with). ``facts['usable']`` says whether the image was a render of the catalogue."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    ink = binarise(gray)
    kinds = kinds or [k for k in MAPPED if k in symbols()]
    facts: dict[str, Any] = {"rendered": looks_rendered(gray), "kinds": len(kinds)}
    scene = Scene(tee_needs_dot=True, text_from_ocr=True)
    if not ink.any() or (not facts["rendered"] and not force):  # a photo or a pencil sketch: not for this reader
        facts["usable"] = False
        return scene, facts
    soft = cv2.dilate(ink, np.ones((3, 3), np.uint8))
    guess = stroke_px(ink)
    if scale:
        s, fit, how = scale, 0.0, "given"
    else:
        s, fit, how = find_scale(ink, soft, kinds, guess)
    facts.update(stroke_px=guess, scale=round(float(s), 4), scale_fit=round(float(fit), 3), scale_from=how)
    unit = s  # pixels per diagram unit

    # writing-like ink: small pieces that are not long straight runs; a label's halo cuts what it is drawn over
    long_px = max(6, round(8.5 * unit))
    lines0 = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((1, long_px), np.uint8)) | cv2.morphologyEx(
        ink, cv2.MORPH_OPEN, np.ones((long_px, 1), np.uint8))  # fmt: skip
    rest = ink & ~cv2.dilate(lines0, np.ones((3, 3), np.uint8)) & 1
    n, lab, stats, _ = cv2.connectedComponentsWithStats(rest.astype(np.uint8), connectivity=8)
    small = np.zeros(n, bool)
    glyph = max(4.0, 9.5 * unit)
    small[1:] = (stats[1:, cv2.CC_STAT_WIDTH] <= glyph) & (stats[1:, cv2.CC_STAT_HEIGHT] <= glyph)
    writing0 = small[lab].astype(np.uint8)
    halo = max(1, math.ceil(1.6 * unit))
    wide = soft | cv2.dilate(writing0, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * halo + 3, 2 * halo + 3)))

    import time

    clock = time.monotonic()
    took: dict[str, float] = {}

    def lap(name: str) -> None:
        nonlocal clock
        now = time.monotonic()
        took[name] = round(took.get(name, 0.0) + now - clock, 2)
        clock = now

    tpls = templates(kinds, unit, turns=False)
    hits = find_symbols(ink, soft, None, tpls)  # upright symbols, strokes fully on ink
    lap("symbols")
    facts["templates"] = len(tpls)

    def without(found: list[Hit]) -> np.ndarray:
        """The ink without the symbols found. Writing drawn across a symbol stays: with the symbol's exact strokes
        set aside, a small piece of ink (a glyph) that lies mostly outside them is writing; the editor draws each
        label over a white halo, so a glyph is never fused with the stroke it crosses."""
        zone = np.zeros_like(ink)
        lines = np.zeros_like(ink)
        for k in found:
            th, tw = k.t.strokes.shape
            ax0, ay0 = max(0, k.x), max(0, k.y)
            ax1, ay1 = min(zone.shape[1], k.x + tw), min(zone.shape[0], k.y + th)
            zone[ay0:ay1, ax0:ax1] |= k.t.erase[ay0 - k.y : ay1 - k.y, ax0 - k.x : ax1 - k.x]
            lines[ay0:ay1, ax0:ax1] |= k.t.strokes[ay0 - k.y : ay1 - k.y, ax0 - k.x : ax1 - k.x]
        apart = ink & ~cv2.dilate(lines, np.ones((3, 3), np.uint8)) & 1
        m, lab2, st2, _ = cv2.connectedComponentsWithStats(apart.astype(np.uint8), connectivity=8)
        glyph_like = (st2[:, cv2.CC_STAT_WIDTH] <= glyph) & (st2[:, cv2.CC_STAT_HEIGHT] <= glyph)
        inside = np.bincount(lab2[zone.astype(bool)], minlength=m).astype(np.float64)
        # a piece of the symbol itself lies wholly in its zone; a glyph (even one over the symbol) reaches out
        on_symbol = inside >= 0.9 * np.maximum(1, st2[:, cv2.CC_STAT_AREA])
        keep = glyph_like & ~on_symbol
        keep[0] = False
        writing = keep[lab2].astype(np.uint8)
        return (ink & ~(zone & ~writing & 1) & 1).astype(np.uint8)

    long_k = np.ones((1, long_px), np.uint8)
    thick = max(2.0, 2.1 * unit) if unit >= 0.9 else 2.0

    def lines_of(erased: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        return cv2.morphologyEx(erased, cv2.MORPH_OPEN, long_k), cv2.morphologyEx(erased, cv2.MORPH_OPEN, long_k.T)

    erased = without(hits)
    hmask, vmask = lines_of(erased)

    if turns:  # turned and mirrored symbols: looked for only where a wire ends on nothing
        ends = _loose_ends(hmask, vmask, hits, unit, thick)
        facts["loose_wire_ends"] = len(ends)
        if ends:
            turned = [t for t in templates(kinds, unit, turns=True) if (t.rot, t.mirror) != (0, False)]
            reach = max((max(t.strokes.shape) for t in turned), default=0) + 8
            cands: list[Hit] = []
            seen: set[tuple[int, int]] = set()
            for ex, ey in ends:
                cell = (ex // reach, ey // reach)
                if cell in seen:
                    continue
                seen.add(cell)
                wx0, wy0 = max(0, cell[0] * reach - reach), max(0, cell[1] * reach - reach)
                wx1, wy1 = min(ink.shape[1], wx0 + 3 * reach), min(ink.shape[0], wy0 + 3 * reach)
                win = np.ascontiguousarray(erased[wy0:wy1, wx0:wx1])  # a turned symbol's leads are still in it
                if not win.any():
                    continue
                for k in find_symbols(win, cv2.dilate(win, np.ones((3, 3), np.uint8)), None, turned):
                    k.x += wx0
                    k.y += wy0
                    cands.append(k)
            got = pick(cands, hits)  # windows overlap: one of each, none over a symbol already found
            facts["turned_symbols"] = len(got)
            if got:
                hits += got
                erased = without(hits)
                hmask, vmask = lines_of(erased)
    lap("turned")

    if tolerant:  # symbols a label was drawn across: most of the strokes on ink, the rest under writing
        lsoft = cv2.dilate(erased, np.ones((3, 3), np.uint8))
        more = [k for k in find_symbols(erased, lsoft, lsoft | (wide & ~soft & 1), tpls) if k.real >= MIN_OCCLUDED_COVER]
        more = pick(more, hits)
        facts["occluded_symbols"] = len(more)
        if more:
            hits += more
            erased = without(hits)
            hmask, vmask = lines_of(erased)
        lap("occluded")

    lap("turned")
    # The image starts on a whole diagram unit (the export's view box) and everything is drawn on whole units, so
    # at one and a half pixels per unit or more a measured position is rounded to the unit it was drawn on.
    def u(v: float) -> float:
        return float(round(v)) if unit >= 1.5 else round(v * 2) / 2

    for k in hits:
        # the template's strokes are drawn half a pixel before their coordinate (see ``template``)
        at = (u((k.x + k.t.origin[0] + 0.5) / unit), u((k.y + k.t.origin[1] + 0.5) / unit))
        bx = k.t.box
        scene.symbols.append(Placed(k.t.kind, at, k.t.rot, k.t.mirror, 1.0,
                                    (at[0] + bx[0], at[1] + bx[1], at[0] + bx[2], at[1] + bx[3]), confidence=round(min(1.0, k.real), 3)))  # fmt: skip

    line_mask = cv2.dilate(hmask | vmask, np.ones((3, 3), np.uint8))
    # junction dots: discs wider than a busbar is thick
    d = max(3, round(5.2 * unit))
    discs = cv2.morphologyEx(erased, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (d, d)))
    nd, _, dstats, dcent = cv2.connectedComponentsWithStats(discs, connectivity=8)
    dot_mask = np.zeros_like(ink)
    for i in range(1, nd):
        w_, h_ = dstats[i, cv2.CC_STAT_WIDTH], dstats[i, cv2.CC_STAT_HEIGHT]
        if max(w_, h_) <= 9.5 * unit + 2 and min(w_, h_) >= 0.5 * max(w_, h_):
            cx, cy = dcent[i]
            scene.dots.append((round(cx / unit * 2) / 2, round(cy / unit * 2) / 2))
            cv2.circle(dot_mask, (int(round(cx)), int(round(cy))), int(math.ceil(4.2 * unit)) + 1, 1, -1)

    text_ink = erased & ~line_mask & ~dot_mask & 1
    # writing: lines of glyphs
    kx = max(3, round(4.0 * unit))
    blobs = cv2.dilate(text_ink, np.ones((1, 2 * kx + 1), np.uint8))
    nt, _, tstats, _ = cv2.connectedComponentsWithStats(blobs, connectivity=8)
    text_boxes: list[tuple[int, int, int, int]] = []
    for i in range(1, nt):
        x, y, w_, h_, _area = tstats[i]
        x, w_ = x + kx, w_ - 2 * kx
        if w_ < 1 or h_ < max(3, 2.5 * unit) or h_ > 14 * unit + 4:
            continue
        if int(text_ink[y : y + h_, x : x + w_].sum()) < max(6, 4 * unit * unit):
            continue
        text_boxes.append((int(x), int(y), int(x + w_), int(y + h_)))
    text_cover = np.zeros_like(ink)
    pad = max(2, math.ceil(2.0 * unit))
    for x0, y0, x1, y1 in text_boxes:
        text_cover[max(0, y0 - pad) : y1 + pad, max(0, x0 - pad) : x1 + pad] = 1

    def hidden_h(pos: float, a: float, b: float) -> bool:
        row = int(min(max(pos, 0), ink.shape[0] - 1))
        seg = text_cover[row, int(a) : int(b) + 1]
        return seg.size > 0 and float(seg.mean()) > 0.6

    def hidden_v(pos: float, a: float, b: float) -> bool:
        col = int(min(max(pos, 0), ink.shape[1] - 1))
        seg = text_cover[int(a) : int(b) + 1, col]
        return seg.size > 0 and float(seg.mean()) > 0.6

    max_gap = 40 * unit
    for pos, a, b, th in _join_runs(_runs(hmask, True), hidden_h, max_gap):
        p, q = (u(a / unit), u(pos / unit)), (u(b / unit), u(pos / unit))
        if th >= thick:
            scene.bars.append(Bar(p, q))
        else:
            scene.wires.append([p, q])
    for pos, a, b, th in _join_runs(_runs(vmask, False), hidden_v, max_gap):
        p, q = (u(pos / unit), u(a / unit)), (u(pos / unit), u(b / unit))
        if th >= thick:
            scene.bars.append(Bar(p, q))
        else:
            scene.wires.append([p, q])

    lap("lines")
    # read the writing
    lines: list[tuple[tuple[int, int, int, int], str, float]] = []
    if ocr is not None and getattr(ocr, "name", "none") != "none":
        for x0, y0, x1, y1 in sorted(text_boxes, key=lambda bb: (bb[1], bb[0])):
            m = 2
            crop = gray[max(0, y0 - m) : y1 + m, max(0, x0 - m) : x1 + m].copy()
            keep = cv2.dilate(text_ink[max(0, y0 - m) : y1 + m, max(0, x0 - m) : x1 + m], np.ones((3, 3), np.uint8))
            crop[keep == 0] = 255  # only the writing: no wire or symbol the label was drawn over
            text, conf = ocr.read(crop)
            if text:
                lines.append(((x0, y0, x1, y1), text, conf))
    lap("ocr")
    facts["seconds"] = took
    scene.labels = _blocks(lines, unit)
    facts.update(symbols=len(scene.symbols), busbars=len(scene.bars), wires=len(scene.wires), dots=len(scene.dots),
                 text_lines=len(text_boxes), read_lines=len(lines))  # fmt: skip
    mean_real = float(np.mean([k.real for k in hits])) if hits else 0.0
    facts["mean_cover"] = round(mean_real, 3)
    facts["usable"] = bool(hits) and mean_real >= 0.8
    scene.tolerance = max(2.5, 2.5 / unit)
    if unit < 0.8:
        scene.issues.append(Issue("low_resolution", f"the drawing is only {unit:.2f} px per unit: writing and thin lines may be lost; "
                                                    "export it larger, or as SVG", severity="warning"))  # fmt: skip
    return scene, facts


def _loose_ends(hmask: np.ndarray, vmask: np.ndarray, hits: list[Hit], unit: float, thick: float) -> list[tuple[int, int]]:
    """Ends of thin straight runs that touch nothing: no symbol pin, no crossing run, no busbar (pixels)."""
    from gridwright_vision.sld import pins

    reach = max(3, math.ceil(2.5 * unit))
    anchors = np.zeros_like(hmask)
    for k in hits:
        placement = {"at": (0.0, 0.0), "rot": k.t.rot, "mirror": k.t.mirror, "scale": 1.0}
        for local in pins(k.t.kind).values():
            px, py = transform(local, placement)
            cv2.circle(anchors, (int(round(k.x + k.t.origin[0] + px * unit)), int(round(k.y + k.t.origin[1] + py * unit))), reach, 1, -1)
    out: list[tuple[int, int]] = []
    for mask, other, horizontal in ((hmask, vmask, True), (vmask, hmask, False)):
        near = cv2.dilate(other, np.ones((2 * reach + 1, 2 * reach + 1), np.uint8)) | anchors
        for pos, a, b, th in _runs(mask, horizontal):
            if th >= thick:
                continue  # a busbar ends in the open by nature
            for end in (a, b - 1):
                x, y = (int(end), int(pos)) if horizontal else (int(pos), int(end))
                y, x = min(max(y, 0), near.shape[0] - 1), min(max(x, 0), near.shape[1] - 1)
                if not near[y, x]:
                    out.append((x, y))
    return out


def _blocks(lines: list[tuple[tuple[int, int, int, int], str, float]], unit: float) -> list[Label]:
    """Lines written under each other (same left edge, one line height apart) are one label block."""
    labels: list[Label] = []
    last_box: list[tuple[int, int, int, int]] = []
    for box, text, conf in sorted(lines, key=lambda t: (t[0][1], t[0][0])):
        x0, y0, x1, y1 = box
        for i, last in enumerate(last_box):
            if abs(x0 - last[0]) <= 2.5 * unit and 5.5 * unit <= (y0 - last[1]) <= 12.5 * unit:
                labels[i].lines.append(text)
                labels[i].confidence = min(labels[i].confidence, conf)
                last_box[i] = box
                break
        else:
            labels.append(Label((x0 / unit, y1 / unit), [text], "start", (y1 - y0) / unit, conf))
            last_box.append(box)
    return labels
