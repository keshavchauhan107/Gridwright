"""Automatic single-line diagram layout of a feeder (orthogonal, pins on the snap grid).

The network is walked breadth first from the head node (the source end); every section becomes a vertical
string of symbols below its upstream node, in CYME order (from-end devices, body devices, to-end devices).
A node feeding two or more branches, or labelled as a bus, becomes a horizontal busbar spanning its
branches; every other node is a junction. Leaves get consecutive columns and a parent is centred over its
children (a tidy tree), so wires are straight vertical drops and busbar taps. A busbar that is to be vertical stands in
a column of its own, with its branches in the columns to its right: each leaves the bar sideways and then goes down, the
nearest one lowest, so that they do not cross. Loads and capacitors hang below their node. Sections that close a loop (ties between two branches) are drawn horizontally below the
lower end and routed orthogonally; parts not reached from the head (islands) are laid out to the right.

Conductors (cables, overhead lines) are not symbols: they are the wires of their section. Positions are
symbol hotspots, chosen so that the pins (not the boxes) sit on the grid lines; every wire carries an
explicit orthogonal ``path`` and the ``ref`` of its section.
"""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import cast

from gridwright.domain.equipment import EquipmentLibrary
from gridwright.domain.network import Device, FeederNetwork, Section
from gridwright.sld.content import Content, Drawn, node_name
from gridwright.sld.document import (
    SERIES_PINS,
    SHUNT_PINS,
    SHUNT_ROT,
    SOURCE_KIND,
    SOURCE_PIN,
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
    Rot,
    SldSource,
    Wire,
    node_ref,
    safe_id,
    section_ref,
    snap,
    symbols,
    transform,
    wire_id,
)

COLUMN = 160.0  # horizontal distance between leaf columns (room for labels)
BARE_SECTION = 80.0  # a section without symbols (a plain conductor span)
LEAD = 20.0  # wire between a node and the first/last pin of a string
BUS_MARGIN = 40.0
TAP_STEP = 80.0  # distance between the branches of a vertical busbar
SHUNT_DROP = 40.0  # a load or capacitor hangs this far below its node
SHUNT_STEP = 60.0  # distance between symbols hanging from one node
LOOP_DROP = 80.0  # a loop-closing section runs this far below its lower end


def pin_offset(kind: str, pin: str, rot: int = 0) -> XY:
    """Offset of a pin from the hotspot at the given rotation (scale 1, not mirrored)."""
    return transform(symbols()[kind].terminals[pin], (0.0, 0.0), rot)


def series_length(kind: str) -> float:
    """Distance between the two pins of a series symbol."""
    a, b = SERIES_PINS[kind]
    terminals = symbols()[kind].terminals
    return abs(terminals[b][1] - terminals[a][1])


@dataclass
class _Tree:
    children: dict[str, list[tuple[Section, str]]] = field(default_factory=lambda: defaultdict(list))
    roots: list[str] = field(default_factory=list)
    extra: list[Section] = field(default_factory=list)


def _spanning_tree(net: FeederNetwork, sections: list[Section]) -> _Tree:
    """Breadth-first spanning forest from the head node; the remaining sections close loops."""
    adjacency: dict[str, list[tuple[Section, str]]] = defaultdict(list)
    for s in sections:
        adjacency[s.from_node].append((s, s.to_node))
        adjacency[s.to_node].append((s, s.from_node))
    tree = _Tree()
    seen: set[str] = set()
    used: set[str] = set()
    node_ids = [n.id for n in net.nodes]
    starts = [net.head_node_id] if net.head_node_id in set(node_ids) else []
    starts += node_ids
    for root in starts:
        if root in seen:
            continue
        tree.roots.append(root)
        seen.add(root)
        queue = deque([root])
        while queue:
            node = queue.popleft()
            for s, other in adjacency[node]:
                if s.id in used:
                    continue
                used.add(s.id)
                if other in seen:
                    tree.extra.append(s)
                    continue
                seen.add(other)
                tree.children[node].append((s, other))
                queue.append(other)
    return tree


