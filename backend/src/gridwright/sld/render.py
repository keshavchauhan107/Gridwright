"""Network -> diagram: render a feeder as a :class:`DiagramFile` and keep a stored one in step with it.

:func:`render` (docs/sld-document.md, section 4):

* without a stored document, or with one whose source is ``auto``, the automatic layout
  (:mod:`gridwright.sld.layout`); drawing-only symbols, annotations and sheets of the stored one are kept;
* the automatic layout keeps a busbar upright that is so in the stored document (:func:`turned`);
* with a placed document (``user``, ``migrated``, ``vision``...): the fields rendered from the network (name,
  state, equipment, params) are refreshed, and when the document still draws exactly this network
  (``plan`` yields no commands) it is returned as it is, whatever the planner drew;
* when the network changed since, the document is rebuilt: everything that still exists keeps its placement
  and look, new items are placed next to their nearest placed neighbour, items whose network object is gone
  are dropped, wires are rebuilt from the network (a stored wire between the same two ends keeps its path),
  and drawing-only elements, their wires, annotations and sheets are kept.

:func:`load_document` reads a stored document of either generation; a 1.0 diagram (``SldDiagram``: ``at`` =
centre of a 40-unit box, ``SldEnd``, ``route``) is converted by :func:`from_legacy`.
"""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Collection, Mapping
from typing import Any

from gridwright.domain.equipment import EquipmentLibrary
from gridwright.domain.network import FeederNetwork
from gridwright.sld.content import Content, node_name
from gridwright.sld.document import (
    FORMAT,
    GRID,
    KIND_TYPE,
    SERIES_PINS,
    SHUNT_PINS,
    SOURCE_KIND,
    SOURCE_PIN,
    STATE_KEYS,
    XY,
    Bus,
    BusLayout,
    DiagramFile,
    DiagramMeta,
    Element,
    GridplanMeta,
    IdAllocator,
    Junction,
    JunctionLayout,
    Placement,
    SldSource,
    Underlay,
    Wire,
    clamp_scale,
    end_item,
    node_ref,
    parse_ref,
    safe_id,
    section_ref,
    snap,
    source_ref,
    symbols,
    transform,
    wire_id,
)
from gridwright.sld.layout import auto_layout
from gridwright.sld.sync import DiagramMappingError, plan

_RENDERED = ("name", "state", "equipment", "params")
BAR_SPAN = 120.0  # a junction drawn as a busbar


def render(
    net: FeederNetwork,
    stored: DiagramFile | None = None,
    library: EquipmentLibrary | None = None,
    vertical: Collection[str] = (),
) -> DiagramFile:
    """The diagram of ``net``: ``stored`` reconciled with the network, or the automatic layout. ``vertical``: nodes whose
    busbar is drawn upright if it is new."""
    if stored is None:
        return auto_layout(net, library, vertical)
    if stored.source is SldSource.AUTO:
        return relayout(net, stored, library)
    refreshed = refresh(net, stored, library)
    try:
        consistent = not plan(net, refreshed).commands
    except DiagramMappingError:
        consistent = False
    if consistent:
        return refreshed
    return rebuild(net, auto_layout(net, library, vertical), refreshed, keep=True)


def relayout(
    net: FeederNetwork,
    stored: DiagramFile | None = None,
    library: EquipmentLibrary | None = None,
    bars: Mapping[str, str | None] | None = None,
) -> DiagramFile:
    """The automatic layout; drawing-only items, annotations and sheets of ``stored`` are kept, and so are the busbars an
    automatic layout had upright. ``bars``: busbars to turn (:func:`turned`)."""
    upright = (
        {n for n, how in bar_directions(stored).items() if how == "vertical"} if _is_auto(stored) else set()
    )
    for node, how in (bars or {}).items():
        if how is not None:
            (upright.add if how == "vertical" else upright.discard)(node)
    fresh = auto_layout(net, library, upright)
    if stored is None:
        return fresh
    return rebuild(net, fresh, stored, keep=False).stamp(source=SldSource.AUTO, underlay=None)


def _is_auto(stored: DiagramFile | None) -> bool:
    return stored is not None and stored.source is SldSource.AUTO


