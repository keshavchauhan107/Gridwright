"""Design briefs produced by agents (or the UI) and consumed by the deterministic builder."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from gridwright.domain.enums import NetworkMode
from gridwright.domain.geometry import LonLat


class Construction(StrEnum):
    UNDERGROUND = "underground"
    OVERHEAD = "overhead"


class DtStrategy(StrEnum):
    HVDS_1P = "hvds_1p"  # single-phase 25 kVA DTs on 6.35 kV taps (dominant practice in NET.mdb)
    THREE_PHASE = "three_phase"  # 3-phase DTs teed from RMUs or the trunk


class TieSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    to_feeder: str = Field(description="Feeder code to tie to with a normally-open switch")
    to_node: str | None = Field(default=None, description="Node of that feeder; nearest node when omitted")
    to_lonlat: LonLat | None = Field(
        default=None, description="Position of the tie node (filled by the service)"
    )


class FeederDesignSpec(BaseModel):
    """Everything needed to build one 11 kV feeder. Missing equipment ids fall back to learned defaults."""

    model_config = ConfigDict(extra="forbid")

    substation_code: str
    name: str = Field(min_length=1, max_length=120)
    feeder_code: str | None = None
    mode: NetworkMode = NetworkMode.GEO
    route: list[LonLat] = Field(
        default_factory=list, description="Trunk path starting at the substation (geo)"
    )
    start: LonLat | None = Field(default=None, description="Trunk start when not at the substation (geo)")
    destination: LonLat | None = Field(default=None, description="Trunk end when no route is given (geo)")
    trunk_length_m: float = Field(default=3000.0, gt=0, le=30_000)
    construction: Construction = Construction.UNDERGROUND
    rmu_count: int = Field(default=3, ge=0, le=30)
    dt_strategy: DtStrategy = DtStrategy.HVDS_1P
    dt_count: int = Field(default=20, ge=0, le=600)
    dt_kva: float | None = Field(default=None, gt=0)
    target_load_kva: float | None = Field(default=None, ge=0)
    load_class: str = "MIX"
    power_factor_pct: float = Field(default=98.0, gt=0, le=100)
    tap_length_m: float = Field(default=30.0, gt=0, le=2000)
    lateral_length_m: float = Field(default=60.0, gt=0, le=5000)
    tie: TieSpec | None = None
    trunk_equipment: str | None = None
    lateral_equipment: str | None = None
    tap_equipment: str | None = None
    busbar_equipment: str | None = None
    breaker_equipment: str | None = None
    switch_equipment: str | None = None
    fuse_equipment: str | None = None
    dt_equipment: str | None = None
