"""Administrative and electrical hierarchy: circle > division > sub-division > substation > feeder."""

from __future__ import annotations

from collections import Counter

from pydantic import BaseModel, ConfigDict, Field

from gridwright.domain.enums import DesignStatus, NetworkMode
from gridwright.domain.geometry import LonLat

UNASSIGNED = "UNASSIGNED"


class _Entity(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str = Field(min_length=1, max_length=64, description="Unique code within its level")
    name: str = Field(min_length=1, max_length=200)
    aliases: tuple[str, ...] = ()


class Circle(_Entity):
    pass


class Division(_Entity):
    circle_code: str


class SubDivision(_Entity):
    division_code: str


class Substation(_Entity):
    sub_division_code: str
    voltage_primary_kv: float | None = None
    voltage_secondary_kv: float = 11.0
    location: LonLat | None = None
    source_equipment_ids: tuple[str, ...] = ()
    capacity_mva: float | None = None


class Feeder(_Entity):
    substation_code: str
    voltage_kv: float = 11.0
    mode: NetworkMode = NetworkMode.GEO
    status: DesignStatus = DesignStatus.DRAFT


class Hierarchy(BaseModel):
    """A complete hierarchy snapshot, as stored in a .nahb file."""

    model_config = ConfigDict(extra="forbid")

    circles: list[Circle] = Field(default_factory=list)
    divisions: list[Division] = Field(default_factory=list)
    sub_divisions: list[SubDivision] = Field(default_factory=list)
    substations: list[Substation] = Field(default_factory=list)
    feeders: list[Feeder] = Field(default_factory=list)

    def substation(self, code: str) -> Substation | None:
        return next((s for s in self.substations if s.code == code), None)

    def feeder(self, code: str) -> Feeder | None:
        return next((f for f in self.feeders if f.code == code), None)

    def feeders_of(self, substation_code: str) -> list[Feeder]:
        return [f for f in self.feeders if f.substation_code == substation_code]

    def integrity_errors(self) -> list[str]:
        """Return duplicate-code and parent-reference errors (rule HIER-001)."""
        errors: list[str] = []
        levels: tuple[tuple[str, list[_Entity]], ...] = (
            ("circle", list(self.circles)),
            ("division", list(self.divisions)),
            ("sub_division", list(self.sub_divisions)),
            ("substation", list(self.substations)),
            ("feeder", list(self.feeders)),
        )
        for level, items in levels:
            counts = Counter(i.code for i in items)
            errors += [f"duplicate {level} code {code!r}" for code, n in sorted(counts.items()) if n > 1]

        circles = {c.code for c in self.circles}
        divisions = {d.code for d in self.divisions}
        sub_divisions = {s.code for s in self.sub_divisions}
        substations = {s.code for s in self.substations}
        errors += [
            f"division {d.code!r} references unknown circle {d.circle_code!r}"
            for d in self.divisions
            if d.circle_code not in circles
        ]
        errors += [
            f"sub-division {s.code!r} references unknown division {s.division_code!r}"
            for s in self.sub_divisions
            if s.division_code not in divisions
        ]
        errors += [
            f"substation {s.code!r} references unknown sub-division {s.sub_division_code!r}"
            for s in self.substations
            if s.sub_division_code not in sub_divisions
        ]
        errors += [
            f"feeder {f.code!r} references unknown substation {f.substation_code!r}"
            for f in self.feeders
            if f.substation_code not in substations
        ]
        return errors
