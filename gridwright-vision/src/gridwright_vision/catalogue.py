"""Symbol catalogue: what a drawn shape means electrically and how it lands in network.schema.json.

``model`` says how the symbol is written to the FeederNetwork:

* a network.schema ``DeviceType`` (breaker, switch, fuse, ...): two-terminal symbols become a section carrying
  that device; one-terminal ones (spot_load, shunt_capacitor) hang on a short section of their own
* ``source``    the feeder head (Source + head node)
* ``bus``       a node; every wire touching it is the same node
* ``rmu``       a bus node with one switch section per way
* ``generator`` a spot_load with ``attributes.der`` (no generator DeviceType in the schema)
* ``none``      recognised but not part of the network (earthing, metering, CT, arrester, PT). With two terminals
                it sits in the line and passes it through, so both sides are one node.

Kept in sync by hand with backend/src/gridwright/sketch/symbols.yaml (same class names and CIM classes), so a
network produced here reads the same as one produced by the backend importer.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Symbol:
    name: str
    model: str
    cim_class: str
    terminals: int  # 0 = many (bus, RMU)
    synonyms: tuple[str, ...]
    description: str


_S = Symbol
SYMBOLS: dict[str, Symbol] = {
    s.name: s
    for s in (
        _S("source", "source", "EnergySource", 1,
           ("GRID", "SOURCE", "S/S", "SUBSTATION", "INCOMER", "INCOMING", "FROM"),
           "Upstream supply: a circle with a sine wave or ~, a grid/substation box, or an arrow labelled with the "
           "grid or incoming line name."),
        _S("busbar", "bus", "BusbarSection", 0, ("BUS", "BUSBAR", "B/B", "HT BUS", "LT BUS"),
           "A long, usually thicker straight line that several bays or feeders tap off, or two parallel lines "
           "closed at the ends (double-line busbar)."),
        _S("breaker", "breaker", "Breaker", 2, ("CB", "VCB", "OCB", "ACB", "MCCB", "SF6", "SF-6 CB", "BREAKER"),
           "A small square or rectangle (filled or open) drawn in the line, or an X on the line; often CB/VCB."),
        _S("disconnector", "switch", "Disconnector", 2, ("ISOLATOR", "ISO", "DISCONNECTOR", "AB SWITCH", "GOS", "DS"),
           "A slanted blade between two contacts (one end hinged on the line), no arc box; off-load isolator."),
        _S("load_break_switch", "switch", "LoadBreakSwitch", 2, ("SWITCH", "LBS", "SW", "N/O", "NOP", "TIE"),
           "A slanted blade with a small circle, bar or arc mark; NO / NOP marks a normally-open point."),
        _S("fuse", "fuse", "Fuse", 2, ("FUSE", "DO", "D/O", "HRC", "FU"),
           "A small narrow rectangle with the line running through it."),
        _S("recloser", "recloser", "Recloser", 2, ("RECLOSER", "ACR", "REC"),
           "A breaker square marked R or ACR."),
        _S("sectionaliser", "sectionalizer", "Sectionaliser", 2, ("SECTIONALISER", "SECTIONALIZER", "SEC"),
           "A switch marked S or SEC."),
        _S("transformer", "transformer", "PowerTransformer", 2, ("DT", "TR", "TRF", "T/F", "XMER", "KVA", "MVA"),
           "Two overlapping or touching circles (or two coils), usually labelled with kVA/MVA and a ratio like 33/11 kV."),
        _S("cable", "cable", "ACLineSegment", 2, ("CABLE", "UG", "XLPE", "SQ MM", "MM2", "3C"),
           "A line explicitly labelled as underground cable (UG, XLPE, a cross-section) — only when drawn as a "
           "distinct labelled element."),
        _S("overhead_line", "overhead_line", "ACLineSegment", 2, ("OH", "OHL", "LINE", "DOG", "RABBIT", "ACSR"),
           "A line explicitly labelled as an overhead conductor (OH, ACSR, DOG) with a length."),
        _S("load", "spot_load", "EnergyConsumer", 1, ("LOAD", "CONSUMER", "KW"),
           "An arrow pointing away from the line, or a box/circle labelled as a load or consumer."),
        _S("capacitor", "shunt_capacitor", "LinearShuntCompensator", 1, ("CAP", "CAPACITOR", "KVAR"),
           "Two short parallel plates hanging off the line, labelled kVAr."),
        _S("generator", "generator", "SynchronousMachine", 1, ("GEN", "DG", "G", "SOLAR", "PV", "DER", "WIND"),
           "A circle with G or a sine wave on a branch, a PV panel or a wind turbine."),
        _S("rmu", "rmu", "LoadBreakSwitch", 0, ("RMU", "CSS", "3 WAY", "4 WAY", "RING MAIN UNIT"),
           "A box labelled RMU or CSS with several cables leaving it."),
        _S("motor", "spot_load", "AsynchronousMachine", 1, ("M", "MOTOR", "HP"),
           "A circle with M; modelled as a load."),
        _S("current_transformer", "none", "CurrentTransformer", 2, ("CT", "CTS", "CTR"),
           "A small coil, loop or circle threaded on the line itself, often with a ratio like 300/5A."),
        _S("voltage_transformer", "none", "PotentialTransformer", 1, ("PT", "VT", "CVT"),
           "A small winding or capacitor stack on a side branch, labelled PT/VT/CVT."),
        _S("surge_arrester", "none", "SurgeArrester", 1, ("LA", "SA", "ARRESTER"),
           "A small rectangle/arrow on a side branch to earth, labelled LA."),
        _S("earth", "none", "Ground", 1, ("EARTH", "GROUND", "E"),
           "Three shrinking horizontal lines."),
        _S("meter", "none", "Meter", 1, ("METER", "KWH", "M"), "A circle or box labelled M/kWh hanging off the line."),
        _S("relay", "none", "ProtectionEquipment", 1, ("RELAY", "51", "50", "87", "21"),
           "A circle or box with an ANSI device number; protection, not part of the network."),
    )
}  # fmt: skip

CLASS_NAMES: tuple[str, ...] = tuple(SYMBOLS)
ELECTRICAL_SERIES = frozenset(
    ("breaker", "switch", "fuse", "recloser", "sectionalizer", "transformer", "cable", "overhead_line")
)


def get(name: str | None) -> Symbol | None:
    return SYMBOLS.get(name or "")


def prompt_table() -> str:
    """The catalogue as prompt text."""
    lines = []
    for s in SYMBOLS.values():
        syn = ", ".join(s.synonyms)
        lines.append(f"- {s.name}: {s.description} Words: {syn}.")
    return "\n".join(lines)
