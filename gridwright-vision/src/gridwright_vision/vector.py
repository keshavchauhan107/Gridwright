"""Vector drawings (SVG): read the geometry itself, no pixels and no OCR.

A drawing exported by the SLD editor (or any SVG drawn with the platform's symbol catalogue) holds every stroke
exactly. Each group of strokes is compared with the catalogue symbols under the eight turns/mirrors and any
scale (``match_symbol``); what matches is that symbol at that exact place, and its pins are known. Thick straight
strokes are busbars, the other strokes wires, filled dots junctions, and the writing is read as text.
``scene.to_document`` then joins everything by coincidence of points.

Ids found in the file are not used to decide anything: a renamed or id-less SVG reads the same.
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from functools import cache
from typing import Any

from gridwright_vision.diagram import Issue
from gridwright_vision.scene import Bar, Label, Placed, Scene
from gridwright_vision.sld import symbols, transform

XY = tuple[float, float]
Matrix = tuple[float, float, float, float, float, float]  # a b c d e f: x' = a x + c y + e, y' = b x + d y + f
IDENTITY: Matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
_NUM = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_TRANSFORM = re.compile(r"(matrix|translate|scale|rotate|skewX|skewY)\s*\(([^)]*)\)")
_ORIENTATIONS = [(rot, mirror) for mirror in (False, True) for rot in (0, 90, 180, 270)]
MATCH_TOLERANCE = 0.02  # of the symbol's larger side


def is_svg(data: bytes) -> bool:
    head = data[:2000].lstrip(b"\xef\xbb\xbf").lstrip().lower()
    return head.startswith(b"<svg") or (head.startswith(b"<?xml") and b"<svg" in data[:4000].lower())


# ---------------------------------------------------------------- primitives
@dataclass
class Prim:
    tag: str  # line | polyline | polygon | ellipse | rect | path | text
    pts: list[XY]
    width: float = 1.0  # stroke width (0 = not stroked)
    filled: bool = False
    text: str = ""
    size: float = 0.0  # font size
    anchor: str = "start"
    ident: str | None = None


@dataclass
class Group:
    prims: list[Prim] = field(default_factory=list)
    ident: str | None = None
    explicit: bool = False  # a <g> with a transform or an id: a candidate symbol


def _mul(m: Matrix, n: Matrix) -> Matrix:
    a, b, c, d, e, f = m
    a2, b2, c2, d2, e2, f2 = n
    return (a * a2 + c * b2, b * a2 + d * b2, a * c2 + c * d2, b * c2 + d * d2, a * e2 + c * f2 + e, b * e2 + d * f2 + f)


def _apply(m: Matrix, p: XY) -> XY:
    return (m[0] * p[0] + m[2] * p[1] + m[4], m[1] * p[0] + m[3] * p[1] + m[5])


def _parse_transform(text: str | None) -> Matrix:
    m = IDENTITY
    for name, args in _TRANSFORM.findall(text or ""):
        v = [float(x) for x in _NUM.findall(args)]
        if name == "matrix" and len(v) == 6:
            t: Matrix = (v[0], v[1], v[2], v[3], v[4], v[5])
        elif name == "translate" and v:
            t = (1.0, 0.0, 0.0, 1.0, v[0], v[1] if len(v) > 1 else 0.0)
        elif name == "scale" and v:
            t = (v[0], 0.0, 0.0, v[1] if len(v) > 1 else v[0], 0.0, 0.0)
        elif name == "rotate" and v:
            r = math.radians(v[0])
            cs, sn = math.cos(r), math.sin(r)
            t = (cs, sn, -sn, cs, 0.0, 0.0)
            if len(v) == 3:
                t = _mul(_mul((1.0, 0.0, 0.0, 1.0, v[1], v[2]), t), (1.0, 0.0, 0.0, 1.0, -v[1], -v[2]))
        else:
            continue
        m = _mul(m, t)
    return m


def _style(el: ET.Element, inherited: dict[str, str]) -> dict[str, str]:
    out = dict(inherited)
    for key in ("stroke", "stroke-width", "fill", "font-size", "text-anchor", "display", "visibility", "opacity"):
        v = el.get(key)
        if v is not None:
            out[key] = v
    for part in (el.get("style") or "").split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            out[k.strip()] = v.strip()
    return out


def _f(el: ET.Element, key: str, default: float = 0.0) -> float:
    try:
        return float(re.sub(r"[a-z%]+$", "", (el.get(key) or "").strip()) or default)
    except ValueError:
        return default


def _is_white(colour: str) -> bool:
    c = colour.strip().lower()
    return c in ("#fff", "#ffffff", "white", "rgb(255,255,255)", "rgb(255, 255, 255)")


def _path_points(d: str) -> list[XY]:
    """End points and control points of a path, absolute (enough to recognise and bound a catalogue symbol)."""
    tokens = re.findall(r"[MmLlHhVvCcSsQqTtAaZz]|" + _NUM.pattern, d)
    pts: list[XY] = []
    x = y = sx = sy = 0.0
    i, cmd = 0, ""
    counts = {"M": 2, "L": 2, "T": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "A": 7}
    while i < len(tokens):
        if tokens[i].isalpha():
            cmd = tokens[i]
            i += 1
            if cmd in "Zz":
                x, y = sx, sy
            continue
        n = counts.get(cmd.upper())
        if n is None or i + n > len(tokens):
            break
        v = [float(t) for t in tokens[i : i + n]]
        i += n
        rel = cmd.islower()
        up = cmd.upper()
        if up == "H":
            x = x + v[0] if rel else v[0]
        elif up == "V":
            y = y + v[0] if rel else v[0]
        elif up == "A":
            x, y = (x + v[5], y + v[6]) if rel else (v[5], v[6])
        else:
            pairs = [(v[k], v[k + 1]) for k in range(0, n, 2)]
            if rel:
                pairs = [(x + px, y + py) for px, py in pairs]
            pts.extend(pairs[:-1])
            x, y = pairs[-1]
        pts.append((x, y))
        if up == "M":
            sx, sy = x, y
            cmd = "l" if rel else "L"
    return pts


def _prims(el: ET.Element, m: Matrix, style: dict[str, str]) -> list[Prim]:
    tag = el.tag.rsplit("}", 1)[-1]
    if style.get("display") == "none" or style.get("visibility") == "hidden":
        return []
    stroke = style.get("stroke", "none")
    fill = style.get("fill", "black")
    scale = math.sqrt(abs(m[0] * m[3] - m[1] * m[2])) or 1.0
    width = 0.0 if stroke in ("none", "transparent") else _f_str(style.get("stroke-width", "1")) * scale
    filled = fill not in ("none", "transparent") and not _is_white(fill)
    ident = el.get("id")
    pts: list[XY]
    if tag == "line":
        pts = [(_f(el, "x1"), _f(el, "y1")), (_f(el, "x2"), _f(el, "y2"))]
        filled = False  # a line has no inside
    elif tag in ("polyline", "polygon"):
        v = [float(x) for x in _NUM.findall(el.get("points") or "")]
        pts = [(v[i], v[i + 1]) for i in range(0, len(v) - 1, 2)]
    elif tag in ("circle", "ellipse"):
        cx, cy = _f(el, "cx"), _f(el, "cy")
        rx = _f(el, "r") if tag == "circle" else _f(el, "rx")
        ry = _f(el, "r") if tag == "circle" else _f(el, "ry")
        pts = [(cx - rx, cy), (cx + rx, cy), (cx, cy - ry), (cx, cy + ry)]
        tag = "ellipse"
    elif tag == "rect":
        x, y, w, h = _f(el, "x"), _f(el, "y"), _f(el, "width"), _f(el, "height")
        pts = [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
    elif tag == "path":
        pts = _path_points(el.get("d") or "")
    elif tag == "text":
        text = "".join(el.itertext()).strip()
        if not text:
            return []
        p = _apply(m, (_f(el, "x"), _f(el, "y")))
        return [Prim("text", [p], 0.0, True, text, _f_str(style.get("font-size", "0")) * scale, style.get("text-anchor", "start"), ident)]
    else:
        return []
    if not pts or (width == 0.0 and not filled):
        return []
    if _is_white(stroke) and not filled:
        return []
    return [Prim(tag, [_apply(m, p) for p in pts], width, filled, ident=ident)]


def flatten(el: ET.Element, m: Matrix, style: dict[str, str]) -> list[Prim]:
    """Every primitive under an element, through nested groups and their transforms."""
    tag = el.tag.rsplit("}", 1)[-1]
    st = _style(el, style)
    mm = _mul(m, _parse_transform(el.get("transform")))
    if tag in ("g", "svg", "a", "switch"):
        out: list[Prim] = []
        for c in el:
            out.extend(flatten(c, mm, st))
        return out
    return _prims(el, mm, st)


def _f_str(text: str) -> float:
    m = _NUM.search(text or "")
    return float(m.group(0)) if m else 0.0


def read_groups(data: bytes) -> tuple[list[Group], str | None, tuple[float, float, float, float] | None]:
    """Every drawn primitive in drawing coordinates, grouped as the file groups them."""
    root = ET.fromstring(data)
    groups: list[Group] = []
    loose = Group()
    title: str | None = None
    view: tuple[float, float, float, float] | None = None
    vb = [float(x) for x in _NUM.findall(root.get("viewBox") or "")]
    if len(vb) == 4:
        view = (vb[0], vb[1], vb[2], vb[3])

    def walk(el: ET.Element, m: Matrix, style: dict[str, str], into: Group | None) -> None:
        nonlocal title
        tag = el.tag.rsplit("}", 1)[-1]
        if tag in ("defs", "metadata", "clipPath", "mask", "style", "script", "symbol", "pattern"):
            return
        if tag == "title":
            if title is None and el.text:
                title = el.text.strip()
            return
        st = _style(el, style)
        mm = _mul(m, _parse_transform(el.get("transform")))
        if tag in ("svg", "g", "a", "switch"):
            children = list(el)
            if tag == "g" and into is None and children and (el.get("transform") or el.get("id")):
                prims: list[Prim] = []
                for c in children:
                    prims.extend(flatten(c, mm, st))
                nested = any(c.tag.rsplit("}", 1)[-1] == "g" for c in children)
                if prims and (not nested or match_symbols(prims)):  # a symbol (its picture may nest groups)
                    groups.append(Group(prims, el.get("id"), True))
                    return
            for c in children:
                walk(c, mm, st, into)
            return
        target = into if into is not None else loose
        if tag == "rect" and view and into is None:  # the page background
            w, h = _f(el, "width"), _f(el, "height")
            if w >= view[2] * 0.98 and h >= view[3] * 0.98:
                return
        target.prims.extend(_prims(el, mm, st))

    walk(root, IDENTITY, {}, None)
    if loose.prims:
        groups.append(loose)
    return groups, title, view


# ---------------------------------------------------------------- catalogue matching
@dataclass(frozen=True)
class _Shape:
    """A symbol's strokes in a normal form: box at the origin, larger side 1."""

    feats: tuple[tuple[str, tuple[XY, ...]], ...]
    texts: tuple[str, ...]
    box: tuple[float, float, float, float]
    size: float


