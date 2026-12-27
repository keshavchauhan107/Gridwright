"""The grid around the feeders as IEC CIM: hierarchy, substations, HV lines, LV networks and structures.

:func:`grid_to_cim` complements :func:`gridwright.cim.mapping.feeder_to_cim` (one feeder's medium-voltage network).
Both derive an object's mRID from its platform id, so the documents of a substation and of its feeders can be merged:
a Substation, BaseVoltage or AssetInfo has the same mRID in each.

=====================================  ==========================================================================
Platform record                        CIM objects
=====================================  ==========================================================================
region, sub-region, substation         GeographicalRegion, SubGeographicalRegion, Substation (with Location)
voltage inside a substation            VoltageLevel, BaseVoltage
power transformer                      PowerTransformer with one PowerTransformerEnd per winding
busbar, bay, switchgear, capacitors    BusbarSection, Bay, Breaker / Disconnector / ..., LinearShuntCompensator
HV line and its spans                  Line containing ACLineSegments
LV span, LV load                       ACLineSegment, EnergyConsumer in the Feeder that supplies them
pole, tower, underground structure     Pole, Tower, UndergroundStructure (assets with a Location)
=====================================  ==========================================================================
"""

from __future__ import annotations

from typing import Any

from gridwright.cim.mapping import WGS84_URN, CimModel, CimObject, asset_attributes, mrid, series_impedance
from gridwright.domain.enums import EquipmentType, SwitchState
from gridwright.domain.equipment import EquipmentLibrary
from gridwright.domain.geometry import LonLat
from gridwright.domain.grid import CIM_CLASS, GridModel, HvSegment, LvSegment, Structure
from gridwright.domain.hierarchy import Hierarchy

_SWITCHES = frozenset({"breaker", "disconnector", "switch", "fuse"})
# StructureMaterialKind has four values; every other material is "other", with the source's word beside it.
_MATERIAL_KIND = {
    "concrete": "concrete",
    "light_concrete": "concrete",
    "steel": "steel",
    "iron": "steel",
    "metal": "steel",
    "wood": "wood",
}


