"""Utility hierarchy with the levels of IEC CIM (61970-301): region > sub-region > substation > feeder.

``Region`` is a GeographicalRegion and ``SubRegion`` a SubGeographicalRegion; CIM has no further region level.
Files written before .nahb 1.3 used circle > division > sub-division: they are converted when read (circle ->
region, division -> sub-region, sub-division folded into its division)."""

from __future__ import annotations

from collections import Counter
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from gridwright.domain.enums import DesignStatus, NetworkMode
from gridwright.domain.geometry import LonLat

UNASSIGNED = "UNASSIGNED"


class _Entity(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str = Field(min_length=1, max_length=64, description="Unique code within its level")
    name: str = Field(min_length=1, max_length=200)
    aliases: tuple[str, ...] = ()


class Region(_Entity):
    pass


class SubRegion(_Entity):
    region_code: str


class Substation(_Entity):
    sub_region_code: str
    voltage_primary_kv: float | None = None
    voltage_secondary_kv: float = 11.0
    location: LonLat | None = None
    source_equipment_ids: tuple[str, ...] = ()
    capacity_mva: float | None = None


class Feeder(_Entity):
    substation_code: str
    voltage_kv: float = 11.0
    power_transformer_id: str | None = Field(
        default=None, description="Substation power transformer that feeds it (gridwright.domain.grid)"
    )
    mode: NetworkMode = NetworkMode.GEO
    status: DesignStatus = DesignStatus.DRAFT


def upgrade_legacy_hierarchy(data: Any) -> Any:
    """Convert a circle/division/sub-division hierarchy (.nahb up to 1.2) to region/sub-region."""
    if not isinstance(data, dict) or not ({"circles", "divisions", "sub_divisions"} & data.keys()):
        return data
    out = {k: v for k, v in data.items() if k not in ("circles", "divisions", "sub_divisions")}
    out["regions"] = data.get("circles") or []
    out["sub_regions"] = [
        {("region_code" if k == "circle_code" else k): v for k, v in d.items()}
        for d in data.get("divisions") or []
    ]
    parent = {s["code"]: s["division_code"] for s in data.get("sub_divisions") or []}
    out["substations"] = [
        {
            ("sub_region_code" if k == "sub_division_code" else k): (
                parent.get(v, v) if k == "sub_division_code" else v
            )
            for k, v in s.items()
        }
        for s in data.get("substations") or []
    ]
    return out


class Hierarchy(BaseModel):
    """A complete hierarchy snapshot, as stored in a .nahb file."""

    model_config = ConfigDict(extra="forbid")

    regions: list[Region] = Field(default_factory=list)
    sub_regions: list[SubRegion] = Field(default_factory=list)
    substations: list[Substation] = Field(default_factory=list)
    feeders: list[Feeder] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _upgrade_legacy(cls, data: Any) -> Any:
        return upgrade_legacy_hierarchy(data)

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
            ("region", list(self.regions)),
            ("sub_region", list(self.sub_regions)),
            ("substation", list(self.substations)),
            ("feeder", list(self.feeders)),
        )
        for level, items in levels:
            counts = Counter(i.code for i in items)
            errors += [f"duplicate {level} code {code!r}" for code, n in sorted(counts.items()) if n > 1]

        regions = {c.code for c in self.regions}
        sub_regions = {d.code for d in self.sub_regions}
        substations = {s.code for s in self.substations}
        errors += [
            f"sub-region {d.code!r} references unknown region {d.region_code!r}"
            for d in self.sub_regions
            if d.region_code not in regions
        ]
        errors += [
            f"substation {s.code!r} references unknown sub-region {s.sub_region_code!r}"
            for s in self.substations
            if s.sub_region_code not in sub_regions
        ]
        errors += [
            f"feeder {f.code!r} references unknown substation {f.substation_code!r}"
            for f in self.feeders
            if f.substation_code not in substations
        ]
        return errors
