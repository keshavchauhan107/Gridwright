"""Network + diagram -> the single-line diagram document (SLD document 2.0), laid over the drawing.

The document is the SLD editor's ``DiagramFile`` with the platform's extension fields (``docs/sld-document.md``):
``elements`` (symbols, ``ref`` into the network), ``buses`` and ``junctions`` (network nodes), ``wires`` (two
ends, ``ref`` to their section, an explicit ``path``), ``layout`` (where each symbol's *hotspot* is) and
``meta.gridplan`` (format, source ``vision``, the prepared image as underlay).

The network (network.schema.json) says what is connected; this document says where it is drawn. Every position
is the prepared image's pixel position times ``SCALE`` and the prepared image is the underlay at the same scale,
so the digital SLD lies over the drawing it was read from.

* A symbol is placed so that the pins of its catalogue entry (``schema/sld-symbols.json``, vendored from the
  platform) land on the points where the drawn wires reach it: turned (0/90/180/270), mirrored and scaled to
  them. Pins are not symmetric about the hotspot, so the hotspot is solved from the pins, never assumed central.
* Symbols the network has no device for (CT, PT, arrester, earth, meter, relay) are drawing-only elements: no
  ``ref``, wired where they were drawn. A CT sits in the line: the wire piece on each side goes to one pin.
* A busbar line becomes a busbar of its drawn length; every other network node is a junction where its wires
  meet in the ink.
* Wires follow the traced ink between their two ends and are made orthogonal (the editor does the same to any
  path); ends that are almost in line are lined up, moving a symbol by at most ``ALIGN`` diagram units.
"""

from __future__ import annotations

import heapq
import json
import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from functools import cache
from importlib import resources
from typing import Any

from gridwright_vision import catalogue
from gridwright_vision.diagram import Component, Diagram, Point

FORMAT = "gridplan.sld"
FORMAT_VERSION = "2.0.0"
SCALE = 0.5  # diagram units per prepared-image pixel
ALIGN = 3.0  # ends of a straight wire closer than this across it are lined up (diagram units)
ROUTE_TOLERANCE = 14.0  # a wire end this close to traced ink follows it (diagram units)
LINK = 5.0  # traced pieces ending this close together are one junction (diagram units)
MIN_SCALE, MAX_SCALE = 0.25, 4.0  # the editor's limits
XY = tuple[float, float]

# network device type -> symbol kind (docs/sld-document.md section 2)
_KIND = {
    "breaker": "breaker", "switch": "load-switch", "fuse": "fuse", "recloser": "recloser",
    "sectionalizer": "sectionalizer", "regulator": "voltage-regulator", "transformer": "transformer-2w",
    "shunt_capacitor": "shunt-capacitor", "spot_load": "load",
}  # fmt: skip
_GENERATOR_CIM = ("SynchronousMachine", "GeneratingUnit")
# symbol kind -> network device type when read back (the platform's reverse mapping); every other kind is
# drawing-only
MAPPED = {
    "breaker": "breaker", "load-switch": "switch", "disconnector": "switch", "fuse-switch-disconnector": "switch",
    "fuse": "fuse", "recloser": "recloser", "sectionalizer": "sectionalizer", "voltage-regulator": "regulator",
    "transformer-2w": "transformer", "autotransformer": "transformer", "shunt-capacitor": "shunt_capacitor",
    "load": "spot_load", "generator": "spot_load", "grid-source": "source",
}  # fmt: skip
SERIES_PINS = ("t1", "t2")  # upstream, downstream
_ONE_PIN = {"shunt-capacitor": "t1", "load": "t_top", "generator": "t_bottom", "grid-source": "t_bottom"}
# gridwright-vision class without a network device -> drawing-only symbol kind
_DRAWING = {
    "current_transformer": "ct", "voltage_transformer": "pt", "surge_arrester": "arrester", "earth": "earth",
    "relay": "protective-relay",
}  # fmt: skip
_METERS = (
    (r"\bK?WH\b|ENERGY", "energy-meter"), (r"\bK?VARH?\b", "varmeter"), (r"\bPF\b|COS", "power-factor-meter"),
    (r"\bHZ\b|FREQ", "frequency-meter"), (r"\b[KM]?W\b|WATT", "wattmeter"), (r"\bK?V\b|VOLT", "voltmeter"),
    (r"\bK?A\b|AMM|AMP", "ammeter"),
)  # fmt: skip
_ORDER = {"from": 0, "body": 1, "to": 2}
_ID_BAD = re.compile(r"[^A-Za-z0-9_-]")


# ---------------------------------------------------------------- symbol catalogue
@cache
def symbols() -> dict[str, dict[str, Any]]:
    """The platform's symbol catalogue (id -> entry), vendored and drift-tested."""
    text = resources.files("gridwright_vision.schema").joinpath("sld-symbols.json").read_text(encoding="utf-8")
    return {s["id"]: s for s in json.loads(text)["symbols"]}


def pins(kind: str) -> dict[str, XY]:
    """Pin id -> position in the symbol's own coordinates (the hotspot is the origin)."""
    return {t["id"]: (float(t["x"]), float(t["y"])) for t in symbols().get(kind, {}).get("terminals", [])}


def transform(local: XY, placement: dict[str, Any]) -> XY:
    """Symbol coordinates -> diagram: scale, mirror (flip x), turn clockwise, move (the editor's transformPoint)."""
    s = placement.get("scale", 1.0) or 1.0
    x, y = local[0] * s, local[1] * s
    if placement.get("mirror"):
        x = -x
    rot = placement.get("rot", 0) or 0
    if rot == 90:
        x, y = -y, x
    elif rot == 180:
        x, y = -x, -y
    elif rot == 270:
        x, y = y, -x
    return (x + placement["at"][0], y + placement["at"][1])


def element_kind(device: dict[str, Any]) -> str | None:
    """Symbol kind of a network device, or None for conductors (drawn as the wires of their section)."""
    if device["type"] in ("cable", "overhead_line"):
        return None
    attrs = device.get("attributes") or {}
    if device["type"] == "switch" and attrs.get("cim_type") == "Disconnector":
        return "disconnector"
    if device["type"] == "spot_load" and (attrs.get("cim_type") in _GENERATOR_CIM or attrs.get("der")):
        return "generator"
    return _KIND.get(device["type"])


def drawing_kind(c: Component) -> str | None:
    """Symbol kind of a recognised symbol the network has no device for."""
    if c.cls == "meter":
        text = f"{c.name or ''} {c.text or ''}".upper()
        return next((kind for pattern, kind in _METERS if re.search(pattern, text)), "energy-meter")
    return _DRAWING.get(c.cls)


def is_series(kind: str) -> bool:
    return kind not in _ONE_PIN and all(p in pins(kind) for p in SERIES_PINS)


