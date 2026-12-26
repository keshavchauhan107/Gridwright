"""The part of the IEC Common Information Model (CIM) that describes a distribution network.

CIM is a UML ontology standardised as IEC 61970 (transmission/EMS: Core, Topology, Wires, DiagramLayout in
IEC 61970-301) and IEC 61968 (distribution: Common, Assets, AssetInfo, Metering in IEC 61968-11 and -9).
The platform's own model maps onto these classes (``gridwright.cim.mapping``); the classes, their
inheritance and their associations seed the knowledge graph, and the CIM conformance rules
(``gridwright.rules.cim``) check the constraints the standard implies. The training data only holds sample
networks, so CIM is the reference for *what a valid network is*, while the samples tell *what is typical*.

Only the classes, attributes and associations the platform uses are listed; names follow CIM 17
(CGMES 3 / IEC 61970-301:2020) spelling. Abstract intermediate classes that add nothing the platform uses
(ACDCTerminal, Connector, EnergyConnection, RegulatingCondEq, RotatingMachine, ShuntCompensator, TapChanger,
PerLengthImpedance) are folded into their subclasses, so ``parent`` skips them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cache

IEC_61970_301 = "IEC 61970-301"
IEC_61968_11 = "IEC 61968-11"
IEC_61968_9 = "IEC 61968-9"


@dataclass(frozen=True)
class Association:
    role: str  # role name at the far end, e.g. ``Terminals``
    target: str  # class name
    multiplicity: str  # ``0..1``, ``1``, ``0..*``, ``1..*``


@dataclass(frozen=True)
class CimClass:
    name: str
    package: str
    standard: str
    description: str
    parent: str | None = None
    attributes: dict[str, str] = field(default_factory=dict)  # name -> meaning (unit)
    associations: tuple[Association, ...] = ()
    enumeration: tuple[str, ...] = ()  # literals when the class is an enumeration

    @property
    def uri(self) -> str:
        return f"cim:{self.name}"


def _a(role: str, target: str, multiplicity: str) -> Association:
    return Association(role, target, multiplicity)


_CLASSES: tuple[CimClass, ...] = (
    # ------------------------------------------------------------------ Core
    CimClass(
        "IdentifiedObject",
        "Core",
        IEC_61970_301,
        "Root class of everything that needs identification and naming. mRID is the globally unique "
        "master resource identifier.",
        attributes={
            "mRID": "Master resource identifier, globally unique (UUID)",
            "name": "Human-readable name",
            "aliasName": "Alternative name",
            "description": "Free text",
        },
    ),
    CimClass(
        "PowerSystemResource",
        "Core",
        IEC_61970_301,
        "A power system resource is an item of equipment or a container of equipment that is modelled as "
        "a distinct object, e.g. a feeder, a substation, a switch.",
        parent="IdentifiedObject",
        associations=(
            _a("Location", "Location", "0..1"),
            _a("AssetDatasheet", "AssetInfo", "0..1"),
            _a("Assets", "Asset", "0..*"),
        ),
    ),
    CimClass(
        "Equipment",
        "Core",
        IEC_61970_301,
        "The parts of a power system that are physical devices, electronic or mechanical.",
        parent="PowerSystemResource",
        attributes={
            "normallyInService": "In service in the normal (planned) state",
            "inService": "In service in the current state",
        },
        associations=(_a("EquipmentContainer", "EquipmentContainer", "0..1"),),
    ),
    CimClass(
        "ConductingEquipment",
        "Core",
        IEC_61970_301,
        "Equipment that carries current or is conductively connected to the network through Terminals. "
        "Series equipment (lines, switches, transformers) has two or more terminals, shunt equipment "
        "(loads, sources, compensators) has one.",
        parent="Equipment",
        associations=(_a("BaseVoltage", "BaseVoltage", "0..1"), _a("Terminals", "Terminal", "0..*")),
    ),
    CimClass(
        "Terminal",
        "Core",
        IEC_61970_301,
        "An electrical connection point of a ConductingEquipment. Terminals of different equipment are "
        "joined through a ConnectivityNode. Terminal.phases says which phases the connection carries.",
        parent="IdentifiedObject",
        attributes={
            "sequenceNumber": "Order of the terminal on its equipment (1 = from side)",
            "phases": "PhaseCode of the connection",
            "connected": "True when the terminal is connected in the current state",
        },
        associations=(
            _a("ConductingEquipment", "ConductingEquipment", "1"),
            _a("ConnectivityNode", "ConnectivityNode", "0..1"),
        ),
    ),
    CimClass(
        "ConnectivityNodeContainer",
        "Core",
        IEC_61970_301,
        "A container of ConnectivityNodes, used to group the topology of a substation or feeder.",
        parent="PowerSystemResource",
        associations=(_a("ConnectivityNodes", "ConnectivityNode", "0..*"),),
    ),
    CimClass(
        "EquipmentContainer",
        "Core",
        IEC_61970_301,
        "A modelling construct that groups equipment, e.g. a Substation, VoltageLevel or Feeder.",
        parent="ConnectivityNodeContainer",
        associations=(_a("Equipments", "Equipment", "0..*"),),
    ),
    CimClass(
        "GeographicalRegion",
        "Core",
        IEC_61970_301,
        "A geographical region of the utility's service territory (the platform's region).",
        parent="IdentifiedObject",
        associations=(_a("Regions", "SubGeographicalRegion", "0..*"),),
    ),
    CimClass(
        "SubGeographicalRegion",
        "Core",
        IEC_61970_301,
        "A subset of a geographical region (the platform's sub-region).",
        parent="IdentifiedObject",
        associations=(
            _a("Region", "GeographicalRegion", "0..1"),
            _a("Substations", "Substation", "0..*"),
        ),
    ),
    CimClass(
        "Substation",
        "Core",
        IEC_61970_301,
        "A collection of equipment for transforming or switching power, e.g. a 66/11 kV or 220/66/11 kV "
        "grid substation that feeds 11 kV feeders.",
        parent="EquipmentContainer",
        associations=(
            _a("Region", "SubGeographicalRegion", "0..1"),
            _a("VoltageLevels", "VoltageLevel", "0..*"),
            _a("NormalEnergizedFeeder", "Feeder", "0..*"),
        ),
    ),
    CimClass(
        "VoltageLevel",
        "Core",
        IEC_61970_301,
        "A collection of equipment at one nominal voltage inside a substation, e.g. the 11 kV bus.",
        parent="EquipmentContainer",
        attributes={
            "highVoltageLimit": "Upper voltage limit (kV)",
            "lowVoltageLimit": "Lower voltage limit (kV)",
        },
        associations=(_a("Substation", "Substation", "1"), _a("BaseVoltage", "BaseVoltage", "1")),
    ),
    CimClass(
        "Bay",
        "Core",
        IEC_61970_301,
        "A collection of the switchgear of one circuit (line, feeder, transformer) in a substation.",
        parent="EquipmentContainer",
        associations=(_a("VoltageLevel", "VoltageLevel", "0..1"), _a("Substation", "Substation", "0..1")),
    ),
    CimClass(
        "Line",
        "Wires",
        IEC_61970_301,
        "A container of the ACLineSegments of one circuit between substations, e.g. a 138 kV line.",
        parent="EquipmentContainer",
        associations=(_a("Region", "SubGeographicalRegion", "0..1"),),
    ),
    CimClass(
        "Feeder",
        "Core",
        IEC_61970_301,
        "A collection of equipment energised from one substation breaker in the normal state. "
        "NormalHeadTerminal is the terminal of the feeder breaker where the feeder starts.",
        parent="EquipmentContainer",
        associations=(
            _a("NormalEnergizingSubstation", "Substation", "0..1"),
            _a("NormalHeadTerminal", "Terminal", "0..1"),
            _a("NormalEnergizedSubstation", "Substation", "0..*"),
        ),
    ),
    CimClass(
        "BaseVoltage",
        "Core",
        IEC_61970_301,
        "Defines a system base voltage referenced by equipment, e.g. 11 kV or 0.415 kV.",
        parent="IdentifiedObject",
        attributes={"nominalVoltage": "Nominal line-to-line voltage (kV)"},
    ),
    CimClass(
        "PhaseCode",
        "Core",
        IEC_61970_301,
        "Enumeration of phase combinations, used on Terminal.phases and UsagePoint.phaseCode.",
        enumeration=("ABC", "ABCN", "AB", "AC", "BC", "A", "B", "C", "AN", "BN", "CN", "N", "none"),
    ),
    # ------------------------------------------------------------------ Topology
    CimClass(
        "ConnectivityNode",
        "Topology",
        IEC_61970_301,
        "A point where terminals of conducting equipment are connected with zero impedance (a network "
        "node). The platform's nodes are ConnectivityNodes.",
        parent="IdentifiedObject",
        associations=(
            _a("ConnectivityNodeContainer", "ConnectivityNodeContainer", "1"),
            _a("Terminals", "Terminal", "0..*"),
        ),
    ),
    # ------------------------------------------------------------------ Wires
    CimClass(
        "Conductor",
        "Wires",
        IEC_61970_301,
        "Combination of conducting material with consistent electrical characteristics, building a single "
        "electrical system between two points.",
        parent="ConductingEquipment",
        attributes={"length": "Segment length (m)"},
    ),
    CimClass(
        "ACLineSegment",
        "Wires",
        IEC_61970_301,
        "A wire or combination of wires (cable or overhead line) with consistent electrical characteristics "
        "between two terminals. Impedance comes from PerLengthImpedance or the WireInfo datasheet.",
        parent="Conductor",
        attributes={
            "r": "Positive-sequence resistance of the whole segment (ohm)",
            "x": "Positive-sequence reactance (ohm)",
            "r0": "Zero-sequence resistance (ohm)",
            "x0": "Zero-sequence reactance (ohm)",
            "bch": "Positive-sequence shunt susceptance (S)",
        },
        associations=(_a("PerLengthImpedance", "PerLengthSequenceImpedance", "0..1"),),
    ),
    CimClass(
        "PerLengthSequenceImpedance",
        "Wires",
        IEC_61970_301,
        "Sequence impedance per unit length, shared by line segments of the same construction.",
        parent="IdentifiedObject",
        attributes={
            "r": "Positive-sequence resistance (ohm/m)",
            "x": "Positive-sequence reactance (ohm/m)",
            "r0": "Zero-sequence resistance (ohm/m)",
            "x0": "Zero-sequence reactance (ohm/m)",
            "bch": "Positive-sequence susceptance (S/m)",
        },
    ),
    CimClass(
        "BusbarSection",
        "Wires",
        IEC_61970_301,
        "A conductor, or group of conductors, with negligible impedance that connects other equipment "
        "inside a substation or ring main unit.",
        parent="ConductingEquipment",
        attributes={"ipMax": "Maximum allowable peak short-circuit current (A)"},
    ),
    CimClass(
        "Switch",
        "Wires",
        IEC_61970_301,
        "A generic device that can open or close a circuit. normalOpen is the state in the normal "
        "configuration; normally-open switches are the tie (open) points between feeders.",
        parent="ConductingEquipment",
        attributes={
            "normalOpen": "Open in the normal configuration",
            "open": "Open in the current state",
            "ratedCurrent": "Continuous current rating (A)",
            "retained": "Kept in a bus-branch (reduced) model",
        },
    ),
    CimClass(
        "ProtectedSwitch",
        "Wires",
        IEC_61970_301,
        "A switch that can interrupt current under fault conditions.",
        parent="Switch",
        attributes={"breakingCapacity": "Maximum fault current it can interrupt (A)"},
    ),
    CimClass(
        "Breaker",
        "Wires",
        IEC_61970_301,
        "A mechanical switching device that makes, carries and breaks currents under normal and fault "
        "conditions. The feeder breaker at the substation is the feeder's head.",
        parent="ProtectedSwitch",
        attributes={"inTransitTime": "Time to open or close (s)"},
    ),
    CimClass(
        "LoadBreakSwitch",
        "Wires",
        IEC_61970_301,
        "A switch that makes, carries and breaks currents under normal conditions (RMU and pole switches).",
        parent="ProtectedSwitch",
    ),
    CimClass(
        "Recloser",
        "Wires",
        IEC_61970_301,
        "A protected switch that automatically recloses after tripping on a fault.",
        parent="ProtectedSwitch",
    ),
    CimClass(
        "Disconnector",
        "Wires",
        IEC_61970_301,
        "A switch that isolates a circuit; it can open only when (almost) no current flows.",
        parent="Switch",
    ),
    CimClass(
        "Fuse",
        "Wires",
        IEC_61970_301,
        "An overcurrent protective device whose fusible element melts to open the circuit, typically "
        "protecting a distribution transformer.",
        parent="Switch",
    ),
    CimClass(
        "Sectionaliser",
        "Wires",
        IEC_61970_301,
        "A switch that isolates a faulted section by counting upstream recloser operations.",
        parent="Switch",
    ),
    CimClass(
        "PowerTransformer",
        "Wires",
        IEC_61970_301,
        "An electrical device of two or more coupled windings that transforms voltage, e.g. an 11/0.433 kV "
        "distribution transformer (DT). Its windings are PowerTransformerEnds.",
        parent="ConductingEquipment",
        attributes={"vectorGroup": "Vector group, e.g. Dyn11"},
        associations=(_a("PowerTransformerEnd", "PowerTransformerEnd", "0..*"),),
    ),
    CimClass(
        "TransformerEnd",
        "Wires",
        IEC_61970_301,
        "A conducting connection point of a transformer winding; endNumber 1 is the high-voltage side.",
        parent="IdentifiedObject",
        attributes={"endNumber": "Number of the end, 1 = highest voltage"},
        associations=(_a("Terminal", "Terminal", "0..1"), _a("BaseVoltage", "BaseVoltage", "0..1")),
    ),
    CimClass(
        "PowerTransformerEnd",
        "Wires",
        IEC_61970_301,
        "A winding of a PowerTransformer with its ratings.",
        parent="TransformerEnd",
        attributes={
            "ratedS": "Rated apparent power (kVA)",
            "ratedU": "Rated line-to-line voltage (kV)",
            "r": "Resistance referred to this end (ohm)",
            "x": "Reactance referred to this end (ohm)",
            "connectionKind": "Winding connection (D, Y, Yn, I)",
        },
        associations=(_a("PowerTransformer", "PowerTransformer", "0..1"),),
    ),
    CimClass(
        "RatioTapChanger",
        "Wires",
        IEC_61970_301,
        "A tap changer that changes the voltage ratio; a voltage regulator is a PowerTransformer with a "
        "RatioTapChanger.",
        parent="PowerSystemResource",
        attributes={"stepVoltageIncrement": "Voltage change per step (%)"},
        associations=(_a("TransformerEnd", "TransformerEnd", "1"),),
    ),
    CimClass(
        "EnergySource",
        "Wires",
        IEC_61970_301,
        "A generic equivalent of an energy supplier: the upstream grid seen from the feeder head, with "
        "its Thevenin impedance.",
        parent="ConductingEquipment",
        attributes={
            "nominalVoltage": "Nominal line-to-line voltage (kV)",
            "voltageMagnitude": "Operating voltage magnitude (kV)",
            "r": "Positive-sequence resistance (ohm)",
            "x": "Positive-sequence reactance (ohm)",
        },
    ),
    CimClass(
        "EnergyConsumer",
        "Wires",
        IEC_61970_301,
        "A point of consumption: the aggregated load of a distribution transformer or a customer.",
        parent="ConductingEquipment",
        attributes={
            "p": "Active power (kW)",
            "q": "Reactive power (kvar)",
            "customerCount": "Number of customers supplied",
        },
    ),
    CimClass(
        "LinearShuntCompensator",
        "Wires",
        IEC_61970_301,
        "A shunt capacitor or reactor bank with equal sections.",
        parent="ConductingEquipment",
        attributes={
            "nomU": "Rated voltage (kV)",
            "bPerSection": "Susceptance per section (S)",
            "sections": "Sections in service",
        },
    ),
    CimClass(
        "PowerElectronicsConnection",
        "Wires",
        IEC_61970_301,
        "A connection to the AC network for energy production or consumption that uses power electronics: the "
        "inverter of a PV system or a battery. The DC side is one or more PowerElectronicsUnits.",
        parent="ConductingEquipment",
        attributes={
            "p": "Active power injection (kW)",
            "q": "Reactive power injection (kvar)",
            "ratedS": "Inverter apparent power rating (kVA)",
            "ratedU": "Rated voltage (kV)",
        },
        associations=(_a("PowerElectronicsUnit", "PowerElectronicsUnit", "0..*"),),
    ),
    CimClass(
        "PowerElectronicsUnit",
        "Wires",
        IEC_61970_301,
        "A generating or storage unit connected to the network through a PowerElectronicsConnection.",
        parent="Equipment",
        attributes={"maxP": "Maximum active power (kW)", "minP": "Minimum active power (kW)"},
        associations=(_a("PowerElectronicsConnection", "PowerElectronicsConnection", "1"),),
    ),
    CimClass(
        "PhotoVoltaicUnit",
        "Wires",
        IEC_61970_301,
        "A photovoltaic array behind an inverter.",
        parent="PowerElectronicsUnit",
    ),
    CimClass(
        "BatteryUnit",
        "Wires",
        IEC_61970_301,
        "A battery behind an inverter: stored energy and its rating.",
        parent="PowerElectronicsUnit",
        attributes={"ratedE": "Energy capacity (kWh)", "storedE": "Energy stored (kWh)"},
    ),
    CimClass(
        "SynchronousMachine",
        "Wires",
        IEC_61970_301,
        "A rotating machine whose shaft turns at the system frequency: a generator such as a diesel set or a "
        "small hydro unit.",
        parent="ConductingEquipment",
        attributes={
            "p": "Active power injection (kW)",
            "q": "Reactive power injection (kvar)",
            "ratedS": "Apparent power rating (kVA)",
            "ratedU": "Rated voltage (kV)",
        },
    ),
    # ------------------------------------------------------------------ DiagramLayout (single-line diagrams)
    CimClass(
        "Diagram",
        "DiagramLayout",
        IEC_61970_301,
        "A schematic (single-line) diagram of part of the network.",
        parent="IdentifiedObject",
        attributes={"orientation": "Coordinate system orientation (positive y down or up)"},
    ),
    CimClass(
        "DiagramObject",
        "DiagramLayout",
        IEC_61970_301,
        "The graphic of one IdentifiedObject on a Diagram.",
        parent="IdentifiedObject",
        associations=(
            _a("Diagram", "Diagram", "1"),
            _a("IdentifiedObject", "IdentifiedObject", "0..1"),
            _a("DiagramObjectPoints", "DiagramObjectPoint", "0..*"),
        ),
    ),
    CimClass(
        "DiagramObjectPoint",
        "DiagramLayout",
        IEC_61970_301,
        "A point of a DiagramObject in diagram coordinates.",
        attributes={"xPosition": "X", "yPosition": "Y", "sequenceNumber": "Order of the point"},
    ),
    # ------------------------------------------------------------------ IEC 61968 Common
    CimClass(
        "Location",
        "Common",
        IEC_61968_11,
        "The place where a power system resource or asset is, given by PositionPoints in a "
        "CoordinateSystem (WGS84 for the platform).",
        parent="IdentifiedObject",
        associations=(
            _a("CoordinateSystem", "CoordinateSystem", "0..1"),
            _a("PositionPoints", "PositionPoint", "0..*"),
            _a("PowerSystemResources", "PowerSystemResource", "0..*"),
        ),
    ),
    CimClass(
        "PositionPoint",
        "Common",
        IEC_61968_11,
        "A point of a Location: longitude (x) and latitude (y) for a WGS84 coordinate system.",
        attributes={
            "xPosition": "Longitude",
            "yPosition": "Latitude",
            "zPosition": "Elevation of the ground above the geoid (m)",
            "sequenceNumber": "Order along a line",
        },
    ),
    CimClass(
        "CoordinateSystem",
        "Common",
        IEC_61968_11,
        "The coordinate reference system of Locations, e.g. urn:ogc:def:crs:EPSG::4326.",
        parent="IdentifiedObject",
        attributes={"crsUrn": "URN of the coordinate reference system"},
    ),
    # ------------------------------------------------------------------ IEC 61968 Assets / AssetInfo
    CimClass(
        "Asset",
        "Assets",
        IEC_61968_11,
        "A tangible resource of the utility (a particular cable drum, a DT with a serial number).",
        parent="IdentifiedObject",
        attributes={"serialNumber": "Manufacturer serial number"},
        associations=(
            _a("AssetInfo", "AssetInfo", "0..1"),
            _a("PowerSystemResources", "PowerSystemResource", "0..*"),
        ),
    ),
    CimClass(
        "Structure",
        "Assets",
        IEC_61968_11,
        "A construction that holds conductors and equipment, e.g. a pole or tower. One structure can carry "
        "several circuits.",
        parent="Asset",
        attributes={
            "height": "Visible height above the ground, or depth of an underground structure (m)",
            "materialKind": "Material: concrete, steel, wood or other",
        },
        associations=(_a("Location", "Location", "0..1"),),
    ),
    CimClass(
        "Pole",
        "Assets",
        IEC_61968_11,
        "A pole that supports overhead lines.",
        parent="Structure",
        attributes={"length": "Total length, with the part in the ground (m)"},
    ),
    CimClass(
        "Tower", "Assets", IEC_61968_11, "A tower that supports high-voltage lines.", parent="Structure"
    ),
    CimClass(
        "UndergroundStructure",
        "Assets",
        IEC_61968_11,
        "An underground structure: a manhole, vault or cable box.",
        parent="Structure",
    ),
    CimClass(
        "AssetInfo",
        "AssetInfo",
        IEC_61968_11,
        "A datasheet: the type-level properties shared by all assets of one catalogue item. The platform's "
        "equipment library entries are AssetInfo.",
        parent="IdentifiedObject",
        associations=(_a("PowerSystemResources", "PowerSystemResource", "0..*"),),
    ),
    CimClass(
        "WireInfo",
        "AssetInfo",
        IEC_61968_11,
        "Datasheet of a conductor: material, size, ratings and resistance.",
        parent="AssetInfo",
        attributes={
            "ratedCurrent": "Current-carrying capacity (A)",
            "material": "Conductor material (aluminium, copper)",
            "sizeDescription": "Size, e.g. 300 sq mm",
            "rAC25": "AC resistance per length at 25 C (ohm/m)",
        },
    ),
    CimClass(
        "CableInfo",
        "AssetInfo",
        IEC_61968_11,
        "Datasheet of an underground cable, e.g. 11 kV 3C 300 sq mm Al XLPE.",
        parent="WireInfo",
        attributes={"insulationMaterial": "Insulation, e.g. crosslinkedPolyethylene (XLPE)"},
    ),
    CimClass(
        "OverheadWireInfo",
        "AssetInfo",
        IEC_61968_11,
        "Datasheet of an overhead conductor, e.g. ACSR Dog or aerial bunched cable.",
        parent="WireInfo",
    ),
    CimClass(
        "PowerTransformerInfo",
        "AssetInfo",
        IEC_61968_11,
        "Datasheet of a power transformer; groups the TransformerTankInfos.",
        parent="AssetInfo",
        associations=(_a("TransformerTankInfos", "TransformerTankInfo", "0..*"),),
    ),
    CimClass(
        "TransformerTankInfo",
        "AssetInfo",
        IEC_61968_11,
        "Datasheet of a transformer tank with its TransformerEndInfos.",
        parent="AssetInfo",
        associations=(_a("TransformerEndInfos", "TransformerEndInfo", "0..*"),),
    ),
    CimClass(
        "TransformerEndInfo",
        "AssetInfo",
        IEC_61968_11,
        "Datasheet of one transformer winding.",
        parent="AssetInfo",
        attributes={
            "endNumber": "Winding number, 1 = high voltage",
            "ratedS": "Rated apparent power (kVA)",
            "ratedU": "Rated voltage (kV)",
            "connectionKind": "Winding connection",
        },
    ),
    CimClass(
        "SwitchInfo",
        "AssetInfo",
        IEC_61968_11,
        "Datasheet of a switch, breaker or fuse.",
        parent="AssetInfo",
        attributes={
            "ratedCurrent": "Continuous current rating (A)",
            "ratedVoltage": "Rated voltage (kV)",
            "breakingCapacity": "Interrupting rating (A)",
            "isSinglePhase": "Single-phase device",
        },
    ),
    # ------------------------------------------------------------------ IEC 61968-9 Metering
    CimClass(
        "UsagePoint",
        "Metering",
        IEC_61968_9,
        "A logical point where a customer's consumption is measured; linked to the EnergyConsumer that "
        "supplies it.",
        parent="IdentifiedObject",
        attributes={"ratedPower": "Contracted demand (kVA)", "phaseCode": "Phases supplied"},
        associations=(_a("Equipments", "Equipment", "0..*"),),
    ),
)


@cache
def cim_classes() -> dict[str, CimClass]:
    return {c.name: c for c in _CLASSES}


def ancestors(name: str) -> list[str]:
    """``name`` and its superclasses, nearest first."""
    classes = cim_classes()
    out: list[str] = []
    current: str | None = name
    while current is not None and current in classes:
        out.append(current)
        current = classes[current].parent
    return out


def is_a(name: str, ancestor: str) -> bool:
    return ancestor in ancestors(name)


def all_attributes(name: str) -> dict[str, str]:
    """Own and inherited attributes."""
    out: dict[str, str] = {}
    for cls in reversed(ancestors(name)):
        out.update(cim_classes()[cls].attributes)
    return out
