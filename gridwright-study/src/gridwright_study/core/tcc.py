"""Time-current curves of protective devices (relays, reclosers, fuses), as plain functions of current.

Every curve answers one question: how long (s) does the device take to operate at a current I (A)? ``math.inf``
means it does not operate.

* **Relays** (breakers): inverse-time overcurrent curves as formulas.

  - IEC 60255-151 (IEC 60255-3): ``t = TMS * k / (M**a - 1)``; standard inverse (k 0.14, a 0.02), very inverse
    (13.5, 1), extremely inverse (80, 2), long-time inverse (120, 1).
  - IEEE C37.112: ``t = TD * (A / (M**p - 1) + B)``; moderately inverse (A 0.0515, B 0.114, p 0.02), very inverse
    (19.61, 0.491, 2), extremely inverse (28.2, 0.1217, 2).

  ``M = I / pickup``. The curves are defined up to ``max_multiple`` (20) x pickup; above it the time stays at the
  20 x value, as numerical relays do. An optional instantaneous element (``instantaneous_a``) operates in
  ``instantaneous_s``.
* **Reclosers:** the fast (``A``) and delayed (``D``) curves of OpenDSS's built-in ``TCC_Curve`` library (multiples
  of the minimum trip, clearing times), interpolated log-log. The delayed curve never runs below the fast one.
* **Fuses:** EEI-NEMA K (fast) and T (slow) expulsion links, ANSI C37.43 melting-current bands at 300 s (600 s
  above 100 A), 10 s and 0.1 s. Minimum melt uses the low edge of each band, maximum melt the high edge; between
  the points the curve is interpolated log-log, above the 0.1 s point it follows constant I^2 t (adiabatic melting)
  and below the long-time point the link does not melt. Total clearing = maximum melt + arcing time
  (``arcing_s``, 0.013 s).
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

# --------------------------------------------------------------------------------------------- relay formulas
IEC = {  # name -> (k, alpha)
    "iec_si": (0.14, 0.02),
    "iec_vi": (13.5, 1.0),
    "iec_ei": (80.0, 2.0),
    "iec_lti": (120.0, 1.0),
}
IEEE = {  # name -> (A, B, p)
    "ieee_mi": (0.0515, 0.114, 0.02),
    "ieee_vi": (19.61, 0.491, 2.0),
    "ieee_ei": (28.2, 0.1217, 2.0),
}
CURVE_NAMES = {
    "iec_si": "IEC standard inverse",
    "iec_vi": "IEC very inverse",
    "iec_ei": "IEC extremely inverse",
    "iec_lti": "IEC long-time inverse",
    "ieee_mi": "IEEE moderately inverse",
    "ieee_vi": "IEEE very inverse",
    "ieee_ei": "IEEE extremely inverse",
    "recloser_a": "recloser fast (A)",
    "recloser_d": "recloser delayed (D)",
}

# ------------------------------------------------------------------------------------- recloser curve tables
# OpenDSS built-in TCC_Curve.a and TCC_Curve.d: (multiple of minimum trip, clearing time s)
RECLOSER_TABLES = {
    "recloser_a": ((1.0, 0.15), (2.5, 0.07), (4.5, 0.05), (8.0, 0.045), (14.0, 0.045)),
    "recloser_d": ((1.0, 6.0), (2.5, 0.7), (4.5, 0.2), (8.0, 0.06), (14.0, 0.02)),
}

# --------------------------------------------------------------------------------------------- fuse links
# ANSI C37.43 (EEI-NEMA) melting current bands, A: rating -> (long time s, I_long min, max, I_10s min, max,
# I_0.1s min, max). 300 s for links up to 100 A, 600 s above.
K_LINKS: dict[int, tuple[float, float, float, float, float, float, float]] = {
    6: (300, 12.0, 14.4, 13.5, 20.5, 72, 86),
    8: (300, 15.0, 18.0, 18.0, 27.0, 97, 116),
    10: (300, 19.5, 23.4, 22.5, 34.0, 128, 154),
    12: (300, 25.0, 30.0, 29.5, 44.0, 166, 199),
    15: (300, 31.0, 37.2, 37.0, 55.0, 215, 258),
    20: (300, 39.0, 47.0, 48.0, 71.0, 273, 328),
    25: (300, 50.0, 60.0, 60.0, 90.0, 350, 420),
    30: (300, 63.0, 76.0, 77.5, 115.0, 447, 546),
    40: (300, 80.0, 96.0, 98.0, 146.0, 565, 680),
    50: (300, 101.0, 121.0, 126.0, 188.0, 719, 862),
    65: (300, 128.0, 153.0, 159.0, 237.0, 918, 1100),
    80: (300, 160.0, 192.0, 205.0, 307.0, 1180, 1420),
    100: (300, 200.0, 240.0, 258.0, 388.0, 1520, 1820),
    140: (600, 310.0, 372.0, 350.0, 525.0, 2470, 2970),
    200: (600, 480.0, 576.0, 550.0, 825.0, 3840, 4560),
}
T_LINKS: dict[int, tuple[float, float, float, float, float, float, float]] = {
    6: (300, 12.0, 14.4, 15.3, 23.0, 120, 144),
    8: (300, 15.0, 18.0, 20.5, 31.0, 166, 199),
    10: (300, 19.5, 23.4, 26.5, 40.0, 224, 269),
    12: (300, 25.0, 30.0, 34.5, 52.0, 296, 355),
    15: (300, 31.0, 37.2, 44.5, 67.0, 388, 466),
    20: (300, 39.0, 47.0, 57.0, 85.0, 496, 595),
    25: (300, 50.0, 60.0, 73.5, 109.0, 635, 762),
    30: (300, 63.0, 76.0, 93.0, 138.0, 812, 975),
    40: (300, 80.0, 96.0, 120.0, 178.0, 1040, 1240),
    50: (300, 101.0, 121.0, 152.0, 226.0, 1310, 1570),
    65: (300, 128.0, 153.0, 195.0, 291.0, 1650, 1975),
    80: (300, 160.0, 192.0, 248.0, 370.0, 2080, 2490),
    100: (300, 200.0, 240.0, 319.0, 475.0, 2620, 3150),
    140: (600, 310.0, 372.0, 520.0, 775.0, 4000, 4800),
    200: (600, 480.0, 576.0, 850.0, 1275.0, 6250, 7470),
}
FUSE_TABLES = {"K": K_LINKS, "T": T_LINKS}


ALIASES = {
    "si": "iec_si",
    "ni": "iec_si",
    "standard_inverse": "iec_si",
    "normal_inverse": "iec_si",
    "iec_standard_inverse": "iec_si",
    "vi": "iec_vi",
    "very_inverse": "iec_vi",
    "iec_very_inverse": "iec_vi",
    "ei": "iec_ei",
    "extremely_inverse": "iec_ei",
    "iec_extremely_inverse": "iec_ei",
    "lti": "iec_lti",
    "long_time_inverse": "iec_lti",
    "mi": "ieee_mi",
    "moderately_inverse": "ieee_mi",
    "ieee_moderately_inverse": "ieee_mi",
    "u1": "ieee_mi",
    "u3": "ieee_vi",
    "u4": "ieee_ei",
    "ieee_very_inverse": "ieee_vi",
    "ieee_extremely_inverse": "ieee_ei",
    "a": "recloser_a",
    "fast": "recloser_a",
    "d": "recloser_d",
    "delayed": "recloser_d",
    "slow": "recloser_d",
}


def family(name: object) -> str | None:
    """A curve name from data or options (``"IEC SI"``, ``"very inverse"``, ``"ieee_vi"``, ``"A"``) as a key of
    :data:`IEC`, :data:`IEEE` or :data:`RECLOSER_TABLES`; ``None`` when it is not a known curve (``"0"``,
    ``"DEFAULT"``)."""
    if name is None:
        return None
    key = str(name).strip().lower().replace("-", "_").replace(" ", "_")
    if key in IEC or key in IEEE or key in RECLOSER_TABLES:
        return key
    return ALIASES.get(key)


class Curve(Protocol):
    label: str

    def time(self, amps: float) -> float: ...


def _loglog(points: tuple[tuple[float, float], ...], x: float) -> float:
    """Interpolate y(x) log-log through ``points`` (x ascending); outside the range the end value holds."""
    if x <= points[0][0]:
        return points[0][1]
    if x >= points[-1][0]:
        return points[-1][1]
    for (x0, y0), (x1, y1) in itertools.pairwise(points):
        if x0 <= x <= x1:
            f = (math.log(x) - math.log(x0)) / (math.log(x1) - math.log(x0))
            return math.exp(math.log(y0) + f * (math.log(y1) - math.log(y0)))
    return points[-1][1]


@dataclass
class RelayCurve:
    """Inverse-time overcurrent relay (``family`` in IEC / IEEE) plus the breaker's interrupting time."""

    family: str
    pickup_a: float
    dial: float  # TMS (IEC) or TD (IEEE)
    breaker_s: float = 0.05  # interrupting time of the breaker the relay trips
    max_multiple: float = 20.0
    instantaneous_a: float | None = None
    instantaneous_s: float = 0.05

    @property
    def label(self) -> str:
        dial = "TMS" if self.family.startswith("iec") else "TD"
        return f"{CURVE_NAMES.get(self.family, self.family)}, pickup {self.pickup_a:.0f} A, {dial} {self.dial:g}"

    def relay_time(self, amps: float) -> float:
        """Operating time of the relay alone (what CTI between two relays is measured on)."""
        if self.pickup_a <= 0 or amps <= self.pickup_a * 1.0001:
            return math.inf
        if self.instantaneous_a and amps >= self.instantaneous_a:
            return self.instantaneous_s
        m = min(amps / self.pickup_a, self.max_multiple)
        if self.family in IEC:
            k, a = IEC[self.family]
            return self.dial * k / (m**a - 1)
        if self.family in IEEE:
            a_, b_, p = IEEE[self.family]
            return self.dial * (a_ / (m**p - 1) + b_)
        raise ValueError(f"unknown relay curve {self.family!r}")

    def time(self, amps: float) -> float:
        """Clearing time: relay plus breaker."""
        t = self.relay_time(amps)
        return t + self.breaker_s if math.isfinite(t) else t

    def unit_time(self, amps: float) -> float:
        """Relay time at dial 1 (to work out the dial a required time needs)."""
        return RelayCurve(self.family, self.pickup_a, 1.0, 0.0, self.max_multiple).relay_time(amps)


