"""Diagram from drawn geometry: the SLD of a network read from a drawing, aligned with that drawing.

The hand-drawn import knows where every symbol, busbar, junction and wire was drawn (image pixels). This
module turns those positions into a :class:`DiagramFile` in the same frame as the image, so the digital SLD
lies exactly over the original (``meta.gridplan.underlay``) and a reviewer sees at once where the reading
went wrong:

1. Symbols, busbars and junctions are placed at their drawn positions (``hints``; a two-pin symbol midway
   between its drawn terminals); anything the drawing gives no position for is placed next to its
   neighbours, as :func:`gridwright.sld.render.render` does for new network items.
2. Each symbol is turned (0/90/180/270 degrees) so that its pins face the wires they join, and a two-pin
   symbol is scaled to the drawn distance between its terminals.
3. Each wire follows the traced ink between its two ends when a traced polyline joins them; otherwise it
   gets one orthogonal bend, which is how single-line diagrams are drawn.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from gridwright.domain.equipment import EquipmentLibrary
from gridwright.domain.network import FeederNetwork
from gridwright.sld.document import (
    SERIES_PINS,
    XY,
    Bus,
    BusLayout,
    DiagramFile,
    DiagramMeta,
    Element,
    GridplanMeta,
    Junction,
    JunctionLayout,
    Placement,
    Rot,
    SldSource,
    SymbolSpec,
    Underlay,
    end_item,
    node_ref,
    safe_id,
    transform,
)
from gridwright.sld.layout import auto_layout
from gridwright.sld.render import rebuild

ROUTE_TOLERANCE = 14.0  # diagram units: how close a traced polyline must pass to both ends of a wire
_ROTATIONS: tuple[Rot, ...] = (0, 90, 180, 270)


@dataclass
class ElementHint:
    at: XY  # drawn centre of the symbol
    terminals: list[XY] = field(default_factory=list)  # drawn terminal points, if known
    size: float | None = None  # drawn symbol size (longest box side), if known


@dataclass
class BusHint:
    at: XY
    span: float
    vertical: bool = False


@dataclass
class GeometryHints:
    elements: dict[str, ElementHint] = field(default_factory=dict)  # element ref (device uid / source:<id>)
    buses: dict[str, BusHint] = field(default_factory=dict)  # network node id
    junctions: dict[str, XY] = field(default_factory=dict)  # network node id
    polylines: list[list[XY]] = field(default_factory=list)  # traced wires


def _dist(a: XY, b: XY) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _hold(spec: SymbolSpec) -> XY:
    """The point of a symbol that is put on the drawn centre: midway between the pins of a series symbol,
    else the middle of the drawing."""
    pins = SERIES_PINS.get(spec.id)
    if pins is None:
        return spec.centre
    (ax, ay), (bx, by) = spec.terminals[pins[0]], spec.terminals[pins[1]]
    return ((ax + bx) / 2, (ay + by) / 2)


def _orient(doc: DiagramFile, element: Element, hint: ElementHint, targets: dict[str, XY]) -> None:
    """Place a symbol on its drawn centre, turned so its pins face the items its wires lead to."""
    spec = doc.specs().get(element.kind)
    if spec is None:
        doc.layout[element.id] = Placement(at=hint.at)
        return
    centre = hint.at
    scale = 1.0
    pins = SERIES_PINS.get(spec.id)
    if pins is not None and len(hint.terminals) == 2:
        (ax, ay), (bx, by) = hint.terminals
        centre = (round((ax + bx) / 2, 2), round((ay + by) / 2, 2))  # on the wire axis
        length = _dist(spec.terminals[pins[0]], spec.terminals[pins[1]])
        scale = min(max(_dist(*hint.terminals) / length, 0.4), 4.0)
    elif hint.size:
        scale = min(max(hint.size / max(spec.width, spec.height, 1.0), 0.4), 4.0)
    scale = round(scale, 3)
    hold = _hold(spec)
    best: Placement | None = None
    best_cost = math.inf
    for rot in _ROTATIONS:
        dx, dy = transform(hold, (0.0, 0.0), rot, False, scale)
        at = (round(centre[0] - dx, 2), round(centre[1] - dy, 2))
        cost = sum(
            _dist(transform(spec.terminals[pin], at, rot, False, scale), point)
            for pin, point in targets.items()
            if pin in spec.terminals
        )
        if cost < best_cost - 1e-6:
            best_cost = cost
            best = Placement(at=at, rot=rot or None, scale=scale if scale != 1.0 else None)
    assert best is not None
    doc.layout[element.id] = best


def _route(pa: XY, pb: XY, polylines: list[list[XY]]) -> list[XY]:
    """The path of a wire: along the traced ink that joins its ends, else one orthogonal bend."""
    best: list[XY] | None = None
    best_score = math.inf
    for line in polylines:
        if len(line) < 2:
            continue
        ia = min(range(len(line)), key=lambda i: _dist(line[i], pa))
        ib = min(range(len(line)), key=lambda i: _dist(line[i], pb))
        da, db = _dist(line[ia], pa), _dist(line[ib], pb)
        if ia == ib or da > ROUTE_TOLERANCE or db > ROUTE_TOLERANCE:
            continue
        if da + db < best_score:
            step = 1 if ib > ia else -1
            best, best_score = line[ia + step : ib : step], da + db
    if best is not None:
        return _simplify([pa, *best, pb])
    if abs(pa[0] - pb[0]) < 2 or abs(pa[1] - pb[1]) < 2:
        return [pa, pb]
    return [pa, (pa[0], pb[1]), pb]


def _simplify(points: list[XY], tolerance: float = 2.5) -> list[XY]:
    """Douglas-Peucker: drop bend points that lie on the line between their neighbours."""
    if len(points) < 3:
        return [(round(p[0], 1), round(p[1], 1)) for p in points]
    a, b = points[0], points[-1]
    length = _dist(a, b) or 1e-9

    def off(p: XY) -> float:
        return abs((b[0] - a[0]) * (a[1] - p[1]) - (a[0] - p[0]) * (b[1] - a[1])) / length

    index = max(range(1, len(points) - 1), key=lambda i: off(points[i]))
    if off(points[index]) <= tolerance:
        return _simplify([a, b], tolerance)
    return _simplify(points[: index + 1], tolerance)[:-1] + _simplify(points[index:], tolerance)


def diagram_from_geometry(
    net: FeederNetwork,
    hints: GeometryHints,
    *,
    source: SldSource = SldSource.SKETCH,
    underlay: Underlay | None = None,
    library: EquipmentLibrary | None = None,
) -> DiagramFile:
    fresh = auto_layout(net, library)
    refs = {e.ref: e for e in fresh.elements if e.ref}
    seed = DiagramFile(
        meta=DiagramMeta(title=net.feeder_code, gridplan=GridplanMeta(feeder_code=net.feeder_code, source=source)),
        elements=[refs[ref].model_copy() for ref in sorted(hints.elements) if ref in refs],
        buses=[
            Bus(
                id=f"bus_{safe_id(node)}", ref=node_ref(node),
                layout=BusLayout(at=h.at, span=max(h.span, 20.0), rot=90 if h.vertical else None),
            )
            for node, h in sorted(hints.buses.items())
        ],
        junctions=[
            Junction(id=f"j_{safe_id(node)}", ref=node_ref(node), layout=JunctionLayout(at=at))
            for node, at in sorted(hints.junctions.items())
            if node not in hints.buses
        ],
    )  # fmt: skip
    seed.layout = {e.id: Placement(at=hints.elements[e.ref].at) for e in seed.elements if e.ref}
    doc = rebuild(net, fresh, seed, keep=True).stamp(source=source, underlay=underlay)

    # turn and scale the drawn symbols towards what their wires lead to
    points = doc.points()
    hinted = {e.id: e for e in doc.elements if e.ref in hints.elements}
    targets: dict[str, dict[str, XY]] = {eid: {} for eid in hinted}
    for w in doc.wires:
        for mine, other in ((w.ends[0], w.ends[1]), (w.ends[1], w.ends[0])):
            item, pin = end_item(mine)
            if pin is not None and item in hinted:
                point = points.end(other, doc.layout[item].at)
                if point is not None:
                    targets[item][pin] = point
    for eid, element in hinted.items():
        assert element.ref is not None
        _orient(doc, element, hints.elements[element.ref], targets[eid])

    points = doc.points()
    for w in doc.wires:
        between = points.wire(*w.ends)
        w.path = _route(between[0], between[1], hints.polylines) if between is not None else None
    return doc
