"""A year of hourly load (and PV) multipliers: given as 8760 values, or synthesised from the daily shape.

Synthesis: ``load(day, hour) = daily[hour] x monthly[month] x (weekend_factor if the day is a weekend day else 1)``.
The daily shape is :func:`gridwright_study.core.timeseries.load_shape` (the request's 24 values, a named profile, or
``load.daily_default``); the monthly and weekend factors come from a climate preset (the feeder's region
decides, else ``india``; also ``temperate``) in :data:`DEFAULTS`, merged with
``defaults/assumptions.yaml#yearly``. Each use of a preset is
reported as an assumption. The calendar is ``year`` (default 2026) with 29 February dropped: always 365 days.

PV: ``pv.irradiance_daily`` (a clear-day shape) x a monthly factor that also carries the cloud cover, so a preset's
specific yield is realistic (India about 1,600 kWh/kWp/yr, temperate about 1,000). Day length does not change with
the season. Ambient temperature (transformer ageing) is the month's mean plus a daily swing peaking at 15:00.

Representative days: a synthesised year is exactly 12 months x {weekday, weekend} x 24 hours with day counts as
weights, so 576 solves give the same totals as 8760. A given 8760 profile is averaged per month and day type for
that method (peaks are smoothed: use the hourly method for exact peaks and limit hours).
"""

from __future__ import annotations

import calendar
import copy
import datetime as dt
import math
from dataclasses import dataclass
from typing import Any

from gridwright_study.config import load_defaults, region_at
from gridwright_study.core.feeder import Feeder
from gridwright_study.core.timeseries import load_shape
from gridwright_study.errors import InvalidRequest

HOURS = 8760
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

DEFAULTS: dict[str, Any] = {
    "climate": "india",
    "year": 2026,
    "method": "auto",  # auto | representative_days | hourly
    "hourly_max_buses": 2500,  # auto: a given 8760 profile is solved hour by hour up to this many buses
    "climates": {
        "india": {  # north India: summer (cooling) peak, monsoon dip in PV, Sunday the weekly off day
            "load_monthly": [0.82, 0.80, 0.88, 0.97, 1.00, 1.00, 0.95, 0.93, 0.93, 0.88, 0.80, 0.82],
            "weekend_factor": 0.93,
            "weekend_days": [6],  # Monday = 0 ... Sunday = 6
            "pv_monthly": [0.50, 0.56, 0.60, 0.62, 0.62, 0.52, 0.42, 0.42, 0.48, 0.54, 0.52, 0.48],
            "ambient_c": [14, 17, 23, 29, 33, 33, 31, 30, 29, 25, 20, 15],
        },
        "temperate": {  # winter (heating, lighting) peak, Saturday and Sunday off
            "load_monthly": [1.00, 0.97, 0.90, 0.82, 0.76, 0.74, 0.76, 0.76, 0.78, 0.85, 0.93, 1.00],
            "weekend_factor": 0.90,
            "weekend_days": [5, 6],
            "pv_monthly": [0.12, 0.20, 0.30, 0.42, 0.50, 0.52, 0.52, 0.46, 0.36, 0.24, 0.13, 0.09],
            "ambient_c": [2, 3, 7, 10, 14, 17, 19, 19, 15, 11, 6, 3],
        },
    },
    "ambient_daily_swing_k": 5.0,  # +- around the monthly mean, warmest at 15:00
    # IEEE C57.91 steady-state hot spot, ONAN: rated top-oil rise 55 K, hot spot over top oil 25 K (110 C at 30 C
    # ambient), load/no-load loss ratio 4.5, exponents n = m = 0.8; ageing doubles about every 6-7 K above 110 C
    "transformer_thermal": {"top_oil_rise_k": 55.0, "hot_spot_rise_k": 25.0, "loss_ratio": 4.5, "n": 0.8, "m": 0.8},
}