def bar_directions(doc: DiagramFile | None) -> dict[str, str | None]:
    """How the busbars of a diagram are drawn: node -> "vertical" or "horizontal"."""
    out: dict[str, str | None] = {}
    for bus in doc.buses if doc else ():
        ref = parse_ref(bus.ref)
        if ref is not None and ref[0] == "node" and bus.layout is not None:
            out.setdefault(ref[1], "vertical" if bus.layout.rot in (90, 270) else "horizontal")
    return out


def turned(
    net: FeederNetwork,
    stored: DiagramFile | None,
    bars: Mapping[str, str | None],
    library: EquipmentLibrary | None = None,
) -> DiagramFile:
    """The diagram with the busbars at these nodes "vertical" or "horizontal" (None: as they are). The automatic layout
    makes room for them; in a placed document they turn where they are, and a node drawn as a mere junction becomes a
    busbar."""
    if stored is None or _is_auto(stored):
        return relayout(net, stored, library, bars)
    doc = render(net, stored, library, {n for n, how in bars.items() if how == "vertical"})
    for node, how in bars.items():
        _draw_bar(doc, node_ref(node), how)
    return doc


def _draw_bar(doc: DiagramFile, ref: str, how: str | None) -> None:
    bus = next((b for b in doc.buses if b.ref == ref and b.layout is not None), None)
    if bus is None:
        junction = next((j for j in doc.junctions if j.ref == ref and j.layout is not None), None)
        if junction is None or junction.layout is None:
            return
        bus = Bus(
            id=junction.id,
            name=junction.name,
            ref=ref,
            layout=BusLayout(at=junction.layout.at, span=BAR_SPAN),
        )
        doc.junctions.remove(junction)
        doc.buses.append(bus)
    elif how is None or how == ("vertical" if bus.layout and bus.layout.rot in (90, 270) else "horizontal"):
        return
    assert bus.layout is not None
    bus.layout = bus.layout.model_copy(update={"rot": 90 if how == "vertical" else None})
    points = doc.points()
    for wire in doc.wires:
        if bus.id in (end_item(wire.ends[0])[0], end_item(wire.ends[1])[0]):
            wire.path = points.route(*wire.ends)


def refresh(net: FeederNetwork, stored: DiagramFile, library: EquipmentLibrary | None = None) -> DiagramFile:
    """``stored`` with the fields rendered from the network written again (nothing is moved or rewired)."""
    doc = stored.model_copy(deep=True)
    content = Content(net, library)
    devices = {d.uid: d for d in net.devices}
    for e in doc.elements:
        if e.ref is None:
            continue
        device = devices.get(e.ref)
        if device is not None and KIND_TYPE.get(e.kind) is device.type:
            key = STATE_KEYS.get(e.kind)
            fields = content.fields(device)
            e.name, e.equipment = fields["name"], fields["equipment"]
            e.state = {**(e.state or {}), key: device.is_open} if key else e.state
            e.params = content.params(device, e.kind) or None
        elif e.kind == SOURCE_KIND and net.source is not None and e.ref == source_ref(net.source.id):
            fields = content.source_fields()
            e.name, e.equipment = fields["name"], fields["equipment"]
    nodes = {n.id: n for n in net.nodes}
    for bus in doc.buses:
        ref = parse_ref(bus.ref)
        if ref is not None and ref[0] == "node" and ref[1] in nodes:
            bus.name = node_name(nodes[ref[1]])
    for junction in doc.junctions:
        ref = parse_ref(junction.ref)
        if ref is not None and ref[0] == "node" and ref[1] in nodes:
            junction.name = nodes[ref[1]].label or None
    title = doc.meta.title if doc.meta and doc.meta.title else net.feeder_code
    doc.meta = (doc.meta or DiagramMeta()).model_copy(update={"title": title})
    return doc.stamp(feeder_code=net.feeder_code)


# --------------------------------------------------------------------------- rebuild
def _is_drawing(element: Element) -> bool:
    """Kept as drawn: drawing-only kinds, and any symbol without a ``ref`` (a device symbol the planner placed but
    has not wired yet stays on the drawing until it is connected)."""
    return element.ref is None or (element.kind not in KIND_TYPE and element.kind != SOURCE_KIND)