def main_pin(kind: str) -> str | None:
    """The pin a one-pin symbol hangs on (the first of the catalogue for drawing-only kinds)."""
    return _ONE_PIN.get(kind) or next(iter(pins(kind)), None)


def make_id(text: str, taken: set[str]) -> str:
    """A document id: ``[A-Za-z0-9_-]`` only (the editor splits pin references at the first dot), unique."""
    base = _ID_BAD.sub("_", text) or "x"
    out, n = base, 1
    while out in taken:
        n += 1
        out = f"{base}_{n}"
    taken.add(out)
    return out


def wire_id(a: str, b: str) -> str:
    """The editor's ``wireIdFromEnds``: FNV-1a of the sorted ends, base 36."""
    h = 0x811C9DC5
    for ch in "|".join(sorted((a, b))):
        h = ((h ^ ord(ch)) * 0x01000193) & 0xFFFFFFFF
    digits, out = "0123456789abcdefghijklmnopqrstuvwxyz", ""
    while True:
        h, r = divmod(h, 36)
        out = digits[r] + out
        if not h:
            return f"w_{out}"


# ---------------------------------------------------------------- what is drawn where
@dataclass
class _Item:
    """One symbol of the document and the drawn points its pins belong on (prepared-image pixels)."""

    id: str
    kind: str
    ref: str | None
    name: str | None
    comp: Component | None = None
    device: dict[str, Any] | None = None
    targets: dict[str, Point] = field(default_factory=dict)  # pin -> drawn terminal point
    guess: dict[str, Point] = field(default_factory=dict)  # pin -> point taken from the box (nothing was traced)
    box: tuple[float, float, float, float] | None = None  # the drawn symbol
    ends: dict[str, str] = field(default_factory=dict)  # pin -> group key


@dataclass
class _Att:
    end: str  # "<element>.<pin>", or "~<section>.<a|b>" for the end of a conductor
    point: Point | None
    section: str | None


@dataclass
class _Group:
    """A piece of wire as drawn: the main piece of a network node, the far side of a CT, or an open end."""

    key: str
    node: str | None = None  # the network node it draws
    atts: list[_Att] = field(default_factory=list)
    anchor: str | None = None  # id of its busbar or junction
    bus: dict[str, Any] | None = None
    at: XY | None = None  # junction position (diagram units)


def terminal_nodes(code: str, c: Component) -> list[str]:
    """Network node of each terminal of a two-terminal symbol, as ``build.build_network`` names them."""
    terms = [f"{code}:{t}" if t else f"{code}:{c.id}.T{i}" for i, t in enumerate(c.terminals)]
    terms += [f"{code}:{c.id}.T{i}" for i in range(len(terms), 2)]
    if terms[0] == terms[1]:
        terms[1] = f"{code}:{c.id}.T1"
    return terms


def _stub_nodes(network: dict[str, Any]) -> set[str]:
    """Own nodes of loads, capacitors and generators: the symbol's pin stands for them, no junction is drawn."""
    devices: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for d in network["devices"]:
        devices[d["section_id"]].append(d)
    touch: dict[str, int] = defaultdict(int)
    for s in network["sections"]:
        touch[s["from_node"]] += 1
        touch[s["to_node"]] += 1
    out = set()
    for s in network["sections"]:
        kinds = [element_kind(d) for d in devices.get(s["id"], [])]
        if kinds and all(k in _ONE_PIN for k in kinds) and touch[s["to_node"]] == 1 and s["to_node"] != network["head_node_id"]:
            out.add(s["to_node"])
    return out


