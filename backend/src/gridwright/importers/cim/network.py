"""Build platform feeders from the CIM terminal export.

Mapping (export ``linked_equiptype`` -> platform):

* ``CIRCUIT HEAD BREAKER``                     breaker on the first section; its source-side node is the head
* ``OH_PRIMARY_CONDUCTOR`` / ``UG_PRIMARY_...``   overhead line / cable with the segment length
* ``CUTOUT``, ``BRANCH_LINE_FUSE``             fuse
* ``AUTOMATIC_RECLOSER``, ``VAC_FAULT_INTERRUPTER`` recloser
* switches, elbows, buses, junction bars, potheads, transformer locations, taps: switch (the export models
  them as bus-bus load-break switches); their export type is kept in ``attributes["cim_type"]``
* ``OH_TRANSFORMER`` / ``UG_TRANSFORMER``       transformer at the to-end of a primary -> secondary section
* ``LOAD``                                     spot load on its own section from the transformer secondary
* ``SGEN`` / ``GEN``                           DER entries on the spot load at that secondary
* ``CAPACITOR_BANK``                           shunt capacitor on a stub section, with its control settings
* ``TIE_CABLE``                                normally-open switch on a stub section, ``attributes["tie_to"]``
* ``LINE_REGULATOR``                           regulator
* end bells, fault indicators, feed points, ground banks: node labels (no electrical model)
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from gridwright.domain.enums import (
    DesignStatus,
    DeviceLocation,
    DeviceType,
    EquipmentType,
    NetworkMode,
    Phase,
    SwitchState,
)
from gridwright.domain.equipment import EquipmentLibrary
from gridwright.domain.hierarchy import Circle, Division, Feeder, Hierarchy, SubDivision, Substation
from gridwright.domain.network import (
    CustomerLoad,
    Device,
    FeederNetwork,
    Node,
    Section,
    Source,
    SourceImpedance,
)
from gridwright.importers.cim.equipment import EquipmentCatalogue
from gridwright.importers.cim.source import TerminalRow, per_phase_sum, phases
from gridwright.importers.cyme.report import ImportReport, IssueSeverity

CIRCLE, DIVISION, SUB_DIVISION = "CIMREF", "CIMREF-DIV", "CIMREF-SD"
BREAKER = "CIRCUIT HEAD BREAKER"
CONDUCTORS = {"OH_PRIMARY_CONDUCTOR": DeviceType.OVERHEAD_LINE, "UG_PRIMARY_CONDUCTOR": DeviceType.CABLE}
FUSES = frozenset({"CUTOUT", "BRANCH_LINE_FUSE"})
RECLOSERS = frozenset({"AUTOMATIC_RECLOSER", "VAC_FAULT_INTERRUPTER"})
SWITCHES = frozenset(
    {
        "OH_SWITCH",
        "UG_SWITCH",
        "ELBOW",
        "PE_GEAR_SWITCH",
        "UG_BUS",
        "JUNCTION_BAR",
        "POTHEAD",
        "OH_TRANSFORMER_LOCATION",
        "DISTRIBUTION_TAP",
    }
)
TRANSFORMERS = frozenset({"OH_TRANSFORMER", "UG_TRANSFORMER"})
GENERATORS = frozenset({"SGEN", "GEN"})
ACCESSORIES = frozenset({"ENDBELL", "FAULT_INDICATOR", "FEED_POINT", "GROUND_BANK"})
# Location containers the export gives a generic ABC phase; they take the phases of the section feeding them.
INHERIT_PHASE = frozenset({"OH_TRANSFORMER_LOCATION"})


@dataclass
class CimImportResult:
    hierarchy: Hierarchy
    networks: list[FeederNetwork]
    library: EquipmentLibrary
    report: ImportReport
    feeder_mrids: dict[str, str] = field(default_factory=dict)  # feeder code -> CIM Feeder mRID


def feeder_code(circuit_key: str, kv: float) -> str:
    """``CKT_9024_07660`` at 17.28 kV -> ``CIM9024-17.28KV-007660`` (matches NAME-001)."""
    parts = circuit_key.removeprefix("CKT_").split("_")
    head = parts[0] if parts and parts[0].isdigit() else "0"
    tail = parts[-1] if len(parts) > 1 and parts[-1].isdigit() else "0"
    return f"CIM{head}-{kv:g}KV-{int(tail):06d}"


def _phase(value: str | None, default: Phase = Phase.ABC) -> Phase:
    p = phases(value)
    return Phase(p) if p else default


def _lonlat(point: Any) -> tuple[float, float] | None:
    if isinstance(point, list | tuple) and len(point) >= 2:
        lon, lat = float(point[0]), float(point[1])
        if -180 <= lon <= 180 and -90 <= lat <= 90:
            return (lon, lat)
    return None


class _FeederBuilder:
    def __init__(self, rows: list[TerminalRow], catalogue: EquipmentCatalogue, report: ImportReport) -> None:
        self.rows = rows
        self.catalogue = catalogue
        self.report = report
        self.nodes: dict[str, Node] = {}
        self.sections: list[Section] = []
        self.devices: list[Device] = []
        self.loads: list[CustomerLoad] = []
        self._section_ids: set[str] = set()
        self._device_ids: set[tuple[DeviceType, str]] = set()
        self._loads_at: defaultdict[str, list[Device]] = defaultdict(list)
        self.head: str | None = None
        self.source: Source | None = None
        self.kv = next(
            (r.num("externalgrid_nominal_voltage") for r in rows if r.linked_type == BREAKER), None
        )

    # ------------------------------------------------------------------ primitives
    def node(self, node_id: str, label: str | None = None) -> str:
        node = self.nodes.get(node_id)
        if node is None:
            self.nodes[node_id] = Node(id=node_id, label=label)
        elif label and not node.label:
            self.nodes[node_id] = node.model_copy(update={"label": label})
        return node_id

    def place(self, node_id: str | None, point: Any) -> None:
        lonlat = _lonlat(point)
        if node_id and lonlat and node_id in self.nodes and self.nodes[node_id].lonlat is None:
            self.nodes[node_id] = self.nodes[node_id].model_copy(update={"lonlat": lonlat})

    def section(self, row: TerminalRow, upstream: str, downstream: str, phase: Phase) -> str:
        sid, n = row.equipment_id, 1
        while sid in self._section_ids:
            n += 1
            sid = f"{row.equipment_id}~{n}"
        self._section_ids.add(sid)
        self.node(upstream)
        self.node(downstream)
        vertices: list[tuple[float, float]] = []
        for f in row.geometry:
            if f.geometry_type == "LineString" and f.feature_type == "ROUTE" and len(f.coordinates) >= 2:
                self.place(upstream, f.coordinates[0])
                self.place(downstream, f.coordinates[-1])
                vertices = [p for p in (_lonlat(c) for c in f.coordinates[1:-1]) if p]
            elif f.geometry_type == "Point":
                self.place(upstream if f.feature_type == "PIN1" else downstream, f.coordinates)
        self.sections.append(
            Section(id=sid, from_node=upstream, to_node=downstream, phase=phase, vertices=vertices)
        )
        return sid

    def device(
        self,
        sid: str,
        dtype: DeviceType,
        row: TerminalRow,
        equipment_id: str | None,
        **fields: Any,
    ) -> Device:
        did, n = row.equipment_id, 1
        while (dtype, did) in self._device_ids:
            n += 1
            did = f"{row.equipment_id}~{n}"
        self._device_ids.add((dtype, did))
        attributes = {"cim_type": row.linked_type, **fields.pop("attributes", {})}
        device = Device(
            id=did, type=dtype, section_id=sid, equipment_id=equipment_id, attributes=attributes, **fields
        )
        self.devices.append(device)
        return device

    # ------------------------------------------------------------------ elements
    def breaker(self, row: TerminalRow) -> None:
        if row.downstream is None:
            self.report.add(
                "CIM_BREAKER_NO_BUS", IssueSeverity.ERROR, "Head breaker without a bus", row.circuit_key
            )
            return
        self.head = self.node(row.node_id, label="Source")
        sid = self.section(row, row.node_id, row.downstream, Phase.ABC)
        eq = self.catalogue.switchgear(row, EquipmentType.BREAKER)
        self.device(sid, DeviceType.BREAKER, row, eq, location=DeviceLocation.FROM, phase=Phase.ABC)
        kv = self.kv or 0.0
        sc = row.num("externalgrid_sc_mva")
        impedance = None
        if kv and sc:
            z = kv * kv / sc
            rx = row.num("externalgrid_rx") or 0.0
            x1 = z / math.sqrt(1 + rx * rx)
            x0 = (row.num("externalgrid_x0x") or 1.0) * x1
            impedance = SourceImpedance(
                r1=rx * x1, x1=x1, r0=(row.num("externalgrid_r0x0") or 0.0) * x0, x0=x0
            )
        vm = row.num("externalgrid_vm_pu") or 1.0
        self.source = Source(
            id=f"SRC-{row.circuit_key}",
            node_id=row.node_id,
            equipment_id=self.catalogue.source(row, kv),
            kvll=kv,
            operating_kv_ln=(round(vm * kv / math.sqrt(3), 4),) * 3 if kv else None,
            impedance=impedance,
        )

    def series(self, row: TerminalRow) -> None:
        if row.upstream is None or row.downstream is None:
            self.report.add(
                "CIM_NO_EDGE", IssueSeverity.WARNING, "Series equipment without both nodes", row.equipment_id
            )
            return
        t = row.linked_type
        if t in CONDUCTORS:
            dtype = CONDUCTORS[t]
            sid = self.section(row, row.upstream, row.downstream, _phase(row.get("line_connected_phase")))
            etype = EquipmentType.CABLE if dtype is DeviceType.CABLE else EquipmentType.OVERHEAD_LINE
            km = row.num("aclinesegmentasset_conductorlength_seg_gg_km") or 0.0
            self.device(sid, dtype, row, self.catalogue.line(row, etype), length_m=round(km * 1000, 3))
        elif t in TRANSFORMERS:
            sid = self.section(row, row.upstream, row.downstream, _phase(row.get("xfrmr_connected_phase")))
            self.device(
                sid, DeviceType.TRANSFORMER, row, self.catalogue.transformer(row), location=DeviceLocation.TO
            )
        elif t == "LINE_REGULATOR":
            sid = self.section(row, row.upstream, row.downstream, Phase.ABC)
            self.device(sid, DeviceType.REGULATOR, row, self.catalogue.regulator(row, self.kv or 0.0))
        else:
            self._switching(row)

    def _switching(self, row: TerminalRow) -> None:
        t = row.linked_type
        assert row.upstream is not None
        assert row.downstream is not None
        phase = _phase(row.get("switch_connected_phase"))
        sid = self.section(row, row.upstream, row.downstream, phase)
        state = (
            SwitchState.OPEN
            if (row.get("switch_status_value") or "").upper() == "FALSE"
            else SwitchState.CLOSED
        )
        if t in FUSES:
            dtype, etype = DeviceType.FUSE, EquipmentType.FUSE
        elif t in RECLOSERS:
            dtype, etype = DeviceType.RECLOSER, EquipmentType.RECLOSER
        else:
            dtype, etype = DeviceType.SWITCH, EquipmentType.SWITCH
            if t not in SWITCHES and t != "TIE_CABLE":
                self.report.add(
                    "CIM_UNKNOWN_TYPE", IssueSeverity.WARNING, "Unknown type modelled as switch", t
                )
        attributes: dict[str, Any] = {}
        if t == "TIE_CABLE":
            own, _, rest = row.equipment_id.partition("$")
            attributes["tie_to"] = rest.split("_", 1)[0] if rest else None
            attributes["tie_from"] = own
        self.device(
            sid,
            dtype,
            row,
            self.catalogue.switchgear(row, etype),
            location=DeviceLocation.FROM,
            phase=phase,
            state=state,
            attributes=attributes,
        )

    def capacitor(self, row: TerminalRow) -> None:
        if row.upstream is None:
            return
        far = row.downstream or f"-777777{row.upstream}"
        sid = self.section(row, row.upstream, far, _phase(row.get("shunt_connected_phase")))
        attributes = {
            "control_mode": (row.get("shunt_control_mode") or "").lower() or None,
            "v_on_pu": row.num("shunt_v_thr_on"),
            "v_off_pu": row.num("shunt_v_thr_off"),
        }
        self.device(
            sid,
            DeviceType.SHUNT_CAPACITOR,
            row,
            self.catalogue.capacitor(row),
            location=DeviceLocation.TO,
            state=SwitchState.CLOSED,
            attributes={k: v for k, v in attributes.items() if v is not None},
        )

    def load(self, row: TerminalRow) -> None:
        if row.upstream is None:
            self.report.add(
                "CIM_LOAD_NO_NODE", IssueSeverity.WARNING, "Load without a node", row.equipment_id
            )
            return
        phase = _phase(row.get("load_connected_phase"))
        load_node = self.node(f"LD-{row.equipment_id}", label="Load")
        self.place(load_node, next((f.coordinates for f in row.geometry if f.geometry_type == "Point"), None))
        sid = self.section(row, row.upstream, load_node, phase)
        device = self.device(sid, DeviceType.SPOT_LOAD, row, None, location=DeviceLocation.TO, phase=phase)
        self._loads_at[row.upstream].append(device)
        p_kw = per_phase_sum(row.get("load_p_mw")) * 1000
        q_kvar = per_phase_sum(row.get("load_q_mvar")) * 1000
        kva = math.hypot(p_kw, q_kvar)
        if kva == 0:
            self.report.add("CIM_LOAD_ZERO", IssueSeverity.INFO, "Load with zero P and Q", row.equipment_id)
        self.loads.append(
            CustomerLoad(
                device_id=device.id,
                customer_id=f"{device.id}-C1",
                consumer_class=(row.get("load_type") or row.get("customer_type") or "MIX").upper(),
                kva=round(kva, 3),
                power_factor_pct=round(abs(p_kw) / kva * 100, 2) if kva else 90.0,
                phase=phase,
            )
        )

    def generator(self, row: TerminalRow) -> None:
        if row.upstream is None:
            return
        prefix = "sgen" if row.linked_type == "SGEN" else "gen"
        entry = {
            "id": row.equipment_id,
            "type": (row.get(f"{prefix}_type") or "OTHER").lower(),
            "kva": round((row.num(f"{prefix}_sn_mva") or 0.0) * 1000, 3),
            "phase": phases(row.get(f"{prefix}_connected_phase")),
        }
        hosts = self._loads_at.get(row.upstream)
        if not hosts:  # DER without a load: an export-only spot load carries it
            phase = _phase(row.get(f"{prefix}_connected_phase"))
            der_node = self.node(f"DER-{row.equipment_id}", label="DER")
            sid = self.section(row, row.upstream, der_node, phase)
            hosts = [
                self.device(sid, DeviceType.SPOT_LOAD, row, None, location=DeviceLocation.TO, phase=phase)
            ]
            self._loads_at[row.upstream] = hosts
        hosts[0].attributes.setdefault("der", []).append(entry)

    def inherit_phases(self) -> None:
        incoming = {s.to_node: s for s in self.sections}
        containers = {d.section_id for d in self.devices if d.attributes.get("cim_type") in INHERIT_PHASE}
        changed: dict[str, Phase] = {}
        for i, s in enumerate(self.sections):
            parent = incoming.get(s.from_node)
            if s.id in containers and parent is not None and not s.phase.issubset(parent.phase):
                phase = Phase.from_conductors(s.phase.conductors & parent.phase.conductors)
                changed[s.id] = parent.phase if phase is Phase.NONE else phase
                self.sections[i] = s.model_copy(update={"phase": changed[s.id]})
                self.report.add(
                    "CIM_PHASE_INHERITED",
                    IssueSeverity.INFO,
                    "Transformer location with a generic ABC phase takes the phases of its feeding section",
                    s.id,
                )
        if changed:
            self.devices = [
                d.model_copy(update={"phase": changed[d.section_id]}) if d.section_id in changed else d
                for d in self.devices
            ]

    # ------------------------------------------------------------------ run
    def build(self, code: str) -> FeederNetwork:
        by_role: defaultdict[str, list[TerminalRow]] = defaultdict(list)
        for row in self.rows:
            t = row.linked_type
            role = (
                "breaker"
                if t == BREAKER
                else "load"
                if t == "LOAD"
                else "generator"
                if t in GENERATORS
                else "capacitor"
                if t == "CAPACITOR_BANK"
                else "accessory"
                if t in ACCESSORIES
                else "series"
            )
            by_role[role].append(row)
        for row in by_role["breaker"]:
            self.breaker(row)
        for row in by_role["series"]:
            self.series(row)
        self.inherit_phases()
        for row in by_role["capacitor"]:
            self.capacitor(row)
        for row in by_role["load"]:
            self.load(row)
        for row in by_role["generator"]:
            self.generator(row)
        for row in by_role["accessory"]:
            if row.node_id in self.nodes:
                self.node(row.node_id, label=row.linked_type.replace("_", " ").title())
        return FeederNetwork(
            feeder_code=code,
            head_node_id=self.head or "",
            source=self.source,
            nodes=list(self.nodes.values()),
            sections=self.sections,
            devices=self.devices,
            loads=self.loads,
        )


def _circuit_name(rows: Iterable[TerminalRow]) -> str | None:
    """The circuit's own name: the FROM part of its tie cables (``ALBACORE$BLUEGILL_...``)."""
    names = Counter(r.equipment_id.split("$", 1)[0] for r in rows if r.linked_type == "TIE_CABLE")
    return names.most_common(1)[0][0].upper() if names else None


