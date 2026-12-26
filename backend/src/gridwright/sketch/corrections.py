"""Planner corrections to a sketch IR (docs/sld-sketch-import.md, step 7).

Every correction is a typed, replayable operation. Applying a batch to a copy of the IR yields the next
revision; the batch itself is stored (``sketch_correction``) so it can be audited, re-applied after a
re-recognition, and later used as training feedback.
"""

from __future__ import annotations

import math
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from gridwright.core.errors import ValidationFailedError
from gridwright.sketch.catalogue import UNKNOWN, Catalogue
from gridwright.sketch.fuse import UNITS
from gridwright.sketch.ir import (
    Attribute,
    AttrStatus,
    BBox,
    ConnStatus,
    IrConnection,
    IrConnectivityNode,
    IrEquipment,
    IrTerminal,
    Point,
    SketchIR,
)
from gridwright.sketch.validate import unreached

Value = float | int | str | bool | None
SWITCHING = frozenset({"breaker", "switch", "rmu", "fuse", "recloser", "sectionalizer"})
RATING_INPUTS = frozenset({"kva", "kv", "kv_secondary", "size_sqmm", "rated_a", "material", "phases"})


class _Op(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SetSymbol(_Op):
    op: Literal["set_symbol"] = "set_symbol"
    equipment_id: str
    symbol: str


class SetAttribute(_Op):
    op: Literal["set_attribute"] = "set_attribute"
    equipment_id: str
    key: str = Field(
        description="name, equipment_id, kva, kv, length_m, rated_a, size_sqmm, normal_open, phases ..."
    )
    value: Value = None


class AcceptSuggestions(_Op):
    op: Literal["accept_suggestions"] = "accept_suggestions"
    equipment_ids: list[str] | None = Field(default=None, description="All equipment when omitted")


class AutoComplete(_Op):
    """Settle everything the review would ask for, with stated assumptions, so the sketch can be approved.

    Proposed connections are confirmed; of unclear ones the likeliest is kept where a terminal has no other
    connection; open recognition issues are closed as read; missing lengths and loads get the assumed values;
    suggestions are accepted. The service then picks the closest library item where none was close enough to
    suggest, and leaves out what still cannot be built (``leave_out_unbuildable``).
    """

    op: Literal["auto_complete"] = "auto_complete"
    length_m: float = Field(default=50.0, gt=0, le=30_000, description="Assumed length of an unlabelled line")
    load_kva: float = Field(default=25.0, gt=0, le=100_000, description="Assumed kVA of an unlabelled load")


class SetConnection(_Op):
    op: Literal["set_connection"] = "set_connection"
    connection_id: str
    status: Literal["confirmed", "rejected"]


class Connect(_Op):
    """Connect a terminal to a node, or two terminals to each other."""

    op: Literal["connect"] = "connect"
    terminal_id: str
    node_id: str | None = None
    other_terminal_id: str | None = None


class Disconnect(_Op):
    op: Literal["disconnect"] = "disconnect"
    terminal_id: str


class MergeNodes(_Op):
    op: Literal["merge_nodes"] = "merge_nodes"
    node_ids: list[str] = Field(min_length=2)


class ResolveIssue(_Op):
    op: Literal["resolve_issue"] = "resolve_issue"
    issue_id: str
    join: bool | None = Field(
        default=None, description="Crossings and near misses: join the nodes (true) or keep them apart"
    )
    note: str | None = None


class MarkIntended(_Op):
    op: Literal["mark_intended"] = "mark_intended"
    equipment_id: str
    intended: bool = True


class AddEquipment(_Op):
    op: Literal["add_equipment"] = "add_equipment"
    symbol: str
    name: str | None = None
    bbox: BBox | None = None
    attributes: dict[str, Value] = Field(default_factory=dict)


class RemoveEquipment(_Op):
    op: Literal["remove_equipment"] = "remove_equipment"
    equipment_id: str


class SetMeta(_Op):
    op: Literal["set_meta"] = "set_meta"
    feeder_name: str | None = None
    substation_code: str | None = None
    voltage_kv: float | None = Field(default=None, gt=0, le=800)


Correction = Annotated[
    SetSymbol
    | SetAttribute
    | AcceptSuggestions
    | AutoComplete
    | SetConnection
    | Connect
    | Disconnect
    | MergeNodes
    | ResolveIssue
    | MarkIntended
    | AddEquipment
    | RemoveEquipment
    | SetMeta,
    Field(discriminator="op"),
]
CORRECTIONS_ADAPTER: TypeAdapter[list[Correction]] = TypeAdapter(list[Correction])


def parse_corrections(raw: list[dict[str, object]]) -> list[_Op]:
    return list(CORRECTIONS_ADAPTER.validate_python(raw))


def _user(value: Value, key: str) -> Attribute:
    if value is None:
        return Attribute(
            value=None, status=AttrStatus.MISSING, reason="cleared by the planner", confidence=0.0
        )
    return Attribute(value=value, unit=UNITS.get(key, ""), status=AttrStatus.USER, confidence=1.0)


class _Applier:
    def __init__(self, ir: SketchIR, catalogue: Catalogue, nominal_kv: float = 11.0) -> None:
        self.ir = ir
        self.catalogue = catalogue
        self.nominal_kv = nominal_kv
        self.changed: set[str] = set()  # equipment whose derived attributes must be recomputed

    def equipment(self, equipment_id: str) -> IrEquipment:
        eq = self.ir.equipment_by_id().get(equipment_id)
        if eq is None:
            raise ValidationFailedError(f"Equipment {equipment_id!r} does not exist in this sketch")
        return eq

    def terminal(self, terminal_id: str) -> IrTerminal:
        t = self.ir.terminals().get(terminal_id)
        if t is None:
            raise ValidationFailedError(f"Terminal {terminal_id!r} does not exist in this sketch")
        return t

    def node(self, node_id: str) -> IrConnectivityNode:
        n = self.ir.node_by_id().get(node_id)
        if n is None:
            raise ValidationFailedError(f"Node {node_id!r} does not exist in this sketch")
        return n

    def _release(self, terminal_id: str) -> None:
        for c in self.ir.connections:
            if c.terminal_id == terminal_id and c.status is not ConnStatus.REJECTED:
                c.status = ConnStatus.REJECTED

    def _attach(self, terminal_id: str, node_id: str) -> None:
        self._release(terminal_id)
        self.ir.connections.append(
            IrConnection(
                id=self.ir.next_id("C"), terminal_id=terminal_id, node_id=node_id, status=ConnStatus.CONFIRMED,
                confidence=1.0, evidence=["connected by the planner"], source="user",
            )
        )  # fmt: skip

    def _sync_terminals(self, eq: IrEquipment) -> None:
        sym = self.catalogue.get(eq.symbol)
        if sym is None or sym.multi_terminal:
            if not eq.terminals:
                eq.terminals = [IrTerminal(id=f"{eq.id}.T1", equipment_id=eq.id, sequence=1)]
            return
        want = sym.terminal_count
        for t in eq.terminals[want:]:
            self._release(t.id)
        eq.terminals = eq.terminals[:want]
        for n in range(len(eq.terminals) + 1, want + 1):
            eq.terminals.append(IrTerminal(id=f"{eq.id}.T{n}", equipment_id=eq.id, sequence=n))

    def merge(self, node_ids: list[str]) -> None:
        keep = self.node(node_ids[0])
        others = [self.node(n).id for n in node_ids[1:] if n != keep.id]
        for c in self.ir.connections:
            if c.node_id in others:
                c.node_id = keep.id
        for w in self.ir.wires:
            if w.node_id in others:
                w.node_id = keep.id
        keep.junction = True
        self.ir.nodes = [n for n in self.ir.nodes if n.id not in others]
        for issue in self.ir.issues:
            if issue.element_ids and set(issue.element_ids) <= {keep.id, *others}:
                issue.element_ids = [keep.id]
                if not issue.resolved:
                    issue.resolved, issue.resolution = True, "joined by the planner"
            else:
                issue.element_ids = [keep.id if e in others else e for e in issue.element_ids]

    def apply(self, op: _Op) -> None:
        ir = self.ir
        match op:
            case SetSymbol(equipment_id=eid, symbol=symbol):
                eq = self.equipment(eid)
                sym = self.catalogue.get(symbol)
                if sym is None and symbol != UNKNOWN:
                    raise ValidationFailedError(
                        f"Unknown symbol type {symbol!r}", details={"symbols": self.catalogue.keys()}
                    )
                eq.symbol, eq.cim_class = symbol, sym.cim_class if sym else None
                if (
                    eq.attributes.get("equipment_id")
                    and eq.attributes["equipment_id"].status is not AttrStatus.USER
                ):
                    del eq.attributes["equipment_id"]
                self._sync_terminals(eq)
                for issue in ir.issues:
                    if issue.kind.value == "unknown_symbol" and eid in issue.element_ids and sym is not None:
                        issue.resolved, issue.resolution = True, f"type set to {sym.label}"
                self.changed.add(eid)
            case SetAttribute(equipment_id=eid, key=key, value=value):
                eq = self.equipment(eid)
                if key == "name":
                    eq.name = str(value) if value not in (None, "") else None
                else:
                    eq.attributes[key] = _user(value, key)
                    derived = eq.attributes.get("equipment_id")
                    if key in RATING_INPUTS and derived is not None and derived.status is not AttrStatus.USER:
                        del eq.attributes["equipment_id"]  # re-matched from the new rating
                self.changed.add(eid)
            case AcceptSuggestions(equipment_ids=ids):
                accept_suggestions(ir, set(ids) if ids is not None else None)
            case AutoComplete(length_m=length_m, load_kva=load_kva):
                self.auto_complete(length_m, load_kva)
            case SetConnection(connection_id=cid, status=status):
                conn = next((c for c in ir.connections if c.id == cid), None)
                if conn is None:
                    raise ValidationFailedError(f"Connection {cid!r} does not exist in this sketch")
                if status == "confirmed":
                    self._release(conn.terminal_id)
                    conn.status, conn.confidence = ConnStatus.CONFIRMED, 1.0
                    conn.evidence.append("confirmed by the planner")
                else:
                    conn.status = ConnStatus.REJECTED
            case Connect(terminal_id=tid, node_id=node_id, other_terminal_id=other):
                self.terminal(tid)
                if node_id is not None:
                    self._attach(tid, self.node(node_id).id)
                elif other is not None:
                    self.terminal(other)
                    current = ir.terminal_nodes().get(other)
                    if current is not None:
                        self._attach(tid, current.node_id)
                    else:
                        node = IrConnectivityNode(id=ir.next_id("CN"))
                        ir.nodes.append(node)
                        self._attach(tid, node.id)
                        self._attach(other, node.id)
                else:
                    raise ValidationFailedError("connect needs node_id or other_terminal_id")
            case Disconnect(terminal_id=tid):
                self.terminal(tid)
                self._release(tid)
            case MergeNodes(node_ids=node_ids):
                self.merge(node_ids)
            case ResolveIssue(issue_id=iid, join=join, note=note):
                found = next((i for i in ir.issues if i.id == iid), None)
                if found is None:
                    raise ValidationFailedError(f"Issue {iid!r} does not exist in this sketch")
                nodes = [e for e in found.element_ids if e in ir.node_by_id()]
                if join and len(nodes) >= 2:
                    self.merge(nodes)
                found.resolved = True
                found.resolution = note or (
                    "joined" if join else "kept apart" if join is False else "reviewed"
                )
            case MarkIntended(equipment_id=eid, intended=intended):
                self.equipment(eid).intended_isolated = intended
            case AddEquipment(symbol=symbol, name=name, bbox=bbox, attributes=attrs):
                sym = self.catalogue.get(symbol)
                if sym is None:
                    raise ValidationFailedError(f"Unknown symbol type {symbol!r}")
                eq = IrEquipment(
                    id=ir.next_id("E"), symbol=symbol, cim_class=sym.cim_class, name=name, bbox=bbox, confidence=1.0,
                    attributes={k: _user(v, k) for k, v in attrs.items()},
                )  # fmt: skip
                ir.equipment.append(eq)
                self._sync_terminals(eq)
                self.changed.add(eq.id)
            case RemoveEquipment(equipment_id=eid):
                remove_equipment(ir, self.equipment(eid))
            case SetMeta():
                for key in ("feeder_name", "substation_code", "voltage_kv"):
                    if key in op.model_fields_set:
                        setattr(ir.meta, key, getattr(op, key))
            case _:
                raise ValidationFailedError(f"Unsupported correction {op!r}")

    def auto_complete(self, length_m: float, load_kva: float) -> None:
        ir = self.ir
        for (
            eq
        ) in ir.equipment:  # re-match transformer items that were only accepted, never typed by the planner
            attr = eq.attributes.get("equipment_id")
            if (
                self._platform(eq) == "transformer"
                and attr is not None
                and attr.status is AttrStatus.USER
                and ((attr.reason or "").startswith("accepted suggestion"))
            ):
                del eq.attributes["equipment_id"]
                self.changed.add(eq.id)
        active = ir.terminal_nodes()
        best_unclear: dict[str, IrConnection] = {}
        for c in ir.connections:
            if c.status is ConnStatus.PROPOSED:
                c.status = ConnStatus.CONFIRMED
                c.evidence.append("confirmed by auto-complete")
            elif c.status is ConnStatus.AMBIGUOUS and c.terminal_id not in active:
                best = best_unclear.get(c.terminal_id)
                if best is None or c.confidence > best.confidence:
                    best_unclear[c.terminal_id] = c
        for c in ir.connections:
            if c.status is not ConnStatus.AMBIGUOUS:
                continue
            if best_unclear.get(c.terminal_id) is c:
                c.status = ConnStatus.CONFIRMED
                c.evidence.append("likeliest reading, kept by auto-complete")
            else:
                c.status = ConnStatus.REJECTED
        for issue in ir.open_issues():
            issue.resolved, issue.resolution = True, "accepted as read (auto-complete)"
        kv = ir.meta.voltage_kv or self.nominal_kv
        assumed = {
            "length_m": (length_m, f"assumed {length_m:g} m (auto-complete)"),
            "kva": (load_kva, f"assumed {load_kva:g} kVA (auto-complete)"),
            "kv": (kv, f"assumed {kv:g} kV (auto-complete)"),
        }
        for eq in ir.equipment:
            sym = self.catalogue.get(eq.symbol)
            for key in sym.required if sym is not None else ():
                attr = eq.attributes.get(key)
                if key in assumed and (attr is None or not attr.known):
                    value, reason = assumed[key]
                    eq.attributes[key] = Attribute(
                        value=value,
                        unit=UNITS.get(key, ""),
                        status=AttrStatus.USER,
                        reason=reason,
                        confidence=0.3,
                    )
        accept_suggestions(ir, None)
        self.establish_source()
        self.unshort()
        self.join_islands()
        self.align_source()
        self.open_loops()
        self.protect_transformers()

    def _top(self, eq: IrEquipment) -> float:
        return eq.bbox.y0 if eq.bbox is not None else float("inf")

    def _graph(self) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
        """Equipment -> its active nodes, node -> equipment on it."""
        eq_nodes: dict[str, list[str]] = {}
        node_eqs: dict[str, list[str]] = {}
        for t_id, conn in self.ir.terminal_nodes().items():
            eq_id = t_id.rsplit(".T", 1)[0]
            eq_nodes.setdefault(eq_id, []).append(conn.node_id)
            node_eqs.setdefault(conn.node_id, []).append(eq_id)
        return eq_nodes, node_eqs

    def _spread(self, start: set[str], blocked: set[str]) -> set[str]:
        """Equipment reachable from ``start`` without passing through ``blocked`` equipment."""
        eq_nodes, node_eqs = self._graph()
        seen, queue = set(start), list(start)
        while queue:
            for node in eq_nodes.get(queue.pop(), []):
                for other in node_eqs.get(node, []):
                    if other not in seen and other not in blocked:
                        seen.add(other)
                        queue.append(other)
        return seen

    def establish_source(self) -> None:
        """One source at the feeder voltage, as the rules require.

        * Feeder voltage: when busbars carry written voltages and none is the entered one, the lowest busbar
          voltage on the drawing (the distribution side of a substation diagram).
        * No source drawn: one on the busbar at the feeder voltage (top-most), else on the top-most free end.
        * Several sources: the one nearest the feeder voltage, then top-most, is kept.
        * With a source placed here, equipment above the feeder voltage, and what hangs only on it, is upstream of
          the feeder: left out.
        """
        ir = self.ir
        buses = [e for e in ir.equipment if self._platform(e) == "bus"]
        bus_kv = sorted({kv for e in buses if isinstance(kv := e.attr("kv"), int | float)})
        feeder_kv = ir.meta.voltage_kv
        if bus_kv and (feeder_kv is None or all(abs(kv - feeder_kv) > 0.01 for kv in bus_kv)):
            self._note(f"feeder voltage set to {bus_kv[0]:g} kV, the lowest busbar voltage on the drawing")
            ir.meta.voltage_kv = feeder_kv = bus_kv[0]
        feeder_kv = feeder_kv or self.nominal_kv

        def off(eq: IrEquipment) -> float:
            kv = eq.attr("kv_secondary") or eq.attr("kv")
            return abs(kv - feeder_kv) if isinstance(kv, int | float) else 0.0

        sources = sorted(
            (e for e in ir.equipment if self._platform(e) == "source"), key=lambda e: (off(e), self._top(e))
        )
        for extra in sources[1:]:
            remove_equipment(ir, extra)
            self._note(f"{extra.name or extra.id} left out: a feeder has one source")
        if not sources:
            active = ir.terminal_nodes()
            at_kv = [
                e
                for e in buses
                if isinstance(e.attr("kv"), int | float) and abs(e.attr("kv") - feeder_kv) < 0.01
            ]
            node_id: str | None = None
            where_eq: IrEquipment | None = None
            for bus in sorted(at_kv or buses, key=self._top):
                node_id = next((c.node_id for t in bus.terminals if (c := active.get(t.id))), None)
                if node_id is not None:
                    where_eq = bus
                    break
            if node_id is None:  # no connected busbar: the top-most free end of the drawing
                free = [
                    (self._terminal_point(t.id) or (0.0, float("inf")), t.id, e)
                    for e in ir.equipment if (s := self.catalogue.get(e.symbol)) and s.modelled
                    for t in e.terminals if t.id not in active
                ]  # fmt: skip
                if not free:
                    return
                _, terminal_id, where_eq = min(free, key=lambda f: (f[0][1], f[1]))
                node_id = ir.next_id("CN")
                ir.nodes.append(IrConnectivityNode(id=node_id, point=self._terminal_point(terminal_id)))
                self._attach(terminal_id, node_id)
            assert where_eq is not None
            src_id = ir.next_id("E")
            box = where_eq.bbox
            ir.equipment.append(
                IrEquipment(
                    id=src_id, symbol="source", cim_class=self.catalogue.get("source").cim_class,  # type: ignore[union-attr]
                    name="Source", confidence=0.3,
                    bbox=BBox(x0=box.x0, y0=box.y0 - 40, x1=box.x0 + 30, y1=box.y0 - 10) if box else None,
                    terminals=[IrTerminal(id=f"{src_id}.T1", equipment_id=src_id, sequence=1)],
                    attributes={"kv": Attribute(value=feeder_kv, unit="kV", status=AttrStatus.USER, confidence=0.3,
                                                reason="source added by auto-complete")},
                )
            )  # fmt: skip
            self._attach(f"{src_id}.T1", node_id)
            self._note(f"added the source on {where_eq.name or where_eq.id} (none was drawn)")
            self._drop_upstream(ir.equipment_by_id()[src_id], feeder_kv)

    def _drop_upstream(self, source: IrEquipment, feeder_kv: float) -> None:
        """With a source placed by auto-complete, what is above the feeder voltage lies upstream of it.

        A drawn source is trusted instead: there a higher written voltage is more likely a misread label.
        """
        ir = self.ir
        upstream = {
            e.id for e in ir.equipment
            if e is not source and isinstance(kv := e.attr("kv"), int | float) and kv > feeder_kv * 1.05
        }  # fmt: skip
        if not upstream:
            return
        fed = self._spread({source.id}, upstream)
        behind = self._spread(upstream, fed) - fed
        by_id = ir.equipment_by_id()
        for eq_id in sorted(behind):
            remove_equipment(ir, by_id[eq_id])
        self._note(f"left out {len(behind)} item(s) above {feeder_kv:g} kV, upstream of the feeder")

    def open_loops(self) -> None:
        """Make the feeder radial: each closed loop gets an open point, on a switching device where possible."""
        ir = self.ir
        parent: dict[str, str] = {}

        def find(n: str) -> str:
            while parent.setdefault(n, n) != n:
                parent[n] = parent[parent[n]]
                n = parent[n]
            return n

        active = ir.terminal_nodes()
        two_ended: list[tuple[bool, IrEquipment, str, str]] = []
        for eq in ir.equipment:
            sym = self.catalogue.get(eq.symbol)
            nodes = [c.node_id for t in eq.terminals if (c := active.get(t.id))]
            if sym is None or not sym.modelled or len(nodes) < 2:
                continue
            if sym.multi_terminal:  # a busbar joins all its nodes
                for n in nodes[1:]:
                    parent[find(n)] = find(nodes[0])
            elif eq.attr("normal_open") is not True:
                two_ended.append((sym.platform in SWITCHING, eq, nodes[0], nodes[1]))
        for switching, eq, a, b in sorted(
            two_ended, key=lambda x: (x[0], x[1].id)
        ):  # lines first, switches last
            if find(a) != find(b):
                parent[find(a)] = find(b)
            elif switching:
                eq.attributes["normal_open"] = Attribute(
                    value=True, status=AttrStatus.USER, confidence=0.3, reason="open point (auto-complete)"
                )
                self._note(f"{eq.name or eq.id} set normally open: it closed a loop")
            else:
                self._release(eq.terminals[-1].id)
                self._note(f"one end of {eq.name or eq.id} freed: it closed a loop without a switch")

    def _note(self, text: str) -> None:
        self.ir.meta.notes.append(f"Auto-complete: {text}")

    def _platform(self, eq: IrEquipment) -> str | None:
        sym = self.catalogue.get(eq.symbol)
        return sym.platform if sym is not None else None

    def unshort(self) -> None:
        """Repair two-terminal devices read with both ends on one node (bypassed, so not in the circuit).

        A switching device on the source's node is put in series: the source keeps that node, everything else
        moves to the device's other end (the feeder breaker). Elsewhere a switching device is left as read; any
        other device has the end drawn farther from the node freed, so ``join_islands`` reconnects what hangs on it.
        """
        ir = self.ir
        for eq in list(ir.equipment):
            sym = self.catalogue.get(eq.symbol)
            if sym is None or sym.multi_terminal or len(eq.terminals) != 2:
                continue
            active = ir.terminal_nodes()
            a, b = (active.get(t.id) for t in eq.terminals)
            if a is None or b is None or a.node_id != b.node_id:
                continue
            node_id = a.node_id
            if sym.platform in SWITCHING:
                on_node = [
                    t for t in ir.node_members().get(node_id, []) if t not in (a.terminal_id, b.terminal_id)
                ]
                by_id = ir.equipment_by_id()
                source_side = [t for t in on_node if self._platform(by_id[t.rsplit(".T", 1)[0]]) == "source"]
                if not source_side:
                    continue
                downstream = IrConnectivityNode(
                    id=ir.next_id("CN"), point=self._terminal_point(b.terminal_id)
                )
                ir.nodes.append(downstream)
                for t in [*(t for t in on_node if t not in source_side), b.terminal_id]:
                    self._attach(t, downstream.id)
                self._note(
                    f"put {eq.name or eq.id} in series after the source (both ends were read on one node)"
                )
                continue
            here = self._point(node_id)
            ends = [
                (
                    math.dist(p, here) if (p := self._terminal_point(t.id)) and here else float(t.sequence),
                    t.id,
                )
                for t in eq.terminals
            ]
            self._release(max(ends)[1])
            self._note(f"freed one end of {eq.name or eq.id}: both ends were read on the same node")

    def _hops(self) -> dict[str, int]:
        """Connectivity node -> number of devices between it and the source."""
        ir = self.ir
        active = ir.terminal_nodes()
        eq_nodes: dict[str, list[str]] = {}
        node_eqs: dict[str, list[str]] = {}
        for t_id, conn in active.items():
            eq_id = t_id.rsplit(".T", 1)[0]
            eq_nodes.setdefault(eq_id, []).append(conn.node_id)
            node_eqs.setdefault(conn.node_id, []).append(eq_id)
        sources = [e.id for e in ir.equipment if self._platform(e) == "source"]
        hops = {n: 0 for s in sources for n in eq_nodes.get(s, [])}
        frontier = list(hops)
        while frontier:
            nxt = []
            for node in frontier:
                for eq_id in node_eqs.get(node, []):
                    for other in eq_nodes.get(eq_id, []):
                        if other not in hops:
                            hops[other] = hops[node] + 1
                            nxt.append(other)
            frontier = nxt
        return hops

    def align_source(self) -> None:
        """The feeder starts at the source's feeder-voltage side (e.g. the 11 kV side of a 66/11 kV source)."""
        for eq in self.ir.equipment:
            if self._platform(eq) != "source":
                continue
            feeder_kv = self.ir.meta.voltage_kv or eq.attr("kv_secondary")
            kv = eq.attr("kv")
            if (
                isinstance(feeder_kv, int | float)
                and isinstance(kv, int | float)
                and abs(kv - feeder_kv) > 0.01
            ):
                eq.attributes["kv"] = Attribute(
                    value=feeder_kv, unit="kV", status=AttrStatus.USER, confidence=0.5,
                    reason=f"drawn as {kv:g} kV; the feeder starts at its {feeder_kv:g} kV side (auto-complete)",
                )  # fmt: skip
                self._note(f"source set to the {feeder_kv:g} kV feeder voltage (drawn as {kv:g} kV)")

    def protect_transformers(self) -> None:
        """Put a fuse on the supply side of every transformer that has none next to it (rule PROT-002)."""
        ir = self.ir
        hops = self._hops()
        active = ir.terminal_nodes()
        members = ir.node_members()
        by_id = ir.equipment_by_id()
        for dt in [e for e in ir.equipment if self._platform(e) == "transformer"]:
            ends = [
                (hops[c.node_id], t.id, c.node_id)
                for t in dt.terminals
                if (c := active.get(t.id)) and c.node_id in hops
            ]
            if len(ends) < 2:
                continue
            _, hv_terminal, hv_node = min(ends)
            beside = {t.rsplit(".T", 1)[0] for t in members.get(hv_node, [])} - {dt.id}
            if len(beside) == 1 and self._platform(by_id[next(iter(beside))]) in (
                "fuse",
                "breaker",
                "recloser",
            ):
                continue  # already protected by its own device
            where = self._terminal_point(hv_terminal)
            fuse_id = ir.next_id("E")
            fuse = IrEquipment(
                id=fuse_id, symbol="fuse", cim_class=self.catalogue.get("fuse").cim_class,  # type: ignore[union-attr]
                name=f"Fuse {dt.name or dt.id}", confidence=0.3,
                bbox=BBox(x0=where[0] - 6, y0=where[1] - 6, x1=where[0] + 6, y1=where[1] + 6) if where else None,
                terminals=[IrTerminal(id=f"{fuse_id}.T{n}", equipment_id=fuse_id, sequence=n) for n in (1, 2)],
            )  # fmt: skip
            ir.equipment.append(fuse)
            node = IrConnectivityNode(id=ir.next_id("CN"), point=where)
            ir.nodes.append(node)
            self._attach(f"{fuse_id}.T1", hv_node)
            self._attach(f"{fuse_id}.T2", node.id)
            self._attach(hv_terminal, node.id)
            self.changed.add(fuse_id)  # the service picks its library item (typical DT fuse)
            self._note(f"added a fuse on the supply side of {dt.name or dt.id}")

    def _point(self, node_id: str) -> Point | None:
        """Where a node is on the drawing: its own point, else the average of its terminals."""
        node = self.ir.node_by_id().get(node_id)
        if node is not None and node.point is not None:
            return node.point
        pts = [
            p for t in self.ir.node_members().get(node_id, []) if (p := self._terminal_point(t)) is not None
        ]
        return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)) if pts else None

    def _terminal_point(self, terminal_id: str) -> Point | None:
        t = self.ir.terminals().get(terminal_id)
        if t is None:
            return None
        if t.point is not None:
            return t.point
        eq = self.ir.equipment_by_id().get(t.equipment_id)
        return eq.bbox.center if eq is not None and eq.bbox is not None else None

    def join_islands(self) -> None:
        """Join each piece cut off from the source to the nearest point of the connected network.

        One join per round, always the shortest gap on the drawing, as a planner would draw the missing wire:
        an island's node is merged into the nearest connected node, or a free terminal is connected to it.
        """
        ir = self.ir
        for _ in range(len(ir.equipment) + 1):
            cut_off = set(unreached(ir, self.catalogue))
            if not cut_off:
                return
            active = ir.terminal_nodes()
            reached = [
                e for e in ir.equipment if e.id not in cut_off and self.catalogue.get(e.symbol) is not None
            ]
            anchors: list[tuple[Point, str | None, str]] = []  # (where, node or None if free, terminal)
            for eq in reached:
                for t in eq.terminals:
                    conn = active.get(t.id)
                    where = self._point(conn.node_id) if conn else self._terminal_point(t.id)
                    if where is not None:
                        anchors.append((where, conn.node_id if conn else None, t.id))
            best: tuple[float, tuple[Point, str | None, str], str | None, str] | None = None
            for eq in ir.equipment:
                if eq.id not in cut_off:
                    continue
                for t in eq.terminals:
                    conn = active.get(t.id)
                    where = self._point(conn.node_id) if conn else self._terminal_point(t.id)
                    if where is None:
                        continue
                    for anchor in anchors:
                        d = math.dist(where, anchor[0])
                        if best is None or d < best[0]:
                            best = (d, anchor, conn.node_id if conn else None, t.id)
            if best is None:
                return  # nothing with a position left to join: leave_out_unbuildable drops it
            distance, (_, anchor_node, anchor_terminal), island_node, terminal_id = best
            if anchor_node is None:  # a free terminal of the connected network: give it a node first
                anchor_node = ir.next_id("CN")
                ir.nodes.append(IrConnectivityNode(id=anchor_node))
                self._attach(anchor_terminal, anchor_node)
            if island_node is not None:
                self.merge([anchor_node, island_node])
            else:
                self._attach(terminal_id, anchor_node)
            eq = ir.equipment_by_id()[terminal_id.rsplit(".T", 1)[0]]
            self._note(f"joined {eq.name or eq.id} to the nearest connected point ({distance:.0f} px away)")