def rebuild(net: FeederNetwork, fresh: DiagramFile, stored: DiagramFile, *, keep: bool) -> DiagramFile:
    """``fresh`` (the network, laid out) with the placements (``keep``) and the drawing layer of ``stored``."""
    stored_layout = stored.layout
    by_ref: dict[str, Element] = {}
    for e in stored.elements:
        if e.ref and not _is_drawing(e) and e.id in stored_layout:
            by_ref.setdefault(e.ref, e)
    node_item: dict[str, Bus | Junction] = {}
    for item in stored.node_items():  # a node's busbar before its junction
        ref = parse_ref(item.ref)
        if ref is not None and ref[0] == "node" and item.layout is not None:
            node_item.setdefault(ref[1], item)
    plain = {j.id: j for j in stored.junctions if j.ref is None and j.layout is not None}

    # which stored items stand for the same thing as a fresh one
    kept: dict[str, str] = {}  # fresh id -> stored id
    if keep:
        for fe in fresh.elements:
            if fe.ref in by_ref:
                kept[fe.id] = by_ref[fe.ref].id
        for fa in fresh.node_items():
            ref = parse_ref(fa.ref)
            if ref is not None and ref[1] in node_item:
                kept[fa.id] = node_item[ref[1]].id
            elif ref is None and fa.id in plain:
                kept[fa.id] = fa.id  # a pass-through junction of the layout (parallel sections)
    drawing = [e for e in stored.elements if _is_drawing(e)]
    ids = IdAllocator({*kept.values(), *(e.id for e in drawing)})
    # Un-referenced busbars and junctions are the old drawing's own wiring (corners, extra joints, a second bar on one
    # node: a drawing read by gridwright-vision has many). Keeping positions they stay; laid out afresh they would be left
    # behind where the network used to be, so they go (drawing-only symbols are kept either way).
    soft = [i for i in stored.node_items() if i.ref is None and i.id not in ids.taken] if keep else []
    ids.taken |= {i.id for i in soft}
    rename = {fid: kept.get(fid) or ids.take(fid) for fid in _item_ids(fresh)}

    # where new items go: beside the nearest placed item along the fresh wires
    fresh_at = _positions(fresh)
    offsets: dict[str, XY] = {}
    if kept:
        stored_at = _positions(stored)
        graph: dict[str, list[str]] = defaultdict(list)
        for w in fresh.wires:
            a, b = end_item(w.ends[0])[0], end_item(w.ends[1])[0]
            graph[a].append(b)
            graph[b].append(a)
        queue: deque[str] = deque()
        for fid, sid in kept.items():
            (fx, fy), (sx, sy) = fresh_at[fid], stored_at[sid]
            offsets[fid] = (snap(sx - fx), snap(sy - fy))
            queue.append(fid)
        while queue:
            current = queue.popleft()
            for other in graph[current]:
                if other not in offsets:
                    offsets[other] = offsets[current]
                    queue.append(other)
    box, fresh_box = stored.bbox(), fresh.bbox()
    aside = (
        (snap(box[2] + 120.0 - fresh_box[0]), snap(box[1] - fresh_box[1]))
        if keep and box and fresh_box
        else (0.0, 0.0)
    )

    def moved(fid: str, at: XY) -> XY:
        dx, dy = offsets.get(fid, aside)
        return (at[0] + dx, at[1] + dy)

    stored_elements = {e.id: e for e in stored.elements}
    elements: list[Element] = []
    layout: dict[str, Placement] = {}
    for fe in fresh.elements:
        place = fresh.layout[fe.id]
        if fe.id in kept:
            se = stored_elements[kept[fe.id]]
            elements.append(
                se.model_copy(
                    update={"kind": fe.kind, "ref": fe.ref, **{f: getattr(fe, f) for f in _RENDERED}}
                )
            )
            layout[se.id] = stored_layout[se.id]
        else:
            elements.append(fe.model_copy(update={"id": rename[fe.id]}))
            layout[rename[fe.id]] = place.model_copy(update={"at": moved(fe.id, place.at)})
    buses: list[Bus] = []
    junctions: list[Junction] = []
    stored_items: dict[str, Bus | Junction] = {i.id: i for i in stored.node_items()}
    for fa in fresh.node_items():
        assert fa.layout is not None
        if fa.id in kept:
            item = stored_items[kept[fa.id]].model_copy(update={"name": fa.name, "ref": fa.ref})
        else:
            new_layout = fa.layout.model_copy(update={"at": moved(fa.id, fa.layout.at)})
            item = fa.model_copy(update={"id": rename[fa.id], "layout": new_layout})
        (buses if isinstance(item, Bus) else junctions).append(item)  # type: ignore[arg-type]

    # the drawing layer of the stored document
    elements += drawing
    for e in drawing:
        if e.id in stored_layout:
            layout[e.id] = stored_layout[e.id]
    result = DiagramFile(
        version=stored.version,
        meta=stored.meta,
        elements=elements,
        buses=buses,
        junctions=junctions,
        layout=layout,
        annotations=stored.annotations,
        sheets=stored.sheets,
        custom_kinds=stored.custom_kinds,
        tags=stored.tags,
        bindings=stored.bindings,
        **(stored.model_extra or {}),
    )
    known = _ends_of(result)
    soft_ids = {i.id for i in soft}
    decoration = _Decoration(stored, drawing, soft_ids, known)

    # wires of the network
    stored_wires = {frozenset(w.ends): w for w in stored.wires} if keep else {}
    wires: list[Wire] = []
    taken: set[str] = set()
    routed: list[tuple[Wire, Wire]] = []  # (result wire, fresh wire) still to route
    for fw in fresh.wires:
        a, b = (_renamed(end, rename) for end in fw.ends)
        old = stored_wires.get(frozenset((a, b)))
        if old is not None:
            wire = old.model_copy(update={"ref": fw.ref})
        elif keep and decoration.joins(a, b):
            continue  # drawn through pass-through junctions or drawing-only symbols: that drawing stays
        else:
            wire = Wire(id=wire_id(a, b), ends=(a, b), ref=fw.ref)
            routed.append((wire, fw))
        if wire.id in taken:
            wire = wire.model_copy(update={"id": IdAllocator(taken).take(wire.id)})
        taken.add(wire.id)
        wires.append(wire)
    extra_wires, extra_items = decoration.wires(taken)
    for item in soft:
        if item.id in extra_items:
            (result.buses if isinstance(item, Bus) else result.junctions).append(item)  # type: ignore[arg-type]
    points = result.points()
    for wire, fw in routed:
        ia, ib = end_item(fw.ends[0])[0], end_item(fw.ends[1])[0]
        if fw.path and ia not in kept and ib not in kept and offsets.get(ia, aside) == offsets.get(ib, aside):
            dx, dy = offsets.get(ia, aside)
            wire.path = [(x + dx, y + dy) for x, y in fw.path]
        else:
            wire.path = points.route(*wire.ends)
    result.wires = wires + extra_wires
    title = stored.meta.title if stored.meta and stored.meta.title else net.feeder_code
    result.meta = (stored.meta or DiagramMeta()).model_copy(update={"title": title})
    return result.stamp(feeder_code=net.feeder_code)


