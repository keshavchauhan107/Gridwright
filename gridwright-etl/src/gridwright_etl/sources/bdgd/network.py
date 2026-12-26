"""Medium-voltage feeders of a substation: topology, devices and loads.

The BDGD links elements by connection points (PAC): a line, switch or transformer joins ``PAC_1`` and ``PAC_2``.
A feeder is traced from its first connection point (``CTMT.PAC_INI``): towards the substation through the feeder
breaker to the busbar, which becomes the head node, and outwards over every closed element. Node ids are the
connection points, which are unique per feeder even where two feeders share a pole.

There is one connection point per pole and feeder, which hides two things the importer puts back:

* **Several devices between the same two points.** A pole with a recloser lists the recloser and its isolators side
  by side. They become one section with the isolators in series; two identical line spans become one section with
  two conductors in parallel.
* **A lateral that passes a pole of its own trunk** shares the trunk's point there, which looks like a closed loop.
  The feeder is traced along its trunk first (a fuse counts as a long way round) and an element that would close a
  loop ends at a point of its own instead. Every such place is reported as ``LOOP_SPLIT``.
"""

from __future__ import annotations

import heapq
import math
from collections import defaultdict, deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any

from gridwright.domain.enums import DeviceLocation, DeviceType, Phase, SwitchState
from gridwright.domain.geometry import haversine_m, polyline_length_m
from gridwright.domain.network import CustomerLoad, Device, FeederNetwork, Node, Section, Source
from gridwright.importers.report import ImportReport, IssueSeverity

from gridwright_etl.gis import Point, Row, number
from gridwright_etl.sources.bdgd import codes
from gridwright_etl.sources.bdgd.equipment import EquipmentCatalogue, link_amps
from gridwright_etl.sources.bdgd.fuses import Fuse, place_fuses
from gridwright_etl.sources.bdgd.loads import POWER_FACTOR_PCT, LoadCurves, LoadGroup, Peak, kw_at

#: What passing a fuse costs, in metres, when a feeder is traced: laterals come after the trunk.
FUSE_COST_M = 10_000.0
#: Which of several devices side by side stands for the section.
_RANK = {
    DeviceType.BREAKER: 0,
    DeviceType.RECLOSER: 1,
    DeviceType.SECTIONALIZER: 2,
    DeviceType.FUSE: 3,
    DeviceType.SWITCH: 4,
}


@dataclass
class Edge:
    """A line or a two-terminal device between two connection points."""

    id: str
    kind: str  # line | switch | regulator
    a: str
    b: str
    row: Row
    open: bool = False
    beside: list[Edge] = field(default_factory=list)  # closed devices between the same two points

    def other(self, node: str) -> str:
        return self.b if node == self.a else self.a

    @property
    def phases(self) -> frozenset[str]:
        """Phase conductors, e.g. ``{"A", "B"}``."""
        return codes.phase(self.row.get("FAS_CON") or self.row.get("FAS_CON_P")).conductors


def bus_names(bars: Iterable[Row], kv: float) -> dict[str, str]:
    """Spellings of the busbar connection points at a voltage -> the busbar's own name.

    Switches name the 13.8 kV bus ``..._BA1138KV`` where the busbar layer has ``..._BA113.8KV``.
    """
    names: dict[str, str] = {}
    for bar in bars:
        if codes.VOLTAGE_KV.get(codes.text(bar.get("TEN_NOM"))) == kv:
            pac = codes.text(bar["PAC"])
            names[pac] = pac
            names[pac.replace(".", "")] = pac
            names[pac.replace(".", ",")] = pac
    return names


@dataclass
class FeederRows:
    """The rows of one feeder."""

    circuit: Row
    code: str
    lines: list[Row] = field(default_factory=list)
    switches: list[Row] = field(default_factory=list)
    transformers: list[Row] = field(default_factory=list)
    capacitors: list[Row] = field(default_factory=list)
    regulators: list[Row] = field(default_factory=list)