def remove_equipment(ir: SketchIR, eq: IrEquipment) -> None:
    terminal_ids = {t.id for t in eq.terminals}
    ir.connections = [c for c in ir.connections if c.terminal_id not in terminal_ids]
    ir.equipment = [e for e in ir.equipment if e.id != eq.id]
    for issue in ir.issues:
        if eq.id in issue.element_ids and not issue.resolved:
            issue.resolved, issue.resolution = True, "equipment removed"


def leave_out_unbuildable(ir: SketchIR, catalogue: Catalogue) -> list[str]:
    """Auto-complete's last step: drop what cannot become part of the feeder, with a note per item.

    That is equipment without a library item (the library has none of its type) and, after that, equipment
    not connected to the source (the feeder rules refuse islands). Returns the notes.
    """
    notes: list[str] = []
    for eq in list(ir.equipment):
        sym = catalogue.get(eq.symbol)
        if (
            sym is not None
            and sym.modelled
            and "equipment_id" in sym.required
            and eq.attr("equipment_id") is None
        ):
            remove_equipment(ir, eq)
            attr = eq.attributes.get("equipment_id")
            why = attr.reason if attr is not None and attr.reason else "no library equipment of this type"
            notes.append(f"{eq.name or eq.id} ({sym.label}) left out: {why}")
            for fuse in [e for e in ir.equipment if e.name == f"Fuse {eq.name or eq.id}"]:  # added for it
                remove_equipment(ir, fuse)
    by_id = ir.equipment_by_id()
    for eq_id in unreached(ir, catalogue):
        eq = by_id[eq_id]
        remove_equipment(ir, eq)
        notes.append(f"{eq.name or eq.id} left out: not connected to the source on the drawing")
    ir.meta.notes.extend(f"Auto-complete: {n}" for n in notes)
    return notes


