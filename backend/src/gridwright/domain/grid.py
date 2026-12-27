"""The grid around the feeders: what sits above them, below them and what carries them.

A :class:`~gridwright.domain.network.FeederNetwork` is the medium-voltage network a planner edits. This module holds
the rest of the utility's network as reference data:

* above the feeder: power transformers, busbars, bays, switchgear and capacitor banks of a substation, and the
  high-voltage lines between substations;
* below the distribution transformers: the low-voltage lines and the load at each of their nodes;
* what carries the conductors: poles, towers and other structures, with their height and ground elevation;
* the daily load curves of customer classes and feeders.

Class names follow IEC CIM (61970-301, 61968-11); :data:`CIM_CLASS` gives the exact class of each record. Positions
are WGS84 longitude/latitude (EPSG:4326), elevations metres above the EGM2008 geoid. The height of a pole is its total
length, with the part in the ground; the height of a tower is the visible one.
Records carry no customer identifiers: loads are totals per node, phase and customer class.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from gridwright.domain.enums import Phase, SwitchState
from gridwright.domain.geometry import LonLat

StructureKind = Literal["pole", "tower", "underground", "platform", "line_joint", "other"]
SubstationEquipmentKind = Literal[
    "busbar", "bay", "breaker", "disconnector", "switch", "fuse", "capacitor_bank"
]
DayType = Literal["workday", "saturday", "sunday"]
#: High-voltage lines count as near feeders up to this many degrees outside the rectangle around them (about 200 m).
NEARBY_DEG = 0.002

CIM_CLASS: dict[str, str] = {
    "pole": "Pole",
    "tower": "Tower",
    "underground": "UndergroundStructure",
    "platform": "Structure",
    "line_joint": "Structure",
    "other": "Structure",
    "busbar": "BusbarSection",
    "bay": "Bay",
    "breaker": "Breaker",
    "disconnector": "Disconnector",
    "switch": "LoadBreakSwitch",
    "fuse": "Fuse",
    "capacitor_bank": "LinearShuntCompensator",
    "power_transformer": "PowerTransformer",
    "hv_line": "Line",
    "hv_segment": "ACLineSegment",
    "lv_segment": "ACLineSegment",
    "lv_load": "EnergyConsumer",
    "load_profile": "ConformLoadSchedule",
}


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attributes: dict[str, Any] = Field(default_factory=dict)


class Structure(_Record):
    """A pole, tower or other support. Shared by every circuit it carries."""

    id: str = Field(min_length=1)
    kind: StructureKind = "pole"
    lonlat: LonLat
    ground_elevation_m: float | None = Field(default=None, description="Ground level above the geoid")
    height_m: float | None = Field(
        default=None, gt=0, description="Total length of a pole, visible height of a tower"
    )
    material: str | None = None
    shape: str | None = None
    strength_dan: float | None = Field(default=None, gt=0, description="Rated top load in daN")


class PowerTransformer(_Record):
    """A substation transformer. Percent values are on ``rated_mva``."""

    id: str = Field(min_length=1)
    substation_code: str
    name: str | None = None
    equipment_id: str | None = Field(default=None, description="Datasheet in the equipment library")
    lonlat: LonLat | None = None
    primary_kv: float = Field(gt=0)
    secondary_kv: float = Field(gt=0)
    tertiary_kv: float | None = None
    rated_mva: float = Field(gt=0, description="Natural cooling rating")
    forced_mva: tuple[float, ...] = Field(default=(), description="Ratings with forced cooling stages")
    vector_group: str | None = None
    r_pct: float | None = None
    x_pct: float | None = None
    no_load_loss_kw: float | None = None
    primary_bus: str | None = None
    secondary_bus: str | None = None
    primary_node: str | None = None
    secondary_node: str | None = None
    in_service: bool = True


class SubstationEquipment(_Record):
    """A busbar, bay, switching device or capacitor bank inside a substation."""

    id: str = Field(min_length=1)
    substation_code: str
    kind: SubstationEquipmentKind
    name: str | None = None
    nominal_kv: float | None = None
    lonlat: LonLat | None = None
    from_node: str | None = None
    to_node: str | None = None
    state: SwitchState = SwitchState.CLOSED
    rated_current_a: float | None = None


class HvLine(_Record):
    """A high-voltage circuit between substations (or from the transmission grid)."""

    id: str = Field(min_length=1)
    name: str
    nominal_kv: float
    substation_codes: tuple[str, ...] = ()


class _Span(_Record):
    """A stretch of conductors between two supports; ``path`` holds every point including both ends."""

    id: str = Field(min_length=1)
    phase: Phase = Phase.ABC
    equipment_id: str | None = None
    length_m: float = Field(ge=0)
    path: list[LonLat] = Field(min_length=2)
    underground: bool = False
    from_node: str
    to_node: str
    from_structure: str | None = None
    to_structure: str | None = None


class HvSegment(_Span):
    line_id: str


class LvSegment(_Span):
    feeder_code: str
    transformer_id: str = Field(description="Distribution transformer (device id) that feeds it")


class LvLoad(_Record):
    """The load of one customer class on one phase set at a low-voltage node."""

    feeder_code: str
    transformer_id: str
    node: str
    consumer_class: str
    phase: Phase = Phase.ABC
    customers: int = Field(default=0, ge=0)
    energy_kwh_year: float = Field(default=0.0, ge=0)
    kva: float = Field(default=0.0, ge=0, description="At the feeder's peak")
    generation_kw: float = Field(default=0.0, ge=0, description="Installed generation behind the meters")
    structure_id: str | None = None


class LoadProfile(_Record):
    """Load over one day in equal steps, as a fraction of the profile's own daily maximum."""

    owner_kind: Literal["consumer_class", "feeder"]
    owner: str
    day_type: DayType
    values: list[float] = Field(min_length=24)

    def hourly(self) -> list[float]:
        """24 hourly means."""
        step = len(self.values) // 24
        return [round(sum(self.values[h * step : (h + 1) * step]) / step, 5) for h in range(24)]