@dataclass
class TableCurve:
    """A curve given as (multiple of pickup, time) points; below the first multiple the device does not operate."""

    name: str
    pickup_a: float
    floor: TableCurve | None = None  # never faster than this curve (delayed recloser curve vs fast)

    @property
    def label(self) -> str:
        return f"{CURVE_NAMES.get(self.name, self.name)}, minimum trip {self.pickup_a:.0f} A"

    def time(self, amps: float) -> float:
        pts = RECLOSER_TABLES[self.name]
        if self.pickup_a <= 0 or amps < self.pickup_a * pts[0][0]:
            return math.inf
        t = _loglog(pts, amps / self.pickup_a)
        if self.floor is not None:
            t = max(t, self.floor.time(amps))
        return t

    relay_time = time


@dataclass
class FuseLink:
    """An EEI-NEMA expulsion fuse link (``kind`` K or T, ``rating`` a standard link size in A)."""

    kind: str
    rating: int
    arcing_s: float = 0.013

    @property
    def label(self) -> str:
        return f"{self.rating}{self.kind} fuse link"

    def _points(self, edge: int) -> tuple[tuple[float, float], ...]:
        row = FUSE_TABLES[self.kind][self.rating]
        long_t = row[0]
        # (current, time) ascending in current
        return (row[1 + edge], long_t), (row[3 + edge], 10.0), (row[5 + edge], 0.1)

    def _melt(self, amps: float, edge: int) -> float:
        pts = self._points(edge)
        if amps < pts[0][0]:
            return math.inf
        if amps >= pts[-1][0]:
            return 0.1 * (pts[-1][0] / amps) ** 2  # constant I^2 t above the 0.1 s point
        for (i0, t0), (i1, t1) in itertools.pairwise(pts):
            if i0 <= amps <= i1:
                f = (math.log(amps) - math.log(i0)) / (math.log(i1) - math.log(i0))
                return math.exp(math.log(t0) + f * (math.log(t1) - math.log(t0)))
        return math.inf

    def min_melt(self, amps: float) -> float:
        return self._melt(amps, 0)

    def max_melt(self, amps: float) -> float:
        return self._melt(amps, 1)

    def total_clear(self, amps: float) -> float:
        t = self.max_melt(amps)
        return t + self.arcing_s if math.isfinite(t) else t

    def time(self, amps: float) -> float:
        return self.total_clear(amps)

    relay_time = total_clear

    @property
    def pickup_a(self) -> float:
        """Smallest current that melts the link (low edge of the long-time band)."""
        return float(FUSE_TABLES[self.kind][self.rating][1])


