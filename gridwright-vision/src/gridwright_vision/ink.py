"""Ink analysis for Set-of-Mark recognition: where are the symbols, the writing and the long lines?

Vision models read symbols and handwriting well but place bounding boxes poorly (often 50-150 px off on a busy
sheet). So boxes come from the ink instead: long straight strokes are separated out as wires, what remains is
grouped into candidate symbol marks (numbered for the model to classify) and text groups (erased before wire
tracing). The model never draws a box; it only says what each numbered mark is.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from gridwright_vision.diagram import Box
from gridwright_vision.image import Prepared


@dataclass
class Mark:
    id: str
    kind: str  # symbol | line  (line = long straight stroke, possibly a busbar)
    box: Box
    touches_wire: bool = True


@dataclass
class InkLayers:
    wires: np.ndarray  # bool: long straight strokes
    residual: np.ndarray  # bool: everything else (symbols, writing)
    marks: list[Mark]
    text_boxes: list[Box]
    line_len: int  # minimum length of a wire stroke, px


def _grow(mask: np.ndarray, stroke: float) -> np.ndarray:
    return cv2.dilate(mask.astype(np.uint8), np.ones((3, 3), np.uint8), iterations=max(1, round(stroke / 2))) > 0


def _free_ends_dropped(h: np.ndarray, v: np.ndarray, ink: np.ndarray, length: int, stroke: float) -> None:
    """Remove straight strokes whose two ends touch nothing (capacitor plates, earth bars, underlines): a wire
    always ends at something, either other ink or another line. Long free strokes (frames, a lone busbar) stay.
    Edits ``h`` and ``v`` in place."""
    lines = (h | v) > 0
    residual = ink & ~_grow(lines, stroke)
    H, W = ink.shape
    r = max(3, int(stroke * 1.5))
    for mask, horizontal in ((h, True), (v, False)):
        n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        for i in range(1, n):
            x, y, bw, bh, _ = stats[i]
            if (bw if horizontal else bh) >= length * 2.5:
                continue
            g = max(1, round(stroke / 2)) + 1
            touched = 0
            ends = ((x, y, x, y + bh), (x + bw, y, x + bw, y + bh)) if horizontal else ((x, y, x + bw, y), (x, y + bh, x + bw, y + bh))
            for ex0, ey0, ex1, ey1 in ends:
                wx0, wy0, wx1, wy1 = max(0, ex0 - r), max(0, ey0 - r), min(W, ex1 + r), min(H, ey1 + r)
                # own stroke, grown, inside a slightly larger window so its edge pixels are not "others"
                ox0, oy0, ox1, oy1 = max(0, wx0 - g), max(0, wy0 - g), min(W, wx1 + g), min(H, wy1 + g)
                own = _grow(labels[oy0:oy1, ox0:ox1] == i, stroke)[wy0 - oy0 : wy1 - oy0, wx0 - ox0 : wx1 - ox0]
                others = residual[wy0:wy1, wx0:wx1] | (lines[wy0:wy1, wx0:wx1] & ~own)
                if others.any():
                    touched += 1
            if touched == 0:
                mask[y : y + bh, x : x + bw][labels[y : y + bh, x : x + bw] == i] = 0


def _line_masks(ink: np.ndarray, length: int, stroke: float) -> np.ndarray:
    u8 = ink.astype(np.uint8)
    h = cv2.morphologyEx(u8, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (length, 1)))
    v = cv2.morphologyEx(u8, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, length)))
    _free_ends_dropped(h, v, ink, length, stroke)
    lines = (h | v) > 0
    # long slanted strokes (diagonal feeders on hand sketches); short blades of switches stay in the residual
    hough = cv2.HoughLinesP(u8 * 255, 1, np.pi / 360, threshold=int(length * 0.8), minLineLength=int(length * 1.6),
                            maxLineGap=2)  # fmt: skip
    if hough is not None:
        slanted = np.zeros_like(u8)
        for x0, y0, x1, y1 in hough.reshape(-1, 4):
            a = abs(np.degrees(np.arctan2(y1 - y0, x1 - x0))) % 90
            if 8 < a < 82:
                cv2.line(slanted, (int(x0), int(y0)), (int(x1), int(y1)), 1, 3)
        lines |= (slanted > 0) & ink
    return lines


def _ring_thickness(wires: np.ndarray, hole: Box, cap: int) -> int:
    """Thickness of the strokes around a hole, measured outwards from the middle of each side."""
    h, w = wires.shape
    x0, y0, x1, y1 = hole
    mx, my = (x0 + x1) // 2, (y0 + y1) // 2
    found = []
    for dx, dy, sx, sy in ((-1, 0, x0 - 1, my), (1, 0, x1, my), (0, -1, mx, y0 - 1), (0, 1, mx, y1)):
        k, x, y = 0, sx, sy
        while k < cap and 0 <= x < w and 0 <= y < h and wires[y, x]:
            k, x, y = k + 1, x + dx, y + dy
        found.append(k)
    # wires attach at side midpoints and read as very thick: take the second thinnest side
    return max(1, sorted(found)[1])


def _boxed_symbols(wires: np.ndarray, stroke: float) -> list[Box]:
    """Closed shapes made only of long straight strokes: a big breaker square, a fuse rectangle (split in two by
    the line through it), a double-line busbar. They are holes of the wire layer whose sides stop at the corners.
    A grid of crossing wires also encloses holes, but its lines run on past the corners, so it is left alone."""
    h, w = wires.shape
    n, labels, stats, _ = cv2.connectedComponentsWithStats((~wires).astype(np.uint8), connectivity=4)
    e = int(stroke + 2)
    holes = []
    for i in range(1, n):
        x, y, bw, bh, area = stats[i]
        if x == 0 or y == 0 or x + bw >= w or y + bh >= h or area < 4 or max(bw, bh) > 0.7 * max(h, w):
            continue  # the sheet frame's inside is a hole too
        holes.append((int(x), int(y), int(x + bw), int(y + bh)))
    # halves of one shape (a fuse's line through the middle) are next to each other: cluster them
    clusters = _cluster(holes, lambda a, b: _gap(a, b) <= e * 2)
    out: list[Box] = []
    big = max(h, w)
    for x0, y0, x1, y1 in clusters:
        long_side, short_side = max(x1 - x0, y1 - y0), min(x1 - x0, y1 - y0)
        if short_side < 2 * stroke:
            continue
        if not (long_side <= 0.2 * big or (short_side <= max(6 * stroke, 0.03 * big) and long_side <= 0.7 * big)):
            continue
        L = int(2 * stroke + 4)
        e = _ring_thickness(wires, (x0, y0, x1, y1), int(4 * stroke + 4)) + 2
        windows = [
            (x0 - e - L, y0 - e, x0 - e, y0), (x1 + e, y0 - e, x1 + e + L, y0),          # top side runs on
            (x0 - e - L, y1, x0 - e, y1 + e), (x1 + e, y1, x1 + e + L, y1 + e),          # bottom side runs on
            (x0 - e, y0 - e - L, x0, y0 - e), (x0 - e, y1 + e, x0, y1 + e + L),          # left side runs on
            (x1, y0 - e - L, x1 + e, y0 - e), (x1, y1 + e, x1 + e, y1 + e + L),          # right side runs on
        ]  # fmt: skip
        runs_on = False
        for a, b, c, d in windows:
            a, b, c, d = max(0, a), max(0, b), min(w, c), min(h, d)
            if c > a and d > b and wires[b:d, a:c].any():
                runs_on = True
                break
        if not runs_on:
            out.append((max(0, x0 - e), max(0, y0 - e), min(w, x1 + e), min(h, y1 + e)))
    return out


def _components(mask: np.ndarray) -> list[tuple[Box, int]]:
    if mask.size == 0:  # a box outside the image (OpenCV raises on empty input)
        return []
    n, _, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)
    out = []
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        out.append(((int(x), int(y), int(x + w), int(y + h)), int(area)))
    return out


def _gap(a: Box, b: Box) -> float:
    dx = max(0, max(a[0], b[0]) - min(a[2], b[2]))
    dy = max(0, max(a[1], b[1]) - min(a[3], b[3]))
    return float(max(dx, dy))


def _union(a: Box, b: Box) -> Box:
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _cluster(boxes: list[Box], near) -> list[Box]:
    """Merge boxes transitively while ``near(a, b)`` holds."""
    parent = list(range(len(boxes)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    order = sorted(range(len(boxes)), key=lambda i: boxes[i][0])
    for k, i in enumerate(order):
        for j in order[k + 1 :]:
            if boxes[j][0] - boxes[i][2] > 200:
                break
            if near(boxes[i], boxes[j]):
                parent[find(i)] = find(j)
    merged: dict[int, Box] = {}
    for i, b in enumerate(boxes):
        r = find(i)
        merged[r] = _union(merged[r], b) if r in merged else b
    return list(merged.values())


def analyse(prep: Prepared) -> InkLayers:
    ink, stroke = prep.ink, prep.stroke
    h, w = ink.shape
    line_len = int(max(stroke * 9, 0.03 * max(h, w), 25))
    wires = _line_masks(ink, line_len, stroke)
    for x0, y0, x1, y1 in _boxed_symbols(wires, stroke):
        wires[y0:y1, x0:x1] = False  # hand the box back to the symbol layer
    grow =cv2.dilate(wires.astype(np.uint8), np.ones((3, 3), np.uint8), iterations=max(1, round(stroke / 2)))
    residual = ink & (grow == 0)
    comps = [(b, a) for b, a in _components(residual) if a >= max(4, stroke * stroke)]

    # touching a wire = attached to the network (symbol); free-floating small blobs = writing
    near_wire = cv2.dilate(wires.astype(np.uint8), np.ones((3, 3), np.uint8), iterations=max(2, round(stroke * 1.5)))
    heights = sorted(b[3] - b[1] for b, _ in comps) or [10]
    glyph_h = heights[len(heights) // 2]  # writing dominates the blob count on almost every sheet
    sym_boxes: list[Box] = []
    glyphs: list[Box] = []
    for b, _area in comps:
        bw, bh = b[2] - b[0], b[3] - b[1]
        touches = bool(near_wire[b[1] : b[3], b[0] : b[2]].any())
        small = max(bw, bh) <= glyph_h * 1.8
        (glyphs if small and not touches else sym_boxes).append(b)

    # symbol parts close together are one symbol (a disconnector's blade and contact, two transformer circles)
    sgap = max(3.0, stroke * 3)
    sym_boxes = _cluster(sym_boxes, lambda a, b: _gap(a, b) <= sgap)
    # characters into words and lines of writing
    tgap = glyph_h * 0.9

    def same_line(a: Box, b: Box) -> bool:
        overlap = min(a[3], b[3]) - max(a[1], b[1])
        return overlap > 0.4 * min(a[3] - a[1], b[3] - b[1]) and _gap(a, b) <= tgap

    text_boxes = _cluster(glyphs, same_line)
    # a "word" as large as a symbol and free-floating is still offered as a mark (an unattached symbol drawn
    # beside the line, a legend item); the model calls it text when it is text
    loose = [b for b in text_boxes if (b[2] - b[0]) < glyph_h * 2.2 and (b[3] - b[1]) > glyph_h * 1.6]
    text_boxes = [b for b in text_boxes if b not in loose]

    marks: list[Mark] = []
    for b in sorted(sym_boxes + loose, key=lambda b: (b[1] // max(1, glyph_h * 2), b[0])):
        marks.append(Mark(id=str(len(marks) + 1), kind="symbol", box=b, touches_wire=b not in loose))

    # long lines that may be busbars: the long or thick horizontal/vertical runs
    for k, (b, _area) in enumerate(
        sorted((c for c in _components(wires) if max(c[0][2] - c[0][0], c[0][3] - c[0][1]) >= 0.18 * max(h, w)),
               key=lambda c: (c[0][1], c[0][0]))
    ):  # fmt: skip
        marks.append(Mark(id=f"B{k + 1}", kind="line", box=b))
    return InkLayers(wires=wires, residual=residual, marks=marks, text_boxes=text_boxes, line_len=line_len)


def split_box(residual: np.ndarray, box: Box, n: int) -> list[Box]:
    """Split a mark holding ``n`` symbols in a row (a bay drawn without long wires between its parts) at the
    thinnest necks along its long axis: the short wire stubs between the symbols."""
    if n <= 1:
        return [box]
    x0, y0, x1, y1 = box
    crop = residual[y0:y1, x0:x1]
    vertical = (y1 - y0) >= (x1 - x0)
    profile = crop.sum(axis=1 if vertical else 0).astype(float)
    length = len(profile)
    if length < n * 4:
        return [box]
    k = max(3, length // 40) | 1
    smooth = np.convolve(profile, np.ones(k) / k, mode="same")
    min_sep = length / (n * 2)
    cuts: list[int] = []
    for idx in np.argsort(smooth):
        if idx < min_sep / 2 or idx > length - min_sep / 2:
            continue
        if all(abs(idx - c) >= min_sep for c in cuts):
            cuts.append(int(idx))
        if len(cuts) == n - 1:
            break
    edges = [0, *sorted(cuts), length]
    out: list[Box] = []
    for a, b in zip(edges, edges[1:], strict=False):
        part = crop[a:b, :] if vertical else crop[:, a:b]
        ys, xs = np.nonzero(part)
        if ys.size == 0:
            continue
        if vertical:
            out.append((x0 + int(xs.min()), y0 + a + int(ys.min()), x0 + int(xs.max()) + 1, y0 + a + int(ys.max()) + 1))
        else:
            out.append((x0 + a + int(xs.min()), y0 + int(ys.min()), x0 + a + int(xs.max()) + 1, y0 + int(ys.max()) + 1))
    return out if len(out) == n else [box]


def draw_marks(img: np.ndarray, marks: list[Mark], *, only: set[str] | None = None) -> np.ndarray:
    """Overlay numbered boxes (red = candidate symbols, blue = long lines). Marks outside ``only`` are grey."""
    out = img.copy()
    scale = max(0.45, min(1.2, max(img.shape[:2]) / 2400))
    thick = max(1, round(scale * 2))
    for m in marks:
        active = only is None or m.id in only
        color = ((40, 40, 230) if m.kind == "symbol" else (220, 120, 20)) if active else (170, 170, 170)
        x0, y0, x1, y1 = m.box
        cv2.rectangle(out, (x0 - 2, y0 - 2), (x1 + 2, y1 + 2), color, thick)
        (tw, th), _ = cv2.getTextSize(m.id, cv2.FONT_HERSHEY_SIMPLEX, scale, thick)
        tx, ty = x0 - 2, y0 - 4
        if ty - th < 0:
            ty = y1 + th + 4
        cv2.rectangle(out, (tx, ty - th - 2), (tx + tw + 2, ty + 2), (255, 255, 255), -1)
        cv2.putText(out, m.id, (tx + 1, ty), cv2.FONT_HERSHEY_SIMPLEX, scale, color, thick, cv2.LINE_AA)
    return out
