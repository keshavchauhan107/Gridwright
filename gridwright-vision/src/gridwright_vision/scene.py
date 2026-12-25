"""A scene: catalogue symbols at exact places, busbars, wire polylines, junction dots and label blocks.

It is what the exact readers produce (``vector.py`` from a vector drawing, ``cad.py`` from a clean raster render)
before anything is interpreted. ``to_document`` turns it into the platform's SLD document 2.0 purely by geometry:

* a wire end on a symbol pin is that pin; on a busbar it is the busbar; anything else is a junction where the wire
  ends meet (a wire ending on the middle of another wire splits it there: a T joint);
* a label block belongs to the symbol it was placed beside; its first line(s) are the name and the following ones
  are the parameters the catalogue shows on the canvas, in catalogue order (``1250A`` -> ``In``).

``network_of`` then derives the FeederNetwork from that document (nets by union-find over the wire ends, the same
``build_network`` as every other reader) and writes the ``ref`` of every element, busbar and junction.
All coordinates are diagram units (the editor's).
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from gridwright_vision import catalogue
from gridwright_vision.build import build_network
from gridwright_vision.diagram import Component, Diagram, Issue, Net
from gridwright_vision.sld import FORMAT, FORMAT_VERSION, MAPPED, SCALE, main_pin, make_id, pins, symbols, transform, wire_id

XY = tuple[float, float]

# editor symbol kind -> gridwright-vision catalogue class (what build_network understands)
CLASS_OF_KIND = {
    "breaker": "breaker", "load-switch": "load_break_switch", "disconnector": "disconnector",
    "fuse-switch-disconnector": "load_break_switch", "fuse": "fuse", "recloser": "recloser",
    "sectionalizer": "sectionaliser", "transformer-2w": "transformer", "autotransformer": "transformer",
    "shunt-capacitor": "capacitor", "load": "load", "generator": "generator", "grid-source": "source",
}  # fmt: skip
_SWITCHING = {"breaker", "load-switch", "disconnector", "fuse-switch-disconnector", "recloser", "sectionalizer"}
_OPEN_WORDS = re.compile(r"^\(?\s*(N\s*[/|Il]?\s*[O0]\s*P?|NOP|OPEN|NORMALLY\s+OPEN)\s*\)?$", re.I)
_BLOWN_WORDS = re.compile(r"^\(?\s*BLOWN\s*\)?$", re.I)
_NUMBER = re.compile(r"^-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")


@dataclass
class Placed:
    """A catalogue symbol where it was drawn."""

    kind: str
    at: XY
    rot: int = 0
    mirror: bool = False
    scale: float = 1.0
    box: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)  # x0, y0, x1, y1
    confidence: float = 1.0
    hint: str | None = None  # an id found in the drawing (SVG group id), kept only as evidence

    @property
    def placement(self) -> dict[str, Any]:
        out: dict[str, Any] = {"at": [round(self.at[0], 3), round(self.at[1], 3)]}
        if self.rot:
            out["rot"] = self.rot
        if self.mirror:
            out["mirror"] = True
        if abs(self.scale - 1.0) > 1e-6:
            out["scale"] = round(self.scale, 4)
        return out

    def pin_points(self) -> dict[str, XY]:
        p = {"at": self.at, "rot": self.rot, "mirror": self.mirror, "scale": self.scale}
        return {name: transform(local, p) for name, local in pins(self.kind).items()}


@dataclass
class Bar:
    a: XY
    b: XY
    name: str | None = None


@dataclass
class Label:
    """Lines of writing placed together (one block)."""

    at: XY  # anchor of the first line
    lines: list[str]
    anchor: str = "start"  # start | middle | end
    size: float = 7.0
    confidence: float = 1.0


@dataclass
class Scene:
    symbols: list[Placed] = field(default_factory=list)
    bars: list[Bar] = field(default_factory=list)
    wires: list[list[XY]] = field(default_factory=list)
    dots: list[XY] = field(default_factory=list)  # drawn junction dots
    labels: list[Label] = field(default_factory=list)
    title: str | None = None
    issues: list[Issue] = field(default_factory=list)
    tolerance: float = 0.5  # how close two points must be to be the same point (diagram units)
    # A wire ending on the middle of another wire joins it only where a junction dot is drawn (the editor's
    # convention: it draws a dot wherever three or more wires meet, so a touch without one is not a joint).
    # False: any wire end on another wire is a T joint (drawings that do not draw dots).
    tee_needs_dot: bool = True
    # the writing was read by OCR: a value line may hold a letter for a digit (``OkA`` is ``0kA``)
    text_from_ocr: bool = False


# ---------------------------------------------------------------- labels
def assign_labels(scene: Scene) -> dict[int, Label]:
    """Symbol index -> its label block: each block goes to the symbol whose outline is nearest to where the block
    starts (the editor writes a symbol's label beside it); a symbol keeps the nearest block when two want it."""
    best: dict[int, tuple[float, Label]] = {}
    spare: list[Label] = []
    for lab in scene.labels:
        x, y = lab.at
        cands: list[tuple[float, int]] = []
        for i, s in enumerate(scene.symbols):
            x0, y0, x1, y1 = s.box
            dx = max(x0 - x, 0.0, x - x1)
            dy = max(y0 - y, 0.0, y - y1)
            d = math.hypot(dx, dy)
            if d <= 60.0:
                cands.append((d, i))
        if not cands:
            spare.append(lab)
            continue
        d, i = min(cands)
        if i not in best or d < best[i][0]:
            if i in best:
                spare.append(best[i][1])
            best[i] = (d, lab)
        else:
            spare.append(lab)
    for lab in spare:
        scene.issues.append(Issue("unassigned_label", f"writing not attached to a symbol: {' / '.join(lab.lines)[:80]}",
                                  severity="info"))  # fmt: skip
    return {i: lab for i, (_, lab) in best.items()}


_AS_DIGIT = str.maketrans({"O": "0", "o": "0", "Q": "0", "D": "0", "I": "1", "l": "1", "|": "1", "i": "1", "S": "5", "s": "5",
                            "B": "8", "Z": "2", "z": "2", ",": ".", " ": ""})  # fmt: skip


def split_label(kind: str, lines: list[str], ocr: bool = False) -> tuple[str | None, dict[str, Any], bool]:
    """(name, params, open) from a symbol's label lines: trailing lines that fit the catalogue's on-canvas
    parameters (value + unit, in catalogue order) are parameters; a line saying N/O or OPEN marks it open."""
    lines = [ln.strip() for ln in lines if ln.strip()]
    is_open = False
    kept: list[str] = []
    declared = {st["name"] for st in symbols().get(kind, {}).get("state") or []}
    for ln in lines:
        if ("open" in declared or kind in _SWITCHING) and _OPEN_WORDS.match(ln):
            is_open = True
        elif "blown" in declared and _BLOWN_WORDS.match(ln):
            is_open = True
        else:
            kept.append(ln)
    shown = [p for p in (symbols().get(kind, {}).get("params") or []) if p.get("showOnCanvas")]
    params: dict[str, Any] = {}
    # match from the end: the parameters are the last lines, in catalogue order
    take = len(kept)
    pi = len(shown) - 1
    li = len(kept) - 1
    while li >= 1 and pi >= 0:  # the first line is always the name
        value = _param_value(shown[pi], kept[li], ocr)
        if value is None:
            pi -= 1
            continue
        params[shown[pi]["name"]] = value
        take = li
        li -= 1
        pi -= 1
    name = "\n".join(kept[:take]) if kept[:take] else None
    return name, {k: params[k] for k in (p["name"] for p in shown) if k in params}, is_open


def _param_value(param: dict[str, Any], line: str, ocr: bool = False) -> Any:
    unit = param.get("unit") or ""
    line = line.strip()
    if unit:
        if line.endswith(unit):
            body = line[: -len(unit)].strip()
        elif ocr and line.lower().endswith(unit.lower()):  # OCR mixes cases: ``KA`` for ``kA``
            body = line[: -len(unit)].strip()
        else:
            return None
    else:
        body = line
    if param.get("type") == "number":
        if ocr and not _NUMBER.fullmatch(body):  # a letter read for a digit in what must be a number
            fixed = body.translate(_AS_DIGIT)
            body = fixed if _NUMBER.fullmatch(fixed) else body
        m = _NUMBER.match(body)
        if not m or m.end() != len(body):
            return None
        v = float(body)
        return int(v) if v.is_integer() and "." not in body and "e" not in body.lower() else v
    if not unit and param.get("type") == "string":
        if ocr:
            ratio = body.translate(_AS_DIGIT)
            if re.fullmatch(r"[\d.]+/[\d.]+(?:/[\d.]+)?", ratio):
                return ratio
        return body if re.fullmatch(r"[\d.]+\s*/\s*[\d.]+(?:\s*/\s*[\d.]+)?(?:\s*k?V)?", body) or len(body) <= 24 else None
    return body or None


# ---------------------------------------------------------------- scene -> document
class _Points:
    """Points within the tolerance are one point (grid hash)."""

    def __init__(self, tol: float) -> None:
        self.tol = max(tol, 1e-6)
        self.cells: dict[tuple[int, int], list[int]] = defaultdict(list)
        self.pts: list[XY] = []

    def _cell(self, p: XY) -> tuple[int, int]:
        return (math.floor(p[0] / self.tol), math.floor(p[1] / self.tol))

    def find(self, p: XY) -> int | None:
        cx, cy = self._cell(p)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for i in self.cells.get((cx + dx, cy + dy), ()):
                    q = self.pts[i]
                    if abs(q[0] - p[0]) <= self.tol and abs(q[1] - p[1]) <= self.tol:
                        return i
        return None

    def add(self, p: XY) -> int:
        i = self.find(p)
        if i is None:
            i = len(self.pts)
            self.pts.append(p)
            self.cells[self._cell(p)].append(i)
        return i


def _on_segment(p: XY, a: XY, b: XY, tol: float) -> bool:
    ax, ay, bx, by = a[0], a[1], b[0], b[1]
    length = math.hypot(bx - ax, by - ay)
    if length < 1e-9:
        return math.dist(p, a) <= tol
    t = ((p[0] - ax) * (bx - ax) + (p[1] - ay) * (by - ay)) / (length * length)
    if t < -tol / length or t > 1 + tol / length:
        return False
    qx, qy = ax + t * (bx - ax), ay + t * (by - ay)
    return math.hypot(p[0] - qx, p[1] - qy) <= tol


def _split_wires(wires: list[list[XY]], tol: float, only_at: list[XY] | None = None) -> list[list[XY]]:
    """Split a wire where another wire's end lies on its middle (a T joint); with ``only_at``, only where one of
    those points (the drawn junction dots) is."""
    ends = [w[k] for w in wires for k in (0, -1) if len(w) >= 2]
    if only_at is not None:
        marks = _Points(max(tol, 1.0))
        for d in only_at:
            marks.add(d)
        ends = [p for p in ends if marks.find(p) is not None]
    if not ends:
        return [w for w in wires if len(w) >= 2]
    grid: dict[tuple[int, int], list[XY]] = defaultdict(list)
    cell = 40.0
    for p in ends:
        grid[(math.floor(p[0] / cell), math.floor(p[1] / cell))].append(p)
    out: list[list[XY]] = []
    for w in wires:
        if len(w) < 2:
            continue
        pieces: list[XY] = [w[0]]
        for a, b in zip(w, w[1:], strict=False):
            cuts: list[tuple[float, XY]] = []
            x0, x1 = sorted((a[0], b[0]))
            y0, y1 = sorted((a[1], b[1]))
            for cx in range(math.floor((x0 - tol) / cell), math.floor((x1 + tol) / cell) + 1):
                for cy in range(math.floor((y0 - tol) / cell), math.floor((y1 + tol) / cell) + 1):
                    for p in grid.get((cx, cy), ()):
                        if math.dist(p, a) <= tol or math.dist(p, b) <= tol or math.dist(p, w[0]) <= tol or math.dist(p, w[-1]) <= tol:
                            continue
                        if _on_segment(p, a, b, tol):
                            cuts.append((math.dist(p, a), p))
            for _, p in sorted(cuts):
                if math.dist(p, pieces[-1]) > tol:
                    pieces.append(p)
                    out.append(pieces)
                    pieces = [p]
            pieces.append(b)
        out.append(pieces)
    return out


def to_document(scene: Scene, *, code: str = "SLD", source: str = "vision") -> dict[str, Any]:
    """The SLD document 2.0 of a scene (no ``ref`` yet: ``network_of`` writes them)."""
    tol = scene.tolerance
    taken: set[str] = set()
    labels = assign_labels(scene)
    elements: list[dict[str, Any]] = []
    layout: dict[str, Any] = {}
    pin_at = _Points(tol)
    pin_name: dict[int, str] = {}
    for i, s in enumerate(scene.symbols):
        lab = labels.get(i)
        name, params, is_open = split_label(s.kind, lab.lines, scene.text_from_ocr) if lab else (None, {}, False)
        base = f"{s.kind}_{name}" if name else f"{s.kind}_{i + 1}"
        eid = make_id(base.replace(":", "_").replace("\n", "_")[:80], taken)
        e: dict[str, Any] = {"id": eid, "kind": s.kind}
        if name:
            e["name"] = name
        if params:
            e["params"] = params
        declared = {st["name"] for st in symbols().get(s.kind, {}).get("state") or []}
        if "open" in declared:
            e["state"] = {"open": is_open}
        elif "blown" in declared:
            e["state"] = {"blown": is_open}
        elements.append(e)
        layout[eid] = s.placement
        for pin, p in s.pin_points().items():
            k = pin_at.add(p)
            pin_name.setdefault(k, f"{eid}.{pin}")

    buses: list[dict[str, Any]] = []
    bars: list[tuple[str, XY, XY]] = []
    for n, b in enumerate(scene.bars, start=1):
        bid = make_id(f"bus_{n}", taken)
        vertical = abs(b.b[0] - b.a[0]) < abs(b.b[1] - b.a[1])
        span = math.dist(b.a, b.b)
        entry: dict[str, Any] = {
            "id": bid,
            "layout": {"at": [round((b.a[0] + b.b[0]) / 2, 3), round((b.a[1] + b.b[1]) / 2, 3)], "span": round(span, 3)},
        }
        if vertical:
            entry["layout"]["rot"] = 90
        if b.name:
            entry["name"] = b.name
        buses.append(entry)
        bars.append((bid, b.a, b.b))

    wires_in = _split_wires(scene.wires, tol, scene.dots if scene.tee_needs_dot else None)
    joint_at = _Points(tol)
    joint_id: dict[int, str] = {}
    junctions: list[dict[str, Any]] = []

    def end_of(p: XY) -> tuple[str, XY]:
        """What a wire end is on, and the exact point of it there (a measured end is only near it)."""
        k = pin_at.find(p)
        if k is not None:
            return pin_name[k], pin_at.pts[k]
        for bid, a, b in bars:
            if _on_segment(p, a, b, tol):
                if abs(b[0] - a[0]) >= abs(b[1] - a[1]):  # along a horizontal bar: keep x, take the bar's y
                    return bid, (min(max(p[0], min(a[0], b[0])), max(a[0], b[0])), (a[1] + b[1]) / 2)
                return bid, ((a[0] + b[0]) / 2, min(max(p[1], min(a[1], b[1])), max(a[1], b[1])))
        j = joint_at.add(p)
        if j not in joint_id:
            jid = make_id(f"j_{len(joint_id) + 1}", taken)
            joint_id[j] = jid
            q = joint_at.pts[j]
            junctions.append({"id": jid, "layout": {"at": [round(q[0], 3), round(q[1], 3)]}})
        return joint_id[j], joint_at.pts[j]

    wires: list[dict[str, Any]] = []
    seen_wires: dict[str, int] = {}
    for w in wires_in:
        (a, pa), (b, pb) = end_of(w[0]), end_of(w[-1])
        if a == b and len(w) == 2:
            continue  # a stub that starts and ends on the same thing
        w = [pa, *w[1:-1], pb]  # the path starts and ends exactly on what it joins
        path = [[round(p[0], 3), round(p[1], 3)] for p in w]
        if "." in a and "." in b:  # pin to pin: the node between them needs an anchor (the middle of the wire)
            mid = _middle(w)
            jid = make_id(f"j_{len(joint_id) + len(wires) + 1}", taken)
            junctions.append({"id": jid, "layout": {"at": [round(mid[0], 3), round(mid[1], 3)]}})
            first, second = _cut_at(w, mid)
            for x, y, pts in ((a, jid, first), (jid, b, second)):
                _add_wire(wires, seen_wires, x, y, [[round(p[0], 3), round(p[1], 3)] for p in pts])
            continue
        _add_wire(wires, seen_wires, a, b, path)

    # drawn dots that no wire end reached are still junction marks (kept for the reviewer)
    for d in scene.dots:
        if joint_at.find(d) is None and pin_at.find(d) is None and not any(_on_segment(d, a, b, tol) for _, a, b in bars):
            scene.issues.append(Issue("loose_dot", f"junction dot at {d[0]:.0f},{d[1]:.0f} joins no wire end", severity="info"))

    doc: dict[str, Any] = {
        "version": "1",
        "meta": {
            "title": scene.title or code,
            "gridplan": {"format": FORMAT, "format_version": FORMAT_VERSION, "feeder_code": code, "revision": 0,
                         "source": source},
        },
        "elements": elements,
        "buses": buses,
        "junctions": junctions,
        "wires": wires,
        "layout": layout,
    }  # fmt: skip
    return doc


def _add_wire(wires: list[dict[str, Any]], seen: dict[str, int], a: str, b: str, path: list[list[float]]) -> None:
    wid = wire_id(a, b)
    n = seen.get(wid, 0)
    seen[wid] = n + 1
    if n:  # a second wire between the same two ends keeps its own id
        wid = f"{wid}_{n + 1}"
    wires.append({"id": wid, "ends": [a, b], "path": path})


def _middle(w: list[XY]) -> XY:
    total = sum(math.dist(p, q) for p, q in zip(w, w[1:], strict=False))
    run = 0.0
    for p, q in zip(w, w[1:], strict=False):
        d = math.dist(p, q)
        if run + d >= total / 2 and d > 0:
            t = (total / 2 - run) / d
            return (p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1]))
        run += d
    return w[0]


