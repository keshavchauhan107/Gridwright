"""Loads from billed energy and typical load curves.

The BDGD gives the energy each customer used in every month and a typical curve (96 quarter-hours) for each
customer type on a working day, a Saturday and a Sunday. A customer's demand at quarter-hour ``q`` of a day of type
``d`` in month ``m`` is its energy in the month shared out over the days of the month in proportion to the curves,
as the regulator does for its loss calculation. The load kept in a network is the demand at the feeder's own peak:
the month, day type and quarter-hour with the highest total. Holidays count as the weekday they fall on.
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

import numpy as np
from gridwright.domain.enums import Phase
from gridwright.domain.grid import DayType, LoadProfile

from gridwright_etl.gis import Row, number
from gridwright_etl.sources.bdgd import codes

DAY_TYPES: tuple[tuple[str, DayType], ...] = (("DU", "workday"), ("SA", "saturday"), ("DO", "sunday"))
POWER_FACTOR_PCT = 92.0  # the regulated minimum; the BDGD holds no reactive energy
STEPS = 96

Array = np.ndarray


def month_energy(row: Row) -> Array:
    """Energy of the twelve months, kWh; corrections billed as negative energy count as zero."""
    return np.array([max(0.0, number(row.get(f"ENE_{m:02d}"))) for m in range(1, 13)])


class LoadCurves:
    """kW per kWh of the month, by curve, month, day type and quarter-hour."""

    def __init__(self, rows: Iterable[Row], year: int) -> None:
        raw: dict[str, Array] = defaultdict(lambda: np.zeros((3, STEPS)))
        kinds = {code: i for i, (code, _) in enumerate(DAY_TYPES)}
        for r in rows:
            i = kinds.get(codes.text(r.get("TIP_DIA")))
            if i is not None:
                raw[codes.text(r["COD_ID"])][i] = [
                    max(0.0, number(r.get(f"POT_{q:02d}"))) for q in range(1, STEPS + 1)
                ]
        days = np.zeros((12, 3))
        for m in range(12):
            for week in calendar.monthcalendar(year, m + 1):
                for d, date in enumerate(week):
                    if date:
                        days[m][0 if d < 5 else d - 4] += 1
        self.factors: dict[str, Array] = {}
        for code, curve in raw.items():
            energy = days @ (curve.sum(axis=1) / 4)  # kWh in each month if the curve were in kW
            if energy.min() > 0:
                self.factors[code] = curve[None, :, :] / energy[:, None, None]
        self._flat = np.broadcast_to(1 / (days.sum(axis=1) * 24)[:, None, None], (12, 3, STEPS))

    def factor(self, curve: str) -> Array:
        """(12, 3, 96) kW per kWh; a flat day for a curve the source does not have."""
        return self.factors.get(curve, self._flat)


@dataclass(frozen=True)
class LoadKey:
    """What a group of customers has in common in the network."""

    transformer: str  # distribution transformer, or "" for a medium-voltage customer
    node: str
    consumer_class: str
    phase: Phase


@dataclass
class LoadGroup:
    key: LoadKey
    customers: int = 0
    lamps: int = 0
    energy: dict[str, Array] = field(default_factory=dict)  # curve -> kWh by month

    def add(self, row: Row, *, lamp: bool = False) -> None:
        if lamp:
            self.lamps += 1
        elif codes.text(row.get("SIT_ATIV")) == "AT":
            self.customers += 1
        curve = codes.text(row.get("TIP_CC"))
        energy = month_energy(row)
        self.energy[curve] = self.energy[curve] + energy if curve in self.energy else energy

    @property
    def energy_kwh(self) -> float:
        return float(sum(e.sum() for e in self.energy.values()))


@dataclass(frozen=True)
class Peak:
    month: int  # 1-12
    day_type: DayType
    step: int  # quarter-hour, 0-95
    kw: float

    @property
    def time(self) -> str:
        return f"{self.step // 4:02d}:{self.step % 4 * 15:02d}"


def _demand(energy: Mapping[str, Array], curves: LoadCurves) -> Array:
    total = np.zeros((12, 3, STEPS))
    for curve, months in energy.items():
        total += curves.factor(curve) * months[:, None, None]
    return total


def _sum_energy(groups: Iterable[LoadGroup]) -> dict[str, Array]:
    total: dict[str, Array] = {}
    for g in groups:
        for curve, months in g.energy.items():
            total[curve] = total[curve] + months if curve in total else months.copy()
    return total


def feeder_peak(groups: Iterable[LoadGroup], curves: LoadCurves) -> tuple[Peak, Array]:
    """The hour of highest demand and the feeder's demand (12, 3, 96) in kW."""
    demand = _demand(_sum_energy(groups), curves)
    m, d, q = np.unravel_index(int(demand.argmax()), demand.shape)
    return Peak(int(m) + 1, DAY_TYPES[int(d)][1], int(q), float(demand[m, d, q])), demand


def kw_at(group: LoadGroup, peak: Peak, curves: LoadCurves) -> float:
    d = next(i for i, (_, name) in enumerate(DAY_TYPES) if name == peak.day_type)
    m = peak.month - 1
    return float(sum(e[m] * curves.factor(c)[m, d, peak.step] for c, e in group.energy.items()))


def _profile(owner_kind: str, owner: str, demand: Array) -> list[LoadProfile]:
    """Three day profiles from kW by day type; each is relative to its own maximum."""
    out = []
    for i, (_, day_type) in enumerate(DAY_TYPES):
        top = float(demand[i].max())
        if top > 0:
            out.append(
                LoadProfile(
                    owner_kind=owner_kind,
                    owner=owner,
                    day_type=day_type,
                    values=[round(float(v) / top, 4) for v in demand[i]],
                    attributes={"peak_kw": round(top, 1)},
                )
            )
    return out


def feeder_profiles(feeder: str, demand: Array, peak: Peak) -> list[LoadProfile]:
    """Day curves of a feeder in the month of its peak."""
    return _profile("feeder", feeder, demand[peak.month - 1])


def class_profiles(groups: Iterable[LoadGroup], curves: LoadCurves) -> list[LoadProfile]:
    """Day curves of every consumer class, averaged over the year and weighted by energy."""
    by_class: dict[str, list[LoadGroup]] = defaultdict(list)
    for g in groups:
        by_class[g.key.consumer_class].append(g)
    out: list[LoadProfile] = []
    for name in sorted(by_class):
        out += _profile("consumer_class", name, _demand(_sum_energy(by_class[name]), curves).mean(axis=0))
    return out