def settings() -> dict[str, Any]:
    """:data:`DEFAULTS` with ``defaults/assumptions.yaml#yearly`` on top (climates merged one level deep)."""
    out = copy.deepcopy(DEFAULTS)
    given = load_defaults().get("yearly") or {}
    for k, v in given.items():
        if k == "climates" and isinstance(v, dict):
            for name, preset in v.items():
                out["climates"].setdefault(name, {}).update(preset or {})
        else:
            out[k] = v
    return out


@dataclass
class RepDay:
    """One representative day: ``days`` calendar days of a month and day type share these 24 hours."""

    month: int  # 1-12
    weekend: bool
    days: int
    load: list[float]
    pv: list[float]
    ambient: list[float]


@dataclass
class YearProfile:
    source: str  # "given" | "synthesised"
    climate: str
    year: int
    days: list[tuple[int, bool]]  # 365 x (month, weekend)
    daily: list[float]
    monthly: list[float]
    weekend_factor: float
    pv_daily: list[float]
    pv_monthly: list[float]
    ambient_c: list[float]
    swing_k: float
    given: list[float] | None = None  # 8760 load multipliers
    given_pv: list[float] | None = None  # 8760 irradiance multipliers

    def ambient(self, month: int, hour: int) -> float:
        return float(self.ambient_c[month - 1]) + self.swing_k * math.cos(2 * math.pi * (hour - 15) / 24)

    def load_at(self, day: int, hour: int) -> float:
        if self.given is not None:
            return self.given[day * 24 + hour]
        month, weekend = self.days[day]
        return self.daily[hour] * self.monthly[month - 1] * (self.weekend_factor if weekend else 1.0)

    def pv_at(self, day: int, hour: int) -> float:
        if self.given_pv is not None:
            return self.given_pv[day * 24 + hour]
        return self.pv_daily[hour] * self.pv_monthly[self.days[day][0] - 1]

    def hourly(self) -> list[float]:
        """8760 load multipliers."""
        return [self.load_at(d, h) for d in range(365) for h in range(24)]

    def rep_days(self) -> list[RepDay]:
        """Month x day type, each with its day count; 8760 profiles are averaged per group and hour."""
        out = []
        for month in range(1, 13):
            for weekend in (False, True):
                idx = [d for d, (m, w) in enumerate(self.days) if m == month and w == weekend]
                if not idx:
                    continue
                load = [sum(self.load_at(d, h) for d in idx) / len(idx) for h in range(24)]
                pv = [sum(self.pv_at(d, h) for d in idx) / len(idx) for h in range(24)]
                amb = [self.ambient(month, h) for h in range(24)]
                out.append(RepDay(month, weekend, len(idx), load, pv, amb))
        return out


def calendar_days(year: int, weekend_days: list[int]) -> list[tuple[int, bool]]:
    """365 (month, is_weekend) pairs from 1 January of ``year``; 29 February is skipped in a leap year."""
    out = []
    day = dt.date(year, 1, 1)
    while day.year == year:
        if not (day.month == 2 and day.day == 29):
            out.append((day.month, day.weekday() in weekend_days))
        day += dt.timedelta(days=1)
    return out


def _floats(values: Any, n: int, what: str) -> list[float]:
    if not isinstance(values, list) or len(values) != n:
        raise InvalidRequest(f"{what} needs {n} values, got {len(values) if isinstance(values, list) else values!r}")
    out = [float(x) for x in values]
    if min(out) < 0:
        raise InvalidRequest(f"{what} has a negative value")
    return out


def _given_yearly(options: dict[str, Any], profiles: dict[str, list[float]] | None) -> list[float] | None:
    chosen = options.get("profile")
    if isinstance(chosen, list) and len(chosen) == HOURS:
        return _floats(chosen, HOURS, "options.profile")
    if isinstance(chosen, str) and profiles and len(profiles.get(chosen) or []) == HOURS:
        return _floats(profiles[chosen], HOURS, f"profiles.{chosen}")
    if profiles and profiles.get("yearly") is not None:
        return _floats(profiles["yearly"], HOURS, "profiles.yearly")
    return None