class _Plan:
    """Items (symbols) and groups (wire pieces) of a drawing, from the network and the diagram it was built from."""

    def __init__(self, network: dict[str, Any], diagram: Diagram) -> None:
        self.network, self.diagram = network, diagram
        self.code = code = network["feeder_code"]
        self.items: list[_Item] = []
        self.groups: dict[str, _Group] = {}
        self.conductors: list[str] = []
        self.taken: set[str] = set()
        self.nodes = {n["id"] for n in network["nodes"]}
        self.stubs = _stub_nodes(network)
        extras = [*diagram.extras, *(c for c in diagram.components
                                     if (s := catalogue.get(c.cls)) is not None and s.model == "none")]  # fmt: skip
        comps = {c.id: c for c in [*diagram.components, *extras]}
        sections = {s["id"]: s for s in network["sections"]}

        # the source
        if network.get("source"):
            comp = next((c for c in diagram.components
                         if (s := catalogue.get(c.cls)) is not None and s.model == "source" and c.terminals), None)  # fmt: skip
            src = network["source"]
            item = self._item(f"source:{src['id']}", "grid-source", (comp.name if comp else None) or "Source", comp)
            node = src["node_id"]
            self._attach(item, "t_bottom", self._end(comp, 0, node), None, 0)

        # network devices, section by section
        for d in sorted(network["devices"], key=lambda d: _ORDER.get(d.get("location", "body"), 1)):
            s = sections[d["section_id"]]
            attrs = d.get("attributes") or {}
            comp = comps.get(attrs.get("component", ""))
            kind = element_kind(d)
            if kind is None:  # a conductor: the wire of its section
                i, j = self._ends_of(comp, s)
                self.conductors.append(s["id"])
                self._group(self._end(comp, i, s["from_node"])).atts.append(
                    _Att(f"~{s['id']}.a", self._point(comp, i), s["id"]))  # fmt: skip
                self._group(self._end(comp, j, s["to_node"])).atts.append(
                    _Att(f"~{s['id']}.b", self._point(comp, j), s["id"]))  # fmt: skip
                continue
            name = d.get("label") or d["id"].rsplit(":", 1)[-1]
            way = attrs.get("rmu_way")
            item = self._item(f"{d['type']}:{d['id']}", kind, name, None if way else comp, d)
            if way and comp is not None:  # one RMU drawn for several ways: a switch from its bus to each way
                k = way - 1
                p = self._point(comp, k)
                if p is not None and comp.box:
                    cx, cy = (comp.box[0] + comp.box[2]) / 2, (comp.box[1] + comp.box[3]) / 2
                    if abs(p[0] - cx) >= abs(p[1] - cy):
                        inner = (p[0] + math.copysign(min(abs(p[0] - cx) * 0.6, 60.0), cx - p[0]), p[1])
                    else:
                        inner = (p[0], p[1] + math.copysign(min(abs(p[1] - cy) * 0.6, 60.0), cy - p[1]))
                    item.targets = {"t1": inner, "t2": p}
                bus = f"{code}:{comp.id}.bus"  # the section may run either way: the BFS orients it from the head
                way_node = s["to_node"] if s["from_node"] == bus else s["from_node"]
                self._attach(item, "t1", bus, s["id"])
                self._attach(item, "t2", self._net_key(comp, k) or way_node, s["id"])
            elif is_series(kind):
                i, j = self._ends_of(comp, s)
                self._attach(item, "t1", self._end(comp, i, s["from_node"]), s["id"], i)
                self._attach(item, "t2", self._end(comp, j, s["to_node"]), s["id"], j)
            else:
                self._attach(item, main_pin(kind), self._end(comp, 0, s["from_node"]), s["id"], 0)

        # symbols the network has no device for
        for c in extras:
            kind = drawing_kind(c)
            if kind is None:
                continue
            item = self._item(None, kind, c.name, c)
            if catalogue.SYMBOLS[c.cls].terminals == 2:
                keys = [self._net_key(c, i) for i in range(2)]
                split = len(set(c.terminals[:2])) > 1  # read without tracing: its sides are two network nodes
                for i, pin in enumerate(SERIES_PINS):
                    if keys[i] and not (split and i == 1):
                        self._attach(item, pin, keys[i], None, i)
            elif (key := self._net_key(c, 0)) and (pin := main_pin(kind)):
                self._attach(item, pin, key, None, 0)

        for node in sorted(self.nodes - self.stubs):  # nodes nothing drawn touches still get their junction
            self._group(node)

    # ----- helpers
    def _item(self, ref: str | None, kind: str, name: str | None, comp: Component | None,
              device: dict[str, Any] | None = None) -> _Item:  # fmt: skip
        eid = make_id(ref if ref else f"{kind}:{comp.id if comp else len(self.items)}", self.taken)
        box = tuple(float(v) for v in comp.box) if comp is not None and comp.box else None
        item = _Item(eid, kind, ref, name, comp, device, box=box)  # type: ignore[arg-type]
        self.items.append(item)
        return item

    def _group(self, key: str) -> _Group:
        if key not in self.groups:
            self.groups[key] = _Group(key, node=key if key in self.nodes else None)
        return self.groups[key]

    def _net_key(self, c: Component | None, i: int | None) -> str | None:
        """Group of terminal ``i``: the piece of its net it is drawn on."""
        if c is None or i is None or i >= len(c.terminals) or not c.terminals[i]:
            return None
        piece = c.pieces[i] if i < len(c.pieces) and c.pieces[i] else c.terminals[i]
        return f"{self.code}:{piece}"

    def _end(self, c: Component | None, i: int | None, node: str) -> str:
        """Group of a device end on network node ``node``."""
        key = self._net_key(c, i)
        if key is None or c is None or node == f"{self.code}:{c.id}.T{i}":
            return node
        return key

    def _ends_of(self, c: Component | None, s: dict[str, Any]) -> tuple[int | None, int | None]:
        """Terminal indices of a two-terminal symbol on the from and the to node of its section."""
        if c is None:
            return None, None
        nodes = terminal_nodes(self.code, c)
        i = nodes.index(s["from_node"]) if s["from_node"] in nodes else None
        j = nodes.index(s["to_node"]) if s["to_node"] in nodes else None
        return i, j

    @staticmethod
    def _point(c: Component | None, i: int | None) -> Point | None:
        if c is None or i is None or i >= len(c.terminal_points) or c.terminal_points[i] is None:
            return None
        p = c.terminal_points[i]
        return (float(p[0]), float(p[1]))  # type: ignore[index]

    def _attach(self, item: _Item, pin: str | None, key: str, section: str | None, i: int | None = None) -> None:
        if pin is None:
            return
        p = self._point(item.comp, i) if pin not in item.targets else item.targets[pin]
        if p is not None:
            item.targets[pin] = p
        item.ends[pin] = key
        self._group(key).atts.append(_Att(f"{item.id}.{pin}", p, section))


def drawn_pins(network: dict[str, Any], diagram: Diagram) -> dict[str, dict[str, Point]]:
    """Element id -> pin -> the point where the drawing's wire reaches that pin (prepared-image pixels)."""
    return {i.id: dict(i.targets) for i in _Plan(network, diagram).items if i.targets}


# ---------------------------------------------------------------- placing a symbol on its drawn terminals
def _place(kind: str, targets: dict[str, XY], box: tuple[float, float, float, float] | None) -> dict[str, Any] | None:
    """Placement (hotspot, turn, mirror, scale) that puts the pins on ``targets`` (diagram units).

    Two pins fix turn, scale and hotspot (the mirror follows the side the body was drawn on); one pin fixes the
    hotspot, the drawn box gives turn and size. Without any drawn point the box centre is the symbol's centre.
    """
    sym = symbols().get(kind)
    if sym is None:
        return None
    local = pins(kind)
    vx, vy, vw, vh = (float(v) for v in sym["viewBox"].split())
    centre = (vx + vw / 2, vy + vh / 2)
    drawn_centre = ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2) if box else None
    side = max(box[2] - box[0], box[3] - box[1]) if box else None
    known = [p for p in targets if p in local]
    best: tuple[tuple[float, ...], dict[str, Any]] | None = None
    for rot in (0, 90, 180, 270):
        for mirror in (False, True):
            p: dict[str, Any] = {"at": (0.0, 0.0), "rot": rot, "mirror": mirror, "scale": 1.0}
            if len(known) >= 2:
                a, b = known[0], known[1]
                d_local = math.dist(local[a], local[b]) or 1.0
                p["scale"] = round(min(max(math.dist(targets[a], targets[b]) / d_local, MIN_SCALE), MAX_SCALE), 3)
                ta, tb = transform(local[a], p), transform(local[b], p)
                p["at"] = ((targets[a][0] + targets[b][0] - ta[0] - tb[0]) / 2, (targets[a][1] + targets[b][1] - ta[1] - tb[1]) / 2)
                error = sum(math.dist(transform(local[k], p), targets[k]) for k in (a, b))
            else:
                if side is not None:
                    p["scale"] = round(min(max(side / max(vw, vh), 0.4), MAX_SCALE), 3)
                if known:
                    t = transform(local[known[0]], p)
                    p["at"] = (targets[known[0]][0] - t[0], targets[known[0]][1] - t[1])
                elif drawn_centre is not None:
                    if rot or mirror:
                        continue
                    t = transform(centre, p)
                    p["at"] = (drawn_centre[0] - t[0], drawn_centre[1] - t[1])
                else:
                    return None
                error = 0.0
            body = math.dist(transform(centre, p), drawn_centre) if drawn_centre else 0.0
            score = (round(error, 3), round(body, 3), float(mirror), float(rot))
            if best is None or score < best[0]:
                best = (score, p)
    if best is None:
        return None
    p = best[1]
    return {"at": [round(p["at"][0], 2), round(p["at"][1], 2)], "rot": p["rot"], "mirror": p["mirror"], "scale": p["scale"]}


