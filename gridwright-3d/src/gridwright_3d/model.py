"""What a scene is made from: the parts of the platform's networks, grid model and equipment library that 3D needs.

Field names are those of the platform (docs/nahb-schema); everything else in a record is ignored, so the platform can
grow without a change here.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

LonLat = tuple[float, float]


class _Record(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Node(_Record):
    id: str
    lonlat: LonLat | None = None
    structure_id: str | None = None


class Section(_Record):
    id: str
    from_node: str
    to_node: str
    phase: str | None = "ABC"
    vertices: list[LonLat] = Field(default_factory=list)


class Device(_Record):
    id: str
    type: str
    section_id: str
    location: str = "body"  # from | body | to: where on its section
    equipment_id: str | None = None
    phase: str | None = None
    state: str = "closed"
    length_m: float | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)


class Source(_Record):
    node_id: str
    kvll: float | None = None


class Network(_Record):
    feeder_code: str
    head_node_id: str | None = None
    source: Source | None = None
    nodes: list[Node] = Field(default_factory=list)
    sections: list[Section] = Field(default_factory=list)
    devices: list[Device] = Field(default_factory=list)


class Structure(_Record):
    id: str
    kind: str = "pole"
    lonlat: LonLat
    ground_elevation_m: float | None = None
    height_m: float | None = None
    material: str | None = None
    shape: str | None = None
    strength_dan: float | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)


class LvSegment(_Record):
    id: str
    feeder_code: str = ""
    transformer_id: str = ""
    phase: str | None = "ABC"
    equipment_id: str | None = None
    length_m: float = 0.0
    path: list[LonLat] = Field(default_factory=list)
    underground: bool = False
    from_node: str
    to_node: str
    from_structure: str | None = None
    to_structure: str | None = None


class HvLine(_Record):
    id: str
    name: str = ""
    nominal_kv: float | None = None


class HvSegment(_Record):
    id: str
    line_id: str = ""
    phase: str | None = "ABC"
    equipment_id: str | None = None
    path: list[LonLat] = Field(default_factory=list)
    underground: bool = False
    from_node: str
    to_node: str
    from_structure: str | None = None
    to_structure: str | None = None


class PowerTransformer(_Record):
    id: str
    substation_code: str = ""
    name: str | None = None
    lonlat: LonLat | None = None
    primary_kv: float | None = None
    secondary_kv: float | None = None
    rated_mva: float | None = None
    forced_mva: list[float] = Field(default_factory=list)
    primary_node: str | None = None
    secondary_node: str | None = None


class SubstationEquipment(_Record):
    id: str
    substation_code: str = ""
    kind: str  # busbar | bay | breaker | disconnector | switch | fuse | capacitor_bank
    name: str | None = None
    nominal_kv: float | None = None
    lonlat: LonLat | None = None
    from_node: str | None = None
    to_node: str | None = None
    state: str = "closed"
    rated_current_a: float | None = None


class Grid(_Record):
    structures: list[Structure] = Field(default_factory=list)
    power_transformers: list[PowerTransformer] = Field(default_factory=list)
    substation_equipment: list[SubstationEquipment] = Field(default_factory=list)
    lv_segments: list[LvSegment] = Field(default_factory=list)
    hv_lines: list[HvLine] = Field(default_factory=list)
    hv_segments: list[HvSegment] = Field(default_factory=list)


class Equipment(_Record):
    id: str
    type: str = ""
    phases: int | None = None
    rated_kv: float | None = None
    rated_kva: float | None = None
    params: dict[str, Any] = Field(default_factory=dict)


class SceneRequest(_Record):
    """One or more feeders with the grid around them. The same content gives the same scene."""

    name: str | None = None
    networks: list[Network] = Field(min_length=1)
    grid: Grid = Field(default_factory=Grid)
    equipment: list[Equipment] = Field(default_factory=list)
