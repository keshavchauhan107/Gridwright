"""Diagram -> network: what a saved diagram changes in the feeder (docs/sld-document.md, section 5).

:func:`plan` reads the electrical content of a :class:`DiagramFile` and returns the edit commands that
turn the network into it:

1. **Connectivity.** Wire ends are merged with union-find. A busbar, a junction that refers to a network node
   and an un-referenced junction joining three or more wires are *nodes*; two different nodes are never
   merged, so a wire that joins them (directly or through pass-through junctions and two-pin drawing-only
   symbols) is a conductor-only section.
2. **Anchors** are the node sets, plus sets where three or more things meet or where a chain ends.
3. **Chains** of series symbols between two anchors are sections. A chain is an existing section when its
   devices or wires name it (or, without any reference, when an existing section joins the same two nodes);
   otherwise it is a new section. One-pin symbols (load, generator, capacitor) hang from an anchor.
4. The **target network** is built from that, carrying over by id everything the diagram does not show
   (map positions, conductors, lengths, loads, attributes, settings, things that are not drawn at all).
5. :func:`diff` turns the difference into commands.

``plan(net, render(net))`` yields no commands (tested on synthetic and real feeders).

Deleting a symbol removes its device and nothing else: when a section lost symbols and what is left of it
no longer reaches both of its nodes, the section keeps its two nodes and its other content (the next render
closes the gap); a section left without any content is removed, with a node it leaves unconnected.
"""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from gridwright.core.errors import ValidationFailedError
from gridwright.domain.commands import (
    AddDevice,
    AddLoad,
    AddNode,
    AddSection,
    CommandError,
    RemoveDevice,
    RemoveLoad,
    RemoveNode,
    RemoveSection,
    SetHead,
    SetSource,
    UpdateDevice,
    UpdateNode,
    UpdateSection,
    _Cmd,
    apply_batch,
)
from gridwright.domain.enums import DeviceLocation, DeviceType, SwitchState
from gridwright.domain.network import CustomerLoad, Device, FeederNetwork, Node, Section, Source
from gridwright.sld.content import Drawn, device_name, node_name
from gridwright.sld.document import (
    KIND_TYPE,
    SERIES_PINS,
    SHUNT_PINS,
    SOURCE_KIND,
    SOURCE_PIN,
    STATE_KEYS,
    DiagramFile,
    Element,
    Wire,
    end_item,
    kind_attributes,
    node_ref,
    parse_ref,
    section_ref,
    source_ref,
)

_SWITCHING_FIRST = frozenset(
    {DeviceType.BREAKER, DeviceType.SWITCH, DeviceType.FUSE, DeviceType.RECLOSER, DeviceType.SECTIONALIZER}
)


