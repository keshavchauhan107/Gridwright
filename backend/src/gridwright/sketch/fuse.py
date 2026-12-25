"""Fusion: detections + wire geometry + the model's links -> the IR (docs/sld-sketch-import.md, step 3).

Evidence rules, in order of trust:

1. **Geometry** (traced ink). A wire end inside a symbol's box (plus a small tolerance) is a *confirmed*
   connection; within a wider tolerance it is *proposed*. Strokes joined by a T or a dot are one node; strokes
   that cross without a dot are two nodes (an informational crossing issue lets the planner flip it). A busbar
   is the traced line along its box. Strokes that reach no symbol (text, the frame, the background of a
   photo) are left out; a gap of about a stroke between two circuit wires is joined and reported.
2. **Adjacency**. Two symbols drawn touching each other, with no wire between them, are *proposed* connected.
3. **The vision model's links**. They raise the confidence of geometry that agrees. When there is no usable
   geometry they become *proposed* connections; when geometry contradicts them they become low-confidence
   proposals plus a review issue. A model link is never *confirmed* on its own.

Nothing ambiguous is resolved here: an unresolved knot of strokes becomes an error issue, a near miss a warning.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass

import numpy as np

from gridwright.sketch.catalogue import UNKNOWN, Catalogue
from gridwright.sketch.detect import DetectionResult
from gridwright.sketch.geometry import WireGraph
from gridwright.sketch.ir import (
    Attribute,
    AttrStatus,
    BBox,
    ConnStatus,
    Detection,
    IrConnection,
    IrConnectivityNode,
    IrEquipment,
    IrIssue,
    IrTerminal,
    IssueKind,
    Point,
    SketchIR,
    SketchMeta,
    SketchSource,
    TextItem,
    Wire,
)
from gridwright.sketch.text import parse_ratings

RATING_KEYS = (
    "kva",
    "kv",
    "kv_secondary",
    "size_sqmm",
    "rated_a",
    "length_m",
    "kvar",
    "phases",
    "material",
    "normal_open",
)
UNITS = {
    "kva": "kVA",
    "kv": "kV",
    "kv_secondary": "kV",
    "size_sqmm": "mm2",
    "rated_a": "A",
    "length_m": "m",
    "kvar": "kvar",
}


@dataclass
class _Contact:
    equipment: str
    point: Point
    net: int
    distance: float


class _UnionFind:
    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def find(self, x: str) -> str:
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def attributes_from_text(*texts: str | None, confidence: float = 0.9) -> dict[str, Attribute]:
    """Ratings written next to a symbol as IR attributes (status ``read``)."""
    joined = " ".join(t for t in texts if t)
    parsed = parse_ratings(joined)
    out: dict[str, Attribute] = {}
    for key in RATING_KEYS:
        if key in parsed:
            out[key] = Attribute(
                value=parsed[key], unit=UNITS.get(key, ""), status=AttrStatus.READ, text=joined[:200],
                confidence=confidence * (0.8 if key == "kva" and parsed.get("kva_from_kw") else 1.0),
            )  # fmt: skip
    return out


def wire_masks(detections: DetectionResult, catalogue: Catalogue) -> list[BBox]:
    """Boxes blanked out before the wires are traced: symbols and text, but not busbars (a bus is a wire)."""
    symbols = [
        s.bbox
        for s in detections.symbols
        if (sym := catalogue.get(s.symbol)) is None or sym.platform != "bus"
    ]
    return symbols + [t.bbox for t in detections.texts if t.bbox is not None]


def fuse(
    detections: DetectionResult,
    wires: WireGraph | None,
    catalogue: Catalogue,
    *,
    source: SketchSource | None = None,
    stroke_px: float = 3.0,
) -> SketchIR:
    ir = SketchIR(
        catalogue_version=catalogue.version,
        source=source or SketchSource(),
        meta=SketchMeta(
            feeder_name=detections.feeder_name, voltage_kv=detections.voltage_kv, notes=list(detections.notes)
        ),
        recognition={
            "detector": detections.detector,
            "model": detections.model,
            "prompt_version": detections.prompt_version,
            "usage": detections.usage,
            "geometry": wires is not None,
        },
    )
    stroke = max(1.0, wires.stroke_px if wires else stroke_px)
    # wire ends of a clean contact sit about one stroke from the (masked) symbol box
    tight, loose = 2 * stroke + 3, 6 * stroke + 8

    # ------------------------------------------------------------------ equipment from detections
    by_detection: dict[str, IrEquipment] = {}
    for i, s in enumerate(detections.symbols, start=1):
        det = Detection(
            id=f"D{i}", symbol=s.symbol, bbox=s.bbox, confidence=s.confidence, detector=detections.detector,
            label=s.label, text=s.text,
        )  # fmt: skip
        ir.detections.append(det)
        sym = catalogue.get(s.symbol)
        eq = IrEquipment(
            id=f"E{i}",
            symbol=s.symbol if sym else UNKNOWN,
            cim_class=sym.cim_class if sym else None,
            name=s.label,
            attributes=attributes_from_text(s.label, s.text),
            detection_ids=[det.id],
            bbox=s.bbox,
            confidence=s.confidence,
        )
        if eq.name is None and (name := parse_ratings(s.text).get("name")):
            eq.name = name
        if sym is not None and not sym.multi_terminal:
            eq.terminals = [
                IrTerminal(id=f"{eq.id}.T{n}", equipment_id=eq.id, sequence=n)
                for n in range(1, sym.terminal_count + 1)
            ]
        ir.equipment.append(eq)
        by_detection[s.id] = eq
        if sym is None:
            ir.issues.append(
                IrIssue(
                    id=ir.next_id("I"), kind=IssueKind.UNKNOWN_SYMBOL, severity="error", element_ids=[eq.id],
                    message=f"Unrecognised symbol {eq.id}{f' ({s.label})' if s.label else ''}: choose its type",
                )
            )  # fmt: skip
        elif not sym.modelled:
            ir.issues.append(
                IrIssue(
                    id=ir.next_id("I"), kind=IssueKind.NOT_MODELLED, severity="info", element_ids=[eq.id],
                    message=f"{sym.label} {eq.name or eq.id} is recorded but not part of the network model",
                    resolved=True,
                )
            )  # fmt: skip

    _assign_texts(ir, detections)

    # ------------------------------------------------------------------ geometry: contacts and nodes
    uf = _UnionFind()
    connections: list[tuple[str, str, ConnStatus, float, str, list[str]]] = []  # terminal, group key, ...
    net_points: dict[int, list[Point]] = defaultdict(list)
    kept: set[int] = set()  # nets that reach a symbol; the others are text, frame or background
    if wires is not None:
        for net in wires.nets:
            uf.find(f"net{net.id}")
            net_points[net.id] = list(net.ends)
        on_bars = _bus_contacts(ir, wires, catalogue)
        contacts = _circuit(
            _contacts(ir, wires, loose, catalogue, skip={c.equipment for c in on_bars}) + on_bars,
            wires,
            stroke,
        )
        kept = {c.net for c in contacts}
        _attach(ir, contacts, uf, connections, catalogue, tight)
        _through_labels(ir, wires, detections, contacts, kept, uf, loose)
        _dangling(ir, wires, contacts, kept, uf, stroke)
    _adjacency(ir, uf, connections, catalogue, tight)
    _pass_through(ir, uf, connections, catalogue)
    if wires is not None:
        kept_groups = {uf.find(f"net{n}") for n in kept}
        stray = [n.id for n in wires.nets if uf.find(f"net{n.id}") not in kept_groups]
        if stray:
            ir.issues.append(
                IrIssue(
                    id=ir.next_id("I"), kind=IssueKind.DANGLING_WIRE, severity="info", element_ids=[],
                    message=f"{len(stray)} strokes reach no symbol (text, frame, background) and were left out",
                    resolved=True, resolution="not part of the circuit",
                )
            )  # fmt: skip
        for p in wires.knot_points:
            hit = wires.nearest_net(p, stroke * 2 + 2)
            if hit is not None and uf.find(f"net{hit[0]}") in kept_groups:
                ir.issues.append(
                    IrIssue(
                        id=ir.next_id("I"), kind=IssueKind.CROSSING, severity="info",
                        element_ids=[f"net:{hit[0]}"],
                        message=f"Several strokes meet at ({p[0]:.0f}, {p[1]:.0f}) on a straight line: joined "
                        "(a symbol or label on the wire); separate them if they are different wires",
                        resolved=True, resolution="joined automatically",
                    )
                )  # fmt: skip
    else:
        kept_groups = set()

    # ------------------------------------------------------------------ build nodes
    group_points: dict[str, list[Point]] = defaultdict(list)
    junction_groups: set[str] = set()
    for net_id, pts in net_points.items():
        group_points[uf.find(f"net{net_id}")].extend(pts)
    if wires is not None:
        for p in wires.junction_points:
            hit = wires.nearest_net(p, stroke * 2 + 2)
            if hit is not None:
                junction_groups.add(uf.find(f"net{hit[0]}"))
    terminals = ir.terminals()
    for t_id, key, *_ in connections:
        t = terminals.get(t_id)
        if t is not None and t.point is not None:
            group_points[uf.find(key)].append(t.point)
    node_of_group: dict[str, str] = {}

    def node_for(key: str) -> str:
        root = uf.find(key)
        if root not in node_of_group:
            pts = group_points.get(root) or []
            point = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)) if pts else None
            node = IrConnectivityNode(
                id=f"CN{len(ir.nodes) + 1}", point=point, junction=root in junction_groups
            )
            ir.nodes.append(node)
            node_of_group[root] = node.id
        return node_of_group[root]

    seen: set[tuple[str, str]] = set()
    for t_id, key, status, confidence, src, evidence in connections:
        node_id = node_for(key)
        if (t_id, node_id) in seen:
            continue
        seen.add((t_id, node_id))
        ir.connections.append(
            IrConnection(
                id=f"C{len(ir.connections) + 1}", terminal_id=t_id, node_id=node_id, status=status,
                confidence=round(confidence, 3), evidence=evidence, source=src,
            )
        )  # fmt: skip

    if wires is not None:
        for net in wires.nets:  # circuit wires that end on no terminal still form a node
            if uf.find(f"net{net.id}") in kept_groups:
                node_for(f"net{net.id}")
        for issue in ir.issues:
            issue.element_ids = [
                node_for(f"net{e[4:]}") if e.startswith("net:") else e for e in issue.element_ids
            ]
        for seg_id, seg in wires.segments.items():
            net_index = wires.net_of_segment.get(seg_id)
            group = uf.find(f"net{net_index}") if net_index is not None else None
            if group not in kept_groups:
                continue
            ir.wires.append(
                Wire(
                    id=f"W{seg_id}",
                    points=seg.polyline(max(1.0, stroke / 2)),
                    node_id=node_of_group.get(group) if group else None,
                )
            )
        for crossing in wires.crossings:
            nodes_here = sorted(
                {
                    node_of_group[uf.find(f"net{n}")]
                    for n in crossing.nets
                    if uf.find(f"net{n}") in node_of_group
                }
            )
            if len(nodes_here) < 2:
                continue
            ambiguous = crossing.kind != "crossing"
            ir.issues.append(
                IrIssue(
                    id=ir.next_id("I"),
                    kind=IssueKind.AMBIGUOUS_CROSSING if ambiguous else IssueKind.CROSSING,
                    severity="error" if ambiguous else "info",
                    element_ids=nodes_here,
                    message=(
                        f"Several lines meet at ({crossing.point[0]:.0f}, {crossing.point[1]:.0f}): "
                        "say whether they are joined"
                        if ambiguous
                        else f"Lines cross at ({crossing.point[0]:.0f}, {crossing.point[1]:.0f}) without a "
                        "junction dot: treated as not connected"
                    ),
                    resolved=not ambiguous,
                    resolution=None if ambiguous else "not connected (no junction mark)",
                )
            )
    _model_links(ir, detections, by_detection, wires is not None and bool(wires.nets))
    return ir


# ------------------------------------------------------------------------------------------ helpers
def _assign_texts(ir: SketchIR, detections: DetectionResult) -> None:
    """Free text near a symbol fills ratings it does not have yet; other text is kept on the sheet."""
    boxes = [e for e in ir.equipment if e.bbox is not None]
    for i, t in enumerate(detections.texts, start=1):
        item = TextItem(id=f"X{i}", text=t.text, bbox=t.bbox, confidence=t.confidence)
        if t.bbox is not None and boxes:
            nearest = min(boxes, key=lambda e: e.bbox.distance(t.bbox.center) if e.bbox else math.inf)  # type: ignore[union-attr]
            assert nearest.bbox is not None
            reach = 1.5 * max(nearest.bbox.width, nearest.bbox.height, 20.0)
            if nearest.bbox.distance(t.bbox.center) <= reach:
                found = attributes_from_text(t.text, confidence=0.7 * t.confidence + 0.1)
                if found:
                    item.equipment_id = nearest.id
                    for key, attr in found.items():
                        nearest.attributes.setdefault(key, attr)
        ir.texts.append(item)


def _is_bus(eq: IrEquipment, catalogue: Catalogue) -> bool:
    sym = catalogue.get(eq.symbol)
    return sym is not None and sym.platform == "bus"


def _contacts(
    ir: SketchIR, wires: WireGraph, loose: float, catalogue: Catalogue, skip: set[str]
) -> list[_Contact]:
    """Wire ends at symbols, except the busbars in ``skip``: their line was traced (see ``_bus_contacts``).

    A busbar whose line was masked out (older geometry) is reached by wire ends like any other symbol.
    """
    boxes = [(e.id, e.bbox) for e in ir.equipment if e.bbox is not None and e.id not in skip]
    out = []
    for net in wires.nets:
        for end in net.ends:
            best: tuple[float, str] | None = None
            for eq_id, box in boxes:
                d = box.distance(end)
                if d <= loose and (best is None or d < best[0]):
                    best = (d, eq_id)
            if best is not None:
                out.append(_Contact(best[1], end, net.id, best[0]))
    return out


def _circuit(contacts: list[_Contact], wires: WireGraph, stroke: float) -> list[_Contact]:
    """Contacts of circuit wires only: a net that joins two symbols, or a long one (a feeder leaving the sheet).

    A short stroke touching a single symbol is its label or a piece of its outline, not a wire.
    """
    touched: dict[int, set[str]] = defaultdict(set)
    for c in contacts:
        touched[c.net].add(c.equipment)
    length: dict[int, float] = defaultdict(float)
    for sid, seg in wires.segments.items():
        net = wires.net_of_segment.get(sid)
        if net is not None and net in touched:
            length[net] += seg.length
    circuit = {n for n, eqs in touched.items() if len(eqs) >= 2 or length[n] >= 15 * stroke}
    return [c for c in contacts if c.net in circuit]


def _bus_contacts(ir: SketchIR, wires: WireGraph, catalogue: Catalogue) -> list[_Contact]:
    """A busbar is the traced line that runs along its box (the model's box is only roughly placed).

    Every net with a long run inside the box is the bus. When a switch sits on the bus line inside the box (a
    bus coupler or sectionaliser), the line is split into sections, so only the longest run is this bus.
    """
    out: list[_Contact] = []
    h, w = wires.label.shape
    pad = 2 * wires.stroke_px + 2
    for eq in ir.equipment:
        if eq.bbox is None or not _is_bus(eq, catalogue):
            continue
        box = eq.bbox.expand(pad)
        x0, y0 = max(0, int(box.x0)), max(0, int(box.y0))
        x1, y1 = min(w, math.ceil(box.x1)), min(h, math.ceil(box.y1))
        window = wires.label[y0:y1, x0:x1]
        ys, xs = np.nonzero(window)
        if not len(ys):
            continue
        nets = window[ys, xs] - 1
        horizontal = eq.bbox.width >= eq.bbox.height
        run = max(eq.bbox.width, eq.bbox.height)
        found: list[tuple[int, int, Point]] = []
        for net in np.unique(nets):
            mask = nets == net
            along = xs[mask] if horizontal else ys[mask]
            extent = int(along.max() - along.min()) if len(along) else 0
            if extent >= max(0.2 * run, 4 * wires.stroke_px):
                point = (float(xs[mask].mean() + x0), float(ys[mask].mean() + y0))
                found.append((extent, int(net), point))
        if not found:
            continue
        found.sort(reverse=True)
        split = any(
            o is not eq and o.bbox is not None and len(o.terminals) == 2 and eq.bbox.contains(o.bbox.center)
            for o in ir.equipment
        )
        for _extent, net, point in found[:1] if split else found:
            out.append(_Contact(eq.id, point, net, 0.0))
    return out


def _attach(
    ir: SketchIR,
    contacts: list[_Contact],
    uf: _UnionFind,
    connections: list[tuple[str, str, ConnStatus, float, str, list[str]]],
    catalogue: Catalogue,
    tight: float,
) -> None:
    by_eq: dict[str, list[_Contact]] = defaultdict(list)
    for c in contacts:
        by_eq[c.equipment].append(c)
    for eq in ir.equipment:
        found = by_eq.get(eq.id, [])
        sym = catalogue.get(eq.symbol)
        if not found or sym is None or eq.bbox is None:
            continue

        shared_node = sym.platform in ("bus", "rmu")  # wires on a bus or RMU way meet there by design

        def link(terminal: IrTerminal, group: list[_Contact], shared_node: bool = shared_node) -> None:
            group.sort(key=lambda c: c.distance)
            terminal.point = group[0].point
            nets = []
            for c in group:
                if c.net not in nets:
                    nets.append(c.net)
            first = nets[0]
            for k, net in enumerate(nets):
                contact = next(c for c in group if c.net == net)
                status = ConnStatus.CONFIRMED if contact.distance <= tight else ConnStatus.PROPOSED
                confidence = 0.95 if status is ConnStatus.CONFIRMED else 0.7
                evidence = [f"wire end {contact.distance:.0f} px from the symbol"]
                if k and not shared_node:
                    # several wires on one terminal of a two-terminal symbol: they meet there, but check it
                    status, confidence = ConnStatus.PROPOSED, min(confidence, 0.65)
                    evidence.append("several wires reach the same terminal")
                uf.union(f"net{first}", f"net{net}")
                connections.append((terminal.id, f"net{net}", status, confidence, "geometry", evidence))

        if sym.platform == "bus":
            t = IrTerminal(id=f"{eq.id}.T1", equipment_id=eq.id, sequence=1)
            eq.terminals = [t]
            link(t, list(found))
        elif sym.platform == "rmu":
            by_net: dict[int, list[_Contact]] = defaultdict(list)
            for c in found:
                by_net[c.net].append(c)
            eq.terminals = []
            for n, (_, group) in enumerate(
                sorted(by_net.items(), key=lambda kv: (kv[1][0].point[0], kv[1][0].point[1])), start=1
            ):
                t = IrTerminal(id=f"{eq.id}.T{n}", equipment_id=eq.id, sequence=n)
                eq.terminals.append(t)
                link(t, group)
        elif len(eq.terminals) == 1:
            link(eq.terminals[0], list(found))
        elif len(eq.terminals) == 2:
            groups = _split_two(eq.bbox, found)
            for terminal, group in zip(eq.terminals, groups, strict=False):
                if group:
                    link(terminal, group)
            if len({c.net for c in found}) > 2:
                ir.issues.append(
                    IrIssue(
                        id=ir.next_id("I"), kind=IssueKind.AMBIGUOUS_TERMINAL, severity="warning",
                        element_ids=[eq.id],
                        message=f"{eq.name or eq.id}: more wires reach it than it has terminals; check which "
                        "wire belongs to which side",
                    )
                )  # fmt: skip


def _split_two(box: BBox, contacts: list[_Contact]) -> list[list[_Contact]]:
    """Wire ends around a two-terminal symbol, split into its two sides (T1 = left / top)."""
    xs = [c.point[0] for c in contacts]
    ys = [c.point[1] for c in contacts]
    if box.width >= 1.2 * box.height:
        axis = 0
    elif box.height >= 1.2 * box.width:
        axis = 1
    elif len(contacts) == 1:  # square box: the side the wire leaves from
        dx, dy = xs[0] - box.center[0], ys[0] - box.center[1]
        axis = 0 if abs(dx) >= abs(dy) else 1
    else:
        axis = 0 if (max(xs) - min(xs)) >= (max(ys) - min(ys)) else 1
    if len(contacts) == 1:  # one wire: the terminal on its side
        before = contacts[0].point[axis] <= box.center[axis]
        return [list(contacts), []] if before else [[], list(contacts)]
    ordered = sorted(contacts, key=lambda c: c.point[axis])
    gaps = [ordered[i + 1].point[axis] - ordered[i].point[axis] for i in range(len(ordered) - 1)]
    cut = max(range(len(gaps)), key=lambda i: gaps[i]) + 1
    return [ordered[:cut], ordered[cut:]]


def _through_labels(
    ir: SketchIR,
    wires: WireGraph,
    detections: DetectionResult,
    contacts: list[_Contact],
    kept: set[int],
    uf: _UnionFind,
    loose: float,
) -> None:
    """A label written over a wire is masked out with the text, which cuts the wire in two.

    Two circuit-wire ends facing each other across a label box, in a straight line, are one wire again.
    """
    touching = {(round(c.point[0]), round(c.point[1])) for c in contacts}
    ends = [
        (net.id, end)
        for net in wires.nets
        if net.id in kept
        for end in net.ends
        if (round(end[0]), round(end[1])) not in touching
    ]
    for text in detections.texts:
        box = text.bbox
        if box is None:
            continue
        near = [(n, p) for n, p in ends if box.distance(p) <= loose]
        for i, (na, a) in enumerate(near):
            for nb, b in near[i + 1 :]:
                if na == nb or uf.find(f"net{na}") == uf.find(f"net{nb}"):
                    continue
                dx, dy = abs(a[0] - b[0]), abs(a[1] - b[1])
                straight = min(dx, dy) <= max(2 * wires.stroke_px, 0.15 * max(dx, dy))
                mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
                if straight and box.expand(wires.stroke_px).contains(mid):
                    uf.union(f"net{na}", f"net{nb}")
                    ir.issues.append(
                        IrIssue(
                            id=ir.next_id("I"), kind=IssueKind.DANGLING_WIRE, severity="info",
                            element_ids=[f"net:{na}"],
                            message=f"The wire runs under the label '{text.text[:40]}': its two ends are joined",
                            resolved=True, resolution="joined automatically",
                        )
                    )  # fmt: skip


def _dangling(
    ir: SketchIR, wires: WireGraph, contacts: list[_Contact], kept: set[int], uf: _UnionFind, stroke: float
) -> None:
    """Wire ends that touch nothing. Only circuit wires (``kept``: they reach a symbol) are looked at.

    A gap of about a stroke between two circuit wires is a pen lift or a label mask: joined, and reported.
    A wider near miss is left to the planner.
    """
    touching = {(round(c.point[0]), round(c.point[1])) for c in contacts}
    knots = [c.point for c in wires.crossings]
    gap = 4 * stroke + 6
    close = 3 * stroke + 4  # thinning shortens each stroke end by about a pixel
    reported: set[tuple[int, int]] = set()
    for net in wires.nets:
        if net.id not in kept:
            continue
        for end in net.ends:
            if (round(end[0]), round(end[1])) in touching:
                continue
            if any(math.hypot(end[0] - k[0], end[1] - k[1]) <= 2 * stroke + 2 for k in knots):
                continue
            near = wires.nearest_net(end, gap, exclude=net.id)
            if near is not None and near[0] not in kept:
                continue  # a stray stroke (text) next to the wire
            if near is not None and near[1] <= close:
                if uf.find(f"net{net.id}") != uf.find(f"net{near[0]}"):
                    uf.union(f"net{net.id}", f"net{near[0]}")
                    ir.issues.append(
                        IrIssue(
                            id=ir.next_id("I"), kind=IssueKind.DANGLING_WIRE, severity="info",
                            element_ids=[f"net:{net.id}"],
                            message=f"A wire stops {near[1]:.0f} px short of another at ({end[0]:.0f}, "
                            f"{end[1]:.0f}): joined (a pen lift or a label on the wire)",
                            resolved=True, resolution="joined automatically",
                        )
                    )  # fmt: skip
                continue
            if near is not None:
                key = tuple(sorted((net.id, near[0])))
                if key in reported:
                    continue
                reported.add(key)  # type: ignore[arg-type]
                ir.issues.append(
                    IrIssue(
                        id=ir.next_id("I"), kind=IssueKind.DANGLING_WIRE, severity="warning",
                        element_ids=[f"net:{net.id}", f"net:{near[0]}"],
                        message=f"A wire ends {near[1]:.0f} px short of another at ({end[0]:.0f}, {end[1]:.0f}): "
                        "join them if they are meant to connect",
                    )
                )  # fmt: skip
            elif len(net.ends) > 1 or net.segments:
                ir.issues.append(
                    IrIssue(
                        id=ir.next_id("I"), kind=IssueKind.DANGLING_WIRE, severity="info",
                        element_ids=[f"net:{net.id}"],
                        message=f"A wire ends at ({end[0]:.0f}, {end[1]:.0f}) without touching a symbol",
                        resolved=True, resolution="open end of a wire",
                    )
                )  # fmt: skip


def _adjacency(
    ir: SketchIR,
    uf: _UnionFind,
    connections: list[tuple[str, str, ConnStatus, float, str, list[str]]],
    catalogue: Catalogue,
    tight: float,
) -> None:
    """Symbols drawn touching each other (no wire between them) are proposed connected."""
    used = {c[0] for c in connections}
    items = [e for e in ir.equipment if e.bbox is not None and catalogue.get(e.symbol) and e.terminals]
    for i, a in enumerate(items):
        for b in items[i + 1 :]:
            assert a.bbox is not None
            assert b.bbox is not None
            if not a.bbox.expand(tight / 2).intersects(b.bbox.expand(tight / 2)):
                continue
            ta = _facing_free_terminal(a, b, used, catalogue)
            tb = _facing_free_terminal(b, a, used, catalogue)
            if ta is None or tb is None:
                continue
            key = f"adj:{a.id}:{b.id}"
            point = ((a.bbox.center[0] + b.bbox.center[0]) / 2, (a.bbox.center[1] + b.bbox.center[1]) / 2)
            for t in (ta, tb):
                if t.point is None:
                    t.point = point
            for t in (ta, tb):
                if t.id in used:  # a bus terminal: join this symbol to the bus node
                    existing = next(c for c in connections if c[0] == t.id)
                    uf.union(existing[1], key)
                else:
                    connections.append(
                        (
                            t.id,
                            key,
                            ConnStatus.PROPOSED,
                            0.7,
                            "adjacency",
                            [f"{a.id} and {b.id} are drawn touching"],
                        )
                    )
                    used.add(t.id)
            uf.find(key)


def _pass_through(
    ir: SketchIR,
    uf: _UnionFind,
    connections: list[tuple[str, str, ConnStatus, float, str, list[str]]],
    catalogue: Catalogue,
) -> None:
    """A two-terminal symbol outside the network model (a CT on the line) joins the wires on both sides."""
    key_of: dict[str, str] = {}
    for t_id, key, *_ in connections:
        key_of.setdefault(t_id, key)
    for eq in ir.equipment:
        sym = catalogue.get(eq.symbol)
        if sym is None or sym.modelled or len(eq.terminals) != 2:
            continue
        keys = [key_of.get(t.id) for t in eq.terminals]
        if keys[0] is not None and keys[1] is not None:
            uf.union(keys[0], keys[1])


def _facing_free_terminal(
    eq: IrEquipment, other: IrEquipment, used: set[str], catalogue: Catalogue
) -> IrTerminal | None:
    sym = catalogue.get(eq.symbol)
    if sym is not None and sym.platform == "bus":
        return eq.terminals[0] if eq.terminals else None
    free = [t for t in eq.terminals if t.id not in used]
    if not free or eq.bbox is None or other.bbox is None:
        return None
    if len(free) == 1:
        return free[0]
    # Two free terminals: the one on the side facing the other symbol (T1 = left/top).
    dx = other.bbox.center[0] - eq.bbox.center[0]
    dy = other.bbox.center[1] - eq.bbox.center[1]
    along_x = eq.bbox.width >= eq.bbox.height
    forward = dx > 0 if along_x else dy > 0
    return free[1] if forward else free[0]


def _model_links(
    ir: SketchIR, detections: DetectionResult, by_detection: dict[str, IrEquipment], geometry: bool
) -> None:
    node_of_terminal = {c.terminal_id: c for c in ir.connections if c.status.active}
    for link in detections.links:
        a, b = by_detection.get(link.a), by_detection.get(link.b)
        if a is None or b is None:
            continue
        nodes_a = {node_of_terminal[t.id].node_id: t for t in a.terminals if t.id in node_of_terminal}
        nodes_b = {node_of_terminal[t.id].node_id: t for t in b.terminals if t.id in node_of_terminal}
        shared = set(nodes_a) & set(nodes_b)
        if shared:
            for node in shared:
                for t in (nodes_a[node], nodes_b[node]):
                    c = node_of_terminal[t.id]
                    c.evidence.append("the vision model sees this wire too")
                    if c.status is ConnStatus.PROPOSED:
                        c.confidence = round(max(c.confidence, min(0.85, 0.5 + link.confidence / 2)), 3)
            continue
        free_a = next((t for t in a.terminals if t.id not in node_of_terminal), None)
        free_b = next((t for t in b.terminals if t.id not in node_of_terminal), None)
        if not geometry:
            confidence = min(link.confidence, 0.7)
        else:
            confidence = min(link.confidence * 0.6, 0.5)
            ir.issues.append(
                IrIssue(
                    id=ir.next_id("I"), kind=IssueKind.MODEL_DISAGREES, severity="warning",
                    element_ids=[a.id, b.id],
                    message=f"The vision model sees a wire between {a.name or a.id} and {b.name or b.id}, "
                    "the traced lines do not: check the drawing",
                )
            )  # fmt: skip
        target: str | None = None
        joined: list[IrTerminal] = []
        if free_a is not None and free_b is not None:
            new_node = IrConnectivityNode(id=ir.next_id("CN"), point=None)
            ir.nodes.append(new_node)
            target, joined = new_node.id, [free_a, free_b]
        elif free_a is not None and nodes_b:
            target, joined = next(iter(nodes_b)), [free_a]
        elif free_b is not None and nodes_a:
            target, joined = next(iter(nodes_a)), [free_b]
        if target is None:
            continue
        for t in joined:
            conn = IrConnection(
                id=ir.next_id("C"), terminal_id=t.id, node_id=target, status=ConnStatus.PROPOSED,
                confidence=round(confidence, 3), evidence=["the vision model links these symbols"], source="vlm",
            )  # fmt: skip
            ir.connections.append(conn)
            node_of_terminal[t.id] = conn