def _cut_at(w: list[XY], mid: XY) -> tuple[list[XY], list[XY]]:
    for i, (p, q) in enumerate(zip(w, w[1:], strict=False)):
        if _on_segment(mid, p, q, 1e-6):
            return [*w[: i + 1], mid], [mid, *w[i + 1 :]]
    return [w[0], mid], [mid, w[-1]]


# ---------------------------------------------------------------- document -> network
def diagram_of(doc: dict[str, Any]) -> tuple[Diagram, dict[str, str], dict[str, str]]:
    """The ``Diagram`` an SLD document describes, (element id -> component id) and (anchor id -> net id).

    Every wire joins its two ends; a drawing-only symbol passes the line through. Coordinates are stored in
    prepared-image pixels like every other diagram (document units / ``SCALE``).
    """
    parent: dict[str, str] = {}

    def find(a: str) -> str:
        parent.setdefault(a, a)
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for w in doc.get("wires", []):
        a, b = w["ends"]
        parent[find(a)] = find(b)
    lay = doc.get("layout") or {}
    for e in doc["elements"]:
        if e["kind"] not in MAPPED:
            names = [f"{e['id']}.{p}" for p in pins(e["kind"])]
            for n in names[1:]:
                if n in parent and names[0] in parent:
                    parent[find(n)] = find(names[0])
    buses = {b["id"]: b for b in doc.get("buses", [])}
    junctions = {j["id"]: j for j in doc.get("junctions", [])}
    roots: dict[str, str] = {}
    members: dict[str, list[str]] = defaultdict(list)
    for key in list(parent):
        r = find(key)
        if r not in roots:
            roots[r] = f"N{len(roots) + 1}"
        members[roots[r]].append(key)
    px = 1.0 / SCALE
    nets: list[Net] = []
    anchor_net: dict[str, str] = {}
    for nid, keys in members.items():
        bus = next((buses[k] for k in keys if k in buses), None)
        point: XY | None = None
        extent = None
        if bus is not None and bus.get("layout"):
            at, span = bus["layout"]["at"], bus["layout"]["span"]
            point = (at[0] * px, at[1] * px)
            vertical = bus["layout"].get("rot", 0) in (90, 270)
            hx, hy = (0.0, span / 2) if vertical else (span / 2, 0.0)
            extent = (int((at[0] - hx) * px), int((at[1] - hy) * px), int((at[0] + hx) * px), int((at[1] + hy) * px))
        else:
            j = next((junctions[k] for k in keys if k in junctions and junctions[k].get("layout")), None)
            if j is not None:
                point = (j["layout"]["at"][0] * px, j["layout"]["at"][1] * px)
        nets.append(Net(id=nid, point=point, label=(bus or {}).get("name"), is_busbar=bus is not None, extent=extent))
        for k in keys:
            if k in buses or k in junctions:
                anchor_net[k] = nid
    net_of_end = {key: roots[find(key)] for key in parent}

    comps: list[Component] = []
    extras: list[Component] = []
    comp_of: dict[str, str] = {}
    for n, e in enumerate(doc["elements"], start=1):
        kind = e["kind"]
        cls = CLASS_OF_KIND.get(kind)
        p = lay.get(e["id"])
        pin_names = list(pins(kind))
        if kind in MAPPED and cls is not None:
            order = ["t1", "t2"] if all(x in pin_names for x in ("t1", "t2")) and catalogue.SYMBOLS[cls].terminals == 2 else [main_pin(kind) or pin_names[0]]
        else:
            order = pin_names[:2]
        terms = [net_of_end.get(f"{e['id']}.{pin}") for pin in order]
        pts = [tuple(v * px for v in transform(pins(kind)[pin], p)) if p else None for pin in order]
        box = None
        if p:
            vb = [float(v) for v in str(symbols()[kind].get("viewBox", "0 0 0 0")).split()]
            corners = [transform(c, p) for c in ((vb[0], vb[1]), (vb[0] + vb[2], vb[1] + vb[3]))]
            xs, ys = sorted(c[0] for c in corners), sorted(c[1] for c in corners)
            box = (int(xs[0] * px), int(ys[0] * px), int(xs[1] * px), int(ys[1] * px))
        params = e.get("params") or {}
        ratings: dict[str, Any] = {}
        if params.get("S") is not None:
            ratings["kva"] = round(float(params["S"]) * 1000, 6)
        if isinstance(params.get("ratio"), str):
            try:
                vals = [float(v) for v in re.split(r"\s*/\s*", params["ratio"].lower().replace("kv", "").strip())]
                ratings["kv_ratio"], ratings["kv"] = vals, max(vals)
            except ValueError:
                pass
        if params.get("In") is not None:
            ratings["current_a"] = float(params["In"])
        if params.get("P") is not None:
            ratings["kw"] = round(float(params["P"]) * 1000, 6)
        if params.get("Q") is not None:
            ratings["kvar"] = round(float(params["Q"]) * 1000, 6)
        state = e.get("state") or {}
        c = Component(
            id=f"C{n}", cls=cls or "relay", box=box, name=e.get("name"), text="", ratings=ratings,
            normally_open=bool(state.get("open")), terminals=terms, confidence=1.0, evidence="geometry",
            terminal_points=pts, pieces=list(terms),
        )  # fmt: skip
        comp_of[e["id"]] = c.id
        (comps if kind in MAPPED and cls is not None else extras).append(c)
    width = height = 0
    for p in lay.values():
        width, height = max(width, int(p["at"][0] * px)), max(height, int(p["at"][1] * px))
    d = Diagram(width=width, height=height, components=comps, nets=nets, extras=extras, mode="geometry",
                title=(doc.get("meta") or {}).get("title"))  # fmt: skip
    return d, comp_of, anchor_net