class DiagramMappingError(ValidationFailedError):
    """The diagram cannot be read as a network (422, ``details.problems``)."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__(
            f"The diagram cannot be mapped to the network: {len(problems)} problem(s)",
            details={"problems": problems[:20]},
        )
        self.problems = problems


@dataclass
class SyncPlan:
    """What saving a diagram does. Unpacks as ``commands, target = plan(net, diagram)``."""

    commands: list[_Cmd]
    target: FeederNetwork
    summary: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # things the diagram shows that were not applied
    element_refs: dict[str, str] = field(default_factory=dict)  # element id -> device uid / source ref
    node_refs: dict[str, str] = field(default_factory=dict)  # bus / junction id -> node ref
    wire_refs: dict[str, str] = field(default_factory=dict)  # wire id -> section ref

    def __iter__(self) -> Iterator[Any]:
        yield self.commands
        yield self.target


# --------------------------------------------------------------------------- internals
@dataclass
class _Sym:
    element: Element
    type: DeviceType
    pins: tuple[str, ...]  # vertices "<element>.<pin>": (in, out) for series symbols, (pin,) for one-pin ones
    device: Device | None = None  # the network device it refers to
    roots: tuple[str, ...] = ()
    uid: str = ""  # device uid in the target network


@dataclass
class _Chain:
    a: str  # root of the set it starts at
    b: str
    items: list[tuple[_Sym, bool]]  # (symbol, traversed from its in-pin to its out-pin)
    wires: list[Wire]
    section: str | None = None
    absorbed: bool = False  # what is left of a section that lost symbols: its devices stay on that section


class _Sets:
    """Union-find over wire ends in which two sets with different node identities never merge."""

    def __init__(self) -> None:
        self.parent: dict[str, str] = {}
        self.ident: dict[str, tuple[str, str]] = {}

    def find(self, v: str) -> str:
        parent = self.parent
        root = parent.setdefault(v, v)
        while root != parent[root]:
            root = parent[root]
        while parent[v] != root:
            parent[v], v = root, parent[v]
        return root

    def name(self, v: str, ident: tuple[str, str]) -> None:
        self.ident[self.find(v)] = ident

    def union(self, a: str, b: str) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return True
        ia, ib = self.ident.get(ra), self.ident.get(rb)
        if ia is not None and ib is not None and ia != ib:
            return False
        self.parent[rb] = ra
        if ia is None and ib is not None:
            self.ident[ra] = ib
        self.ident.pop(rb, None)
        return True


def _ends(s: Section) -> frozenset[str]:
    return frozenset((s.from_node, s.to_node))


class _Planner:
    def __init__(self, net: FeederNetwork, doc: DiagramFile) -> None:
        self.net = net
        self.doc = doc
        self.drawn = Drawn(net)
        self.code = net.feeder_code
        self.nodes = {n.id: n for n in net.nodes}
        self.sections = {s.id: s for s in net.sections}
        self.devices = {d.uid: d for d in net.devices}
        self.problems: list[str] = []
        self.notes: list[str] = []
        self.sets = _Sets()
        self.series: list[_Sym] = []
        self.shunts: list[_Sym] = []
        self.sources: list[Element] = []
        self.wires_at: dict[str, list[Wire]] = defaultdict(list)
        self.links: list[Wire] = []
        self.node_of: dict[str, str] = {}  # root -> node id
        self.new_nodes: dict[str, Node] = {}
        self.new_ids: set[str] = set()
        self.counters: dict[str, int] = defaultdict(int)
        self.source_element: Element | None = None
        self.names: dict[str, str] = {}  # node id -> the name its busbar (else its junction) shows
        for item in doc.node_items(buses_first=False):
            ref = parse_ref(item.ref)
            if ref is not None and ref[0] == "node" and item.name:
                self.names[ref[1]] = item.name

    # ------------------------------------------------------------------ ids
    def _new_id(self, prefix: str, taken: Any) -> str:
        while True:
            self.counters[prefix] += 1
            candidate = f"{self.code}:{prefix}{self.counters[prefix]}"
            if candidate not in taken and candidate not in self.new_ids:
                self.new_ids.add(candidate)
                return candidate

    def _device_id(self, sym: _Sym, taken: set[str]) -> str:
        element = sym.element
        base = (element.name or "").strip() or element.id
        candidate = base if ":" in base else f"{self.code}:{base}"
        n = 1
        while f"{sym.type.value}:{candidate}" in taken:
            n += 1
            candidate = f"{self.code}:{base}-{n}"
        return candidate

    # ------------------------------------------------------------------ step 1: connectivity
    def classify(self) -> None:
        specs = self.doc.specs()
        claimed: set[str] = set()
        for e in self.doc.elements:
            if e.kind == SOURCE_KIND:
                self.sources.append(e)
                continue
            dtype = KIND_TYPE.get(e.kind)
            if dtype is None:
                spec = specs.get(e.kind)
                if spec is not None and len(spec.terminals) == 2:  # drawing-only, electrically transparent
                    first, second = (f"{e.id}.{pin}" for pin in spec.terminals)
                    self.sets.union(first, second)
                continue
            device = None
            ref = parse_ref(e.ref)
            if (
                ref is not None
                and ref[0] == dtype.value
                and e.ref in self.drawn.devices
                and e.ref not in claimed
            ):
                device = self.drawn.devices[e.ref]
                claimed.add(device.uid)
            if e.kind in SHUNT_PINS:
                self.shunts.append(_Sym(e, dtype, (f"{e.id}.{SHUNT_PINS[e.kind]}",), device))
            else:
                pin_in, pin_out = SERIES_PINS[e.kind]
                self.series.append(_Sym(e, dtype, (f"{e.id}.{pin_in}", f"{e.id}.{pin_out}"), device))

    def connect(self) -> None:
        doc, sets = self.doc, self.sets
        attached: Counter[str] = Counter()
        for w in doc.wires:
            for end in w.ends:
                self.wires_at[end].append(w)
                attached[end] += 1
        same: dict[str, str] = {}  # node id -> first item drawn for it
        bus_ids = {b.id for b in doc.buses}
        for item in doc.node_items():
            ref = parse_ref(item.ref)
            if ref is not None and ref[0] == "node" and ref[1] in self.nodes:
                ident = ("node", ref[1])
            elif item.id in bus_ids or attached[item.id] >= 3:
                ident = ("new", item.id)
            else:
                sets.find(item.id)
                continue
            sets.name(item.id, ident)
            if ident[0] == "node":
                if ident[1] in same:
                    sets.union(same[ident[1]], item.id)
                same.setdefault(ident[1], item.id)
        for w in doc.wires:
            if not sets.union(*w.ends):
                self.links.append(w)
        for sym in [*self.series, *self.shunts]:
            sym.roots = tuple(sets.find(pin) for pin in sym.pins)

    # ------------------------------------------------------------------ steps 2-3: anchors and chains
    def chains(self) -> list[_Chain]:
        sets = self.sets
        self.series_at: dict[str, list[tuple[_Sym, int]]] = defaultdict(list)
        self.busy: set[str] = set()  # sets with a one-pin symbol or the source
        self.degree: Counter[str] = Counter()
        live: list[_Sym] = []
        for sym in self.series:
            if sym.roots[0] == sym.roots[1]:
                self.problems.append(f"{sym.element.kind} {sym.element.id!r} has both pins on the same node")
                continue
            live.append(sym)
            for side, root in enumerate(sym.roots):
                self.series_at[root].append((sym, side))
                self.degree[root] += 1
        for w in self.links:
            for end in w.ends:
                self.degree[sets.find(end)] += 1
        for shunt in self.shunts:
            self.busy.add(shunt.roots[0])
        for e in self.sources:
            self.busy.add(sets.find(f"{e.id}.{SOURCE_PIN}"))
        forced: set[str] = set()

        def is_anchor(root: str) -> bool:
            return root in sets.ident or self.degree[root] != 2 or root in self.busy or root in forced

        visited: set[str] = set()
        out: list[_Chain] = []

        def walk(start: str, sym: _Sym, side: int) -> _Chain:
            items: list[tuple[_Sym, bool]] = []
            while True:
                visited.add(sym.element.id)
                items.append((sym, side == 0))
                root = sym.roots[1 - side]
                if is_anchor(root):
                    break
                following = [(s, k) for s, k in self.series_at[root] if s is not sym]
                if not following or following[0][0].element.id in visited:
                    break
                sym, side = following[0]
            wires: dict[str, Wire] = {}
            for item, _ in items:
                for pin in item.pins:
                    for w in self.wires_at.get(pin, ()):
                        wires[w.id] = w
            return _Chain(a=start, b=root, items=items, wires=list(wires.values()))

        for sym in live:
            for side, root in enumerate(sym.roots):
                if sym.element.id not in visited and is_anchor(root):
                    out.append(walk(root, sym, side))
        for sym in live:  # a ring of symbols without a node: it starts somewhere
            if sym.element.id not in visited:
                forced.add(sym.roots[0])
                out.append(walk(sym.roots[0], sym, 0))
        for w in self.links:
            out.append(_Chain(a=sets.find(w.ends[0]), b=sets.find(w.ends[1]), items=[], wires=[w]))
        loose: list[_Chain] = []  # new symbols that touch nothing: an island the planner has not wired yet
        for chain in out:
            if (
                chain.items
                and all(s.device is None for s, _ in chain.items)
                and self.dangling(chain.a)
                and self.dangling(chain.b)
            ):
                loose.append(chain)
                names = ", ".join(repr(s.element.id) for s, _ in chain.items[:4])
                self.notes.append(f"{names} not connected to the network: added once wired")
        out = [c for c in out if c not in loose]
        for chain in out:
            if chain.a == chain.b:
                names = ", ".join(repr(s.element.id) for s, _ in chain.items[:4])
                self.problems.append(f"the symbols {names} start and end at the same node")
        return [c for c in out if c.a != c.b]

    def existing(self, root: str) -> str | None:
        ident = self.sets.ident.get(root)
        return ident[1] if ident is not None and ident[0] == "node" else None

    def dangling(self, root: str) -> bool:
        return root not in self.sets.ident and self.degree[root] == 1 and root not in self.busy

    def node(self, root: str) -> str:
        """Network node of a set: the one it refers to, else a new node."""
        if root not in self.node_of:
            node_id = self.existing(root)
            if node_id is None:
                node_id = self._new_id("N", self.nodes)
                label = next(
                    (b.name for b in self.doc.buses if b.name and self.sets.find(b.id) == root), None
                )
                self.new_nodes[node_id] = Node(id=node_id, label=label)
            self.node_of[root] = node_id
        return self.node_of[root]

    # ------------------------------------------------------------------ which section each chain is
    def assign(self, chains: list[_Chain]) -> tuple[dict[str, _Chain], set[str]]:
        """(section id -> the chain that is it, sections kept as they are because they lost symbols)."""
        drawn = self.drawn
        present = {s.device.uid for s in [*self.series, *self.shunts] if s.device is not None}
        lost = {sid for sid in drawn.sections if any(d.uid not in present for d in drawn.symbols_of(sid))}
        votes: list[Counter[str]] = []
        for chain in chains:
            count: Counter[str] = Counter()
            for sym, _ in chain.items:
                if sym.device is not None:
                    count[sym.device.section_id] += 2
            for w in chain.wires:
                ref = parse_ref(w.ref)
                if ref is not None and ref[0] == "section" and ref[1] in drawn.sections:
                    count[ref[1]] += 1
            votes.append(count)
        claimed: dict[str, _Chain] = {}
        healed: set[str] = set()

        def between(chain: _Chain) -> frozenset[str] | None:
            a, b = self.existing(chain.a), self.existing(chain.b)
            return frozenset((a, b)) if a is not None and b is not None else None

        for chain, count in zip(chains, votes, strict=True):  # named, and still between the same nodes
            ends = between(chain)
            for sid, _ in sorted(count.items(), key=lambda kv: (-kv[1], kv[0])):
                if sid not in claimed and ends == _ends(drawn.sections[sid]):
                    chain.section = sid
                    claimed[sid] = chain
                    break
        for chain, count in zip(chains, votes, strict=True):  # named, but it ends somewhere else now
            if chain.section is not None:
                continue
            for sid, _ in sorted(count.items(), key=lambda kv: (-kv[1], kv[0])):
                if sid in claimed:
                    continue
                chain.section = sid
                if sid in lost and (self.dangling(chain.a) or self.dangling(chain.b)):
                    chain.absorbed = True
                    healed.add(sid)
                else:
                    claimed[sid] = chain
                break
        free: dict[frozenset[str], list[str]] = defaultdict(list)
        for sid, s in drawn.sections.items():
            if sid not in claimed and sid not in healed:
                free[_ends(s)].append(sid)
        for chain in chains:  # not named: the section that joins the same two nodes, else a new one
            if chain.section is not None:
                continue
            ends = between(chain)
            if ends is not None and free.get(ends):
                chain.section = free[ends].pop(0)
                claimed[chain.section] = chain
        for sid in lost:
            if sid not in claimed:
                healed.add(sid)
        healed -= set(claimed)
        for chain in chains:
            if chain.absorbed and chain.section in claimed:
                chain.absorbed = False  # another chain is that section: this one stands by itself
                chain.section = None
        return claimed, healed

    # ------------------------------------------------------------------ step 4: the target network
    def device_from(self, sym: _Sym, section_id: str, location: DeviceLocation, taken: set[str]) -> Device:
        e, d = sym.element, sym.device
        key = STATE_KEYS.get(e.kind)
        is_open = bool((e.state or {}).get(key, False)) if key else False
        if d is None:
            device_id = self._device_id(sym, taken)
            name = (e.name or "").strip()
            new = Device(
                id=device_id,
                type=sym.type,
                section_id=section_id,
                location=location,
                equipment_id=e.equipment.id if e.equipment is not None else None,
                state=SwitchState.OPEN if is_open else SwitchState.CLOSED,
                attributes=kind_attributes(e.kind, {}),
            )
            if name and name != device_name(new):
                new.label = name
            return new
        changes: dict[str, Any] = {}
        if d.section_id != section_id:
            changes |= {"section_id": section_id, "location": location}
        if e.name and e.name != device_name(d):
            changes["label"] = e.name
        if key:
            state = SwitchState.OPEN if is_open else SwitchState.CLOSED
            if state is not d.state:
                changes["state"] = state
        if e.equipment is not None and e.equipment.id != d.equipment_id:
            changes["equipment_id"] = e.equipment.id
        attributes = kind_attributes(e.kind, d.attributes)
        if attributes != d.attributes:
            changes["attributes"] = attributes
        return d.model_copy(update=changes) if changes else d

    def run(self) -> SyncPlan:
        net, doc, drawn = self.net, self.doc, self.drawn
        self.problems += doc.reference_errors()
        if self.problems:
            raise DiagramMappingError(self.problems)
        self.classify()
        self.connect()
        chains = self.chains()
        _, healed = self.assign(chains)
        if self.problems:
            raise DiagramMappingError(self.problems)

        # sections: (from, to) of every chain
        t_sections: dict[str, Section] = {}
        new_sections: set[str] = set()
        oriented: list[tuple[_Chain, bool]] = []  # (chain, runs a -> b from the section's from-node)
        for chain in chains:
            if chain.absorbed:
                continue
            a, b = self.node(chain.a), self.node(chain.b)
            if chain.section is None:
                chain.section = self._new_id("S", self.sections)
                new_sections.add(chain.section)
                t_sections[chain.section] = Section(id=chain.section, from_node=a, to_node=b)
                oriented.append((chain, True))
                continue
            s = drawn.sections[chain.section]
            if (a, b) == (s.from_node, s.to_node):
                forward = True
            elif (b, a) == (s.from_node, s.to_node):
                forward = False
            else:
                forward = not (b == s.from_node or a == s.to_node)
            rewired = s if _ends(s) == frozenset((a, b)) else s.model_copy(
                update={"from_node": a if forward else b, "to_node": b if forward else a}
            )  # fmt: skip
            t_sections[s.id] = rewired
            oriented.append((chain, forward))
        for sid in healed:
            t_sections[sid] = drawn.sections[sid]
        for sid, s in self.sections.items():  # not drawn: carried over
            if sid not in drawn.sections:
                t_sections[sid] = s

        # a new section runs away from the head
        if new_sections:
            distance = self._distances(t_sections)
            flipped: set[str] = set()
            for sid in new_sections:
                s = t_sections[sid]
                if distance.get(s.to_node, 1 << 30) < distance.get(s.from_node, 1 << 30):
                    t_sections[sid] = s.model_copy(update={"from_node": s.to_node, "to_node": s.from_node})
                    flipped.add(sid)
            oriented = [(c, f != (c.section in flipped)) for c, f in oriented]

        # devices
        t_devices: dict[str, Device] = {}
        taken = set(self.devices)
        for chain, forward in oriented:
            assert chain.section is not None
            items = chain.items if forward else list(reversed(chain.items))
            for k, (sym, _) in enumerate(items):
                self._place(sym, chain.section, _location(sym.type, k, len(items)), t_devices, taken)
        for chain in chains:
            if chain.absorbed and chain.section is not None:
                for sym, _ in chain.items:
                    self._place(sym, chain.section, DeviceLocation.BODY, t_devices, taken)

        # one-pin symbols
        t_loads = list(net.loads)
        for sym in self.shunts:
            root = sym.roots[0]
            wired = root in self.sets.ident or self.degree[root] > 0
            if sym.device is not None:
                d = sym.device
                at = self.node(root) if wired else None
                home = t_sections.get(d.section_id)
                stub_section = drawn.sections.get(d.section_id)
                if home is None and stub_section is not None and (at is None or at in _ends(stub_section)):
                    # its own stub section, drawn as the symbol on the node: the stub end is not drawn
                    shown = {i[1] for i in self.sets.ident.values() if i[0] == "node"}
                    if len(_ends(stub_section) - shown - {at}) >= 1 or at is None:
                        t_sections[stub_section.id] = home = stub_section
                if at is None or (home is not None and at in _ends(home)):
                    if home is not None:
                        self._place(sym, d.section_id, d.location, t_devices, taken)
                    continue
            elif not wired:
                self.notes.append(f"{sym.element.kind} {sym.element.id!r} is not connected; it was not added")
                continue
            at = self.node(root)
            stub = self._new_id("N", self.nodes)
            self.new_nodes[stub] = Node(id=stub)
            sid = self._new_id("S", self.sections)
            t_sections[sid] = Section(id=sid, from_node=at, to_node=stub)
            device = self._place(sym, sid, DeviceLocation.BODY, t_devices, taken)
            if sym.device is None and device.type is DeviceType.SPOT_LOAD:
                t_loads.append(_new_load(device, sym.element))

        # a section that lost symbols and has nothing left goes, with a node it leaves alone
        for d in net.devices:
            if d.uid not in drawn.devices:
                t_devices.setdefault(d.uid, d)
        used = {d.section_id for d in t_devices.values()}
        emptied = [sid for sid in healed if sid not in used]
        for sid in emptied:
            del t_sections[sid]
        t_devices = {
            uid: d
            for uid, d in t_devices.items()
            if d.section_id in t_sections or (uid in self.devices and d.section_id not in self.sections)
        }

        # nodes
        t_source, t_head = self._source(t_sections)
        referenced = {n for s in t_sections.values() for n in (s.from_node, s.to_node)}
        drawn_nodes = {i[1] for i in self.sets.ident.values() if i[0] == "node"}
        orphaned = {n for sid in emptied for n in _ends(drawn.sections[sid])} - referenced
        keep = (drawn_nodes - orphaned) | referenced | {t_head} | ({t_source.node_id} if t_source else set())
        t_nodes = [self._node(n) for n in net.nodes if n.id in keep]
        t_nodes += [n for n in self.new_nodes.values() if n.id in referenced or n.id in self.node_of.values()]

        kept_devices = set(t_devices)
        target = FeederNetwork(
            feeder_code=net.feeder_code,
            head_node_id=t_head,
            source=t_source,
            nodes=t_nodes,
            sections=list(t_sections.values()),
            devices=list(t_devices.values()),
            loads=[
                ld
                for ld in t_loads
                if f"spot_load:{ld.device_id}" in kept_devices
                or f"spot_load:{ld.device_id}" not in self.devices
            ],
        )
        commands = diff(net, target)
        if commands:
            try:
                target, _ = apply_batch(net, commands)
            except CommandError as exc:
                raise DiagramMappingError([exc.message]) from exc
            if errors := [e for e in target.reference_errors() if e not in set(net.reference_errors())]:
                raise DiagramMappingError(errors)
        else:
            target = net
        return SyncPlan(
            commands=commands,
            target=target,
            summary=[describe(c) for c in commands],
            notes=self.notes,
            **self._refs(chains, target),
        )

    def _place(
        self, sym: _Sym, section_id: str, location: DeviceLocation, out: dict[str, Device], taken: set[str]
    ) -> Device:
        device = self.device_from(sym, section_id, location, taken)
        sym.uid = device.uid
        taken.add(device.uid)
        out[device.uid] = device
        return device

    def _node(self, node: Node) -> Node:
        """A node with the name its busbar or junction shows."""
        name = self.names.get(node.id)
        if name is None or name == node_name(node) or name == node.label:
            return node
        return node.model_copy(update={"label": name})

    def _distances(self, sections: dict[str, Section]) -> dict[str, int]:
        adjacency: dict[str, list[str]] = defaultdict(list)
        for s in sections.values():
            adjacency[s.from_node].append(s.to_node)
            adjacency[s.to_node].append(s.from_node)
        distance = {self.net.head_node_id: 0}
        queue = deque([self.net.head_node_id])
        while queue:
            node = queue.popleft()
            for other in adjacency[node]:
                if other not in distance:
                    distance[other] = distance[node] + 1
                    queue.append(other)
        return distance

    def _source(self, sections: dict[str, Section]) -> tuple[Source | None, str]:
        net, sets = self.net, self.sets
        source, head = net.source, net.head_node_id
        chosen: Element | None = None
        if source is not None:
            chosen = next((e for e in self.sources if e.ref == source_ref(source.id)), None)
            if chosen is None and self.sources:
                self.notes.append("the source cannot be removed or replaced on the diagram")
        elif self.sources:
            chosen = self.sources[0]
        for e in self.sources:
            if e is not chosen:
                self.notes.append(f"source symbol {e.id!r} is drawing-only: a feeder has one source")
        if chosen is not None:
            root = sets.find(f"{chosen.id}.{SOURCE_PIN}")
            if root in sets.ident or self.degree[root] > 0:
                at = self.node(root)
                if source is None:
                    equipment = chosen.equipment.id if chosen.equipment is not None else None
                    source = Source(id=f"{self.code}:SOURCE", node_id=at, equipment_id=equipment)
                    if head not in self.nodes:
                        head = at
                elif source.node_id != at:
                    if head == source.node_id:
                        head = at
                    source = source.model_copy(update={"node_id": at})
            elif source is None:
                self.notes.append(f"source symbol {chosen.id!r} is not connected; it was not added")
            self.source_element = chosen
        if head not in self.nodes and head not in self.new_nodes:
            first = next(iter(sections.values()), None)
            if first is not None:
                head = first.from_node
            elif self.new_nodes:
                head = next(iter(self.new_nodes))
        return source, head

    def _refs(self, chains: list[_Chain], target: FeederNetwork) -> dict[str, dict[str, str]]:
        element_refs = {s.element.id: s.uid for s in [*self.series, *self.shunts] if s.uid}
        chosen = self.source_element
        if chosen is not None and target.source is not None:
            element_refs[chosen.id] = source_ref(target.source.id)
        nodes = {n.id for n in target.nodes}
        node_refs: dict[str, str] = {}
        named: set[str] = set()
        for item in self.doc.node_items():
            root = self.sets.find(item.id)
            node_id = self.node_of.get(root)
            if node_id is None or node_id not in nodes:
                continue
            if ("new", item.id) == self.sets.ident.get(root) or parse_ref(item.ref) == ("node", node_id):
                node_refs[item.id] = node_ref(node_id)
                named.add(root)
        for item in self.doc.junctions:  # a new node without a busbar: its first junction is the node
            root = self.sets.find(item.id)
            node_id = self.node_of.get(root)
            if node_id is not None and node_id in nodes and root not in named and root not in self.sets.ident:
                node_refs[item.id] = node_ref(node_id)
                named.add(root)
        sections = {s.id for s in target.sections}
        devices = {d.uid: d for d in target.devices}
        wire_refs: dict[str, str] = {}
        for chain in chains:
            if chain.section in sections:
                for w in chain.wires:
                    wire_refs[w.id] = section_ref(chain.section)
        for sym in self.shunts:
            device = devices.get(sym.uid)
            if device is not None:
                for w in self.wires_at.get(sym.pins[0], ()):
                    wire_refs.setdefault(w.id, section_ref(device.section_id))
        return {"element_refs": element_refs, "node_refs": node_refs, "wire_refs": wire_refs}


def _location(dtype: DeviceType, index: int, count: int) -> DeviceLocation:
    """Where a device new to a section sits, from its place in the chain."""
    if count == 1:
        return DeviceLocation.FROM if dtype in _SWITCHING_FIRST else DeviceLocation.BODY
    if index == 0:
        return DeviceLocation.FROM
    return DeviceLocation.TO if index == count - 1 else DeviceLocation.BODY


def _new_load(device: Device, element: Element) -> CustomerLoad:
    params = element.params or {}
    mw, cos = params.get("P"), params.get("cosphi")
    pf = float(cos) if isinstance(cos, int | float) and not isinstance(cos, bool) and 0 < cos <= 1 else 0.9
    kw = float(mw) * 1000.0 if isinstance(mw, int | float) and not isinstance(mw, bool) and mw > 0 else 0.0
    return CustomerLoad(
        device_id=device.id, customer_id=f"{device.id}-C1", kva=round(kw / pf, 3), power_factor_pct=pf * 100
    )


# --------------------------------------------------------------------------- step 5: diff
def diff(net: FeederNetwork, target: FeederNetwork) -> list[_Cmd]:
    """Commands that turn ``net`` into ``target`` (same feeder)."""
    old_nodes, new_nodes = {n.id: n for n in net.nodes}, {n.id: n for n in target.nodes}
    old_sections, new_sections = {s.id: s for s in net.sections}, {s.id: s for s in target.sections}
    old_devices, new_devices = {d.uid: d for d in net.devices}, {d.uid: d for d in target.devices}
    old_loads = {(ld.device_id, ld.customer_id): ld for ld in net.loads}
    new_loads = {(ld.device_id, ld.customer_id): ld for ld in target.loads}

    moved = {
        sid
        for sid, s in old_sections.items()
        if sid in new_sections
        and (s.from_node, s.to_node) != (new_sections[sid].from_node, new_sections[sid].to_node)
    }
    gone = {sid for sid in old_sections if sid not in new_sections} | moved
    commands: list[_Cmd] = []
    removed: set[str] = set()
    for uid, d in old_devices.items():
        if d.section_id in gone:
            removed.add(uid)
        elif uid not in new_devices or new_devices[uid].section_id != d.section_id:
            removed.add(uid)
            commands.append(RemoveDevice(type=d.type, id=d.id))
    commands += [RemoveSection(id=sid) for sid in old_sections if sid in gone]
    commands += [RemoveNode(id=nid) for nid in old_nodes if nid not in new_nodes]
    commands += [AddNode(node=n) for nid, n in new_nodes.items() if nid not in old_nodes]
    commands += [
        AddSection(section=s) for sid, s in new_sections.items() if sid not in old_sections or sid in moved
    ]
    for uid, d in new_devices.items():
        before = old_devices.get(uid)
        if before is None or uid in removed:
            commands.append(AddDevice(device=d))
        elif before != d:
            changes = {
                f: getattr(d, f)
                for f in ("equipment_id", "state", "phase", "length_m", "location", "label", "attributes")
                if getattr(d, f) != getattr(before, f)
            }
            if changes:
                commands.append(UpdateDevice(type=d.type, id=d.id, **changes))
    for key, ld in new_loads.items():
        dropped = f"spot_load:{ld.device_id}" in removed
        if key not in old_loads or dropped:
            commands.append(AddLoad(load=ld))
        elif old_loads[key] != ld:
            commands += [RemoveLoad(device_id=ld.device_id, customer_id=ld.customer_id), AddLoad(load=ld)]
    for key, ld in old_loads.items():
        if key not in new_loads and f"spot_load:{ld.device_id}" not in removed:
            commands.append(RemoveLoad(device_id=ld.device_id, customer_id=ld.customer_id))
    for sid, s in new_sections.items():
        old = old_sections.get(sid)
        if old is not None and sid not in moved and (old.phase, old.vertices) != (s.phase, s.vertices):
            commands.append(UpdateSection(id=sid, phase=s.phase, vertices=list(s.vertices)))
    for nid, n in new_nodes.items():
        old_node = old_nodes.get(nid)
        if old_node is None or old_node == n:
            continue
        node_changes: dict[str, Any] = {}
        if old_node.label != n.label:
            node_changes["label"] = n.label
        if old_node.lonlat != n.lonlat:
            node_changes |= {"lonlat": n.lonlat} if n.lonlat is not None else {"clear_lonlat": True}
        commands.append(UpdateNode(id=nid, **node_changes))
    if net.source != target.source:
        commands.append(SetSource(source=target.source))
    if net.head_node_id != target.head_node_id:
        commands.append(SetHead(node_id=target.head_node_id))
    return commands


def describe(cmd: _Cmd) -> str:
    """One line for the save result."""
    match cmd:
        case AddNode(node=n):
            return f"Added node {n.id}"
        case RemoveNode(id=i):
            return f"Removed node {i}"
        case UpdateNode(id=i):
            return f"Renamed node {i}" + (f" to {cmd.label}" if cmd.label else "")
        case AddSection(section=s):
            return f"Added section {s.id} ({s.from_node} to {s.to_node})"
        case RemoveSection(id=i):
            return f"Removed section {i}"
        case UpdateSection(id=i):
            return f"Updated section {i}"
        case AddDevice(device=d):
            return f"Added {d.type.value} {d.id} on section {d.section_id}"
        case RemoveDevice(type=t, id=i):
            return f"Removed {t.value} {i}"
        case UpdateDevice(type=t, id=i):
            changed = sorted(cmd.model_fields_set - {"op", "type", "id"})
            parts = []
            for name in changed:
                value = getattr(cmd, name)
                if name == "attributes":
                    parts.append("symbol")
                else:
                    parts.append(f"{name} = {getattr(value, 'value', value)}")
            return f"Updated {t.value} {i}: " + ", ".join(parts)
        case AddLoad(load=ld):
            return f"Added load {ld.customer_id} ({ld.kva:g} kVA) on {ld.device_id}"
        case RemoveLoad(device_id=dev, customer_id=cust):
            return f"Removed load {cust} from {dev}"
        case SetSource(source=src):
            return f"Source at node {src.node_id}" if src else "Removed the source"
        case SetHead(node_id=i):
            return f"Head node is {i}"
    return getattr(cmd, "op", "edit")


def plan(net: FeederNetwork, diagram: DiagramFile) -> SyncPlan:
    """The commands that make ``net`` what ``diagram`` draws, and the network they produce.

    Raises :class:`DiagramMappingError` (422) when the diagram cannot be read as a network.
    """
    return _Planner(net, diagram).run()


def annotate(diagram: DiagramFile, result: SyncPlan) -> DiagramFile:
    """``diagram`` with the refs of the planned network: new items refer to what was created for them."""
    doc = diagram.model_copy(deep=True)
    nodes = {n.id for n in result.target.nodes}
    sections = {s.id for s in result.target.sections}
    for e in doc.elements:
        if e.id in result.element_refs:
            e.ref = result.element_refs[e.id]
        elif e.kind in KIND_TYPE or e.kind == SOURCE_KIND:
            e.ref = None
    for item in doc.node_items():
        if item.id in result.node_refs:
            item.ref = result.node_refs[item.id]
        else:
            ref = parse_ref(item.ref)
            if ref is not None and (ref[0] != "node" or ref[1] not in nodes):
                item.ref = None
    for w in doc.wires:
        if w.id in result.wire_refs:
            w.ref = result.wire_refs[w.id]
        else:
            ref = parse_ref(w.ref)
            if ref is not None and (ref[0] != "section" or ref[1] not in sections):
                w.ref = None
    return doc


__all__ = ["DiagramMappingError", "SyncPlan", "annotate", "diff", "end_item", "plan"]