@dataclass
class StationSide:
    """Medium-voltage switches between the busbars and the feeder exits, shared by the feeders of a substation."""

    edges: list[Edge]
    buses: dict[str, str]
    coords: dict[str, Point]
    used: set[str] = field(default_factory=set)

    def path(self, start: str, circuit: str) -> list[Edge]:
        """Edges from the feeder exit to a busbar, or an empty list."""
        adjacent: dict[str, list[Edge]] = defaultdict(list)
        for e in self.edges:
            if not e.open:
                adjacent[e.a].append(e)
                adjacent[e.b].append(e)
        previous: dict[str, tuple[str, Edge]] = {}
        queue, seen = deque([start]), {start}
        while queue:
            node = queue.popleft()
            if node in self.buses:
                path = []
                while node != start:
                    node, edge = previous[node]
                    path.append(edge)
                path.reverse()
                return self._with_breaker(path, start, circuit, adjacent)
            for e in adjacent[node]:
                nxt = e.other(node)
                if nxt not in seen:
                    seen.add(nxt)
                    previous[nxt] = (node, e)
                    queue.append(nxt)
        return []

    @staticmethod
    def _with_breaker(
        path: list[Edge], start: str, circuit: str, adjacent: dict[str, list[Edge]]
    ) -> list[Edge]:
        """Put the feeder's own breaker in series when the source leaves it hanging beside the path."""

        def is_breaker(e: Edge) -> bool:
            return codes.text(e.row.get("TIP_UNID")) in ("29", "30", "53")

        if any(is_breaker(e) for e in path):
            return path
        node = start
        for i, edge in enumerate(path):
            node = edge.other(node)
            for e in adjacent[node]:
                far = e.other(node)
                if is_breaker(e) and e.id.startswith(circuit) and len(adjacent[far]) == 1:
                    near_line = path[i]
                    moved = Edge(near_line.id, near_line.kind, near_line.other(node), far, near_line.row)
                    return [*path[:i], moved, Edge(e.id, e.kind, far, node, e.row), *path[i + 1 :]]
        return path