def _hierarchy(feeders: list[Feeder], networks: list[FeederNetwork]) -> Hierarchy:
    centroid: dict[float, list[tuple[float, float]]] = defaultdict(list)
    by_code = {n.feeder_code: n for n in networks}
    for f in feeders:
        centroid[f.voltage_kv] += [n.lonlat for n in by_code[f.code].nodes if n.lonlat]
    substations = []
    for kv in sorted({f.voltage_kv for f in feeders}, reverse=True):
        points = centroid[kv]
        location = (
            (sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points))
            if points
            else None
        )
        substations.append(
            Substation(
                code=f"CIMREF-{kv:g}KV",
                name=f"CIM REFERENCE {kv:g} KV",
                sub_division_code=SUB_DIVISION,
                voltage_secondary_kv=kv,
                location=location,
            )
        )
    return Hierarchy(
        circles=[Circle(code=CIRCLE, name="CIM reference networks")],
        divisions=[Division(code=DIVISION, name="CIM reference division", circle_code=CIRCLE)],
        sub_divisions=[
            SubDivision(code=SUB_DIVISION, name="CIM reference sub-division", division_code=DIVISION)
        ],
        substations=substations,
        feeders=feeders,
    )


def build_networks(rows: Iterable[TerminalRow], source_name: str = "CIM export") -> CimImportResult:
    report = ImportReport(source=source_name)
    catalogue = EquipmentCatalogue()
    grouped: defaultdict[str, list[TerminalRow]] = defaultdict(list)
    for row in rows:
        grouped[row.feeder_mrid].append(row)
        report.counts[f"rows.{row.linked_type}"] = report.counts.get(f"rows.{row.linked_type}", 0) + 1
    feeders: list[Feeder] = []
    networks: list[FeederNetwork] = []
    mrids: dict[str, str] = {}
    for mrid, feeder_rows in sorted(grouped.items(), key=lambda kv: kv[1][0].circuit_key):
        builder = _FeederBuilder(feeder_rows, catalogue, report)
        circuit = feeder_rows[0].circuit_key
        if builder.kv is None:
            report.add("CIM_NO_SOURCE", IssueSeverity.ERROR, "Circuit without a head breaker", circuit)
            continue
        code = feeder_code(circuit, builder.kv)
        net = builder.build(code)
        located = sum(1 for n in net.nodes if n.lonlat)
        mode = NetworkMode.GEO if located == len(net.nodes) else NetworkMode.SCHEMATIC
        networks.append(net)
        mrids[code] = mrid
        feeders.append(
            Feeder(
                code=code,
                name=_circuit_name(feeder_rows) or circuit,
                aliases=(circuit, mrid),
                substation_code=f"CIMREF-{builder.kv:g}KV",
                voltage_kv=builder.kv,
                mode=mode,
                status=DesignStatus.IMPORTED,
            )
        )
    report.counts.update(
        {
            "feeders": len(networks),
            "nodes": sum(len(n.nodes) for n in networks),
            "sections": sum(len(n.sections) for n in networks),
            "devices": sum(len(n.devices) for n in networks),
            "loads": sum(len(n.loads) for n in networks),
            "equipment": len(catalogue.library),
        }
    )
    return CimImportResult(_hierarchy(feeders, networks), networks, catalogue.library, report, mrids)