def _shape(prims: list[Prim]) -> _Shape | None:
    geo = [p for p in prims if p.tag != "text"]
    if not geo:
        return None
    xs = [x for p in geo for x, _ in p.pts]
    ys = [y for p in geo for _, y in p.pts]
    x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
    size = max(x1 - x0, y1 - y0)
    if size <= 0:
        return None
    feats = tuple(sorted((p.tag + ("#" if p.filled else ""), tuple(sorted(((x - x0) / size, (y - y0) / size) for x, y in p.pts))) for p in geo))
    # where a letter is written tells a turned ammeter from an upright one (its circle looks the same)
    feats += tuple(sorted((f"text:{p.text}", (((p.pts[0][0] - x0) / size, (p.pts[0][1] - y0) / size),)) for p in prims if p.tag == "text"))
    texts = tuple(sorted(p.text for p in prims if p.tag == "text"))
    return _Shape(feats, texts, (x0, y0, x1, y1), size)


def _error(a: _Shape, b: _Shape, tol: float = MATCH_TOLERANCE) -> float | None:
    """Largest distance between matching points of two normal forms; None when they are not the same picture."""
    if len(a.feats) != len(b.feats) or a.texts != b.texts:
        return None
    if abs((a.box[2] - a.box[0]) / a.size - (b.box[2] - b.box[0]) / b.size) > tol:
        return None
    worst = 0.0
    left = list(b.feats)
    for tag, pts in a.feats:
        best: tuple[float, int] | None = None
        for k, (tag2, pts2) in enumerate(left):
            if tag2 != tag or len(pts2) != len(pts):
                continue
            e = _distance(pts, pts2, tol)
            if e is not None and (best is None or e < best[0]):
                best = (e, k)
        if best is None:
            return None
        worst = max(worst, best[0])
        del left[best[1]]
    return worst