class FeederBuilder:
    """Turns the rows of one feeder into a :class:`FeederNetwork`."""

    def __init__(
        self,
        rows: FeederRows,
        station: StationSide,
        kv: float,
        catalogue: EquipmentCatalogue,
        transformer_records: dict[str, Row],
        poles: dict[str, Row],
        report: ImportReport,
    ) -> None:
        self.rows = rows
        self.station = station
        self.kv = kv
        self.catalogue = catalogue
        self.records = transformer_records
        self.poles = poles
        self.report = report
        self.coords: dict[str, Point] = {}
        self.pole_of: dict[str, str] = {}
        self.sections: list[Section] = []
        self.devices: list[Device] = []
        self.loads: list[CustomerLoad] = []
        self.nodes: dict[str, Node] = {}
        self.feeding: dict[str, str] = {}  # node -> section that feeds it
        self.secondary: dict[str, tuple[str, str]] = {}  # transformer -> (LV node, section id)
        self.phases: dict[str, Phase] = {}  # transformer -> phases
        self._by_id: dict[str, Section] = {}
        self.rename: dict[str, str] = {}
        self.own_fuses: dict[str, list[Fuse]] = {}  # transformer -> the fuses in front of it

    # ------------------------------------------------------------------ topology
    def _edges(self) -> list[Edge]:
        edges = []
        for r in self.rows.lines:
            a, b = codes.text(r["PAC_1"]), codes.text(r["PAC_2"])
            edges.append(Edge(codes.text(r["COD_ID"]), "line", a, b, r))
            pole_a, pole_b = codes.text(r.get("PN_CON_1")), codes.text(r.get("PN_CON_2"))
            points: list[Point] = r.get("geometry") or []
            if len(points) >= 2:
                first = self.poles.get(pole_a, {}).get("geometry")
                if first and haversine_m(first[0], points[0]) > haversine_m(first[0], points[-1]):
                    points = points[::-1]
                r["geometry"] = points
                self.coords.setdefault(a, points[0])
                self.coords.setdefault(b, points[-1])
            for node, pole in ((a, pole_a), (b, pole_b)):
                if pole in self.poles:
                    self.pole_of.setdefault(node, pole)
        own = {id(e.row) for e in self.station.edges}
        for r in self.rows.switches:
            if id(r) not in own:
                edges.append(switch_edge(r))
        for r in self.rows.regulators:
            edges.append(
                Edge(codes.text(r["COD_ID"]), "regulator", codes.text(r["PAC_1"]), codes.text(r["PAC_2"]), r)
            )
        for e in edges:
            if e.kind != "line":
                self._share_position(e.a, e.b, e.row.get("geometry"))
        return self._merge_parallel(self._put_fuses_right(edges))

    def _put_fuses_right(self, edges: list[Edge]) -> list[Edge]:
        fuses, others = [], []
        for e in edges:
            if e.kind == "switch" and not e.open and self._is_fuse(e):
                fuses.append(Fuse(e, link_amps(codes.text(e.row.get("CAP_ELO")).upper())))
            else:
                others.append(e)
        transformers = {}
        for r in self.rows.transformers:
            phases = codes.phase(r.get("FAS_CON_P")).size
            volts = self.kv * math.sqrt(3) if phases == 3 else self.kv / math.sqrt(3)
            transformers[codes.text(r["COD_ID"])] = (codes.text(r["PAC_1"]), number(r.get("POT_NOM")) / volts)
        start = codes.text(self.rows.circuit["PAC_INI"])
        placement = place_fuses(others, fuses, transformers, start, self._cost)
        self.rename = placement.rename
        self.own_fuses = placement.on_transformer
        for far, near in placement.rename.items():
            self._share_position(near, far, None)
        for e in placement.edges:
            if e.kind != "line":
                self._share_position(e.a, e.b, e.row.get("geometry"))
        for ident in placement.changed:
            self._note(
                "FUSE_REPLACED",
                "Fuse whose link cannot carry the branch behind it: moved to a branch of the pole it can carry",
                ident,
            )
        for ident in placement.idle:
            self._note("FUSE_WITHOUT_BRANCH", "Fuse with no branch it could protect: kept as a stub", ident)
        return placement.edges

    def _is_fuse(self, e: Edge) -> bool:
        return switch_type(e.row, self.report)[0] is DeviceType.FUSE

    def at(self, point: str) -> str:
        """The node a connection point of the source became."""
        return self.rename.get(point, point)

    def _merge_parallel(self, edges: list[Edge]) -> list[Edge]:
        groups: dict[tuple[Any, ...], list[Edge]] = defaultdict(list)
        for e in edges:
            conductor = codes.text(e.row.get("TIP_CND")) if e.kind == "line" else ""
            groups[(e.kind, conductor, frozenset((e.a, e.b)), e.open)].append(e)
        out = []
        for group in groups.values():
            if len(group) > 1 and group[0].kind == "switch":
                group.sort(key=self._priority)
            main = group[0]
            main.beside = group[1:]
            out.append(main)
        return out

    def _priority(self, e: Edge) -> tuple[int, float, str]:
        device = switch_type(e.row, self.report)[0]
        return (_RANK[device], -(link_amps(codes.text(e.row.get("CAP_ELO")).upper()) or 0.0), e.id)

    def _cost(self, e: Edge) -> float:
        if e.kind == "line":
            return max(0.0, number(e.row.get("COMP")))
        if e.kind == "switch" and self._is_fuse(e):
            return FUSE_COST_M
        return 0.0

    def _share_position(self, a: str, b: str, point: list[Point] | None) -> None:
        """Both sides of a pole-mounted device are at the same pole."""
        for x, y in ((a, b), (b, a)):
            if y in self.pole_of:
                self.pole_of.setdefault(x, self.pole_of[y])
            if y in self.coords:
                self.coords.setdefault(x, self.coords[y])
        if point:
            self.coords.setdefault(a, point[0])
            self.coords.setdefault(b, point[0])

    def _node(self, node_id: str) -> None:
        if node_id not in self.nodes:
            pole = self.pole_of.get(node_id)
            self.nodes[node_id] = Node(id=node_id, lonlat=self.coords.get(node_id), structure_id=pole)

    def build(self) -> FeederNetwork:
        circuit = codes.text(self.rows.circuit["COD_ID"])
        exit_node = codes.text(self.rows.circuit["PAC_INI"])
        edges = self._edges()
        path = self.station.path(exit_node, circuit)
        head = exit_node
        if path:
            node = exit_node
            for e in path:
                node = e.other(node)
                self.coords.setdefault(node, self.station.coords.get(node) or self.coords[exit_node])
            head = node
            self.station.used |= {e.id for e in path}
        else:
            self.report.add(
                "FEEDER_WITHOUT_BUSBAR",
                IssueSeverity.WARNING,
                "No closed path from the feeder exit to a busbar: the feeder starts at its exit",
                circuit,
            )
        self._node(head)
        node = head
        for e in reversed(path):
            nxt = e.other(node)
            self._add_edge(e, node, nxt)
            node = nxt
        self._trace(edges, exit_node)
        self._add_transformers()
        self._add_shunts()
        self.network = FeederNetwork(
            feeder_code=self.rows.code,
            head_node_id=head,
            source=Source(id=f"SRC-{self.rows.code}", node_id=head, kvll=self.kv),
            nodes=list(self.nodes.values()),
            sections=self.sections,
            devices=self.devices,
            loads=self.loads,
        )
        return self.network

    def _trace(self, edges: list[Edge], start: str) -> None:
        """Add every element reachable from ``start``, upstream node first; closed elements before open ones."""
        adjacent: dict[str, list[Edge]] = defaultdict(list)
        for e in edges:
            adjacent[e.a].append(e)
            adjacent[e.b].append(e)
        done: set[str] = set()
        reached = {start}
        heap: list[tuple[float, int, str, Edge]] = []
        open_edges: deque[tuple[float, str, Edge]] = deque()
        order = 0

        def visit(node: str, cost: float) -> None:
            nonlocal order
            for e in adjacent[node]:
                if e.id not in done and e.open:
                    open_edges.append((cost, node, e))
                elif e.id not in done:
                    order += 1
                    heapq.heappush(heap, (cost + self._cost(e), order, node, e))

        visit(start, 0.0)
        behind_open = False
        while heap or open_edges:
            if heap:
                cost, _, node, e = heapq.heappop(heap)
            else:
                behind_open = True
                cost, node, e = open_edges.popleft()
            if e.id in done:
                continue
            done.add(e.id)
            nxt = e.other(node)
            if nxt == node:
                self._note("ELEMENT_SHORTED", "Element with both ends at one connection point left out", e.id)
                continue
            if nxt in reached:
                if not e.open:
                    nxt = self._own_point(nxt, e.id)
                self._add_edge(e, node, nxt)
                continue
            if behind_open and not e.open:
                self.report.add(
                    "SECTION_BEHIND_OPEN_SWITCH",
                    IssueSeverity.INFO,
                    "Section reached only through an open switch (not energised from this feeder)",
                    e.id,
                )
            self._add_edge(e, node, nxt)
            reached.add(nxt)
            visit(nxt, cost)
        for e in edges:
            if e.id not in done:
                self._note(
                    "ELEMENT_NOT_CONNECTED",
                    "Line or switch without a connection to its feeder left out",
                    f"{codes.text(self.rows.circuit['COD_ID'])}: {e.id}",
                )

    def _own_point(self, node: str, element: str) -> str:
        """A new connection point on the pole of ``node`` for an element that would close a loop."""
        self._note(
            "LOOP_SPLIT",
            "Element that would close a loop ends at its own point on the pole (a lateral beside its trunk)",
            element,
        )
        n = 2
        while f"{node}_P{n}" in self.nodes:
            n += 1
        own = f"{node}_P{n}"
        if node in self.coords:
            self.coords[own] = self.coords[node]
        if node in self.pole_of:
            self.pole_of[own] = self.pole_of[node]
        return own

    def _note(self, code: str, message: str, sample: str) -> None:
        self.report.add(code, IssueSeverity.WARNING, message, sample)

    # ------------------------------------------------------------------ elements
    def _add_edge(self, e: Edge, node: str, nxt: str) -> None:
        self._node(node)
        self._node(nxt)
        phase = codes.phase(e.row.get("FAS_CON"))
        section = Section(id=e.id, from_node=node, to_node=nxt, phase=phase)
        self.sections.append(section)
        self.feeding.setdefault(nxt, e.id)
        if e.kind == "line":
            points: list[Point] = e.row.get("geometry") or []
            section.vertices = list(points[1:-1] if node == e.a else points[1:-1][::-1])
            self.devices.append(self._conductor(e, section))
        elif e.kind == "switch":
            self._add_switches(e, section)
        else:
            self.devices.append(
                Device(
                    id=e.id,
                    type=DeviceType.REGULATOR,
                    section_id=e.id,
                    equipment_id=self.catalogue.regulator(self.kv, phase.size, self.records.get(e.id)),
                    phase=phase,
                )
            )

    def _conductor(self, e: Edge, section: Section) -> Device:
        r = e.row
        install = codes.text(r.get("TIP_INST")).upper()
        underground = "SUBT" in install
        placeholder = "FICTICIO" in codes.text(r.get("DESCR")).upper()
        points: list[Point] = r.get("geometry") or []
        length = number(r.get("COMP"))
        if length <= 0 and len(points) >= 2:
            length = polyline_length_m(points)
        attributes: dict[str, Any] = {"installation": "underground" if underground else "overhead"}
        if codes.text(r.get("ARE_LOC")):
            attributes["area"] = "urban" if codes.text(r["ARE_LOC"]) == "UB" else "rural"
        if placeholder:
            attributes["placeholder_in_source"] = True
        if e.beside:
            attributes["parallel_cables"] = 1 + len(e.beside)
            attributes["parallel_ids"] = [b.id for b in e.beside]
        return Device(
            id=e.id,
            type=DeviceType.CABLE if underground else DeviceType.OVERHEAD_LINE,
            section_id=section.id,
            equipment_id=self.catalogue.conductor(
                r.get("TIP_CND"), self.kv, underground, exit_link=placeholder
            ),
            phase=section.phase,
            length_m=round(length, 3),
            attributes=attributes,
        )

    def _add_switches(self, e: Edge, section: Section) -> None:
        """The section's main device, the isolators beside it in series, and other devices as a note on it."""
        main = self._switch(e, section)
        isolators = []
        for b in e.beside:
            device = self._switch(b, section)
            if device.type is DeviceType.SWITCH:
                isolators.append(device)
            else:
                main.attributes.setdefault("beside", []).append(
                    {"id": device.id, "type": device.type.value, "equipment_id": device.equipment_id}
                )
                self.report.add(
                    "DEVICE_BESIDE",
                    IssueSeverity.INFO,
                    "Protective device beside another one between the same points: kept as a note on it",
                    device.id,
                )
        if isolators:
            main.location = DeviceLocation.BODY
            for device in isolators[1:]:
                device.location = DeviceLocation.TO
        self.devices += [main, *isolators]

    def _switch(self, e: Edge, section: Section) -> Device:
        device, cim, label = switch_type(e.row, self.report)
        link = codes.text(e.row.get("CAP_ELO")).upper()
        holder = codes.CURRENT_A.get(codes.text(e.row.get("COR_NOM")))
        attributes: dict[str, Any] = {"cim_type": cim}
        if device is DeviceType.FUSE and link not in ("", "0"):
            attributes["fuse_link"] = link
        if number(e.row.get("TLCD")):
            attributes["remote_controlled"] = True
        return Device(
            id=e.id,
            type=device,
            section_id=section.id,
            location=DeviceLocation.FROM,
            equipment_id=self.catalogue.switchgear(device, label, self.kv, holder, link),
            phase=section.phase,
            state=SwitchState.OPEN if e.open else SwitchState.CLOSED,
            normal_feeding_node=section.from_node,
            attributes=attributes,
        )

    def _add_transformers(self) -> None:
        for r in self.rows.transformers:
            tid, a = codes.text(r["COD_ID"]), self.at(codes.text(r["PAC_1"]))
            if a not in self.nodes:
                self.report.add(
                    "TRANSFORMER_NOT_CONNECTED",
                    IssueSeverity.WARNING,
                    "Distribution transformer without a connection to its feeder left out",
                    tid,
                )
                continue
            b = codes.text(r["PAC_2"]) or f"{tid}_LV"
            self._share_position(a, b, r.get("geometry"))
            self._node(b)
            phase = codes.phase(r.get("FAS_CON_P"))
            # A transformer and its fuse often share one id: the section needs its own.
            section_id = f"{tid}_TR"
            self.sections.append(Section(id=section_id, from_node=a, to_node=b, phase=phase))
            self.feeding[b] = section_id
            attributes: dict[str, Any] = {}
            mounting = codes.TRANSFORMER_MOUNTING.get(codes.text(r.get("POSTO")))
            if mounting:
                attributes["mounting"] = mounting
            if tap := number(r.get("TAP")):
                attributes["no_load_tap_pu"] = tap
            if number(r.get("MRT")):
                attributes["earth_return"] = True
            if codes.text(r.get("POS")) not in ("", "PD"):
                attributes["owner"] = "third_party"
            self._add_own_fuse(r, self._by_section(section_id))
            self.devices.append(
                Device(
                    id=tid,
                    type=DeviceType.TRANSFORMER,
                    section_id=section_id,
                    location=DeviceLocation.TO,
                    equipment_id=self.catalogue.distribution_transformer(r, self.records.get(tid), self.kv),
                    phase=phase,
                    attributes=attributes,
                )
            )
            self.secondary[tid] = (b, section_id)
            self.phases[tid] = phase

    def _add_own_fuse(self, row: Row, section: Section) -> None:
        """The transformer's fuse at the start of its section: a switch record, else the link in its own record."""
        tid = codes.text(row["COD_ID"])
        fuses = [self._switch(f.edge, section) for f in self.own_fuses.get(tid, [])]
        if fuses:
            main = fuses[0]
            if len(fuses) > 1:
                main.attributes["beside"] = [
                    {"id": f.id, "type": "fuse", "equipment_id": f.equipment_id} for f in fuses[1:]
                ]
            self.devices.append(main)
            return
        link = codes.text(row.get("CAP_ELO")).upper()
        if link_amps(link) is None or tid in self.named_fuses:
            return  # none given, or already placed upstream of the transformer
        holder = codes.CURRENT_A.get(codes.text(row.get("CAP_CHA")))
        self.devices.append(
            Device(
                id=tid,
                type=DeviceType.FUSE,
                section_id=section.id,
                location=DeviceLocation.FROM,
                equipment_id=self.catalogue.switchgear(DeviceType.FUSE, "FUSE", self.kv, holder, link),
                phase=section.phase,
                normal_feeding_node=section.from_node,
                attributes={"cim_type": "Fuse", "fuse_link": link, "from_transformer_record": True},
            )
        )

    @cached_property
    def named_fuses(self) -> set[str]:
        """Transformers with a switch record of their own among the feeder's fuses."""
        return {
            codes.text(r["COD_ID"]).split("_DP_")[0]
            for r in self.rows.switches
            if switch_type(r, self.report)[0] is DeviceType.FUSE
        }

    def _by_section(self, section_id: str) -> Section:
        if len(self._by_id) != len(self.sections):
            self._by_id = {s.id: s for s in self.sections}
        return self._by_id[section_id]

    def _add_shunts(self) -> None:
        for r in self.rows.capacitors:
            cid, node = codes.text(r["COD_ID"]), self.at(codes.text(r["PAC_1"]))
            section = self.feeding.get(node)
            if section is None:
                continue  # on the busbar: part of the substation
            phase = codes.phase(r.get("FAS_CON"))
            kvar = codes.REACTIVE_POWER_KVAR.get(codes.text(r.get("POT_NOM")), 0.0)
            self.devices.append(
                Device(
                    id=cid,
                    type=DeviceType.SHUNT_CAPACITOR,
                    section_id=section,
                    location=self._end(section, node),
                    equipment_id=self.catalogue.capacitor(self.kv, phase.size, kvar),
                    phase=phase,
                )
            )

    def _end(self, section_id: str, node: str) -> DeviceLocation:
        return DeviceLocation.TO if self._by_section(section_id).to_node == node else DeviceLocation.FROM

    # ------------------------------------------------------------------ loads and generation
    def add_loads(self, groups: Iterable[LoadGroup], peak: Peak, curves: LoadCurves, year: int) -> None:
        """Loads at the feeder's peak: at the transformer secondaries, and at the nodes of MV customers."""
        groups = list(groups)
        spread = self._without_survey(groups)
        merged: dict[tuple[str, str, Phase], list[float]] = {}
        for g in groups:
            place = g.key.transformer or g.key.node
            phase = Phase.ABC if place in spread else g.key.phase
            total = merged.setdefault((place, g.key.consumer_class, phase), [0.0, 0.0, 0.0])
            total[0] += kw_at(g, peak, curves)
            total[1] += g.customers
            total[2] += g.energy_kwh
        devices: dict[str, Device] = {}
        count = 0
        for (place, consumer_class, phase), (kw, customers, energy) in sorted(merged.items()):
            if place not in devices:
                if place in self.secondary:
                    device_id, (_, section) = f"LD-{place}", self.secondary[place]
                    location = DeviceLocation.TO
                else:
                    count += 1
                    device_id = f"MVC-{codes.text(self.rows.circuit['COD_ID'])}-{count:03d}"
                    section, location = self.feeding[place], self._end(self.feeding[place], place)
                devices[place] = Device(
                    id=device_id,
                    type=DeviceType.SPOT_LOAD,
                    section_id=section,
                    location=location,
                    attributes={"customers": 0},
                )
            device = devices[place]
            device.attributes["customers"] += int(customers)
            self.loads.append(
                CustomerLoad(
                    device_id=device.id,
                    customer_id=f"{device.id}-{consumer_class}-{phase.value}",
                    consumer_class=consumer_class,
                    kva=round(kw / (POWER_FACTOR_PCT / 100), 3),
                    power_factor_pct=POWER_FACTOR_PCT,
                    phase=phase,
                    load_year=year,
                    customers=int(customers),
                    energy_kwh_year=round(energy, 1),
                )
            )
        self.devices += list(devices.values())

    def _without_survey(self, groups: list[LoadGroup]) -> set[str]:
        """Three-phase transformers whose customers' phases say only how many conductors a service has.

        A utility that has not surveyed the phases writes every single-phase service as A and every two-phase one as
        AB. Taken literally, the whole feeder would hang on one phase, so these loads are spread evenly.
        """
        seen: dict[str, set[Phase]] = defaultdict(set)
        for g in groups:
            if self.phases.get(g.key.transformer) is Phase.ABC:
                seen[g.key.transformer].add(g.key.phase)
        out = {
            t
            for t, phases in seen.items()
            if phases <= {Phase.A, Phase.AB, Phase.ABC} and phases != {Phase.ABC}
        }
        for t in sorted(out):
            self.report.add(
                "LOAD_PHASE_NOT_SURVEYED",
                IssueSeverity.INFO,
                "Every single-phase customer of the transformer is on phase A: their load is spread over the phases",
                t,
            )
        return out

    def add_generation(self, rows: Iterable[tuple[str, float, int]], irradiance: float) -> None:
        """PV by place (transformer or node): kW and number of installations."""
        count = 0
        for place, kw, systems in sorted(rows):
            if place in self.secondary:
                device_id, (_, section) = f"PV-{place}", self.secondary[place]
                location = DeviceLocation.TO
            else:
                count += 1
                device_id = f"PV-{codes.text(self.rows.circuit['COD_ID'])}-{count:03d}"
                section, location = self.feeding[place], self._end(self.feeding[place], place)
            self.devices.append(
                Device(
                    id=device_id,
                    type=DeviceType.PV,
                    section_id=section,
                    location=location,
                    attributes={
                        "kw": round(kw, 3),
                        "systems": systems,
                        # The load is the load at the feeder's peak: so is the sun.
                        "snapshot_irradiance": irradiance,
                    },
                )
            )

    def load_phase(self, transformer: str, phase: Phase) -> Phase:
        """A customer's phases, limited to those its transformer has."""
        available = self.phases.get(transformer, Phase.ABC)
        common = phase.conductors & available.conductors
        return Phase.from_conductors(common) if common else available


