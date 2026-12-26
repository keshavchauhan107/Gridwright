"""Map the platform's network model onto IEC CIM (IEC 61970-301 / IEC 61968-11).

``feeder_to_cim`` produces the CIM view of one feeder: ConnectivityNodes, ConductingEquipment with their
Terminals, AssetInfo datasheets from the equipment library, BaseVoltage, the EnergySource at the head,
EnergyConsumers with UsagePoints, Location (WGS84) and DiagramObjects (schematic positions). PositionPoints
and DiagramObjectPoints are embedded in their Location / DiagramObject to keep the view compact.

A CYME-style *section* carries several devices (a fuse at its from-end, a cable in its body, a transformer
at its to-end). In CIM every device is its own ConductingEquipment, so the section becomes a chain of series
equipment joined by internal ConnectivityNodes, with shunt equipment (loads, capacitors) on the node at
their location.
"""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from typing import Any

from pydantic import BaseModel, Field

from gridwright.domain.enums import DeviceLocation, DeviceType, EquipmentType, SwitchState
from gridwright.domain.equipment import Equipment, EquipmentLibrary
from gridwright.domain.hierarchy import Feeder
from gridwright.domain.network import Device, FeederNetwork
from gridwright.sld.document import DiagramFile

MRID_NAMESPACE = uuid.UUID("6f1c8a52-0d4e-4c55-9a51-2a8f0f3c9b11")
WGS84_URN = "urn:ogc:def:crs:EPSG::4326"

# Platform element -> CIM class.
DEVICE_CLASS: dict[DeviceType, str] = {
    DeviceType.CABLE: "ACLineSegment",
    DeviceType.OVERHEAD_LINE: "ACLineSegment",
    DeviceType.TRANSFORMER: "PowerTransformer",
    DeviceType.BREAKER: "Breaker",
    DeviceType.SWITCH: "LoadBreakSwitch",
    DeviceType.FUSE: "Fuse",
    DeviceType.RECLOSER: "Recloser",
    DeviceType.SECTIONALIZER: "Sectionaliser",
    DeviceType.SHUNT_CAPACITOR: "LinearShuntCompensator",
    DeviceType.REGULATOR: "PowerTransformer",  # with a RatioTapChanger
    DeviceType.SPOT_LOAD: "EnergyConsumer",
    DeviceType.PV: "PowerElectronicsConnection",  # with a PhotoVoltaicUnit
    DeviceType.BESS: "PowerElectronicsConnection",  # with a BatteryUnit
    DeviceType.GENERATOR: "SynchronousMachine",
}
SHUNT_TYPES = frozenset(
    {DeviceType.SPOT_LOAD, DeviceType.SHUNT_CAPACITOR, DeviceType.PV, DeviceType.BESS, DeviceType.GENERATOR}
)
# Inverter-connected DER: the unit class behind the PowerElectronicsConnection.
DER_UNIT_CLASS: dict[DeviceType, str] = {
    DeviceType.PV: "PhotoVoltaicUnit",
    DeviceType.BESS: "BatteryUnit",
}
# More specific CIM classes a device may declare in ``attributes.cim_type`` (e.g. from a hand-drawn SLD).
REFINED_CLASS: dict[tuple[DeviceType, str], str] = {(DeviceType.SWITCH, "Disconnector"): "Disconnector"}

ASSET_INFO_CLASS: dict[EquipmentType, str] = {
    EquipmentType.CABLE: "CableInfo",
    EquipmentType.OVERHEAD_LINE: "OverheadWireInfo",
    EquipmentType.TRANSFORMER: "TransformerTankInfo",
    EquipmentType.REGULATOR: "TransformerTankInfo",
    EquipmentType.BREAKER: "SwitchInfo",
    EquipmentType.SWITCH: "SwitchInfo",
    EquipmentType.FUSE: "SwitchInfo",
    EquipmentType.RECLOSER: "SwitchInfo",
    EquipmentType.SECTIONALIZER: "SwitchInfo",
}

HIERARCHY_CLASS: dict[str, str] = {
    "region": "GeographicalRegion",
    "sub_region": "SubGeographicalRegion",
    "substation": "Substation",
    "feeder": "Feeder",
}

