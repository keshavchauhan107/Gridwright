"""Feeder network model: nodes, sections, devices, loads and the feeding source.

The model follows the CYME section/device structure, which the source data and the utility's
planners already use:

* A **section** is an edge between two nodes with a phase set.
* **Devices** sit on a section, at its body (conductor), its from-end or its to-end.
* Conductors (cables, overhead lines, busbar jumpers) carry the length of the section.
* A **spot load** device carries one or more customer loads.
* **DER** devices (``pv``, ``bess``, ``generator``) are shunt devices at a node, normally at the ``to`` end of a
  short section of their own; their ratings are attributes (``kw``, ``kva``, ``pf``, ...: :mod:`gridwright.domain.der`).
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from gridwright.domain.enums import DeviceLocation, DeviceType, Phase, SwitchState
from gridwright.domain.geometry import LonLat


class Node(BaseModel):
    """A connectivity node. ``lonlat`` is its map position (EPSG:4326); where it is drawn on the single-line
    diagram is kept in the separate SLD document (:mod:`gridplan.sld`)."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    lonlat: LonLat | None = Field(default=None, description="Map position, WGS84 [lon, lat] (EPSG:4326)")
    label: str | None = None
    structure_id: str | None = Field(
        default=None,
        description="Pole, tower or other support at the node (gridwright.domain.grid.Structure)",
    )

    @model_validator(mode="before")
    @classmethod
    def _drop_legacy(cls, data: Any) -> Any:
        # .nahb 1.0 kept a schematic position on each node; the SLD document replaces it.
        if isinstance(data, dict) and "schematic_xy" in data:
            data = {k: v for k, v in data.items() if k != "schematic_xy"}
        return data


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    from_node: str
    to_node: str
    phase: Phase = Phase.ABC
    vertices: list[LonLat] = Field(
        default_factory=list, description="Intermediate map polyline points, WGS84 [lon, lat] (EPSG:4326)"
    )


class Device(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, description="Device number, unique per device type within a feeder")
    type: DeviceType
    section_id: str
    location: DeviceLocation = DeviceLocation.BODY
    equipment_id: str | None = None
    phase: Phase | None = Field(default=None, description="Closed phases of switching devices")
    state: SwitchState = SwitchState.CLOSED
    length_m: float | None = Field(default=None, ge=0, description="Conductor length")
    normal_feeding_node: str | None = None
    label: str | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)

    @property
    def uid(self) -> str:
        return f"{self.type.value}:{self.id}"

    @property
    def is_open(self) -> bool:
        return self.state is SwitchState.OPEN


class CustomerLoad(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device_id: str
    customer_id: str
    consumer_class: str = "MIX"
    kva: float = Field(ge=0)
    power_factor_pct: float = Field(default=90.0, ge=0, le=100)
    phase: Phase = Phase.ABC
    load_year: int | None = None
    customers: int | None = Field(
        default=None, ge=0, description="Number of customers when the record is a total"
    )
    energy_kwh_year: float | None = Field(default=None, ge=0, description="Metered energy in load_year")


class SourceImpedance(BaseModel):
    model_config = ConfigDict(extra="forbid")

    r1: float = 0.0
    x1: float = 0.0
    r0: float = 0.0
    x0: float = 0.0


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    node_id: str
    equipment_id: str | None = None
    kvll: float = 11.0
    frequency_hz: float = Field(default=50.0, gt=0, description="Nominal system frequency")
    operating_kv_ln: tuple[float, float, float] | None = None
    impedance: SourceImpedance | None = None


class FeederNetwork(BaseModel):
    """The full electrical content of one feeder."""

    model_config = ConfigDict(extra="forbid")

    feeder_code: str
    head_node_id: str
    source: Source | None = None
    nodes: list[Node] = Field(default_factory=list)
    sections: list[Section] = Field(default_factory=list)
    devices: list[Device] = Field(default_factory=list)
    loads: list[CustomerLoad] = Field(default_factory=list)

    # ------------------------------------------------------------------ queries
    def devices_on(self, section_id: str) -> list[Device]:
        return [d for d in self.devices if d.section_id == section_id]

    def devices_of_type(self, device_type: DeviceType) -> list[Device]:
        return [d for d in self.devices if d.type is device_type]

    def section_length_m(self, section_id: str) -> float:
        return sum(d.length_m or 0.0 for d in self.devices_on(section_id) if d.type.is_conductor)

    def reference_errors(self) -> list[str]:
        """Dangling references and duplicate ids (rules TOPO-004 / integrity)."""
        errors: list[str] = []
        node_ids = [n.id for n in self.nodes]
        section_ids = [s.id for s in self.sections]
        errors += [f"duplicate node id {i!r}" for i, n in Counter(node_ids).items() if n > 1]
        errors += [f"duplicate section id {i!r}" for i, n in Counter(section_ids).items() if n > 1]
        errors += [
            f"duplicate device {u!r}" for u, n in Counter(d.uid for d in self.devices).items() if n > 1
        ]
        nodes, sections = set(node_ids), set(section_ids)
        if self.head_node_id not in nodes:
            errors.append(f"head node {self.head_node_id!r} is not a node of the feeder")
        for s in self.sections:
            if s.from_node not in nodes:
                errors.append(f"section {s.id!r} from-node {s.from_node!r} does not exist")
            if s.to_node not in nodes:
                errors.append(f"section {s.id!r} to-node {s.to_node!r} does not exist")
            if s.from_node == s.to_node:
                errors.append(f"section {s.id!r} starts and ends at the same node")
        errors += [
            f"device {d.uid!r} references unknown section {d.section_id!r}"
            for d in self.devices
            if d.section_id not in sections
        ]
        load_devices = {d.id for d in self.devices if d.type is DeviceType.SPOT_LOAD}
        errors += [
            f"customer load {ld.customer_id!r} references unknown spot load {ld.device_id!r}"
            for ld in self.loads
            if ld.device_id not in load_devices
        ]
        return errors

    def summary(self) -> dict[str, Any]:
        """Compact digest used by the UI and as LLM context (never the full graph)."""
        by_type = Counter(d.type.value for d in self.devices)
        transformers = self.devices_of_type(DeviceType.TRANSFORMER)
        der: dict[str, float] = {}
        for d in self.devices:
            kw = d.attributes.get("kw") if d.type.is_der else None
            if isinstance(kw, int | float) and not isinstance(kw, bool):
                der[d.type.value] = round(der.get(d.type.value, 0.0) + float(kw), 1)
        out: dict[str, Any] = {
            "feeder": self.feeder_code,
            "nodes": len(self.nodes),
            "sections": len(self.sections),
            "devices": dict(sorted(by_type.items())),
            "transformers": len(transformers),
            "open_points": sum(1 for d in self.devices if d.type.is_switching and d.is_open),
            "conductor_length_m": round(
                sum(d.length_m or 0.0 for d in self.devices if d.type.is_conductor), 1
            ),
            "connected_load_kva": round(sum(ld.kva for ld in self.loads), 1),
            "georeferenced_nodes": sum(1 for n in self.nodes if n.lonlat is not None),
        }
        if der:  # only feeders with DER carry the key
            out["der_kw"] = der
        return out