def accept_suggestions(ir: SketchIR, equipment_ids: set[str] | None) -> None:
    """Every known ``suggested`` attribute (of the given equipment, or all) becomes ``user``."""
    for eq in ir.equipment:
        if equipment_ids is not None and eq.id not in equipment_ids:
            continue
        for attr in eq.attributes.values():
            if attr.status is AttrStatus.SUGGESTED and attr.known:
                attr.status = AttrStatus.USER
                attr.reason = f"accepted suggestion ({attr.reason})" if attr.reason else "accepted suggestion"


def apply_corrections(
    ir: SketchIR, corrections: list[_Op], catalogue: Catalogue, nominal_kv: float = 11.0
) -> tuple[SketchIR, set[str]]:
    """Apply a batch to a copy of ``ir``. Returns the new IR and the equipment whose ratings changed.

    ``nominal_kv``: the utility's feeder voltage, assumed where the sheet gives none.
    """
    applier = _Applier(ir.model_copy(deep=True), catalogue, nominal_kv)
    for index, op in enumerate(corrections):
        try:
            applier.apply(op)
        except ValidationFailedError as exc:
            raise ValidationFailedError(
                f"Correction {index} ({getattr(op, 'op', '?')}) failed: {exc.message}",
                details={"index": index},
            ) from exc
    return applier.ir, applier.changed