# How each platform concept is expressed in CIM (feeds the knowledge base).
CONCEPTS: tuple[tuple[str, str, str], ...] = (
    ("region", "GeographicalRegion", "Top level of the utility hierarchy: the utility's service territory."),
    ("sub_region", "SubGeographicalRegion", "Part of a region; groups substations, e.g. a reliability area."),
    ("substation", "Substation", "Grid substation with a medium-voltage VoltageLevel feeding the feeders."),
    ("feeder", "Feeder", "EquipmentContainer energised from one substation breaker (NormalHeadTerminal)."),
    ("node", "ConnectivityNode", "Network node joining the Terminals of equipment."),
    ("section", "Terminal", "A section's from/to ends are Terminals of its series equipment on two nodes."),
    ("cable", "ACLineSegment", "Underground cable segment; datasheet is a CableInfo."),
    ("overhead_line", "ACLineSegment", "Overhead line segment; datasheet is an OverheadWireInfo."),
    ("transformer", "PowerTransformer", "Distribution transformer with two PowerTransformerEnds."),
    ("breaker", "Breaker", "Feeder breaker at the substation; makes and breaks fault current."),
    ("switch", "LoadBreakSwitch", "RMU or pole switch; normally-open switches are tie points."),
    ("fuse", "Fuse", "Transformer or spur protection."),
    ("recloser", "Recloser", "Auto-reclosing protected switch."),
    ("sectionalizer", "Sectionaliser", "Counts recloser operations and isolates a section."),
    ("shunt_capacitor", "LinearShuntCompensator", "Capacitor bank for voltage support."),
    ("regulator", "RatioTapChanger", "Voltage regulator: a PowerTransformer with a RatioTapChanger."),
    ("spot_load", "EnergyConsumer", "Aggregated load of a transformer; customers are UsagePoints."),
    (
        "pv",
        "PowerElectronicsConnection",
        "PV system: an inverter (PowerElectronicsConnection) with a PhotoVoltaicUnit.",
    ),
    (
        "bess",
        "PowerElectronicsConnection",
        "Battery storage: an inverter (PowerElectronicsConnection) with a BatteryUnit.",
    ),
    ("generator", "SynchronousMachine", "Synchronous generator (diesel set, small hydro) at a node."),
    (
        "power transformer",
        "PowerTransformer",
        "Substation transformer between the HV and the feeder voltage.",
    ),
    ("busbar", "BusbarSection", "Bus inside a substation, in the VoltageLevel of its voltage."),
    ("bay", "Bay", "Substation bay: the switchgear of one line, feeder or transformer."),
    ("HV line", "Line", "High-voltage circuit between substations; its spans are ACLineSegments."),
    ("LV span", "ACLineSegment", "Low-voltage span behind a distribution transformer."),
    ("pole", "Pole", "Support of overhead conductors, with height, material and ground elevation."),
    ("tower", "Tower", "Lattice or tubular support of high-voltage conductors."),
    ("underground structure", "UndergroundStructure", "Manhole, vault or cable box."),
    ("source", "EnergySource", "Upstream grid equivalent at the feeder head."),
    ("equipment", "AssetInfo", "Equipment library entries are AssetInfo datasheets."),
    ("phase", "PhaseCode", "Section and device phases are PhaseCode values on Terminals."),
    ("voltage", "BaseVoltage", "The feeder's nominal voltage is a BaseVoltage."),
    ("open point", "Switch", "A device in the open state is a Switch with normalOpen = true."),
    ("map coordinates", "Location", "WGS84 longitude/latitude as PositionPoints of a Location."),
    ("schematic position", "DiagramObject", "Single-line diagram positions are DiagramObjectPoints."),
)


def mrid(*parts: str) -> str:
    """Deterministic CIM mRID (UUID v5) for a platform element."""
    return str(uuid.uuid5(MRID_NAMESPACE, "/".join(parts)))


class CimObject(BaseModel):
    mrid: str
    cls: str = Field(description="CIM class name")
    name: str | None = None
    source: str | None = Field(default=None, description="Platform element, e.g. device:fuse:FU-3")
    attributes: dict[str, Any] = Field(default_factory=dict)
    refs: dict[str, str | list[str]] = Field(default_factory=dict, description="Association role -> mRID(s)")


class CimModel(BaseModel):
    feeder_code: str
    objects: list[CimObject] = Field(default_factory=list)

    def of_class(self, *classes: str) -> list[CimObject]:
        wanted = set(classes)
        return [o for o in self.objects if o.cls in wanted]

    def by_mrid(self) -> dict[str, CimObject]:
        return {o.mrid: o for o in self.objects}

    def terminals_of(self) -> dict[str, list[CimObject]]:
        """ConductingEquipment mRID -> its Terminals, ordered by sequenceNumber."""
        out: dict[str, list[CimObject]] = defaultdict(list)
        for t in self.of_class("Terminal"):
            out[str(t.refs["ConductingEquipment"])].append(t)
        for terminals in out.values():
            terminals.sort(key=lambda t: t.attributes.get("sequenceNumber", 0))
        return out

    def counts(self) -> dict[str, int]:
        return dict(sorted(Counter(o.cls for o in self.objects).items()))


