"""IR -> platform network (docs/sld-sketch-import.md, step 4). Pure and deterministic.

* Connectivity nodes become nodes; only *active* connections (confirmed or proposed) are used, so an
  ambiguous or rejected connection never enters the network. A terminal without a connection gets a node of
  its own (an open end).
* Two-terminal equipment becomes a section carrying that device, oriented in the direction of supply (breadth
  first from the source): breakers, switches and fuses at the from-end, a transformer at the to-end, a
  conductor in the body with its written length (CYME conventions, prompt.md section 3.3). Nothing that was
  not drawn is added (no invented jumpers or protection).
* A busbar is a node; an RMU is a bus with one load-break switch per connected way; loads, capacitors and
  generators hang on their own short section.
* Every device carries ``attributes.sketch_ref`` (the IR equipment) and, where CIM differs from the platform
  type, ``attributes.cim_type`` (e.g. Disconnector, SynchronousMachine), so the CIM view stays faithful.
* Node positions come from the drawing (image pixels scaled) and are returned beside the network
  (``positions``); :mod:`gridwright.sketch.diagram` turns them into the SLD document, aligned with the drawing.
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any

from gridwright.design.builder import bill_of_quantities
from gridwright.domain.commands import AddDevice, AddLoad, AddNode, AddSection, Editor, SetSource, _Cmd
from gridwright.domain.enums import DesignStatus, DeviceLocation, DeviceType, NetworkMode, Phase, SwitchState
from gridwright.domain.hierarchy import Feeder, Substation
from gridwright.domain.network import CustomerLoad, Device, FeederNetwork, Node, Section, Source
from gridwright.sketch.catalogue import Catalogue
from gridwright.sketch.ir import IrEquipment, Point, SketchIR

SCHEMATIC_PER_PX = 0.5  # schematic units per image pixel
_SERIES_TYPES: dict[str, DeviceType] = {
    "breaker": DeviceType.BREAKER,
    "switch": DeviceType.SWITCH,
    "fuse": DeviceType.FUSE,
    "recloser": DeviceType.RECLOSER,
    "sectionalizer": DeviceType.SECTIONALIZER,
    "transformer": DeviceType.TRANSFORMER,
    "cable": DeviceType.CABLE,
    "overhead_line": DeviceType.OVERHEAD_LINE,
}
_PLATFORM_CIM = {  # CIM class each platform type maps to; others are kept in attributes.cim_type
    DeviceType.BREAKER: "Breaker",
    DeviceType.SWITCH: "LoadBreakSwitch",
    DeviceType.FUSE: "Fuse",
    DeviceType.RECLOSER: "Recloser",
    DeviceType.SECTIONALIZER: "Sectionaliser",
    DeviceType.TRANSFORMER: "PowerTransformer",
    DeviceType.CABLE: "ACLineSegment",
    DeviceType.OVERHEAD_LINE: "ACLineSegment",
    DeviceType.SPOT_LOAD: "EnergyConsumer",
    DeviceType.SHUNT_CAPACITOR: "LinearShuntCompensator",
}
_PREFIX = {
    DeviceType.BREAKER: "CB",
    DeviceType.SWITCH: "SW",
    DeviceType.FUSE: "FU",
    DeviceType.RECLOSER: "RC",
    DeviceType.SECTIONALIZER: "SC",
    DeviceType.TRANSFORMER: "DT",
    DeviceType.SPOT_LOAD: "LD",
    DeviceType.SHUNT_CAPACITOR: "CP",
}


@dataclass
class _Edge:
    a: str
    b: str
    equipment: IrEquipment
    device_type: DeviceType
    label: str | None
    way: int | None = None  # RMU way number


@dataclass
class InterpretResult:
    feeder: Feeder
    network: FeederNetwork
    commands: list[_Cmd]
    element_map: dict[str, list[str]]  # IR equipment id -> platform element refs (node:/section:/device uid)
    node_map: dict[str, str]  # IR connectivity node id -> platform node id
    positions: dict[str, tuple[float, float] | None] = field(default_factory=dict)  # node -> drawn point
    assumptions: list[str] = field(default_factory=list)
    bill_of_quantities: dict[str, Any] = field(default_factory=dict)


def _scaled(point: Point | None) -> tuple[float, float] | None:
    if point is None:
        return None
    return (round(point[0] * SCHEMATIC_PER_PX, 2), round(point[1] * SCHEMATIC_PER_PX, 2))


class _Interpreter:
    def __init__(
        self,
        ir: SketchIR,
        catalogue: Catalogue,
        code: str,
        name: str,
        substation: Substation | None,
        voltage_kv: float,
    ) -> None:
        self.ir, self.catalogue, self.code, self.name = ir, catalogue, code, name
        self.substation, self.kv = substation, voltage_kv
        self.commands: list[_Cmd] = []
        self.editor: Editor | None = None
        self.assumptions: list[str] = []
        self.element_map: dict[str, list[str]] = defaultdict(list)
        self.node_map: dict[str, str] = {}
        self.counters: dict[str, int] = defaultdict(int)
        self.positions: dict[str, tuple[float, float] | None] = {}

    def _id(self, kind: str) -> str:
        self.counters[kind] += 1
        return f"{self.code}:{kind}{self.counters[kind]}"

    def _apply(self, cmd: _Cmd) -> None:
        assert self.editor is not None
        self.editor.apply(cmd)
        self.commands.append(cmd)

    # ------------------------------------------------------------------ nodes
    def _plan_nodes(self) -> dict[str, str]:
        """Platform node id for every terminal (connected ones share their connectivity node)."""
        ir = self.ir
        active = ir.terminal_nodes()
        ir_nodes = ir.node_by_id()
        eq_by_id = ir.equipment_by_id()
        terminal_node: dict[str, str] = {}
        for eq in ir.equipment:
            for t in eq.terminals:
                conn = active.get(t.id)
                if conn is not None:
                    node_id = self.node_map.setdefault(conn.node_id, f"{self.code}:{conn.node_id}")
                    if node_id not in self.positions:
                        cn = ir_nodes.get(conn.node_id)
                        point = cn.point if cn and cn.point else t.point
                        self.positions[node_id] = _scaled(point)
                else:
                    node_id = f"{self.code}:{t.id}"
                    self.positions.setdefault(
                        node_id, _scaled(t.point or (eq.bbox.center if eq.bbox else None))
                    )
                terminal_node[t.id] = node_id
        # Nodes without a position (joined only by the vision model): the centre of their equipment.
        members: dict[str, list[IrEquipment]] = defaultdict(list)
        for t_id, node_id in terminal_node.items():
            members[node_id].append(eq_by_id[t_id.split(".T")[0]])
        for node_id, pos in list(self.positions.items()):
            if pos is None:
                boxes = [e.bbox for e in members.get(node_id, []) if e.bbox is not None]
                if boxes:
                    cx = sum(b.center[0] for b in boxes) / len(boxes)
                    cy = sum(b.center[1] for b in boxes) / len(boxes)
                    self.positions[node_id] = _scaled((cx, cy))
        return terminal_node

    def _add_node(self, node_id: str, label: str | None = None) -> None:
        assert self.editor is not None
        if node_id in self.editor.nodes:
            if label and not self.editor.nodes[node_id].label:
                self.editor.nodes[node_id] = self.editor.nodes[node_id].model_copy(update={"label": label})
            return
        self._apply(AddNode(node=Node(id=node_id, label=label)))

    # ------------------------------------------------------------------ run
    def run(self) -> InterpretResult:
        ir, catalogue = self.ir, self.catalogue
        terminal_node = self._plan_nodes()
        edges: list[_Edge] = []
        shunts: list[tuple[str, IrEquipment, str]] = []  # node, equipment, platform
        sources: list[tuple[IrEquipment, str]] = []
        labels: dict[str, str] = {}
        for eq in ir.equipment:
            sym = catalogue.get(eq.symbol)
            if sym is None or not sym.modelled:
                continue
            nodes = [terminal_node[t.id] for t in eq.terminals]
            if sym.platform == "source":
                if nodes:
                    sources.append((eq, nodes[0]))
            elif sym.platform == "bus":
                for n in nodes:
                    labels.setdefault(n, f"BUS {eq.name}" if eq.name else "BUS")
            elif sym.platform == "rmu":
                bus = f"{self.code}:{eq.id}.bus"
                self.positions[bus] = _scaled(eq.bbox.center if eq.bbox else None)
                labels[bus] = f"{eq.name or 'RMU'} bus"
                for k, n in enumerate(nodes, start=1):
                    edges.append(_Edge(bus, n, eq, DeviceType.SWITCH, f"{eq.name or eq.id} way {k}", way=k))
            elif sym.platform in _SERIES_TYPES and len(nodes) == 2:
                if nodes[0] == nodes[1]:
                    # both ends joined to one node (a misread): give the second end a node of its own
                    t = eq.terminals[1]
                    nodes[1] = f"{self.code}:{t.id}"
                    self.positions.setdefault(
                        nodes[1], _scaled(t.point or (eq.bbox.center if eq.bbox else None))
                    )
                    self.assumptions.append(
                        f"Both ends of {eq.name or eq.id} were joined to the same node; "
                        "its second end is left open (reconnect it)"
                    )
                edges.append(_Edge(nodes[0], nodes[1], eq, _SERIES_TYPES[sym.platform], eq.name))
            elif sym.platform in ("spot_load", "shunt_capacitor", "generator") and nodes:
                shunts.append((nodes[0], eq, sym.platform))

        # head node: the source (first one); otherwise a provisional head
        if sources:
            head_eq, head = sources[0]
            if len(sources) > 1:
                self.assumptions.append(
                    f"{len(sources)} sources drawn; {head_eq.name or head_eq.id} feeds this feeder"
                )
        else:
            head_eq = None
            candidates = [e.a for e in edges] + [n for n, _, _ in shunts] + list(terminal_node.values())
            head = next(
                (n for n in candidates if n in labels), candidates[0] if candidates else f"{self.code}:HEAD"
            )
            self.assumptions.append("No source drawn: the network is shown from a provisional head node")
        self.editor = Editor(FeederNetwork(feeder_code=self.code, head_node_id=head))
        self.positions.setdefault(head, None)
        self._add_node(head, labels.get(head) or (head_eq.name if head_eq else None))
        if head_eq is not None:
            kv = head_eq.attr("kv")
            self._apply(
                SetSource(
                    source=Source(
                        id=f"{self.code}:SOURCE",
                        node_id=head,
                        equipment_id=(
                            self.substation.source_equipment_ids[0]
                            if self.substation and self.substation.source_equipment_ids
                            else None
                        ),
                        kvll=float(kv) if isinstance(kv, int | float) else self.kv,
                    )
                )
            )
            self.element_map[head_eq.id].append(f"node:{head}")

        # orientation: breadth first from the head over the drawn edges
        adjacency: dict[str, list[int]] = defaultdict(list)
        for i, e in enumerate(edges):
            adjacency[e.a].append(i)
            adjacency[e.b].append(i)
        oriented: dict[int, tuple[str, str]] = {}
        seen = {head}
        queue = deque([head])
        while queue:
            node = queue.popleft()
            for i in adjacency.get(node, []):
                if i in oriented:
                    continue
                e = edges[i]
                other = e.b if e.a == node else e.a
                oriented[i] = (node, other)
                if other not in seen:
                    seen.add(other)
                    queue.append(other)
        for i, e in enumerate(edges):
            frm, to = oriented.get(i, (e.a, e.b))
            self._series(e, frm, to, labels)
        for node, eq, platform in shunts:
            self._shunt(node, eq, platform, labels)

        network = self.editor.network()
        feeder = Feeder(
            code=self.code,
            name=self.name.upper(),
            substation_code=self.substation.code if self.substation else "UNASSIGNED",
            voltage_kv=self.kv,
            mode=NetworkMode.SCHEMATIC,
            status=DesignStatus.DRAFT,
        )
        return InterpretResult(
            feeder=feeder,
            network=network,
            commands=self.commands,
            element_map=dict(self.element_map),
            node_map=self.node_map,
            positions={n: p for n, p in self.positions.items() if n in self.editor.nodes},
            assumptions=self.assumptions,
            bill_of_quantities=bill_of_quantities(network),
        )

    # ------------------------------------------------------------------ elements
    def _device_attributes(self, eq: IrEquipment, device_type: DeviceType) -> dict[str, Any]:
        attrs: dict[str, Any] = {"sketch_ref": eq.id}
        if eq.cim_class and eq.cim_class != _PLATFORM_CIM.get(device_type):
            attrs["cim_type"] = eq.cim_class
        return attrs

    def _series(self, e: _Edge, frm: str, to: str, labels: dict[str, str]) -> None:
        eq = e.equipment
        self._add_node(frm, labels.get(frm))
        self._add_node(to, labels.get(to))
        phases = eq.attr("phases")
        phase = Phase.A if phases == 1 else Phase.ABC
        if phases == 1:
            self.assumptions.append(
                f"{eq.name or eq.id} is single-phase; drawn on phase A (change if needed)"
            )
        sid = self._id("S")
        self._apply(AddSection(section=Section(id=sid, from_node=frm, to_node=to, phase=phase)))
        dtype = e.device_type
        equipment_id = eq.attr("equipment_id")
        attrs = self._device_attributes(eq, dtype)
        if e.way is not None:
            attrs["rmu_way"] = e.way
        if dtype.is_conductor:
            length = eq.attr("length_m")
            device = Device(
                id=sid, type=dtype, section_id=sid, location=DeviceLocation.BODY,
                equipment_id=equipment_id, length_m=float(length) if isinstance(length, int | float) else None,
                label=e.label, attributes=attrs,
            )  # fmt: skip
        else:
            is_open = eq.attr("normal_open") is True
            switching = dtype.is_switching
            device = Device(
                id=self._id(_PREFIX[dtype]),
                type=dtype,
                section_id=sid,
                location=DeviceLocation.TO if dtype is DeviceType.TRANSFORMER else DeviceLocation.FROM,
                equipment_id=equipment_id,
                phase=(Phase.NONE if is_open else phase) if switching else None,
                state=SwitchState.OPEN if is_open and switching else SwitchState.CLOSED,
                label=e.label,
                attributes=attrs,
            )
        self._apply(AddDevice(device=device))
        self.element_map[eq.id] += [f"section:{sid}", device.uid]

    def _shunt(self, at: str, eq: IrEquipment, platform: str, labels: dict[str, str]) -> None:
        self._add_node(at, labels.get(at))
        node_id = f"{self.code}:{eq.id}.n"
        pos = self.positions.get(at)
        centre = _scaled(eq.bbox.center) if eq.bbox else None
        self.positions[node_id] = (
            centre if centre and centre != pos else (pos[0] + 20, pos[1] + 30) if pos else None
        )
        self._add_node(node_id, eq.name)
        sid = self._id("S")
        self._apply(AddSection(section=Section(id=sid, from_node=at, to_node=node_id, phase=Phase.ABC)))
        if platform == "shunt_capacitor":
            device = Device(
                id=self._id("CP"), type=DeviceType.SHUNT_CAPACITOR, section_id=sid, location=DeviceLocation.TO,
                equipment_id=eq.attr("equipment_id"), label=eq.name,
                attributes={**self._device_attributes(eq, DeviceType.SHUNT_CAPACITOR), **({"kvar": eq.attr("kvar")} if eq.attr("kvar") else {})},
            )  # fmt: skip
            self._apply(AddDevice(device=device))
        else:
            kva = eq.attr("kva")
            attrs = self._device_attributes(eq, DeviceType.SPOT_LOAD)
            if platform == "generator":
                attrs["der"] = {"type": "generator", "kva": kva}
            device = Device(
                id=self._id("LD"), type=DeviceType.SPOT_LOAD, section_id=sid, location=DeviceLocation.BODY,
                phase=Phase.ABC, label=eq.name, attributes=attrs,
            )  # fmt: skip
            self._apply(AddDevice(device=device))
            if platform == "spot_load":
                self._apply(
                    AddLoad(
                        load=CustomerLoad(
                            device_id=device.id, customer_id=f"{device.id}-C1", consumer_class="MIX",
                            kva=float(kva) if isinstance(kva, int | float) else 0.0, power_factor_pct=95.0,
                            phase=Phase.ABC,
                        )
                    )
                )  # fmt: skip
        self.element_map[eq.id] += [f"node:{node_id}", f"section:{sid}", device.uid]


def interpret(
    ir: SketchIR,
    catalogue: Catalogue,
    *,
    feeder_code: str,
    feeder_name: str,
    substation: Substation | None = None,
    voltage_kv: float | None = None,
) -> InterpretResult:
    kv = voltage_kv or ir.meta.voltage_kv or (substation.voltage_secondary_kv if substation else 11.0)
    return _Interpreter(ir, catalogue, feeder_code, feeder_name, substation, kv).run()