class _GridBuilder:
    def __init__(self, hierarchy: Hierarchy, grid: GridModel, library: EquipmentLibrary) -> None:
        self.hierarchy, self.grid, self.library = hierarchy, grid, library
        self.objects: dict[str, CimObject] = {}

    def add(self, obj: CimObject) -> str:
        self.objects.setdefault(obj.mrid, obj)
        return obj.mrid

    # ------------------------------------------------------------------ shared objects
    def base_voltage(self, kv: float) -> str:
        return self.add(
            CimObject(
                mrid=mrid("BaseVoltage", f"{kv:g}"),
                cls="BaseVoltage",
                name=f"{kv:g} kV",
                attributes={"nominalVoltage": kv},
            )
        )

    def location(self, owner: str, points: list[LonLat], elevations: list[float] | None = None) -> str:
        crs = self.add(
            CimObject(mrid=mrid("crs", WGS84_URN), cls="CoordinateSystem", attributes={"crsUrn": WGS84_URN})
        )
        rows = (
            [[*p, z] for p, z in zip(points, elevations, strict=True)]
            if elevations
            else [list(p) for p in points]
        )
        return self.add(
            CimObject(
                mrid=f"{owner}-L",
                cls="Location",
                attributes={"positionPoints": rows},
                refs={"CoordinateSystem": crs},
            )
        )

    def node(self, node_id: str, container: str, scope: str = "grid") -> str:
        """``scope`` is the feeder code for its nodes: the same mRID as in the feeder's own document."""
        return self.add(
            CimObject(
                mrid=mrid(scope, "node", node_id),
                cls="ConnectivityNode",
                name=node_id,
                refs={"ConnectivityNodeContainer": container},
            )
        )

    def terminal(self, equipment: str, seq: int, node: str, phases: str = "ABC") -> str:
        return self.add(
            CimObject(
                mrid=f"{equipment}-T{seq}",
                cls="Terminal",
                attributes={"sequenceNumber": seq, "phases": phases, "connected": True},
                refs={"ConductingEquipment": equipment, "ConnectivityNode": node},
            )
        )

    def substation(self, code: str) -> str:
        return mrid("substation", code)

    def voltage_level(self, code: str, kv: float) -> str:
        return self.add(
            CimObject(
                mrid=mrid("VoltageLevel", code, f"{kv:g}"),
                cls="VoltageLevel",
                name=f"{code} {kv:g} kV",
                refs={"Substation": self.substation(code), "BaseVoltage": self.base_voltage(kv)},
            )
        )

    def feeder(self, code: str) -> str:
        found = self.hierarchy.feeder(code)
        refs: dict[str, str | list[str]] = {}
        if found is not None and self.hierarchy.substation(found.substation_code):
            refs["NormalEnergizingSubstation"] = self.substation(found.substation_code)
        return self.add(
            CimObject(mrid=mrid("feeder", code), cls="Feeder", name=found.name if found else code, refs=refs)
        )

    # ------------------------------------------------------------------ records
    def upper_hierarchy(self) -> None:
        for region in self.hierarchy.regions:
            self.add(CimObject(mrid=mrid("region", region.code), cls="GeographicalRegion", name=region.name))
        for sub in self.hierarchy.sub_regions:
            self.add(
                CimObject(
                    mrid=mrid("sub_region", sub.code),
                    cls="SubGeographicalRegion",
                    name=sub.name,
                    refs={"Region": mrid("region", sub.region_code)},
                )
            )
        for station in self.hierarchy.substations:
            me = self.substation(station.code)
            refs: dict[str, str | list[str]] = {"Region": mrid("sub_region", station.sub_region_code)}
            if station.location:
                refs["Location"] = self.location(me, [station.location])
            self.add(
                CimObject(
                    mrid=me,
                    cls="Substation",
                    name=station.name,
                    source=f"substation:{station.code}",
                    refs=refs,
                )
            )

    def power_transformers(self) -> None:
        for t in self.grid.power_transformers:
            me = mrid("power_transformer", t.id)
            home = self.substation(t.substation_code)
            refs: dict[str, str | list[str]] = {"EquipmentContainer": home}
            if t.lonlat:
                refs["Location"] = self.location(me, [t.lonlat])
            ends = []
            windings = [(t.primary_kv, t.primary_node), (t.secondary_kv, t.secondary_node)]
            if t.tertiary_kv:
                windings.append((t.tertiary_kv, None))
            for number, (kv, node) in enumerate(windings, start=1):
                level = self.voltage_level(t.substation_code, kv)
                attributes: dict[str, Any] = {"endNumber": number, "ratedU": kv, "ratedS": t.rated_mva * 1000}
                if number == 1:  # series impedance on the first winding, ohm at its voltage
                    base = kv * kv / t.rated_mva
                    attributes["r"] = round(t.r_pct / 100 * base, 6) if t.r_pct is not None else None
                    attributes["x"] = round(t.x_pct / 100 * base, 6) if t.x_pct is not None else None
                ends.append(
                    self.add(
                        CimObject(
                            mrid=f"{me}-E{number}",
                            cls="PowerTransformerEnd",
                            attributes=attributes,
                            refs={
                                "PowerTransformer": me,
                                "Terminal": self.terminal(
                                    me, number, self.node(node or f"{t.id}-{number}", level)
                                ),
                                "BaseVoltage": self.base_voltage(kv),
                            },
                        )
                    )
                )
            refs["PowerTransformerEnd"] = ends
            self.add(
                CimObject(
                    mrid=me,
                    cls="PowerTransformer",
                    name=t.name or t.id,
                    source=f"power_transformer:{t.id}",
                    attributes={"normallyInService": t.in_service, "vectorGroup": t.vector_group},
                    refs=refs,
                )
            )

    def substation_equipment(self) -> None:
        for e in self.grid.substation_equipment:
            me = mrid("substation_equipment", e.id)
            home = self.substation(e.substation_code)
            level = self.voltage_level(e.substation_code, e.nominal_kv) if e.nominal_kv else home
            cls = CIM_CLASS[e.kind]
            if cls == "Bay":
                refs: dict[str, str | list[str]] = {"VoltageLevel" if level != home else "Substation": level}
                self.add(CimObject(mrid=me, cls=cls, name=e.name or e.id, refs=refs))
                continue
            refs = {"EquipmentContainer": level}
            if e.nominal_kv:
                refs["BaseVoltage"] = self.base_voltage(e.nominal_kv)
            if e.lonlat:
                refs["Location"] = self.location(me, [e.lonlat])
            attributes: dict[str, Any] = {"normallyInService": True}
            if e.kind in _SWITCHES:
                attributes |= {
                    "normalOpen": e.state is SwitchState.OPEN,
                    "open": e.state is SwitchState.OPEN,
                    "ratedCurrent": e.rated_current_a,
                }
            self.terminal(me, 1, self.node(e.from_node or e.id, level))
            if e.kind in _SWITCHES:
                self.terminal(me, 2, self.node(e.to_node or f"{e.id}-2", level))
            self.add(
                CimObject(
                    mrid=me,
                    cls=cls,
                    name=e.name or e.id,
                    source=f"substation_equipment:{e.id}",
                    attributes=attributes,
                    refs=refs,
                )
            )

    def conductor_info(self, equipment_id: str | None, underground: bool) -> str | None:
        etype = EquipmentType.CABLE if underground else EquipmentType.OVERHEAD_LINE
        item = self.library.get(etype, equipment_id) if equipment_id else None
        if item is None:
            return None
        return self.add(
            CimObject(
                mrid=mrid("AssetInfo", etype.value, item.id),
                cls="CableInfo" if underground else "OverheadWireInfo",
                name=item.id,
                source=f"equipment:{etype.value}:{item.id}",
                attributes=asset_attributes(item),
            )
        )

    def span(self, s: HvSegment | LvSegment, kind: str, container: str, kv: float | None, scope: str) -> None:
        me = mrid(kind, s.id)
        refs: dict[str, str | list[str]] = {
            "EquipmentContainer": container,
            "Location": self.location(me, list(s.path)),
        }
        if kv:
            refs["BaseVoltage"] = self.base_voltage(kv)
        if info := self.conductor_info(s.equipment_id, s.underground):
            refs["AssetDatasheet"] = info
        etype = EquipmentType.CABLE if s.underground else EquipmentType.OVERHEAD_LINE
        item = self.library.get(etype, s.equipment_id) if s.equipment_id else None
        self.terminal(me, 1, self.node(s.from_node, container, scope), s.phase.value)
        self.terminal(me, 2, self.node(s.to_node, container, scope), s.phase.value)
        self.add(
            CimObject(
                mrid=me,
                cls="ACLineSegment",
                name=s.id,
                source=f"{kind}:{s.id}",
                attributes={
                    "length": s.length_m,
                    "normallyInService": True,
                    **series_impedance(item, s.length_m),
                },
                refs=refs,
            )
        )

    def hv_lines(self) -> None:
        kv = {}
        for line in self.grid.hv_lines:
            kv[line.id] = line.nominal_kv
            self.add(
                CimObject(
                    mrid=mrid("hv_line", line.id), cls="Line", name=line.name, source=f"hv_line:{line.id}"
                )
            )
        for s in self.grid.hv_segments:
            self.span(s, "hv_segment", mrid("hv_line", s.line_id), kv.get(s.line_id), "grid")

    def lv_network(self) -> None:
        for s in self.grid.lv_segments:
            item = next(
                (
                    e
                    for t in (EquipmentType.CABLE, EquipmentType.OVERHEAD_LINE)
                    if s.equipment_id and (e := self.library.get(t, s.equipment_id))
                ),
                None,
            )
            kv = item.rated_kv if item else None
            self.span(s, "lv_segment", self.feeder(s.feeder_code), kv, s.feeder_code)
        for ld in self.grid.lv_loads:
            me = mrid(
                "lv_load", ld.feeder_code, ld.transformer_id, ld.node, ld.consumer_class, ld.phase.value
            )
            home = self.feeder(ld.feeder_code)
            self.terminal(me, 1, self.node(ld.node, home, ld.feeder_code), ld.phase.value)
            self.add(
                CimObject(
                    mrid=me,
                    cls="EnergyConsumer",
                    name=f"{ld.node} {ld.consumer_class}",
                    attributes={"p": ld.kva, "customerCount": ld.customers, "normallyInService": True},
                    refs={"EquipmentContainer": home},
                )
            )

    def structures(self) -> None:
        carried: dict[str, list[str]] = {}
        for kind, spans in (("hv_segment", self.grid.hv_segments), ("lv_segment", self.grid.lv_segments)):
            for s in spans:
                for structure in {s.from_structure, s.to_structure} - {None}:
                    carried.setdefault(str(structure), []).append(mrid(kind, s.id))
        for item in self.grid.structures:
            self.structure(item, sorted(carried.get(item.id, [])))

    def structure(self, item: Structure, carries: list[str]) -> None:
        me = mrid("structure", item.id)
        kind = _MATERIAL_KIND.get(item.material or "", "other") if item.material else None
        # A pole is known by its length, buried part included; how deep it stands is not in the data.
        size = "length" if item.kind == "pole" else "height"
        height = [item.ground_elevation_m] if item.ground_elevation_m is not None else None
        refs: dict[str, str | list[str]] = {"Location": self.location(me, [item.lonlat], height)}
        if carries:
            refs["PowerSystemResources"] = carries
        self.add(
            CimObject(
                mrid=me,
                cls=CIM_CLASS[item.kind],
                name=item.id,
                source=f"structure:{item.id}",
                attributes={
                    size: item.height_m,
                    "materialKind": kind,
                    "material": item.material if kind == "other" else None,
                    "shape": item.shape,
                    "ratedLoad": item.strength_dan * 10 if item.strength_dan else None,  # N at the top
                },
                refs=refs,
            )
        )

    def build(self, name: str) -> CimModel:
        self.upper_hierarchy()
        self.power_transformers()
        self.substation_equipment()
        self.hv_lines()
        self.lv_network()
        self.structures()
        return CimModel(feeder_code=name, objects=list(self.objects.values()))


def grid_to_cim(
    hierarchy: Hierarchy, grid: GridModel, library: EquipmentLibrary, name: str = "GRID"
) -> CimModel:
    """CIM model of the hierarchy and of the part of the grid in ``grid``; ``name`` labels the document."""
    return _GridBuilder(hierarchy, grid, library).build(name)