def switch_edge(row: Row, rename: dict[str, str] | None = None) -> Edge:
    names = rename or {}
    a, b = codes.text(row["PAC_1"]), codes.text(row["PAC_2"])
    return Edge(
        codes.text(row["COD_ID"]),
        "switch",
        names.get(a, a),
        names.get(b, b),
        row,
        codes.text(row.get("P_N_OPE")).upper() == "A",
    )


def switch_type(row: Row, report: ImportReport) -> tuple[DeviceType, str, str]:
    """Platform device type, CIM class and id label of a switching unit."""
    code = codes.text(row.get("TIP_UNID"))
    if code not in codes.SWITCH_UNIT:
        report.add(
            "SWITCH_TYPE_UNKNOWN",
            IssueSeverity.WARNING,
            "Switch type without a mapping: imported as a load-break switch",
            code or "(blank)",
        )
    return codes.SWITCH_UNIT.get(code, (DeviceType.SWITCH, "LoadBreakSwitch", "SWITCH"))


def join_ties(
    networks: list[FeederNetwork],
    circuits_at_pole: dict[str, set[str]],
    codes_of: dict[str, str],
    report: ImportReport,
) -> int:
    """Connect the free end of an open switch to the feeder on its other side.

    The source gives each feeder its own connection points, so an open switch between two feeders ends at a point
    nothing else uses. When another feeder has a node on the same pole, the free end takes that node's id: the two
    networks then share it, which is how studies of several feeders find a tie. Returns the ties joined.
    """
    at_pole: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for net in networks:
        lines = {s.id for s in net.sections} & {d.section_id for d in net.devices if d.type.is_conductor}
        ends = {n for s in net.sections if s.id in lines for n in (s.from_node, s.to_node)}
        for node in net.nodes:
            if node.structure_id and node.id in ends:
                at_pole[node.structure_id].append((net.feeder_code, node.id))
    joined = 0
    for net in networks:
        degree: dict[str, int] = defaultdict(int)
        for s in net.sections:
            degree[s.from_node] += 1
            degree[s.to_node] += 1
        sections = {s.id: s for s in net.sections}
        nodes = {n.id: n for n in net.nodes}
        own = next((c for c, code in codes_of.items() if code == net.feeder_code), "")
        for device in net.devices:
            if not (device.type.is_switching and device.is_open):
                continue
            section = sections[device.section_id]
            free = nodes[section.to_node]
            if degree[free.id] != 1 or free.structure_id is None:
                continue
            others = [(f, n) for f, n in at_pole[free.structure_id] if f != net.feeder_code]
            circuits = sorted(circuits_at_pole.get(free.structure_id, set()) - {own})
            if others:
                feeder, target = min(others, key=lambda o: (o[1].endswith("_S"), o))
                if target not in nodes:
                    net.nodes[net.nodes.index(free)] = other = free.model_copy(update={"id": target})
                    nodes[target] = other
                    section.to_node = target
                    device.attributes["tie_to"] = feeder
                    joined += 1
            elif circuits:
                device.attributes["tie_to"] = codes_of.get(circuits[0], circuits[0])
                report.add(
                    "TIE_OUTSIDE_IMPORT",
                    IssueSeverity.INFO,
                    "Open switch towards a feeder that was not imported",
                    device.id,
                )
    return joined