class _Builder:
    def __init__(
        self, net: FeederNetwork, library: EquipmentLibrary | None, vertical: Collection[str] = ()
    ) -> None:
        self.net = net
        self.vertical = frozenset(vertical)  # nodes whose busbar stands upright
        self.drawn = Drawn(net)
        self.content = Content(net, library)
        self.ids = IdAllocator()
        self.elements: list[Element] = []
        self.layout: dict[str, Placement] = {}
        self.buses: dict[str, Bus] = {}
        self.junctions: dict[str, Junction] = {}
        self.extra_junctions: list[Junction] = []
        self.wires: list[Wire] = []
        self.wire_ids: set[str] = set()
        self.nodes = {n.id: n for n in net.nodes}
        self.hanging: dict[str, int] = defaultdict(int)

    # ------------------------------------------------------------------ helpers
    def anchor(self, node: str) -> str:
        return self.buses[node].id if node in self.buses else self.junctions[node].id

    def kind(self, device: Device) -> str:
        return self.drawn.kinds[device.uid]

    def place(self, device: Device, at: XY, rot: Rot = 0) -> str:
        element = self.content.element(device, self.ids.take(safe_id(device.uid)))
        self.elements.append(element)
        self.layout[element.id] = Placement(at=at, rot=rot or None)
        return element.id

    def wire(self, a: str, b: str, section: str | None, path: list[XY]) -> None:
        wid = wire_id(a, b)
        if wid in self.wire_ids:
            # A second connection between the same two ends (parallel sections): the editor treats wires
            # with equal ends as one, so this one runs through a pass-through junction.
            k = len(path) // 2 if len(path) > 2 else 0
            mid = path[k] if k else (snap((path[0][0] + path[1][0]) / 2), snap((path[0][1] + path[1][1]) / 2))
            joint = Junction(id=self.ids.take(f"jx_{safe_id(section or a)}"), layout=JunctionLayout(at=mid))
            self.extra_junctions.append(joint)
            first, second = (path[: k + 1], path[k:]) if k else ([path[0], mid], [mid, path[-1]])
            self.wire(a, joint.id, section, first)
            self.wire(joint.id, b, section, second)
            return
        self.wire_ids.add(wid)
        path = _tidy(path)
        self.wires.append(Wire(id=wid, ends=(a, b), ref=section_ref(section) if section else None, path=path))

    def is_bus(self, node: str, kids: int) -> bool:
        return kids >= 2 or "BUS" in (self.nodes[node].label or "").upper()

    def is_vertical(self, node: str, kids: int) -> bool:
        return node in self.vertical and self.is_bus(node, kids)

    def string_length(self, section_id: str) -> float:
        series = self.drawn.series.get(section_id)
        if not series:
            return SHUNT_DROP if self.drawn.shunts.get(section_id) else BARE_SECTION
        return sum(series_length(self.kind(d)) + 2 * LEAD for d in series)

    # ------------------------------------------------------------------ layout
    def run(self) -> DiagramFile:
        net = self.net
        tree = _spanning_tree(net, list(self.drawn.sections.values()))
        x: dict[str, float] = {}
        y: dict[str, float] = {}
        foot: dict[
            str, float
        ] = {}  # node -> where its lower side is: the lower end of a vertical busbar, else its row
        taps: dict[
            str, float
        ] = {}  # branch of a vertical busbar (its downstream node) -> the row it leaves the bar in
        downstream: dict[str, str] = {}  # tree section -> its downstream node
        next_column = 0.0
        for root in tree.roots:
            # columns: post-order (iterative, deep feeders)
            first_column = next_column
            stack: list[tuple[str, bool]] = [(root, False)]
            while stack:
                node, expanded = stack.pop()
                kids = [c for _, c in tree.children.get(node, [])]
                if not kids:
                    x[node] = next_column
                    next_column += COLUMN
                elif self.is_vertical(node, len(kids)):
                    x[node] = next_column
                    next_column += COLUMN
                    stack.extend((k, False) for k in reversed(kids))
                elif expanded:
                    x[node] = x[kids[0]] if len(kids) == 1 else snap((x[kids[0]] + x[kids[-1]]) / 2)
                else:
                    stack.append((node, True))
                    stack.extend((k, False) for k in reversed(kids))
            # rows: pre-order
            y[root] = 0.0
            queue = deque([root])
            while queue:
                node = queue.popleft()
                branches = tree.children.get(node, [])
                foot[node] = y[node]
                if self.is_vertical(node, len(branches)):
                    for k, (_, child) in enumerate(reversed(branches)):
                        taps[child] = y[node] + BUS_MARGIN + k * TAP_STEP
                    foot[node] += 2 * BUS_MARGIN + max(0, len(branches) - 1) * TAP_STEP
                for s, child in branches:
                    y[child] = taps.get(child, y[node]) + self.string_length(s.id)
                    downstream[s.id] = child
                    queue.append(child)
            if next_column == first_column:
                next_column += COLUMN
            next_column += COLUMN  # gap between islands

        # anchors
        for n in net.nodes:
            node = n.id
            if node not in x or node in self.buses or node in self.junctions:
                continue
            branches = tree.children.get(node, [])
            if self.is_vertical(node, len(branches)):
                self.buses[node] = Bus(
                    id=self.ids.take(f"bus_{safe_id(node)}"), ref=node_ref(node), name=node_name(n),
                    layout=BusLayout(
                        at=(x[node], (y[node] + foot[node]) / 2), span=foot[node] - y[node], rot=90
                    ),
                )  # fmt: skip
            elif self.is_bus(node, len(branches)):
                xs = [x[c] for _, c in branches] + [x[node]]
                lo, hi = min(xs) - BUS_MARGIN, max(xs) + BUS_MARGIN
                self.buses[node] = Bus(
                    id=self.ids.take(f"bus_{safe_id(node)}"), ref=node_ref(node), name=node_name(n),
                    layout=BusLayout(at=(snap((lo + hi) / 2), y[node]), span=hi - lo),
                )  # fmt: skip
            else:
                self.junctions[node] = Junction(
                    id=self.ids.take(f"j_{safe_id(node)}"), ref=node_ref(node), name=n.label or None,
                    layout=JunctionLayout(at=(x[node], y[node])),
                )  # fmt: skip

        # strings of the tree sections
        for root in tree.roots:
            queue = deque([root])
            while queue:
                node = queue.popleft()
                for s, child in tree.children.get(node, []):
                    tap = (x[node], taps[child]) if child in taps else None
                    top = taps.get(child, y[node])
                    self.vertical_string(s, node, child, x[child], top, y[child], tap)
                    queue.append(child)
        for s in tree.extra:
            self.loop_string(s, x, foot)

        # one-pin devices hang below their node (beside it when the node continues downwards)
        for s in self.drawn.sections.values():
            shunts = self.drawn.shunts.get(s.id)
            if not shunts:
                continue
            node = downstream.get(s.id, s.to_node)
            branches = tree.children.get(node, [])
            first = 1 if branches and not self.is_vertical(node, len(branches)) else 0
            for d in shunts:
                slot = self.hanging[node]
                self.hanging[node] += 1
                self.hang(d, s.id, node, (x[node], foot[node]), (slot + first) * SHUNT_STEP)

        # the source above the head
        if net.source and net.head_node_id in x:
            head = net.head_node_id
            pin = (x[head], y[head] - SHUNT_DROP)
            off = pin_offset(SOURCE_KIND, SOURCE_PIN)
            element = Element(
                id=self.ids.take(safe_id(f"source:{net.source.id}")), **self.content.source_fields()
            )
            self.elements.append(element)
            self.layout[element.id] = Placement(at=(pin[0] - off[0], pin[1] - off[1]))
            self.wire(f"{element.id}.{SOURCE_PIN}", self.anchor(head), None, [pin, (x[head], y[head])])

        return DiagramFile(
            meta=DiagramMeta(
                title=net.feeder_code,
                gridplan=GridplanMeta(feeder_code=net.feeder_code, source=SldSource.AUTO),
            ),
            elements=self.elements,
            buses=list(self.buses.values()),
            junctions=[*self.junctions.values(), *self.extra_junctions],
            wires=self.wires,
            layout=self.layout,
        )

    def hang(self, device: Device, section_id: str, node: str, anchor: XY, dx: float) -> None:
        kind = self.kind(device)
        pin_name = SHUNT_PINS[kind]
        rot = cast(Rot, SHUNT_ROT.get(kind, 0))  # the wired pin turned to face the node
        off = pin_offset(kind, pin_name, rot)
        pin = (anchor[0] + dx, anchor[1] + SHUNT_DROP)
        eid = self.place(device, (pin[0] - off[0], pin[1] - off[1]), rot)
        bus = self.buses.get(node)
        if dx == 0:
            path = [anchor, pin]
        elif (
            bus is not None
            and bus.layout is not None
            and not bus.layout.rot
            and abs(pin[0] - bus.layout.at[0]) <= bus.layout.span / 2
        ):
            path = [(pin[0], anchor[1]), pin]  # a straight tap of the busbar
        else:
            half = anchor[1] + SHUNT_DROP / 2
            path = [anchor, (anchor[0], half), (pin[0], half), pin]
        self.wire(self.anchor(node), f"{eid}.{pin_name}", section_id, path)

    def vertical_string(
        self,
        s: Section,
        upstream: str,
        downstream: str,
        column: float,
        top: float,
        bottom: float,
        tap: XY | None = None,
    ) -> None:
        """A section down one column; ``tap``: the point of a vertical busbar it leaves sideways."""
        series = list(self.drawn.series.get(s.id, ()))
        if s.from_node != upstream:
            series.reverse()  # drawn in the direction of supply
        previous = self.anchor(upstream)
        lead: list[XY] = [tap, (column, top)] if tap else [(column, top)]
        cursor = top
        for d in series:
            kind = self.kind(d)
            pin_in, pin_out = SERIES_PINS[kind]
            off = pin_offset(kind, pin_in)
            start = (column, cursor + LEAD)
            end = (column, start[1] + series_length(kind))
            eid = self.place(d, (start[0] - off[0], start[1] - off[1]))
            self.wire(previous, f"{eid}.{pin_in}", s.id, [*lead, start])
            previous, lead = f"{eid}.{pin_out}", [end]
            cursor = end[1] + LEAD
        self.wire(previous, self.anchor(downstream), s.id, [*lead, (column, bottom)])

    def loop_string(self, s: Section, x: dict[str, float], y: dict[str, float]) -> None:
        """A section closing a loop: horizontal below the lower end, orthogonally routed."""
        a, b = s.from_node, s.to_node
        if x[a] > x[b]:
            a, b = b, a
        series = list(self.drawn.series.get(s.id, ()))
        if s.from_node != a:
            series.reverse()
        level = max(y[a], y[b]) + LOOP_DROP
        left = x[a]
        right = x[b] if x[b] > x[a] else x[a] + COLUMN / 2
        start, end = (x[a], y[a]), (x[b], y[b])
        if not series:
            if x[b] > x[a]:
                path = [start, (left, level), (right, level), end]
            else:  # both ends in one column: round the side
                path = [start, (right, start[1]), (right, end[1]), end]
            self.wire(self.anchor(a), self.anchor(b), s.id, path)
            return
        step = (right - left) / (len(series) + 1)
        previous, previous_point = self.anchor(a), start
        edge = left
        for k, d in enumerate(series, start=1):
            kind = self.kind(d)
            pin_in, pin_out = SERIES_PINS[kind]
            length = series_length(kind)
            off = pin_offset(kind, pin_in, 270)
            px = max(snap(left + k * step - length / 2), edge + LEAD)
            pin = (px, level)
            eid = self.place(d, (pin[0] - off[0], pin[1] - off[1]), 270)
            path = [previous_point, (previous_point[0], level), pin] if k == 1 else [previous_point, pin]
            self.wire(previous, f"{eid}.{pin_in}", s.id, path)
            previous, previous_point = f"{eid}.{pin_out}", (px + length, level)
            edge = px + length
        turn = right if x[b] > x[a] and edge + LEAD <= right else max(right, edge + LEAD)
        self.wire(previous, self.anchor(b), s.id, [previous_point, (turn, level), (turn, end[1]), end])


def _tidy(path: list[XY]) -> list[XY]:
    """Drop repeated points."""
    out: list[XY] = []
    for p in path:
        if not out or out[-1] != p:
            out.append(p)
    return out if len(out) >= 2 else [path[0], path[-1]]


def auto_layout(
    net: FeederNetwork, library: EquipmentLibrary | None = None, vertical: Collection[str] = ()
) -> DiagramFile:
    """A complete diagram of ``net`` laid out from its topology; ``vertical``: nodes whose busbar stands upright."""
    return _Builder(net, library, vertical).run()