def _box_targets(kind: str, box: tuple[float, float, float, float], order: list[str]) -> dict[str, XY]:
    """Pins on the box edges, for a symbol whose wires were not traced (vision-only reading)."""
    x0, y0, x1, y1 = box
    if len(order) >= 2:
        if (y1 - y0) >= (x1 - x0):
            return {order[0]: ((x0 + x1) / 2, y0), order[1]: ((x0 + x1) / 2, y1)}
        return {order[0]: (x0, (y0 + y1) / 2), order[1]: (x1, (y0 + y1) / 2)}
    if not order:
        return {}
    sym = symbols()[kind]
    _, vy, _, vh = (float(v) for v in sym["viewBox"].split())
    above = pins(kind)[order[0]][1] <= vy + vh / 2
    return {order[0]: ((x0 + x1) / 2, y0 if above else y1)}


# ---------------------------------------------------------------- the traced ink of one wire piece
class _Ink:
    """Graph of the traced wire paths of one piece: route along the ink between two points."""

    def __init__(self, paths: list[list[XY]]) -> None:
        self.pts: list[XY] = []
        self.adj: list[dict[int, float]] = []
        ends: list[int] = []
        for path in paths:
            pts = _rdp(path, 0.6)
            if len(pts) < 2:
                continue
            first = len(self.pts)
            for k, p in enumerate(pts):
                self.pts.append(p)
                self.adj.append({})
                if k:
                    self._edge(first + k - 1, first + k)
            ends += [first, len(self.pts) - 1]
        cells: dict[tuple[int, int], list[int]] = defaultdict(list)
        for i in ends:
            cells[(int(self.pts[i][0] // LINK), int(self.pts[i][1] // LINK))].append(i)
        for i in ends:
            cx, cy = int(self.pts[i][0] // LINK), int(self.pts[i][1] // LINK)
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for j in cells.get((cx + dx, cy + dy), ()):
                        if j > i and math.dist(self.pts[i], self.pts[j]) <= LINK:
                            self._edge(i, j)

    def _edge(self, i: int, j: int) -> None:
        w = math.dist(self.pts[i], self.pts[j])
        self.adj[i][j] = self.adj[j][i] = w

    def nearest(self, p: XY | None, limit: float = ROUTE_TOLERANCE) -> int | None:
        if p is None or not self.pts:
            return None
        i = min(range(len(self.pts)), key=lambda k: (self.pts[k][0] - p[0]) ** 2 + (self.pts[k][1] - p[1]) ** 2)
        return i if math.dist(self.pts[i], p) <= limit else None

    def distances(self, src: int) -> tuple[list[float], list[int]]:
        dist = [math.inf] * len(self.pts)
        prev = [-1] * len(self.pts)
        dist[src] = 0.0
        heap = [(0.0, src)]
        while heap:
            d, i = heapq.heappop(heap)
            if d > dist[i]:
                continue
            for j, w in self.adj[i].items():
                if d + w < dist[j]:
                    dist[j], prev[j] = d + w, i
                    heapq.heappush(heap, (d + w, j))
        return dist, prev

    def path(self, prev: list[int], goal: int) -> list[int]:
        out = [goal]
        while prev[out[-1]] >= 0:
            out.append(prev[out[-1]])
        return out[::-1]

    def split(self, i: int, j: int, p: XY) -> int:
        """A new vertex at ``p`` on the edge i-j."""
        self.pts.append(p)
        self.adj.append({})
        k = len(self.pts) - 1
        self._edge(i, k)
        self._edge(k, j)
        return k


def _rdp(points: list[XY], tolerance: float) -> list[XY]:
    """Douglas-Peucker: the polyline without points closer than ``tolerance`` to it."""
    if len(points) < 3:
        return list(points)
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        i, j = stack.pop()
        a, b = points[i], points[j]
        length = math.dist(a, b)
        best, k = 0.0, -1
        for m in range(i + 1, j):
            p = points[m]
            off = (abs((b[0] - a[0]) * (a[1] - p[1]) - (a[0] - p[0]) * (b[1] - a[1])) / length) if length > 1e-9 else math.dist(a, p)
            if off > best:
                best, k = off, m
        if best > tolerance and k > 0:
            keep[k] = True
            stack += [(i, k), (k, j)]
    return [p for p, f in zip(points, keep, strict=True) if f]


def _runs(points: list[XY], short: float = 2.5) -> list[tuple[str, float, float]]:
    """A polyline as alternating horizontal/vertical runs: (orientation, its fixed coordinate, length).

    Segments take their dominant axis, neighbours of one orientation merge, and runs shorter than ``short`` (pen
    wobble, the last pixels before a symbol) are dropped.
    """
    runs: list[list[Any]] = []  # orientation, sum(coordinate * length), length
    for a, b in zip(points, points[1:], strict=False):
        dx, dy = abs(b[0] - a[0]), abs(b[1] - a[1])
        if dx + dy < 1e-6:
            continue
        o = "h" if dx >= dy else "v"
        length = max(dx, dy)
        coord = (a[1] + b[1]) / 2 if o == "h" else (a[0] + b[0]) / 2
        if runs and runs[-1][0] == o:
            runs[-1][1] += coord * length
            runs[-1][2] += length
        else:
            runs.append([o, coord * length, length])
    changed = True
    while changed and len(runs) > 1:
        changed = False
        k = min(range(len(runs)), key=lambda i: runs[i][2])
        if runs[k][2] < short:
            del runs[k]
            changed = True
            merged: list[list[Any]] = []
            for r in runs:
                if merged and merged[-1][0] == r[0]:
                    merged[-1][1] += r[1]
                    merged[-1][2] += r[2]
                else:
                    merged.append(r)
            runs = merged
    return [(o, s / n, n) for o, s, n in runs]


def _ortho(points: list[XY], free_a: str | None = None, free_b: str | None = None) -> list[XY]:
    """An orthogonal path from points[0] to points[-1] along the polyline between them.

    ``free_a`` / ``free_b`` ("x" or "y"): that coordinate of the end may slide (a tap on a busbar); the returned
    path's end then says where it landed.
    """
    a, b = points[0], points[-1]
    runs = _runs(_rdp(points, 1.5))
    if not runs:
        return [a, b]

    def fixed(o: str, p: XY) -> float:
        return p[1] if o == "h" else p[0]

    coords = [c for _, c, _ in runs]
    kinds = [o for o, _, _ in runs]
    slide_a = (free_a == "x" and kinds[0] == "v") or (free_a == "y" and kinds[0] == "h")
    slide_b = (free_b == "x" and kinds[-1] == "v") or (free_b == "y" and kinds[-1] == "h")
    if len(runs) == 1:
        o = kinds[0]
        if slide_a and slide_b:
            c = coords[0]
        elif slide_a:
            c = fixed(o, b)
        elif slide_b:
            c = fixed(o, a)
        elif abs(fixed(o, a) - fixed(o, b)) <= 0.01:
            c = fixed(o, a)
        else:  # the ends are not in line: a jog half way
            if o == "v":
                m = (a[1] + b[1]) / 2
                return [a, (a[0], m), (b[0], m), b]
            m = (a[0] + b[0]) / 2
            return [a, (m, a[1]), (m, b[1]), b]
        if o == "v":
            return [(c, a[1]), (c, b[1])]
        return [(a[0], c), (b[0], c)]
    if not slide_a:
        coords[0] = fixed(kinds[0], a)
    if not slide_b:
        coords[-1] = fixed(kinds[-1], b)
    start = ((coords[0], a[1]) if kinds[0] == "v" else (a[0], coords[0]))
    end = ((coords[-1], b[1]) if kinds[-1] == "v" else (b[0], coords[-1]))
    out = [start]
    for k in range(1, len(runs)):
        v, h = (coords[k - 1], coords[k]) if kinds[k - 1] == "v" else (coords[k], coords[k - 1])
        out.append((v, h))
    out.append(end)
    return out


# ---------------------------------------------------------------- the document
def build_sld(
    network: dict[str, Any],
    diagram: Diagram,
    points: dict[str, Any] | None = None,
    *,
    underlay: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The SLD document of ``network`` over the drawing ``diagram`` was read from.

    ``points``: where ``build_network`` saw each node (pixels), used for nodes without traced ink.
    """
    plan = _Plan(network, diagram)
    code = plan.code
    points = points or {}
    nets = {f"{code}:{n.id}": n for n in diagram.nets}
    node_label = {n["id"]: n.get("label") for n in network["nodes"]}
    loads = {ld["device_id"]: ld for ld in network.get("loads", [])}

    def u(p: Point) -> XY:
        return (float(p[0]) * SCALE, float(p[1]) * SCALE)

    # ----- symbols on their drawn terminals
    layout: dict[str, dict[str, Any]] = {}
    for item in plan.items:
        targets = {pin: u(p) for pin, p in item.targets.items()}
        box = tuple(v * SCALE for v in item.box) if item.box else None
        if not targets and box:
            targets = _box_targets(item.kind, box, list(item.ends))  # type: ignore[arg-type]
        placement = _place(item.kind, targets, box)  # type: ignore[arg-type]
        if placement is not None:
            layout[item.id] = placement
    kind_of = {i.id: i.kind for i in plan.items}

    def pin_at(end: str) -> XY | None:
        eid, _, pin = end.partition(".")
        if eid not in layout or pin not in pins(kind_of[eid]):
            return None
        x, y = transform(pins(kind_of[eid])[pin], layout[eid])
        return (round(x, 2), round(y, 2))

    # ----- anchors: a busbar or junction per network node, a junction where three or more ends meet elsewhere
    inks: dict[str, _Ink] = {}
    by_piece: dict[str, list[list[XY]]] = defaultdict(list)
    for path, piece in zip(diagram.wires, diagram.wire_pieces or [None] * len(diagram.wires), strict=False):
        if piece and len(path) >= 2:
            by_piece[f"{code}:{piece}"].append([u(p) for p in path])
    buses: list[dict[str, Any]] = []
    junctions: list[dict[str, Any]] = []
    for g in plan.groups.values():
        inks[g.key] = ink = _Ink(by_piece.get(g.key, []))
        if g.node is None and len(g.atts) < 3:
            continue
        net = nets.get(g.key)
        short = g.key.rsplit(":", 1)[-1] if g.key.startswith(f"{code}:") else g.key
        if g.node is not None and net is not None and net.extent:
            x0, y0, x1, y1 = (v * SCALE for v in net.extent)
            w, h = x1 - x0, y1 - y0
            g.anchor = make_id(f"bus_{g.node}", plan.taken)
            g.bus = {"at": [round((x0 + x1) / 2, 2), round((y0 + y1) / 2, 2)], "span": round(max(w, h, 20.0), 2),
                     "rot": 90 if h > w else 0}  # fmt: skip
            bus: dict[str, Any] = {"id": g.anchor, "ref": f"node:{g.node}", "name": node_label.get(g.node) or short}
            if net.kv:
                bus["params"] = {"Un": float(net.kv)}
            bus["layout"] = g.bus
            buses.append(bus)
            continue
        g.anchor = make_id(f"j_{g.node or g.key}", plan.taken)
        g.at = _junction_point(g, ink, pin_at, u)
        if g.at is None and g.node in points:
            g.at = u(points[g.node])
        if g.at is None and net is not None and net.point is not None and not net.pieces:
            g.at = u(net.point)
        j: dict[str, Any] = {"id": g.anchor}
        if g.node is not None:
            j["ref"] = f"node:{g.node}"
        junctions.append(j)

    # ----- wires: every end of a group to its anchor, or the two ends of a group without one to each other
    @dataclass
    class _Wire:
        ends: list[str]
        section: str | None
        group: str
        route: list[XY] | None = None

    wires: list[_Wire] = []
    for g in plan.groups.values():
        ink = inks[g.key]
        if g.anchor is not None:
            for a in g.atts:
                wires.append(_Wire([a.end, g.anchor], a.section, g.key, _route(ink, a, g, pin_at, u)))
        elif len(g.atts) == 2:
            a, b = g.atts
            route = None
            ia, ib = ink.nearest(_att_point(a, pin_at, u)), ink.nearest(_att_point(b, pin_at, u))
            if ia is not None and ib is not None:
                dist, prev = ink.distances(ia)
                if math.isfinite(dist[ib]):
                    route = [ink.pts[k] for k in ink.path(prev, ib)]
            wires.append(_Wire([a.end, b.end], a.section or b.section, g.key, route))

    # a conductor is the wire of its section: the two wires that reach its ends become one
    for sid in plan.conductors:
        a = next((w for w in wires if f"~{sid}.a" in w.ends), None)
        b = next((w for w in wires if f"~{sid}.b" in w.ends), None)
        if a is None or b is None:
            wires = [w for w in wires if w is not a and w is not b]
            continue
        ra = a.route if a.ends[0] != f"~{sid}.a" else (a.route[::-1] if a.route else None)
        rb = b.route if b.ends[0] == f"~{sid}.b" else (b.route[::-1] if b.route else None)
        other_a = next(e for e in a.ends if e != f"~{sid}.a")
        other_b = next(e for e in b.ends if e != f"~{sid}.b")
        a.ends, a.section, a.route = [other_a, other_b], sid, (ra + rb if ra and rb else None)
        wires.remove(b)
    wires = [w for w in wires if w.ends[0] != w.ends[1]]

    anchors = {g.anchor: g for g in plan.groups.values() if g.anchor}

    def end_at(end: str) -> XY | None:
        if end in anchors:
            g = anchors[end]
            return (g.bus["at"][0], g.bus["at"][1]) if g.bus else g.at
        return pin_at(end)

    def free(end: str) -> str | None:
        g = anchors.get(end)
        return ("y" if g.bus["rot"] else "x") if g is not None and g.bus else None

    # ----- line up the ends of straight wires (a symbol or junction moves by at most ALIGN)
    parent: dict[tuple[str, str], tuple[str, str]] = {}
    values: dict[tuple[str, str], list[float]] = defaultdict(list)

    def find(k: tuple[str, str]) -> tuple[str, str]:
        parent.setdefault(k, k)
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    for w in wires:
        pa, pb = end_at(w.ends[0]), end_at(w.ends[1])
        if pa is None or pb is None or free(w.ends[0]) or free(w.ends[1]):
            continue
        runs = _runs(_rdp([pa, *(w.route or [])[1:-1], pb], 1.5))
        if len(runs) != 1:
            continue
        axis = "x" if runs[0][0] == "v" else "y"
        k = 0 if axis == "x" else 1
        if abs(pa[k] - pb[k]) > ALIGN or abs(pa[1 - k] - pb[1 - k]) <= ALIGN:
            continue
        ka, kb = (w.ends[0].partition(".")[0], axis), (w.ends[1].partition(".")[0], axis)
        values[ka].append(pa[k])
        values[kb].append(pb[k])
        parent[find(ka)] = find(kb)
    clusters: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
    for k in values:
        clusters[find(k)].append(k)
    for members in clusters.values():
        if any(max(values[m]) - min(values[m]) > 0.011 for m in members):
            continue  # one item with two pins on this line that are not in line themselves
        vals = sorted(values[m][0] for m in members)
        if vals[-1] - vals[0] > 2 * ALIGN:
            continue
        target = vals[len(vals) // 2]
        for m in members:
            shift = target - values[m][0]
            k = 0 if m[1] == "x" else 1
            if m[0] in layout:
                layout[m[0]]["at"][k] = round(layout[m[0]]["at"][k] + shift, 2)
            elif m[0] in anchors and anchors[m[0]].at is not None:
                at = list(anchors[m[0]].at)  # type: ignore[arg-type]
                at[k] += shift
                anchors[m[0]].at = (at[0], at[1])

    # ----- paths
    out_wires: list[dict[str, Any]] = []
    seen: set[str] = set()
    for w in wires:
        wid = wire_id(*w.ends)
        if wid in seen:
            continue
        seen.add(wid)
        doc_wire: dict[str, Any] = {"id": wid, "ends": list(w.ends)}
        if w.section:
            doc_wire["ref"] = f"section:{w.section}"
        pa, pb = end_at(w.ends[0]), end_at(w.ends[1])
        if pa is not None and pb is not None:
            fa, fb = free(w.ends[0]), free(w.ends[1])
            mid = (w.route or [])[1:-1]
            if fa and not w.route:
                pa = (pb[0], pa[1]) if fa == "x" else (pa[0], pb[1])
            if fb and not w.route:
                pb = (pa[0], pb[1]) if fb == "x" else (pb[0], pa[1])
            if fa and w.route:
                pa = (w.route[0][0], pa[1]) if fa == "x" else (pa[0], w.route[0][1])
            if fb and w.route:
                pb = (w.route[-1][0], pb[1]) if fb == "x" else (pb[0], w.route[-1][1])
            path = _ortho([pa, *mid, pb], fa, fb)
            for end, p in ((w.ends[0], path[0]), (w.ends[1], path[-1])):
                g = anchors.get(end)
                if g is not None and g.bus:  # a tap beyond the drawn end of the bar: the bar reaches it
                    k = 1 if g.bus["rot"] else 0
                    lo, hi = g.bus["at"][k] - g.bus["span"] / 2, g.bus["at"][k] + g.bus["span"] / 2
                    lo, hi = min(lo, p[k]), max(hi, p[k])
                    g.bus["at"][k], g.bus["span"] = round((lo + hi) / 2, 2), round(hi - lo, 2)
            clean = [[round(p[0], 2), round(p[1], 2)] for p in path]
            clean = [p for k, p in enumerate(clean) if k == 0 or p != clean[k - 1]]
            if len(clean) >= 2:
                doc_wire["path"] = clean
        out_wires.append(doc_wire)
    for j in junctions:
        g = anchors[j["id"]]
        if g.at is not None:
            j["layout"] = {"at": [round(g.at[0], 2), round(g.at[1], 2)]}

    # ----- elements
    elements: list[dict[str, Any]] = []
    for item in plan.items:
        e: dict[str, Any] = {"id": item.id, "kind": item.kind}
        if item.name:
            e["name"] = item.name
        if item.ref:
            e["ref"] = item.ref
            e["equipment"] = None
        text = (item.comp.text or "").strip() if item.comp is not None else ""
        if text and text != (item.name or ""):
            e["note"] = text
        state = _state(item)
        if state:
            e["state"] = state
        params = _params(item, loads)
        if params:
            e["params"] = params
        elements.append(e)

    meta: dict[str, Any] = {"format": FORMAT, "format_version": FORMAT_VERSION, "feeder_code": code, "revision": 0,
                            "source": "vision"}  # fmt: skip
    if underlay:
        meta["underlay"] = underlay
    return {
        "version": "1",
        "meta": {"title": diagram.title or code, "gridplan": meta},
        "elements": elements,
        "buses": buses,
        "junctions": junctions,
        "wires": out_wires,
        "layout": layout,
    }


def _att_point(a: _Att, pin_at, u) -> XY | None:
    """Where an end of a group is: its drawn point, else the pin as placed."""
    if a.point is not None:
        return u(a.point)
    return None if a.end.startswith("~") else pin_at(a.end)


def _junction_point(g: _Group, ink: _Ink, pin_at, u) -> XY | None:
    """Where the wires of a group meet: the traced branch point nearest to all its ends, else half way along the
    wire between two ends, else just beyond a single end."""
    pts = [p for a in g.atts if (p := _att_point(a, pin_at, u)) is not None]
    idx = [i for p in pts if (i := ink.nearest(p)) is not None]
    if len(idx) >= 2:
        tables = [ink.distances(i) for i in dict.fromkeys(idx)]
        first, prev = tables[0]
        reach = [k for k in range(len(ink.pts)) if math.isfinite(first[k])]
        branch = [k for k in reach if len(ink.adj[k]) >= 3]

        def cost(k: int) -> tuple[int, float]:
            ds = [t[0][k] for t in tables]
            return (sum(1 for d in ds if not math.isfinite(d)), sum(d for d in ds if math.isfinite(d)))

        if branch:
            return ink.pts[min(branch, key=cost)]
        other = next((i for i in idx[1:] if i != idx[0] and math.isfinite(first[i])), None)
        if other is not None:  # a plain wire between two ends: its middle
            route = ink.path(prev, other)
            half, walked = first[other] / 2, 0.0
            for a, b in zip(route, route[1:], strict=False):
                step = ink.adj[a][b]
                if walked + step >= half and step > 0:
                    f = (half - walked) / step
                    p = (ink.pts[a][0] + (ink.pts[b][0] - ink.pts[a][0]) * f, ink.pts[a][1] + (ink.pts[b][1] - ink.pts[a][1]) * f)
                    return ink.pts[ink.split(a, b, p)]
                walked += step
    if len(idx) == 1:  # one end: the far end of its wire
        dist, _ = ink.distances(idx[0])
        far = max((k for k in range(len(ink.pts)) if math.isfinite(dist[k])), key=lambda k: dist[k])
        if dist[far] >= 4.0:
            return ink.pts[far]
    if len(pts) >= 2:
        return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
    if len(pts) == 1:
        return (pts[0][0], pts[0][1] + 10.0)
    return None


def _route(ink: _Ink, a: _Att, g: _Group, pin_at, u) -> list[XY] | None:
    """Traced ink from an end of a group to its anchor (junction point, or the nearest point of the busbar)."""
    src = ink.nearest(_att_point(a, pin_at, u))
    if src is None:
        return None
    dist, prev = ink.distances(src)
    if g.bus is not None:
        k = 1 if g.bus["rot"] else 0
        lo, hi = g.bus["at"][k] - g.bus["span"] / 2 - ALIGN, g.bus["at"][k] + g.bus["span"] / 2 + ALIGN
        on_bar = [i for i, p in enumerate(ink.pts)
                  if math.isfinite(dist[i]) and abs(p[1 - k] - g.bus["at"][1 - k]) <= ALIGN and lo <= p[k] <= hi]  # fmt: skip
        if not on_bar:
            return None
        goal = min(on_bar, key=lambda i: dist[i])
    else:
        goal = ink.nearest(g.at, 1.0) if g.at is not None else None
        if goal is None or not math.isfinite(dist[goal]):
            return None
    return [ink.pts[i] for i in ink.path(prev, goal)]


def _state(item: _Item) -> dict[str, bool]:
    declared = {s["name"] for s in symbols().get(item.kind, {}).get("state") or []}
    is_open = bool(item.device and item.device.get("state") == "open")
    if item.device is None:
        return {}
    return {name: is_open for name in ("open", "blown") if name in declared}


def _params(item: _Item, loads: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Ratings read from the drawing, in the parameters the symbol declares (display values)."""
    declared = {p["name"] for p in symbols().get(item.kind, {}).get("params") or []}
    a = (item.device or {}).get("attributes") or {}
    out: dict[str, Any] = {}
    if "S" in declared and a.get("kva"):
        out["S"] = round(a["kva"] / 1000, 6)
    if "ratio" in declared and item.kind == "transformer-2w" and len(a.get("kv_ratio") or []) >= 2:
        out["ratio"] = "/".join(f"{v:g}" for v in a["kv_ratio"][:2])
    if "In" in declared and a.get("current_a"):
        out["In"] = a["current_a"]
    if "Q" in declared and a.get("kvar"):
        out["Q"] = round(a["kvar"] / 1000, 6)
    if "P" in declared and item.device is not None:
        load = loads.get(item.device["id"])
        if a.get("kw"):
            out["P"] = round(a["kw"] / 1000, 6)
        elif a.get("kva") and load:
            out["P"] = round(a["kva"] * load.get("power_factor_pct", 95.0) / 100 / 1000, 6)
    return out


# ---------------------------------------------------------------- reading a document
def gridplan(doc: dict[str, Any]) -> dict[str, Any]:
    return (doc.get("meta") or {}).get("gridplan") or {}


def placement(doc: dict[str, Any], element_id: str) -> dict[str, Any] | None:
    p = (doc.get("layout") or {}).get(element_id)
    return p if p and p.get("at") is not None else None


def end_point(doc: dict[str, Any], end: str, toward: XY | None = None) -> XY | None:
    """Diagram position of a wire end: a pin, a junction, or the point of a busbar nearest to ``toward``."""
    if "." in end:
        eid, _, pin = end.partition(".")
        e = next((x for x in doc.get("elements", []) if x["id"] == eid), None)
        p = placement(doc, eid)
        if e is None or p is None or pin not in pins(e["kind"]):
            return None
        return transform(pins(e["kind"])[pin], p)
    for b in doc.get("buses", []):
        if b["id"] == end:
            lay = b.get("layout")
            if not lay:
                return None
            if toward is None:
                return (lay["at"][0], lay["at"][1])
            k = 1 if lay.get("rot", 0) in (90, 270) else 0
            at = list(lay["at"])
            at[k] = min(max(toward[k], at[k] - lay["span"] / 2), at[k] + lay["span"] / 2)
            return (at[0], at[1])
    for j in doc.get("junctions", []):
        if j["id"] == end:
            return tuple(j["layout"]["at"]) if j.get("layout") else None  # type: ignore[return-value]
    return None


def wire_points(doc: dict[str, Any], wire: dict[str, Any]) -> list[XY] | None:
    """The polyline a wire is drawn along: its path, else straight between its ends; None if an end has no place."""
    if wire.get("path") and len(wire["path"]) >= 2:
        return [(p[0], p[1]) for p in wire["path"]]
    a, b = wire["ends"]
    pa = end_point(doc, a)
    pb = end_point(doc, b, pa)
    if pb is not None and "." not in a:
        pa = end_point(doc, a, pb)
    return [pa, pb] if pa is not None and pb is not None else None


def node_positions(doc: dict[str, Any], network: dict[str, Any] | None = None) -> dict[str, XY]:
    """Network node id -> where it is drawn: its busbar or junction; with ``network``, a load's or capacitor's
    own node is at the symbol's pin."""
    out: dict[str, XY] = {}
    for a in [*doc.get("junctions", []), *doc.get("buses", [])]:
        ref = a.get("ref") or ""
        if ref.startswith("node:") and a.get("layout"):
            out[ref[5:]] = (a["layout"]["at"][0], a["layout"]["at"][1])
    if network:
        sections = {s["id"]: s for s in network["sections"]}
        by_ref = {e.get("ref"): e for e in doc.get("elements", [])}
        for d in network["devices"]:
            e = by_ref.get(f"{d['type']}:{d['id']}")
            node = sections[d["section_id"]]["to_node"]
            if e is None or node in out or e["kind"] not in _ONE_PIN:
                continue
            p = end_point(doc, f"{e['id']}.{_ONE_PIN[e['kind']]}")
            if p is not None:
                out[node] = (round(p[0], 2), round(p[1], 2))
    return out


def overlay_error(doc: dict[str, Any], drawn: dict[str, dict[str, Point]]) -> dict[str, Any]:
    """Distance between each drawn terminal point and the document's pin there, in prepared-image pixels."""
    errors: list[float] = []
    worst: tuple[float, str] = (0.0, "")
    for eid, targets in drawn.items():
        for pin, p in targets.items():
            q = end_point(doc, f"{eid}.{pin}")
            if q is None:
                continue
            e = math.dist(q, (p[0] * SCALE, p[1] * SCALE)) / SCALE
            errors.append(e)
            if e > worst[0]:
                worst = (e, f"{eid}.{pin}")
    if not errors:
        return {"pins": 0, "mean_px": None, "max_px": None, "worst": None}
    return {"pins": len(errors), "mean_px": round(sum(errors) / len(errors), 2), "max_px": round(max(errors), 2),
            "worst": worst[1] or None}  # fmt: skip


# ---------------------------------------------------------------- validation
@cache
def schema() -> dict[str, Any]:
    """The platform's sld.schema.json (vendored, drift-tested)."""
    return json.loads(resources.files("gridwright_vision.schema").joinpath("sld.schema.json").read_text(encoding="utf-8"))


def schema_errors(doc: dict[str, Any]) -> list[str]:
    """JSON Schema errors, once the vendored schema is the 2.0 document's (it has ``version`` and ``elements``)."""
    from jsonschema import Draft202012Validator

    s = schema()
    if "version" not in (s.get("properties") or {}) or "format" in (s.get("required") or []):
        return []
    return [f"{'/'.join(map(str, e.absolute_path)) or '(root)'}: {e.message}" for e in Draft202012Validator(s).iter_errors(doc)]


_ID_OK = re.compile(r"^[A-Za-z0-9_:-]+$")


def validate_sld(doc: dict[str, Any], network: dict[str, Any] | None = None) -> list[str]:
    """Structural errors of an SLD document; with ``network``, also that every ``ref`` resolves into it and that
    every symbol device and every node of it is drawn."""
    errors: list[str] = []
    if doc.get("version") != "1":
        errors.append("version must be \"1\"")
    for key in ("elements", "buses", "junctions", "wires"):
        if not isinstance(doc.get(key, []), list):
            errors.append(f"{key} must be a list")
            return errors
    if not isinstance(doc.get("elements"), list):
        errors.append("elements is required")
        return errors
    gp = gridplan(doc)
    if gp.get("format") != FORMAT or not str(gp.get("format_version", "")).startswith("2."):
        errors.append("meta.gridplan must name format gridplan.sld 2.x")
    errors += schema_errors(doc)
    elements = {e.get("id"): e for e in doc["elements"]}
    anchors = {a.get("id"): a for a in [*doc.get("buses", []), *doc.get("junctions", [])]}
    ids = [i.get("id") for i in [*doc["elements"], *doc.get("buses", []), *doc.get("junctions", [])]]
    errors += [f"duplicate id {i}" for i in sorted({str(i) for i in ids if ids.count(i) > 1})]
    errors += [f"bad id {i!r}" for i in ids if not isinstance(i, str) or not _ID_OK.match(i)]
    for e in doc["elements"]:
        if e.get("kind") not in symbols():
            errors.append(f"{e.get('id')}: unknown kind {e.get('kind')!r}")
    for b in doc.get("buses", []):
        lay = b.get("layout")
        if lay and (len(lay.get("at", [])) != 2 or not lay.get("span", 0) > 0 or lay.get("rot", 0) not in (0, 90, 180, 270)):
            errors.append(f"{b.get('id')}: bad bus layout")
    for key, p in (doc.get("layout") or {}).items():
        if key not in elements:
            errors.append(f"layout: unknown element {key}")
        elif (len(p.get("at", [])) != 2 or p.get("rot", 0) not in (0, 90, 180, 270)
              or not MIN_SCALE <= p.get("scale", 1) <= MAX_SCALE):  # fmt: skip
            errors.append(f"layout {key}: bad placement")
    wire_ids = [w.get("id") for w in doc.get("wires", [])]
    errors += [f"duplicate wire id {i}" for i in sorted({str(i) for i in wire_ids if wire_ids.count(i) > 1})]
    for w in doc.get("wires", []):
        ends = w.get("ends") or []
        if len(ends) != 2:
            errors.append(f"wire {w.get('id')}: needs two ends")
            continue
        for end in ends:
            if "." in end:
                eid, _, pin = end.partition(".")
                if eid not in elements:
                    errors.append(f"wire {w['id']}: unknown element {eid}")
                elif pin not in pins(elements[eid].get("kind", "")):
                    errors.append(f"wire {w['id']}: {elements[eid].get('kind')} {eid} has no pin {pin}")
            elif end not in anchors:
                errors.append(f"wire {w['id']}: unknown end {end}")
        path = w.get("path")
        if path is not None:
            if len(path) < 2 or any(len(p) != 2 or not all(isinstance(c, int | float) and math.isfinite(c) for c in p) for p in path):
                errors.append(f"wire {w['id']}: bad path")
                continue
            for end, p in ((ends[0], path[0]), (ends[1], path[-1])):
                q = end_point(doc, end, (p[0], p[1]))
                if q is not None and math.dist(q, p) > 0.05:
                    errors.append(f"wire {w['id']}: path does not reach {end}")
    if network is None:
        return errors

    # references into the network
    nodes = {n["id"] for n in network["nodes"]}
    sections = {s["id"] for s in network["sections"]}
    devices = {f"{d['type']}:{d['id']}": d for d in network["devices"]}
    source = f"source:{network['source']['id']}" if network.get("source") else None
    seen: list[str] = []
    for e in doc["elements"]:
        ref = e.get("ref")
        if ref is None:
            if e.get("kind") in MAPPED:
                errors.append(f"{e['id']}: a {e['kind']} without ref is not in the network")
            continue
        seen.append(ref)
        if ref == source:
            if e["kind"] != "grid-source":
                errors.append(f"{e['id']}: the source is drawn as {e['kind']}")
        elif ref not in devices:
            errors.append(f"{e['id']}: ref {ref} is not in the network")
        elif element_kind(devices[ref]) != e["kind"]:
            errors.append(f"{e['id']}: {ref} is drawn as {e['kind']}, not {element_kind(devices[ref])}")
    errors += [f"ref {r} is drawn twice" for r in sorted({r for r in seen if seen.count(r) > 1})]
    wanted = {r for r, d in devices.items() if element_kind(d)} | ({source} if source else set())
    errors += [f"{r} is not drawn" for r in sorted(wanted - set(seen))]
    drawn_nodes: list[str] = []
    for a in anchors.values():
        ref = a.get("ref")
        if ref is None:
            continue
        if not ref.startswith("node:") or ref[5:] not in nodes:
            errors.append(f"{a['id']}: ref {ref} is not a node of the network")
        drawn_nodes.append(ref[5:])
    errors += [f"node {n} is drawn twice" for n in sorted({n for n in drawn_nodes if drawn_nodes.count(n) > 1})]
    errors += [f"node {n} is not drawn" for n in sorted(nodes - _stub_nodes(network) - set(drawn_nodes))]
    for w in doc.get("wires", []):
        ref = w.get("ref")
        if ref is not None and (not ref.startswith("section:") or ref[8:] not in sections):
            errors.append(f"wire {w.get('id')}: ref {ref} is not a section of the network")
    return errors