def fuse_link(rated_a: float, kind: str = "K") -> tuple[FuseLink, str]:
    """The standard link for a rating: the smallest standard size at or above it. Returns (link, note)."""
    kind = kind.upper() if kind and kind.upper() in FUSE_TABLES else "K"
    sizes = sorted(FUSE_TABLES[kind])
    size = next((s for s in sizes if s >= rated_a - 1e-6), sizes[-1])
    note = ""
    if size != rated_a:
        note = f"rated {rated_a:g} A -> nearest standard link {size}{kind}"
        if rated_a > sizes[-1]:
            note = f"rated {rated_a:g} A is above the largest {kind} link; {size}{kind} used"
    return FuseLink(kind, size), note


def points(fn: Callable[[float], float], i_from: float, i_to: float, n: int = 30) -> list[list[float]]:
    """``n`` log-spaced (current A, time s) points of ``fn`` (e.g. ``curve.time``) for a TCC chart (log-log axes);
    points where the device does not operate, or takes over 1000 s, are left out."""
    if i_from <= 0 or i_to <= i_from:
        return []
    out = []
    for k in range(n):
        amps = i_from * (i_to / i_from) ** (k / (n - 1))
        t = fn(amps)
        if math.isfinite(t) and t <= 1000:
            out.append([round(amps, 1), round(t, 4)])
    return out