def asset_attributes(e: Equipment) -> dict[str, Any]:
    attrs: dict[str, Any] = {"ratedCurrent": e.rated_current_a}
    if e.rated_kv:
        attrs["ratedVoltage"] = e.rated_kv
    if "size_mm2" in e.params:
        attrs["sizeDescription"] = f"{e.params['size_mm2']} sq mm"
    if "interrupting_ka" in e.params and isinstance(e.params["interrupting_ka"], int | float):
        attrs["breakingCapacity"] = float(e.params["interrupting_ka"]) * 1000
    if e.phases:
        attrs["isSinglePhase"] = e.phases == 1
    return {k: v for k, v in attrs.items() if v is not None}


def series_impedance(e: Equipment | None, length_m: float | None) -> dict[str, float]:
    """Sequence resistance and reactance of a whole line segment in ohm, when its datasheet gives them."""
    if e is None or not length_m:
        return {}
    names = {"r": "r1_ohm_per_km", "x": "x1_ohm_per_km", "r0": "r0_ohm_per_km", "x0": "x0_ohm_per_km"}
    values = {k: e.params.get(v) for k, v in names.items()}
    return {k: round(v * length_m / 1000, 6) for k, v in values.items() if isinstance(v, int | float)}


class _Builder:
    def __init__(self, net: FeederNetwork, library: EquipmentLibrary, feeder: Feeder | None) -> None:
        self.net = net
        self.library = library
        self.feeder = feeder
        self.code = net.feeder_code
        self.objects: list[CimObject] = []
        self.assets: dict[tuple[EquipmentType, str], str] = {}
        self.node_mrids: dict[str, str] = {}
        self.feeder_mrid = mrid("feeder", self.code)
        self.kv = feeder.voltage_kv if feeder else (net.source.kvll if net.source else 11.0)
        self.base_voltage = mrid("BaseVoltage", f"{self.kv:g}")
        self.coords = {n.id: n.lonlat for n in net.nodes}
        self.diagram = mrid("diagram", self.code)
        self.diagram_points: dict[str, tuple[float, float]] = {}
        self.internal_nodes: set[str] = set()
        self.loads: dict[str, list[Any]] = defaultdict(list)
        for ld in net.loads:
            self.loads[ld.device_id].append(ld)

    def add(self, obj: CimObject) -> CimObject:
        self.objects.append(obj)
        return obj

    def node(self, node_id: str) -> str:
        return self.node_mrids.setdefault(node_id, mrid(self.code, "node", node_id))

    def asset_info(self, device: Device) -> str | None:
        etype = EquipmentType.for_device(device.type)
        if etype is None or not device.equipment_id:
            return None
        key = (etype, device.equipment_id)
        if key in self.assets:
            return self.assets[key]
        e = self.library.get(*key)
        if e is None or etype not in ASSET_INFO_CLASS:
            return None
        info = mrid("AssetInfo", etype.value, e.id)
        self.assets[key] = info
        cls = ASSET_INFO_CLASS[etype]
        if cls == "TransformerTankInfo":
            ends = []
            for number, kv in ((1, e.params.get("primary_kv")), (2, e.params.get("secondary_kv"))):
                end = self.add(
                    CimObject(
                        mrid=mrid("AssetInfo", etype.value, e.id, f"end{number}"),
                        cls="TransformerEndInfo",
                        name=f"{e.id} end {number}",
                        attributes={"endNumber": number, "ratedS": e.rated_kva, "ratedU": kv},
                    )
                )
                ends.append(end.mrid)
            self.add(
                CimObject(
                    mrid=info,
                    cls=cls,
                    name=e.id,
                    source=f"equipment:{etype.value}:{e.id}",
                    refs={"TransformerEndInfos": ends},
                )
            )
        else:
            self.add(
                CimObject(
                    mrid=info,
                    cls=cls,
                    name=e.id,
                    source=f"equipment:{etype.value}:{e.id}",
                    attributes=asset_attributes(e),
                )
            )
        return info

    def terminal(self, equipment: str, seq: int, node_id: str, phases: str) -> str:
        t = self.add(
            CimObject(
                mrid=f"{equipment}-T{seq}",
                cls="Terminal",
                attributes={"sequenceNumber": seq, "phases": phases, "connected": True},
                refs={"ConductingEquipment": equipment, "ConnectivityNode": self.node(node_id)},
            )
        )
        return t.mrid

    def location(self, equipment: str, points: list[tuple[float, float]]) -> str | None:
        if not points:
            return None
        loc = self.add(
            CimObject(
                mrid=f"{equipment}-L",
                cls="Location",
                attributes={"positionPoints": [list(p) for p in points]},
                refs={"CoordinateSystem": mrid("crs", WGS84_URN)},
            )
        )
        return loc.mrid

    def equipment(self, d: Device, a: str, b: str | None, phases: str, vertices: list[Any]) -> None:
        cls = REFINED_CLASS.get((d.type, str(d.attributes.get("cim_type"))), DEVICE_CLASS[d.type])
        eq = mrid(self.code, "device", d.uid)
        attrs: dict[str, Any] = {"normallyInService": True}
        refs: dict[str, str | list[str]] = {
            "EquipmentContainer": self.feeder_mrid,
            "BaseVoltage": self.base_voltage,
        }
        e = (
            self.library.get(et, d.equipment_id)
            if (et := EquipmentType.for_device(d.type)) and d.equipment_id
            else None
        )
        if (info := self.asset_info(d)) is not None:
            refs["AssetDatasheet"] = info
        if cls == "ACLineSegment":
            attrs["length"] = d.length_m
            attrs |= series_impedance(e, d.length_m)
        elif d.type.is_switching:
            attrs["normalOpen"] = d.state is SwitchState.OPEN
            attrs["open"] = d.state is SwitchState.OPEN
            if e and e.rated_current_a:
                attrs["ratedCurrent"] = e.rated_current_a
        elif cls == "LinearShuntCompensator" and e:
            attrs["nomU"] = e.rated_kv
        terminals = [self.terminal(eq, 1, a, phases)]
        if b is not None:
            terminals.append(self.terminal(eq, 2, b, phases))
        if cls == "PowerTransformer":
            ends = []
            for number, kv in (
                (1, e.params.get("primary_kv") if e else None),
                (2, e.params.get("secondary_kv") if e else None),
            ):
                end = self.add(
                    CimObject(
                        mrid=f"{eq}-E{number}",
                        cls="PowerTransformerEnd",
                        attributes={"endNumber": number, "ratedU": kv, "ratedS": e.rated_kva if e else None},
                        refs={"PowerTransformer": eq, "Terminal": terminals[min(number, len(terminals)) - 1]},
                    )
                )
                ends.append(end.mrid)
            refs["PowerTransformerEnd"] = ends
            if d.type is DeviceType.REGULATOR:
                self.add(CimObject(mrid=f"{eq}-TC", cls="RatioTapChanger", refs={"TransformerEnd": ends[0]}))
        if d.type.is_der:
            kw, kva = d.attributes.get("kw"), d.attributes.get("kva")
            if isinstance(kw, int | float) and not isinstance(kw, bool):
                attrs["p"] = kw
            if isinstance(kva, int | float) and not isinstance(kva, bool):
                attrs["ratedS"] = kva
            if (unit_cls := DER_UNIT_CLASS.get(d.type)) is not None:
                unit = (
                    {"ratedE": d.attributes["kwh"]}
                    if isinstance(d.attributes.get("kwh"), int | float)
                    else {}
                )
                self.add(
                    CimObject(
                        mrid=f"{eq}-U",
                        cls=unit_cls,
                        attributes=unit,
                        refs={"PowerElectronicsConnection": eq},
                    )
                )
        if cls == "EnergyConsumer":
            loads = self.loads.get(d.id, [])
            p = sum(ld.kva * ld.power_factor_pct / 100 for ld in loads)
            attrs.update(
                {
                    "p": round(p, 3),
                    "customerCount": sum(1 if ld.customers is None else ld.customers for ld in loads),
                }
            )
            for ld in loads:
                self.add(
                    CimObject(
                        mrid=mrid(self.code, "usage", d.id, ld.customer_id),
                        cls="UsagePoint",
                        name=ld.customer_id,
                        attributes={"ratedPower": ld.kva, "phaseCode": ld.phase.value},
                        refs={"Equipments": [eq]},
                    )
                )
        points = [self.coords[n] for n in ([a, b] if b else [a]) if self.coords.get(n)]
        if b is not None and len(points) == 2 and vertices:
            points = [points[0], *[tuple(v) for v in vertices], points[1]]
        if (loc := self.location(eq, points)) is not None:  # type: ignore[arg-type]
            refs["Location"] = loc
        self.add(
            CimObject(
                mrid=eq, cls=cls, name=d.label or d.id, source=f"device:{d.uid}", attributes=attrs, refs=refs
            )
        )

    def build(self) -> CimModel:
        net, code = self.net, self.code
        self.add(
            CimObject(
                mrid=self.base_voltage,
                cls="BaseVoltage",
                name=f"{self.kv:g} kV",
                attributes={"nominalVoltage": self.kv},
            )
        )
        self.add(
            CimObject(mrid=mrid("crs", WGS84_URN), cls="CoordinateSystem", attributes={"crsUrn": WGS84_URN})
        )
        devices: dict[str, list[Device]] = defaultdict(list)
        for d in net.devices:
            devices[d.section_id].append(d)
        order = {DeviceLocation.FROM: 0, DeviceLocation.BODY: 1, DeviceLocation.TO: 2}
        for s in net.sections:
            on_section = devices.get(s.id, [])
            series = sorted(
                (d for d in on_section if d.type not in SHUNT_TYPES),
                key=lambda d: (order[d.location], not d.type.is_conductor),
            )
            inner = [f"{s.id}~{i}" for i in range(1, len(series))]
            self.internal_nodes.update(inner)
            chain = [s.from_node, *inner, s.to_node]
            for i, d in enumerate(series):
                self.equipment(
                    d,
                    chain[i],
                    chain[i + 1],
                    (d.phase or s.phase).value,
                    s.vertices if d.type.is_conductor else [],
                )
            for d in on_section:
                if d.type in SHUNT_TYPES:
                    at = s.from_node if d.location is DeviceLocation.FROM else s.to_node
                    self.equipment(d, at, None, (d.phase or s.phase).value, [])
        head_terminal = None
        if net.source is not None:
            src = mrid(code, "source", net.source.id)
            head_terminal = self.terminal(src, 1, net.source.node_id, "ABC")
            self.add(
                CimObject(
                    mrid=src,
                    cls="EnergySource",
                    name=net.source.id,
                    source=f"source:{net.source.id}",
                    attributes={"nominalVoltage": net.source.kvll},
                    refs={"EquipmentContainer": self.feeder_mrid, "BaseVoltage": self.base_voltage},
                )
            )
            # The feeder starts at the breaker on the head node, when there is one.
            classes = {o.mrid: o.cls for o in self.objects}
            head = self.node(net.head_node_id)
            head_terminal = next(
                (
                    t.mrid
                    for t in self.objects
                    if t.cls == "Terminal"
                    and t.refs.get("ConnectivityNode") == head
                    and classes.get(str(t.refs["ConductingEquipment"])) == "Breaker"
                ),
                head_terminal,
            )
        for node_id, node_mrid in list(self.node_mrids.items()):
            internal = node_id in self.internal_nodes
            self.add(
                CimObject(
                    mrid=node_mrid,
                    cls="ConnectivityNode",
                    name=None if internal else node_id,
                    source=None if internal else f"node:{node_id}",
                    refs={"ConnectivityNodeContainer": self.feeder_mrid},
                )
            )
        for n in net.nodes:
            if n.id not in self.node_mrids:  # isolated node: no equipment connects to it
                self.add(
                    CimObject(
                        mrid=self.node(n.id),
                        cls="ConnectivityNode",
                        name=n.id,
                        source=f"node:{n.id}",
                        refs={"ConnectivityNodeContainer": self.feeder_mrid},
                    )
                )
            if n.id in self.diagram_points:
                self.add(
                    CimObject(
                        mrid=f"{self.node(n.id)}-D",
                        cls="DiagramObject",
                        attributes={"points": [list(self.diagram_points[n.id])]},
                        refs={"Diagram": self.diagram, "IdentifiedObject": self.node(n.id)},
                    )
                )
        if any(o.cls == "DiagramObject" for o in self.objects):
            self.add(CimObject(mrid=self.diagram, cls="Diagram", name=f"{code} single-line diagram"))
        feeder_refs: dict[str, str | list[str]] = {}
        if self.feeder is not None:
            feeder_refs["NormalEnergizingSubstation"] = mrid("substation", self.feeder.substation_code)
        if head_terminal is not None:
            feeder_refs["NormalHeadTerminal"] = head_terminal
        self.add(
            CimObject(
                mrid=self.feeder_mrid,
                cls="Feeder",
                name=self.feeder.name if self.feeder else code,
                source=f"feeder:{code}",
                refs=feeder_refs,
            )
        )
        return CimModel(feeder_code=code, objects=self.objects)


def feeder_to_cim(
    net: FeederNetwork,
    library: EquipmentLibrary,
    feeder: Feeder | None = None,
    diagram: DiagramFile | None = None,
) -> CimModel:
    """CIM model of a feeder; with ``diagram``, its single-line positions become DiagramObjectPoints."""
    builder = _Builder(net, library, feeder)
    if diagram is not None:
        builder.diagram_points = diagram.node_anchors()
    return builder.build()