def year_profile(feeder: Feeder, options: dict[str, Any], profiles: dict[str, list[float]] | None) -> YearProfile:
    """The year's load and PV multipliers, recording every preset used as an assumption on ``feeder``."""
    cfg = settings()
    climate = str(options.get("climate") or region_at(feeder.lonlat).get("climate") or cfg["climate"]).lower()
    preset = cfg["climates"].get(climate)
    if preset is None:
        raise InvalidRequest(f"Unknown climate {climate!r}; known: {', '.join(sorted(cfg['climates']))}")
    year = int(options.get("year") or cfg["year"])
    weekend_days = [int(x) for x in options.get("weekend_days") or preset["weekend_days"]]
    days = calendar_days(year, weekend_days)
    given = _given_yearly(options, profiles)
    pv_given = (profiles or {}).get("pv_yearly")
    given_pv = _floats(pv_given, HOURS, "profiles.pv_yearly") if pv_given is not None else None

    if given is not None:
        if max(given) <= 0:
            raise InvalidRequest("The yearly profile has no positive value")
        daily = [sum(given[d * 24 + h] for d in range(365)) / 365 for h in range(24)]
        monthly, weekend_factor = [1.0] * 12, 1.0
        source = "given"
    else:
        daily = load_shape(feeder, options, profiles)
        if options.get("monthly_factors") is not None:
            monthly = _floats(options["monthly_factors"], 12, "options.monthly_factors")
        else:
            monthly = [float(x) for x in preset["load_monthly"]]
            feeder.assume(
                "feeder",
                "load_monthly_factors",
                monthly,
                f"yearly.climates.{climate}.load_monthly",
                f"no yearly load profile was given; typical {climate} monthly factors were used",
            )
        if options.get("weekend_factor") is not None:
            weekend_factor = float(options["weekend_factor"])
        else:
            weekend_factor = float(preset["weekend_factor"])
            feeder.assume(
                "feeder",
                "weekend_factor",
                {"factor": weekend_factor, "weekend_days": weekend_days},
                f"yearly.climates.{climate}.weekend_factor",
                "weekend load is not in the data; a typical reduction was used",
            )
        source = "synthesised"
    if options.get("pv_monthly") is not None:
        pv_monthly = _floats(options["pv_monthly"], 12, "options.pv_monthly")
    else:
        pv_monthly = [float(x) for x in preset["pv_monthly"]]
    return YearProfile(
        source=source,
        climate=climate,
        year=year,
        days=days,
        daily=daily,
        monthly=monthly,
        weekend_factor=weekend_factor,
        pv_daily=[float(x) for x in load_defaults()["pv"]["irradiance_daily"]],
        pv_monthly=pv_monthly,
        ambient_c=[float(x) for x in options.get("ambient_c") or preset["ambient_c"]],
        swing_k=float(cfg["ambient_daily_swing_k"]),
        given=given,
        given_pv=given_pv,
    )


def record_pv_assumption(feeder: Feeder, profile: YearProfile, options: dict[str, Any]) -> None:
    """Called only when the circuit has PV: its yearly output follows a preset unless given."""
    if profile.given_pv is None and options.get("pv_monthly") is None:
        feeder.assume(
            "feeder",
            "pv_yearly_profile",
            {"daily": "pv.irradiance_daily", "monthly": profile.pv_monthly},
            f"yearly.climates.{profile.climate}.pv_monthly",
            "no PV production profile was given; a clear-day shape x typical monthly yield was used",
        )


def record_ambient_assumption(feeder: Feeder, profile: YearProfile, options: dict[str, Any]) -> None:
    if options.get("ambient_c") is None:
        feeder.assume(
            "feeder",
            "ambient_temperature_c",
            profile.ambient_c,
            f"yearly.climates.{profile.climate}.ambient_c",
            "ambient temperature is not in the data; typical monthly means were used for transformer ageing",
        )


def month_days(year: int) -> list[int]:
    return [28 if m == 2 else calendar.monthrange(year, m)[1] for m in range(1, 13)]