def _item_ids(doc: DiagramFile) -> list[str]:
    return [e.id for e in doc.elements] + [b.id for b in doc.buses] + [j.id for j in doc.junctions]


def _positions(doc: DiagramFile) -> dict[str, XY]:
    out: dict[str, XY] = {i: p.at for i, p in doc.layout.items()}
    out.update({b.id: b.layout.at for b in doc.buses if b.layout is not None})
    out.update({j.id: j.layout.at for j in doc.junctions if j.layout is not None})
    return out


def _renamed(end: str, rename: dict[str, str]) -> str:
    item, pin = end_item(end)
    item = rename.get(item, item)
    return f"{item}.{pin}" if pin is not None else item


def _ends_of(doc: DiagramFile) -> set[str]:
    """Every wire end the document can resolve: bus and junction ids, and the pins of its elements."""
    specs = doc.specs()
    out = {b.id for b in doc.buses} | {j.id for j in doc.junctions}
    for e in doc.elements:
        spec = specs.get(e.kind)
        out |= {f"{e.id}.{pin}" for pin in (spec.terminals if spec else ())}
    return out


class _Decoration:
    """The stored wires that only draw: those touching drawing-only symbols and un-referenced junctions.

    Such wires are kept as long as they do not connect anything the network does not connect: a group of
    them that hangs from one network item stays; a group that joins exactly two network ends stays when the
    network joins those two ends (the group *is* that connection); anything else loses its wires to the
    network items and is left as loose drawing.
    """

    def __init__(
        self, stored: DiagramFile, drawing: list[Element], soft_ids: set[str], known: set[str]
    ) -> None:
        specs = stored.specs()
        self.parent: dict[str, str] = {}
        self.soft: set[str] = set(soft_ids)
        for e in drawing:
            spec = specs.get(e.kind)
            pins = [f"{e.id}.{pin}" for pin in (spec.terminals if spec else ())]
            self.soft |= set(pins)
            if len(pins) == 2:
                self._union(pins[0], pins[1])
        self.inner: list[Wire] = []
        self.outer: dict[str, list[tuple[Wire, str]]] = defaultdict(list)  # group -> (wire, network end)
        for w in stored.wires:
            a, b = w.ends
            if a in self.soft and b in self.soft:
                self._union(a, b)
                self.inner.append(w)
        for w in stored.wires:
            a, b = w.ends
            if (a in self.soft) != (b in self.soft):
                mine, other = (a, b) if a in self.soft else (b, a)
                if other in known:
                    self.outer[self._find(mine)].append((w, other))
        self.bridges: dict[frozenset[str], str] = {}
        for group, links in self.outer.items():
            ends = {other for _, other in links}
            if len(ends) == 2:
                self.bridges.setdefault(frozenset(ends), group)
        self.used: set[str] = set()

    def _find(self, v: str) -> str:
        root = self.parent.setdefault(v, v)
        while root != self.parent[root]:
            root = self.parent[root]
        self.parent[v] = root
        return root

    def _union(self, a: str, b: str) -> None:
        self.parent[self._find(b)] = self._find(a)

    def joins(self, a: str, b: str) -> bool:
        group = self.bridges.get(frozenset((a, b)))
        if group is None or group in self.used:
            return False
        self.used.add(group)
        return True

    def wires(self, taken: set[str]) -> tuple[list[Wire], set[str]]:
        """(the wires to keep, the bare ids they end at)."""
        out: list[Wire] = [w for w in self.inner if w.id not in taken]
        for group, links in self.outer.items():
            ends = {other for _, other in links}
            if len(ends) == 1 or group in self.used:
                out += [w for w, _ in links if w.id not in taken]
        items = {end for w in out for end in w.ends if "." not in end}
        return out, items


