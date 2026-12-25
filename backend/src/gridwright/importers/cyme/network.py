"""Import CYME networks (NET.mdb) into the Gridwright hierarchy and feeder network model.

Mapping (see prompt.md section 3 and 4):

* ``CYMNETWORK`` row       -> :class:`Feeder` + :class:`FeederNetwork`
* ``Group1``               -> substation (code from the feeder-id prefix, aliases merged)
* ``Group3``               -> division
* circle / sub-division    -> ``UNASSIGNED`` placeholders (not present in CYME data)
* ``CYMNODE`` X/Y          -> WGS84 lon/lat through the CRS in ``CYMDBPARAMETERS``
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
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
from gridwright.domain.hierarchy import (
    UNASSIGNED,
    Circle,
    Division,
    Feeder,
    Hierarchy,
    SubDivision,
    Substation,
)
from gridwright.domain.network import (
    CustomerLoad,
    Device,
    FeederNetwork,
    Node,
    Section,
    Source,
    SourceImpedance,
)
from gridwright.geo.crs import CoordinateTransformer, crs_from_cyme_parameter
from gridwright.importers.cyme.naming import (
    canonical_substation_name,
    is_admin_placeholder,
    parse_network_id,
    parse_voltage_kv,
    to_code,
)
from gridwright.importers.cyme.report import ImportReport, IssueSeverity
from gridwright.importers.cyme.source import Row, TableSource

W = IssueSeverity.WARNING
I = IssueSeverity.INFO  # noqa: E741
E = IssueSeverity.ERROR

#: Device detail tables: device type -> (table, equipment-id column)
DEVICE_TABLES: dict[DeviceType, tuple[str, str | None]] = {
    DeviceType.CABLE: ("CYMUNDERGROUNDLINE", "CableId"),
    DeviceType.OVERHEAD_LINE: ("CYMOVERHEADLINE", "LineId"),
    DeviceType.TRANSFORMER: ("CYMTRANSFORMER", "EquipmentId"),
    DeviceType.BREAKER: ("CYMBREAKER", "EquipmentId"),
    DeviceType.SWITCH: ("CYMSWITCH", "EquipmentId"),
    DeviceType.FUSE: ("CYMFUSE", "EquipmentId"),
    DeviceType.RECLOSER: ("CYMRECLOSER", "EquipmentId"),
    DeviceType.SECTIONALIZER: ("CYMSECTIONALIZER", "EquipmentId"),
    DeviceType.SHUNT_CAPACITOR: ("CYMSHUNTCAPACITOR", "EquipmentId"),
    DeviceType.REGULATOR: ("CYMREGULATOR", "EquipmentId"),
    DeviceType.SPOT_LOAD: ("CYMLOAD", None),
    # DER: imported without ratings (CYME keeps them in converter and DG tables the importer does not read);
    # rule DER-002 then asks for the kW (and kWh) rating.
    DeviceType.PV: ("CYMPHOTOVOLTAIC", None),
    DeviceType.BESS: ("CYMBESS", None),
}

#: Detail attributes kept per device type (CYME column -> Gridwright attribute)
_DETAIL_ATTRIBUTES: dict[DeviceType, dict[str, str]] = {
    DeviceType.CABLE: {"NumberOfCableInParallel": "parallel_cables", "OperatingTemperature": "temperature_c"},
    DeviceType.TRANSFORMER: {
        "PrimaryTapSettingPercent": "primary_tap_pct",
        "SecondaryTapSettingPercent": "secondary_tap_pct",
        "CTPhase": "center_tap_phase",
        "Reversible": "reversible",
    },
    DeviceType.BREAKER: {
        "TCCSettingId": "tcc_setting",
        "RemoteControlled": "remote_controlled",
        "EnableReclosing": "reclosing",
    },
    DeviceType.SWITCH: {"RemoteControlled": "remote_controlled", "Locked": "locked"},
    DeviceType.FUSE: {"TCCSettingId": "tcc_setting"},
}

PLACEHOLDER_EQUIPMENT = frozenset({"DEFAULT", "NA", "XMER"})


@dataclass
class CymeNetworkImport:
    hierarchy: Hierarchy
    networks: list[FeederNetwork]
    report: ImportReport
    source_crs: str
    feeder_source_ids: dict[str, str] = field(default_factory=dict)  # feeder code -> CYME NetworkId


def _group(rows: Any, *keys: str) -> dict[Any, list[Row]]:
    grouped: dict[Any, list[Row]] = defaultdict(list)
    for row in rows:
        key = tuple(row.get(k) for k in keys) if len(keys) > 1 else row.get(keys[0])
        grouped[key].append(row)
    return grouped


def _float(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _kva_and_pf(row: Row, report: ImportReport) -> tuple[float, float]:
    """Convert CYME customer-load values to (kVA, PF %). LoadValueType: 0 kW/kVAR, 1 kVA/PF, 2 kW/PF."""
    v1 = _float(row.get("LoadValue1")) or 0.0
    v2 = _float(row.get("LoadValue2")) or 0.0
    value_type = row.get("LoadValueType") or 0
    if value_type == 1:
        kva, pf = v1, v2
    elif value_type == 2:
        pf = v2
        kva = v1 / (pf / 100) if pf > 0 else v1
    elif value_type == 0:
        kva = math.hypot(v1, v2)
        pf = (v1 / kva * 100) if kva > 0 else 0.0
    else:
        report.add(
            "LOAD_VALUE_TYPE_UNSUPPORTED",
            W,
            "Unsupported LoadValueType; value read as kVA",
            str(row.get("DeviceNumber")),
        )
        kva, pf = v1, 0.0
    if pf <= 0 or pf > 100:
        report.add(
            "LOAD_PF_DEFAULTED",
            I,
            "Power factor missing or invalid; 90 % assumed",
            str(row.get("DeviceNumber")),
        )
        pf = 90.0
    return max(kva, 0.0), pf


class CymeNetworkImporter:
    """Builds hierarchy and feeder networks from a CYME network database."""

    def __init__(
        self, source: TableSource, library: EquipmentLibrary | None = None, source_name: str = "NET.mdb"
    ) -> None:
        self.source = source
        self.library = library
        self.report = ImportReport(source=source_name)

    # ------------------------------------------------------------------ public
    def run(self) -> CymeNetworkImport:
        src = self.source
        params = {r.get("ID"): r for r in src.rows("CYMDBPARAMETERS")}
        crs = crs_from_cyme_parameter((params.get("CoordinateSystem") or {}).get("ValueStr"))
        transformer = CoordinateTransformer(crs)

        networks_rows = list(src.rows("CYMNETWORK"))
        head = {r["NetworkId"]: r["NodeId"] for r in src.rows("CYMHEADNODE")}
        sources = _group(src.rows("CYMSOURCE"), "NetworkId")
        equiv = {r["NodeId"]: r for r in src.rows("CYMEQUIVALENTSOURCE")}
        node_rows = list(src.rows("CYMNODE"))
        nodes = _group(node_rows, "NetworkId")
        # Nodes shared by two feeders are stored once and listed per feeder in CYMNODEINTER.
        nodes_by_id = {r["NodeId"]: r for r in node_rows}
        for inter in src.rows("CYMNODEINTER"):
            shared = nodes_by_id.get(inter["NodeId"])
            members = nodes.setdefault(inter["NetworkId"], [])
            if shared is not None and all(n["NodeId"] != inter["NodeId"] for n in members):
                members.append({**shared, "NetworkId": inter["NetworkId"]})
                self.report.add(
                    "SHARED_NODE",
                    I,
                    "Node shared between feeders (inter-feeder connection)",
                    f"{inter['NetworkId']}: {inter['NodeId']}",
                )
        sections = _group(src.rows("CYMSECTION"), "NetworkId")
        section_devices = _group(src.rows("CYMSECTIONDEVICE"), "NetworkId")
        points = _group(src.rows("CYMINTERMEDIATEPOINT"), "NetworkId", "SectionId")
        tags: dict[tuple[Any, Any, Any], str] = {
            (r.get("NetworkId"), r.get("DeviceType"), r.get("DeviceNumber")): str(r["TagText"])
            for r in src.rows("CYMDEVICETAG")
            if r.get("TagText")
        }
        details: dict[DeviceType, dict[tuple[str, str], Row]] = {}
        for dtype, (table, _) in DEVICE_TABLES.items():
            details[dtype] = {(r["NetworkId"], r["DeviceNumber"]): r for r in src.rows(table)}
        customer_loads = _group(src.rows("CYMCUSTOMERLOAD"), "NetworkId")

        hierarchy, feeder_codes = self._build_hierarchy(
            networks_rows, sources, equiv, head, nodes, transformer
        )

        result: list[FeederNetwork] = []
        for row in networks_rows:
            nid = row["NetworkId"]
            code = feeder_codes[nid]
            network = FeederNetwork(
                feeder_code=code,
                head_node_id=head.get(nid, ""),
                source=self._source(sources.get(nid, []), equiv, nid),
                nodes=self._nodes(nodes.get(nid, []), transformer, nid),
                sections=self._sections(sections.get(nid, []), points, nid, transformer),
                devices=self._devices(section_devices.get(nid, []), details, tags, nid),
                loads=self._loads(customer_loads.get(nid, [])),
            )
            if not network.head_node_id:
                self.report.add("HEAD_NODE_MISSING", E, "Network has no head node", nid)
            for problem in network.reference_errors():
                self.report.add("REFERENCE_ERROR", E, "Dangling or duplicate reference", f"{code}: {problem}")
            result.append(network)

        self._check_equipment(result)
        self._count(hierarchy, result)
        reverse = {v: k for k, v in feeder_codes.items()}
        return CymeNetworkImport(hierarchy, result, self.report, crs, feeder_source_ids=reverse)

    # ------------------------------------------------------------------ hierarchy
    def _build_hierarchy(
        self,
        networks_rows: list[Row],
        sources: dict[Any, list[Row]],
        equiv: dict[str, Row],
        head: dict[str, str],
        nodes: dict[Any, list[Row]],
        transformer: CoordinateTransformer,
    ) -> tuple[Hierarchy, dict[str, str]]:
        circle = Circle(code=UNASSIGNED, name="Unassigned circle")
        divisions: dict[str, Division] = {}
        feeders: list[Feeder] = []
        feeder_codes: dict[str, str] = {}
        station_names: dict[str, Counter[str]] = defaultdict(Counter)
        station_divisions: dict[str, Counter[str]] = defaultdict(Counter)
        station_sources: dict[str, set[str]] = defaultdict(set)
        station_kv: dict[str, Counter[float]] = defaultdict(Counter)
        station_points: dict[str, list[tuple[float, float]]] = defaultdict(list)
        voltage_labels: Counter[str] = Counter()

        for row in networks_rows:
            nid: str = row["NetworkId"]
            parsed = parse_network_id(nid)
            group1 = (row.get("Group1") or "").strip().upper()
            group3 = (row.get("Group3") or "").strip().upper() or UNASSIGNED
            if row.get("Group2"):
                voltage_labels[str(row["Group2"])] += 1
            if parsed is None:
                self.report.add(
                    "NETWORK_ID_UNPARSED", W, "Network id does not follow '<SS>-11KV-<number> <name>'", nid
                )
                station_code = to_code(canonical_substation_name(group1) or UNASSIGNED)
                code, name, kv = to_code(nid), nid.upper(), parse_voltage_kv(row.get("Group2")) or 11.0
            else:
                station_code, code, name, kv = (
                    parsed.substation_code,
                    parsed.feeder_code,
                    parsed.name,
                    parsed.voltage_kv,
                )
            if code in feeder_codes.values():
                self.report.add("FEEDER_CODE_COLLISION", W, "Two networks map to one feeder code", nid)
                code = to_code(nid)
            feeder_codes[nid] = code

            division_code = to_code(group3)
            divisions.setdefault(
                division_code, Division(code=division_code, name=group3, circle_code=UNASSIGNED)
            )
            if group1:
                station_names[station_code][group1] += 1
            station_divisions[station_code][division_code] += 1
            station_kv[station_code][kv] += 1
            for s in sources.get(nid, []):
                if s.get("EquipmentId"):
                    station_sources[station_code].add(s["EquipmentId"])
            head_node = head.get(nid)
            for n in nodes.get(nid, []):
                if n.get("NodeId") == head_node and (n.get("X") or n.get("Y")):
                    station_points[station_code].append(transformer.to_lonlat(n["X"], n["Y"]))
                    break
            feeders.append(
                Feeder(
                    code=code,
                    name=name,
                    substation_code=station_code,
                    voltage_kv=kv,
                    mode=NetworkMode.GEO,
                    status=DesignStatus.IMPORTED,
                    aliases=(nid,),
                )
            )

        if len(voltage_labels) > 1:
            self.report.add(
                "VOLTAGE_LABEL_VARIANTS",
                I,
                "Voltage labels spelled differently (normalised)",
                ", ".join(sorted(voltage_labels)),
            )

        sub_divisions = {
            code: SubDivision(code=f"{UNASSIGNED}-{code}", name=f"Unassigned ({d.name})", division_code=code)
            for code, d in divisions.items()
        }
        substations: list[Substation] = []
        for station_code in sorted(station_divisions):
            names = station_names.get(station_code, Counter())
            canonical = Counter({canonical_substation_name(n): c for n, c in names.items()})
            display = canonical.most_common(1)[0][0] if canonical else station_code
            aliases = tuple(sorted(n for n in names if n != display))
            if len(canonical) > 1:
                self.report.add(
                    "SUBSTATION_NAME_CONFLICT",
                    W,
                    "Feeders with one substation prefix use different substation names",
                    f"{station_code}: {sorted(names)}",
                )
            elif aliases:
                self.report.add(
                    "SUBSTATION_ALIAS_MERGED",
                    I,
                    "Substation name variants merged",
                    f"{display} <- {list(aliases)}",
                )
            div_counts = station_divisions[station_code]
            division_code = div_counts.most_common(1)[0][0]
            if len(div_counts) > 1:
                self.report.add(
                    "SUBSTATION_MULTI_DIVISION",
                    W,
                    "Substation feeds feeders of several divisions; assigned to the majority",
                    f"{station_code}: {dict(div_counts)}",
                )
            pts = station_points.get(station_code) or []
            location = (
                (round(sum(p[0] for p in pts) / len(pts), 7), round(sum(p[1] for p in pts) / len(pts), 7))
                if pts
                else None
            )
            substations.append(
                Substation(
                    code=station_code,
                    name=display,
                    aliases=aliases,
                    sub_division_code=sub_divisions[division_code].code,
                    voltage_secondary_kv=station_kv[station_code].most_common(1)[0][0],
                    location=location,
                    source_equipment_ids=tuple(sorted(station_sources[station_code])),
                )
            )

        self.report.add(
            "CIRCLE_SUBDIVISION_UNASSIGNED",
            I,
            "CYME data has no circle or sub-division; placeholders were created",
            UNASSIGNED,
        )
        hierarchy = Hierarchy(
            circles=[circle],
            divisions=sorted(divisions.values(), key=lambda d: d.code),
            sub_divisions=sorted(sub_divisions.values(), key=lambda s: s.code),
            substations=substations,
            feeders=sorted(feeders, key=lambda f: f.code),
        )
        return hierarchy, feeder_codes

    # ------------------------------------------------------------------ network parts
    def _source(self, rows: list[Row], equiv: dict[str, Row], nid: str) -> Source | None:
        if not rows:
            self.report.add("SOURCE_MISSING", E, "Network has no source", nid)
            return None
        if len(rows) > 1:
            self.report.add("SOURCE_MULTIPLE", W, "Network has several sources; the first is used", nid)
        row = rows[0]
        eq = equiv.get(str(row.get("NodeId")), {})
        a, b, c = (
            _float(row.get(f"OperatingVoltage{p}")) or _float(eq.get(f"OperatingVoltage{i}"))
            for p, i in (("A", 1), ("B", 2), ("C", 3))
        )
        ops = (a, b, c) if a is not None and b is not None and c is not None else None
        impedance = None
        if eq:
            impedance = SourceImpedance(
                r1=_float(eq.get("FirstLevelR1")) or 0.0,
                x1=_float(eq.get("FirstLevelX1")) or 0.0,
                r0=_float(eq.get("FirstLevelR0")) or 0.0,
                x0=_float(eq.get("FirstLevelX0")) or 0.0,
            )
        return Source(
            id=str(row["DeviceNumber"]),
            node_id=str(row["NodeId"]),
            equipment_id=row.get("EquipmentId"),
            kvll=_float(eq.get("KVLL")) or 11.0,
            operating_kv_ln=ops,
            impedance=impedance,
        )

    def _nodes(self, rows: list[Row], transformer: CoordinateTransformer, nid: str) -> list[Node]:
        result: list[Node] = []
        projected: dict[int, tuple[float, float]] = {}
        for i, r in enumerate(rows):
            x, y = _float(r.get("X")), _float(r.get("Y"))
            if x is not None and y is not None and (x or y):
                projected[i] = (x, y)
        lonlats = dict(zip(projected, transformer.many_to_lonlat(projected.values()), strict=True))
        for i, row in enumerate(rows):
            node_id = str(row["NodeId"])
            if i not in lonlats:
                self.report.add("NODE_WITHOUT_COORDINATES", I, "Node has no coordinates", f"{nid}: {node_id}")
            if is_admin_placeholder(node_id):
                self.report.add(
                    "ADMIN_PLACEHOLDER_ID", I, "Placeholder identifier generated by CYME editing", node_id
                )
            result.append(Node(id=node_id, lonlat=lonlats.get(i)))
        return result

    def _sections(
        self, rows: list[Row], points: dict[Any, list[Row]], nid: str, transformer: CoordinateTransformer
    ) -> list[Section]:
        result: list[Section] = []
        for row in rows:
            sid = str(row["SectionId"])
            pts = sorted(points.get((nid, row["SectionId"]), []), key=lambda p: p.get("PointIndex") or 0)
            vertices = transformer.many_to_lonlat([(p["X"], p["Y"]) for p in pts if p.get("X") or p.get("Y")])
            phase = Phase.from_cyme(row.get("Phase"))
            if phase is Phase.NONE:
                self.report.add("SECTION_WITHOUT_PHASE", W, "Section has no phase", f"{nid}: {sid}")
            result.append(
                Section(
                    id=sid,
                    from_node=str(row["FromNodeId"]),
                    to_node=str(row["ToNodeId"]),
                    phase=phase,
                    vertices=vertices,
                )
            )
        return result

    def _devices(
        self,
        rows: list[Row],
        details: dict[DeviceType, dict[tuple[str, str], Row]],
        tags: dict[tuple[Any, Any, Any], str],
        nid: str,
    ) -> list[Device]:
        result: list[Device] = []
        for row in rows:
            number = str(row["DeviceNumber"])
            try:
                dtype = DeviceType.from_cyme(int(row["DeviceType"]))
            except (TypeError, ValueError):
                self.report.add(
                    "DEVICE_TYPE_UNSUPPORTED",
                    W,
                    "Unsupported CYME device type skipped",
                    f"{nid}: {number} (type {row.get('DeviceType')})",
                )
                continue
            detail = details.get(dtype, {}).get((nid, row["DeviceNumber"]))
            if detail is None:
                self.report.add(
                    "DEVICE_DETAIL_MISSING",
                    W,
                    "Section device has no detail record",
                    f"{nid}: {dtype.value} {number}",
                )
                detail = {}
            _, eq_column = DEVICE_TABLES[dtype]
            equipment_id = detail.get(eq_column) if eq_column else None
            closed = detail.get("ClosedPhase")
            state = SwitchState.CLOSED
            phase: Phase | None = None
            if dtype.is_switching and closed is not None:
                phase = Phase.from_cyme(closed)
                state = SwitchState.OPEN if phase is Phase.NONE else SwitchState.CLOSED
            attributes = {
                target: detail[col]
                for col, target in _DETAIL_ATTRIBUTES.get(dtype, {}).items()
                if detail.get(col) not in (None, "")
            }
            length = _float(detail.get("Length")) if dtype.is_conductor else None
            result.append(
                Device(
                    id=number,
                    type=dtype,
                    section_id=str(row["SectionId"]),
                    location=DeviceLocation.from_cyme(row.get("Location")),
                    equipment_id=str(equipment_id) if equipment_id else None,
                    phase=phase,
                    state=state,
                    length_m=length,
                    normal_feeding_node=detail.get("NormalFeedingNodeId") or None,
                    label=tags.get((nid, row["DeviceType"], row["DeviceNumber"])),
                    attributes=attributes,
                )
            )
        return result

    def _loads(self, rows: list[Row]) -> list[CustomerLoad]:
        result: list[CustomerLoad] = []
        for row in rows:
            kva, pf = _kva_and_pf(row, self.report)
            result.append(
                CustomerLoad(
                    device_id=str(row["DeviceNumber"]),
                    customer_id=str(row.get("CustomerNumber") or row["DeviceNumber"]),
                    consumer_class=str(row.get("ConsumerClassId") or "MIX"),
                    kva=round(kva, 4),
                    power_factor_pct=round(pf, 3),
                    phase=Phase.from_cyme(row.get("Phase")) if row.get("Phase") else Phase.ABC,
                    load_year=row.get("LoadYear"),
                )
            )
        return result

    # ------------------------------------------------------------------ checks
    def _check_equipment(self, networks: list[FeederNetwork]) -> None:
        for net in networks:
            for d in net.devices:
                if d.type is DeviceType.SPOT_LOAD or d.type.is_der:
                    continue
                if not d.equipment_id:
                    self.report.add(
                        "DEVICE_WITHOUT_EQUIPMENT",
                        W,
                        "Device has no equipment id",
                        f"{net.feeder_code}: {d.uid}",
                    )
                    continue
                if d.equipment_id.upper() in PLACEHOLDER_EQUIPMENT or "0/0" in d.equipment_id:
                    self.report.add(
                        "PLACEHOLDER_EQUIPMENT",
                        W,
                        "Placeholder equipment id used (DEFAULT, NA, XMER, 0/0 kV)",
                        f"{d.type.value}:{d.equipment_id}",
                    )
                etype = EquipmentType.for_device(d.type)
                if self.library is not None and etype and (etype, d.equipment_id) not in self.library:
                    self.report.add(
                        "EQUIPMENT_NOT_IN_LIBRARY",
                        E,
                        "Equipment id not found in the library",
                        f"{d.type.value}:{d.equipment_id}",
                    )

    def _count(self, hierarchy: Hierarchy, networks: list[FeederNetwork]) -> None:
        c = self.report.counts
        c["divisions"] = len(hierarchy.divisions)
        c["substations"] = len(hierarchy.substations)
        c["feeders"] = len(hierarchy.feeders)
        c["nodes"] = sum(len(n.nodes) for n in networks)
        c["sections"] = sum(len(n.sections) for n in networks)
        c["devices"] = sum(len(n.devices) for n in networks)
        c["customer_loads"] = sum(len(n.loads) for n in networks)
        for dtype, count in Counter(d.type.value for n in networks for d in n.devices).items():
            c[f"devices.{dtype}"] = count