def _distance(a: tuple[XY, ...], b: tuple[XY, ...], tol: float) -> float | None:
    direct = max((max(abs(p[0] - q[0]), abs(p[1] - q[1])) for p, q in zip(a, b, strict=True)), default=0.0)
    if direct <= tol:
        return direct
    rest = list(b)  # the sort order may differ by rounding: match as sets
    worst = 0.0
    for p in a:
        found = None
        for k, q in enumerate(rest):
            e = max(abs(p[0] - q[0]), abs(p[1] - q[1]))
            if e <= tol and (found is None or e < found[0]):
                found = (e, k)
        if found is None:
            return None
        worst = max(worst, found[0])
        del rest[found[1]]
    return worst


@cache
def _catalogue() -> dict[tuple[int, tuple[str, ...]], list[tuple[str, int, bool, _Shape]]]:
    """(number of strokes, texts) -> [(kind, rot, mirror, normal form)] for every symbol in every turn/mirror."""
    out: dict[tuple[int, tuple[str, ...]], list[tuple[str, int, bool, _Shape]]] = {}
    for kind, entry in symbols().items():
        try:
            root = ET.fromstring(f"<g>{entry['svg']}</g>")
        except ET.ParseError:
            continue
        local = flatten(root, IDENTITY, {})
        for rot, mirror in _ORIENTATIONS:
            placement = {"at": (0.0, 0.0), "rot": rot, "mirror": mirror, "scale": 1.0}
            turned = [Prim(p.tag, [transform(q, placement) for q in p.pts], p.width, p.filled, p.text) for p in local]
            shape = _shape(turned)
            if shape is not None:
                out.setdefault((len(shape.feats), shape.texts), []).append((kind, rot, mirror, shape))
    return out