# --------------------------------------------------------------------------- legacy 1.0
_LEGACY_KINDS = {"switch": "load-switch", "regulator": "voltage-regulator", "unknown": "load-switch"}
_LEGACY_HEIGHT = {"transformer-2w": 80.0}


def is_legacy(data: dict[str, Any]) -> bool:
    """A ``gridplan.sld`` 1.x document: ``format`` at the root, no editor ``version``."""
    return data.get("format") == FORMAT and "version" not in data


def load_document(data: dict[str, Any]) -> DiagramFile:
    """A stored diagram of either generation as a :class:`DiagramFile`."""
    return from_legacy(data) if is_legacy(data) else DiagramFile.model_validate(data)


def from_legacy(data: dict[str, Any]) -> DiagramFile:
    """Convert a 1.0 diagram. ``auto`` and ``sketch`` diagrams become an empty ``auto`` document (the next
    render lays them out); placed ones keep their geometry: every pin stays where it was drawn."""
    source = str(data.get("source") or "auto")
    block = GridplanMeta(
        feeder_code=str(data.get("feeder_code") or ""),
        revision=int(data.get("revision") or 0),
        source=SldSource.AUTO if source in ("auto", "sketch") else SldSource(source),
    )
    meta = DiagramMeta(title=block.feeder_code or None, gridplan=block)
    if block.source is SldSource.AUTO:
        return DiagramFile(meta=meta)
    if isinstance(data.get("underlay"), dict):
        block.underlay = Underlay.model_validate(data["underlay"])
    catalogue = symbols()
    ids = IdAllocator()
    rename: dict[str, str] = {}
    pins: dict[str, dict[str, str]] = {}
    elements: list[Element] = []
    layout: dict[str, Placement] = {}
    for raw in data.get("elements") or []:
        kind = _LEGACY_KINDS.get(raw["kind"], raw["kind"])
        if kind not in catalogue:
            kind = "load-switch"
        new_id = rename[raw["id"]] = ids.take(safe_id(raw["id"]))
        terminals = catalogue[kind].terminals
        centre = (float(raw["at"][0]), float(raw["at"][1]))
        rot, flip, scale = int(raw.get("rot") or 0), bool(raw.get("flip")), float(raw.get("scale") or 1.0)
        if kind in SERIES_PINS:
            pin_in, pin_out = SERIES_PINS[kind]
            pins[new_id] = {"t1": pin_in, "t2": pin_out}
            span = abs(terminals[pin_out][1] - terminals[pin_in][1])
            scale = clamp_scale(scale * _LEGACY_HEIGHT.get(kind, 40.0) / span)
            hold: XY = (
                (terminals[pin_in][0] + terminals[pin_out][0]) / 2,
                (terminals[pin_in][1] + terminals[pin_out][1]) / 2,
            )
            where = centre
        else:
            pin = SOURCE_PIN if kind == SOURCE_KIND else SHUNT_PINS.get(kind, next(iter(terminals), "t1"))
            pins[new_id] = {"t1": pin}
            old_pin = (0.0, 20.0) if kind == SOURCE_KIND else (0.0, -20.0)
            where = transform(old_pin, centre, rot, flip, scale)
            if kind == "generator":
                rot = (rot + 180) % 360  # its pin is at the bottom of the new symbol
            hold = terminals.get(pin, (0.0, 0.0))
            scale = clamp_scale(scale)
        dx, dy = transform(hold, (0.0, 0.0), rot, flip, scale)
        elements.append(Element(id=new_id, kind=kind, ref=raw.get("ref")))
        layout[new_id] = Placement(
            at=(round(where[0] - dx, 3), round(where[1] - dy, 3)),
            rot=rot or None,
            mirror=flip or None,
            scale=round(scale, 4) if abs(scale - 1.0) > 1e-9 else None,
        )
    buses = []
    for raw in data.get("buses") or []:
        new_id = rename[raw["id"]] = ids.take(safe_id(raw["id"]))
        buses.append(
            Bus(
                id=new_id, ref=node_ref(raw["node"]),
                layout=BusLayout(at=tuple(raw["at"]), span=float(raw["span"]), rot=int(raw.get("rot") or 0) or None),
            )
        )  # fmt: skip
    junctions = []
    for raw in data.get("junctions") or []:
        new_id = rename[raw["id"]] = ids.take(safe_id(raw["id"]))
        junctions.append(
            Junction(id=new_id, ref=node_ref(raw["node"]), layout=JunctionLayout(at=tuple(raw["at"])))
        )
    doc = DiagramFile(meta=meta, elements=elements, buses=buses, junctions=junctions, layout=layout)
    points = doc.points()
    taken: set[str] = set()
    for raw in data.get("wires") or []:
        ends: list[str] = []
        for end in raw["ends"]:
            item = rename.get(end["id"])
            if item is None:
                break
            terminal = end.get("terminal")
            ends.append(f"{item}.{pins[item].get(terminal, terminal)}" if item in pins else item)
        if len(ends) != 2:
            continue
        a, b = ends
        between = points.wire(a, b)
        bends = [(float(x), float(y)) for x, y in raw.get("route") or []]
        if between is None:
            path = None
        elif bends:
            path = [between[0], *bends, between[1]]
        else:
            path = points.route(a, b)
        section = raw.get("section")
        wid = IdAllocator(taken).take(wire_id(a, b))
        taken.add(wid)
        doc.wires.append(Wire(id=wid, ends=(a, b), ref=section_ref(section) if section else None, path=path))
    return doc


__all__ = [
    "GRID", "bar_directions", "from_legacy", "is_legacy", "load_document", "refresh", "relayout", "render", "turned",
]  # fmt: skip