class GridModel(BaseModel):
    """Any part of the grid around the feeders."""

    model_config = ConfigDict(extra="forbid")

    structures: list[Structure] = Field(default_factory=list)
    power_transformers: list[PowerTransformer] = Field(default_factory=list)
    substation_equipment: list[SubstationEquipment] = Field(default_factory=list)
    hv_lines: list[HvLine] = Field(default_factory=list)
    hv_segments: list[HvSegment] = Field(default_factory=list)
    lv_segments: list[LvSegment] = Field(default_factory=list)
    lv_loads: list[LvLoad] = Field(default_factory=list)
    load_profiles: list[LoadProfile] = Field(default_factory=list)

    def counts(self) -> dict[str, int]:
        return {name: len(getattr(self, name)) for name in type(self).model_fields}

    @property
    def is_empty(self) -> bool:
        return not any(self.counts().values())

    def for_substation(self, code: str) -> GridModel:
        """Equipment inside the substation and the HV lines that reach it."""
        lines = [ln for ln in self.hv_lines if code in ln.substation_codes]
        return self._with_structures(
            GridModel(
                power_transformers=[t for t in self.power_transformers if t.substation_code == code],
                substation_equipment=[e for e in self.substation_equipment if e.substation_code == code],
                hv_lines=lines,
                hv_segments=[s for s in self.hv_segments if s.line_id in {ln.id for ln in lines}],
            )
        )

    def for_feeder(self, code: str, structure_ids: Iterable[str] = ()) -> GridModel:
        """The LV network and load curve of a feeder, with every structure it (or ``structure_ids``) uses."""
        return self._with_structures(
            GridModel(
                lv_segments=[s for s in self.lv_segments if s.feeder_code == code],
                lv_loads=[ld for ld in self.lv_loads if ld.feeder_code == code],
                load_profiles=[
                    p for p in self.load_profiles if p.owner_kind == "consumer_class" or p.owner == code
                ],
            ),
            structure_ids,
        )

    def around(
        self, nodes: Mapping[str, Iterable[tuple[LonLat | None, str | None]]], substations: set[str]
    ) -> GridModel:
        """What stands around some feeders: their low-voltage lines, the substations that feed them, the high-voltage
        lines that pass, and what carries them. No loads. ``nodes``: by feeder, the place and structure of each node."""
        placed = [(at, s) for of_feeder in nodes.values() for at, s in of_feeder]
        lons, lats = [at[0] for at, _ in placed if at], [at[1] for at, _ in placed if at]
        near: set[str] = set()
        if lons:
            west, east = min(lons) - NEARBY_DEG, max(lons) + NEARBY_DEG
            south, north = min(lats) - NEARBY_DEG, max(lats) + NEARBY_DEG
            near = {
                s.id for s in self.structures if west <= s.lonlat[0] <= east and south <= s.lonlat[1] <= north
            }
        segments = [s for s in self.hv_segments if s.from_structure in near or s.to_structure in near]
        passing = {s.line_id for s in segments}
        return self._with_structures(
            GridModel(
                lv_segments=[s for s in self.lv_segments if s.feeder_code in nodes],
                power_transformers=[t for t in self.power_transformers if t.substation_code in substations],
                substation_equipment=[
                    e for e in self.substation_equipment if e.substation_code in substations
                ],
                hv_lines=[ln for ln in self.hv_lines if ln.id in passing],
                hv_segments=segments,
            ),
            (s for _, s in placed if s),
        )

    def upper(self) -> GridModel:
        """The grid above the feeders: substations and HV lines, without structures."""
        return GridModel(
            power_transformers=self.power_transformers,
            substation_equipment=self.substation_equipment,
            hv_lines=self.hv_lines,
            hv_segments=self.hv_segments,
        )

    def _with_structures(self, part: GridModel, extra: Iterable[str] = ()) -> GridModel:
        wanted = {*extra, *part.structure_ids()}
        part.structures = [s for s in self.structures if s.id in wanted]
        return part

    def structure_ids(self) -> set[str]:
        """Structures the segments and loads of this model refer to."""
        spans: list[HvSegment | LvSegment] = [*self.hv_segments, *self.lv_segments]
        ids = {i for s in spans for i in (s.from_structure, s.to_structure) if i}
        return ids | {ld.structure_id for ld in self.lv_loads if ld.structure_id}

    def reference_errors(self) -> list[str]:
        """Duplicate ids and references to missing records inside this model."""
        errors: list[str] = []
        for name in ("structures", "power_transformers", "substation_equipment", "hv_lines", "hv_segments", "lv_segments"):  # fmt: skip
            seen: set[str] = set()
            for record in getattr(self, name):
                if record.id in seen:
                    errors.append(f"duplicate {name} id {record.id!r}")
                seen.add(record.id)
        lines = {ln.id for ln in self.hv_lines}
        errors += [
            f"HV segment {s.id!r} references unknown line {s.line_id!r}"
            for s in self.hv_segments
            if s.line_id not in lines
        ]
        known = {s.id for s in self.structures}
        errors += [f"structure {i!r} is referenced but missing" for i in sorted(self.structure_ids() - known)]
        return errors


def record_key(record: Any) -> tuple[Any, ...]:
    """What identifies a record within its list."""
    if isinstance(record, LvLoad):
        return (record.feeder_code, record.transformer_id, record.node, record.consumer_class, record.phase)
    if isinstance(record, LoadProfile):
        return (record.owner_kind, record.owner, record.day_type)
    return (record.id,)


def merge_grids(parts: Iterable[GridModel]) -> GridModel:
    """One model with every record once; later parts win."""
    merged: dict[str, dict[tuple[Any, ...], Any]] = {name: {} for name in GridModel.model_fields}
    for part in parts:
        for name, records in merged.items():
            records.update({record_key(r): r for r in getattr(part, name)})
    return GridModel(**{name: list(records.values()) for name, records in merged.items()})