def match_symbols(prims: list[Prim]) -> list[Placed]:
    """Every catalogue placement these strokes draw, the closest first. Several come back when the picture is
    symmetric (a fuse upside down looks the same) or two entries share one picture; the pins then differ, and
    the wires of the drawing say which is meant (``read_scene``)."""
    shape = _shape(prims)
    if shape is None or len(shape.feats) > 80:
        return []
    found: list[tuple[float, int, Placed]] = []
    for order, (kind, rot, mirror, ref) in enumerate(_catalogue().get((len(shape.feats), shape.texts), ())):
        e = _error(shape, ref)
        if e is None:
            continue
        scale = shape.size / ref.size
        # the catalogue box corner (turned, scaled) sits on the drawn box corner
        at = (shape.box[0] - ref.box[0] * scale, shape.box[1] - ref.box[1] * scale)
        found.append((round(e, 4), order, Placed(kind, at, rot, mirror, scale, shape.box)))
    found.sort(key=lambda f: (f[0], f[1]))
    return [p for _, _, p in found]


def match_symbol(prims: list[Prim]) -> Placed | None:
    """The catalogue symbol these strokes draw, with its exact placement; None when they are no symbol."""
    found = match_symbols(prims)
    return found[0] if found else None


# ---------------------------------------------------------------- drawing -> scene
def read_scene(data: bytes) -> Scene:
    groups, title, _view = read_groups(data)
    scene = Scene(title=title, tolerance=0.5)
    loose: list[Prim] = []
    choices: list[list[Placed]] = []
    for g in groups:
        found = match_symbols(g.prims) if g.explicit else []
        if found:
            for p in found:
                p.hint = g.ident
            choices.append(found)
        else:
            if g.explicit and any(p.tag != "text" for p in g.prims):
                scene.issues.append(Issue("unknown_symbol", f"group {g.ident or '?'} is not a catalogue symbol; its strokes are read as wires",
                                          severity="warning"))  # fmt: skip
            loose.extend(g.prims)
    # a symmetric picture fits in several turns with different pins: the one whose pins the wires reach is meant
    ends: set[tuple[int, int]] = set()
    for p in loose:
        if p.tag in ("line", "polyline", "path") and len(p.pts) >= 2:
            for q in (p.pts[0], p.pts[-1]) if p.width < 2.0 or len(p.pts) > 2 else p.pts:
                ends.add((round(q[0] * 2), round(q[1] * 2)))
    for found in choices:
        best = found[0]
        if len(found) > 1:
            def reached(pl: Placed) -> int:
                return sum(1 for q in pl.pin_points().values() if (round(q[0] * 2), round(q[1] * 2)) in ends)

            top = max(reached(pl) for pl in found)
            best = next(pl for pl in found if reached(pl) == top)  # the closest picture among the best wired
        scene.symbols.append(best)
    widths = sorted(p.width for p in loose if p.tag in ("line", "polyline") and p.width > 0)
    base = widths[len(widths) // 2] if widths else 1.0
    texts: list[Prim] = []
    for p in loose:
        if p.tag == "text":
            texts.append(p)
        elif p.tag in ("line", "polyline", "path") and not p.filled:
            straight = len(p.pts) == 2 and (abs(p.pts[0][0] - p.pts[1][0]) < 1e-6 or abs(p.pts[0][1] - p.pts[1][1]) < 1e-6)
            if straight and p.width >= 2.0 * base:
                scene.bars.append(Bar(p.pts[0], p.pts[1]))
            elif len(p.pts) >= 2:
                scene.wires.append(list(p.pts))
        elif p.tag == "ellipse" and p.filled:
            cx = (p.pts[0][0] + p.pts[1][0]) / 2
            cy = (p.pts[2][1] + p.pts[3][1]) / 2
            scene.dots.append((cx, cy))
    scene.labels = _label_blocks(texts)
    return scene


def _label_blocks(texts: list[Prim]) -> list[Label]:
    """Consecutive lines written under each other (same x, one line height apart) are one block."""
    blocks: list[Label] = []
    last: Prim | None = None
    for t in texts:
        size = t.size or 7.0
        step = size * 9.0 / 7.0
        if (
            last is not None and blocks
            and abs(t.pts[0][0] - last.pts[0][0]) < 0.01
            and abs((t.pts[0][1] - last.pts[0][1]) - step) < 0.6
            and t.anchor == last.anchor
        ):
            blocks[-1].lines.append(t.text)
        else:
            blocks.append(Label(t.pts[0], [t.text], t.anchor, size))
        last = t
    return blocks


def summary(scene: Scene) -> dict[str, Any]:
    return {"symbols": len(scene.symbols), "busbars": len(scene.bars), "wires": len(scene.wires), "dots": len(scene.dots),
            "labels": len(scene.labels)}  # fmt: skip