def network_of(doc: dict[str, Any], *, code: str = "SLD", default_kv: float = 11.0) -> tuple[dict[str, Any], list[str], Diagram]:
    """Derive the FeederNetwork of an SLD document and write every ``ref`` into the document (in place)."""
    diagram, comp_of, anchor_net = diagram_of(doc)
    network, notes = build_network(diagram, feeder_code=code, default_kv=default_kv)
    by_comp: dict[str, dict[str, Any]] = {}
    for dev in network["devices"]:
        comp = (dev.get("attributes") or {}).get("component")
        if comp and dev["type"] not in ("cable", "overhead_line"):
            by_comp[comp] = dev
    source_comp = next((c.id for c in diagram.components if c.cls == "source" and c.terminals and c.terminals[0]), None)
    if source_comp is None:
        source_comp = next((c.id for c in diagram.components if c.cls == "source"), None)
    used_source = False
    taken = {x["id"] for x in [*doc["elements"], *doc.get("buses", []), *doc.get("junctions", [])]}
    nodes = {n["id"] for n in network["nodes"]}
    lay = doc.get("layout") or {}
    for e in doc["elements"]:
        e.pop("ref", None)
        comp = comp_of.get(e["id"])
        dev = by_comp.get(comp or "")
        if dev is not None:
            e["ref"] = f"{dev['type']}:{dev['id']}"
        elif comp == source_comp and network.get("source") and not used_source and e["kind"] == "grid-source":
            e["ref"] = f"source:{network['source']['id']}"
            used_source = True
        elif e["kind"] in MAPPED:
            # a second source, or a symbol the network could not take: kept as drawn, flagged
            diagram.issues.append(Issue("not_in_network", f"{e.get('name') or e['id']} ({e['kind']}) is drawn but not part of the network",
                                        refs=[e["id"]], severity="warning"))  # fmt: skip
    # one anchor per network node: its busbar, else the junction most wires meet at
    degree: dict[str, int] = defaultdict(int)
    for w in doc.get("wires", []):
        for end in w["ends"]:
            degree[end] += 1
    best: dict[str, tuple[int, int, str]] = {}
    buses = {b["id"] for b in doc.get("buses", [])}
    for aid, net in anchor_net.items():
        node = f"{code}:{net}"
        if node not in nodes:
            continue
        rank = (1 if aid in buses else 0, degree.get(aid, 0), aid)
        if node not in best or rank > best[node]:
            best[node] = rank
    for a in [*doc.get("buses", []), *doc.get("junctions", [])]:
        a.pop("ref", None)
    chosen = {rank[2]: node for node, rank in best.items()}
    for a in [*doc.get("buses", []), *doc.get("junctions", [])]:
        if a["id"] in chosen:
            a["ref"] = f"node:{chosen[a['id']]}"
    # open ends: a node only one pin stands for gets a junction on that pin
    drawn = set(chosen.values())
    sections = {s["id"]: s for s in network["sections"]}
    one_pin_ends = set()
    for dev in network["devices"]:
        s = sections[dev["section_id"]]
        if dev["type"] in ("spot_load", "shunt_capacitor"):
            one_pin_ends.add(s["to_node"])
    comp_el = {c: e for e, c in comp_of.items()}
    el = {e["id"]: e for e in doc["elements"]}
    for c in diagram.components:
        eid = comp_el.get(c.id)
        if eid is None or eid not in lay:
            continue
        for i, _t in enumerate(c.terminals):
            node = f"{code}:{c.id}.T{i}"
            if node in nodes and node not in drawn and node not in one_pin_ends:
                kind = el[eid]["kind"]
                order = ["t1", "t2"] if "t1" in pins(kind) and "t2" in pins(kind) else [main_pin(kind) or ""]
                if i >= len(order) or order[i] not in pins(kind):
                    continue
                at = transform(pins(kind)[order[i]], lay[eid])
                jid = make_id(f"j_open_{len(doc['junctions']) + 1}", taken)
                doc.setdefault("junctions", []).append({"id": jid, "layout": {"at": [round(at[0], 3), round(at[1], 3)]}, "ref": f"node:{node}"})
                drawn.add(node)
    doc["meta"]["gridplan"]["feeder_code"] = code
    return network, notes, diagram
