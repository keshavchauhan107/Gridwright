"""Construction rules: sizes and positions the data does not have (defaults/construction.yaml)."""

from __future__ import annotations

import hashlib
import itertools
import math
import re
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from gridwright_3d.errors import SceneError
from gridwright_3d.geo import Floats

# American wire sizes: "4AWG", "1/0AWG", "4/0AWG"; "336.4MCM"; metric "185MM2"
_SIZE = re.compile(r"^\s*([\d.]+)(?:/(0))?\s*(AWG|MCM|KCMIL|MM2)", re.I)
_STRANDING = 1.14  # outer diameter of a stranded conductor over that of a solid one of the same cross-section


class Rules:
    def __init__(self, path: Path) -> None:
        try:
            text = path.read_text(encoding="utf-8")
            self.data: dict[str, Any] = yaml.safe_load(text)
        except (OSError, yaml.YAMLError) as exc:
            raise SceneError(f"Cannot read the construction rules {path.name}: {exc}") from exc
        self.version = hashlib.sha256(text.encode()).hexdigest()[:12]
        self.mv: dict[str, Any] = self.data["medium_voltage"]
        self.lv: dict[str, Any] = self.data["low_voltage"]
        self.hv: dict[str, Any] = self.data["high_voltage"]
        self.assumptions: dict[str, dict[str, str]] = self.data["assumptions"]
        self.sources: dict[str, dict[str, str]] = self.data["sources"]

    # ------------------------------------------------------------------ poles
    def depth(self, length: float) -> float:
        d = self.data["poles"]["depth"]
        return float(length * d["per_length"] + d["constant"])

    def pole_top(self, shape: str, strength: float) -> tuple[float, float]:
        """Size of the pole top: (diameter, diameter), or both faces of a pole that is not round."""
        if shape != "circular":
            table = self.data["poles"]["double_t"]["top"]
            row = next((r for r in table if strength <= r[0]), table[-1])
            return float(row[1]), float(row[2])
        d = interpolate(self.data["poles"]["circular"]["top"], strength)
        return d, d

    def lattice(self, height: float, strength: float) -> tuple[float, float, float]:
        """Of a lattice tower: width at the ground, width of its upper part, and the height where that begins."""
        size = self.hv["lattice"]
        share = [r[1] for r in size["base"] if strength >= r[0]][-1]
        return round(height * share, 1), float(size["cage"]), round(height * size["waist"], 1)

    # ------------------------------------------------------------------ conductors
    def insulation(self, kv: float) -> dict[str, float]:
        """Discs of an insulator string and least height above a street for a high voltage."""
        return by_voltage(self.hv["insulation"], kv)

    def sag(self, kind: str, span: float) -> float:
        """Sag in the middle of a span: ``bare``, ``compact`` or ``multiplex``."""
        table = self.data["sag"][kind]
        first, last = table[0], table[-1]
        if span <= first[0]:
            return float(first[1] * (span / first[0]) ** 2)
        if span < last[0]:
            return interpolate(table, span)
        if kind == "bare":  # longer spans are strung as in the country, never with less sag than the last short one
            return max(float(last[1]), self.sag("bare_long", span))
        return float(last[1] * span / last[0])

    def high_sag(self, span: float) -> float:
        """Of a high-voltage conductor, strung with the everyday tension."""
        return float(span**2 / (8 * self.hv["catenary"]))

    def hot_sag(self, kind: str, span: Floats, sag: Floats) -> Floats:
        """Sag of conductors when they are as hot as they may get, from the one they were strung with."""
        heat = self.data["heat"][kind]
        grown = heat["expansion"] * (heat["hot"] - heat["strung_at"])
        square = 3 * np.maximum(span, 0.1) ** 2 / 8  # the change of state of a flat span, solved by Newton's method
        weight = heat["stretch"] * square / 3
        cold = np.maximum(sag, 1e-4)
        hot = cold
        for _ in range(30):
            off = hot**2 - cold**2 - square * (grown + weight * (1 / hot - 1 / cold))
            hot = hot - off / (2 * hot + square * weight / hot**2)
        return hot

    def lamp_arm(self, watts: float) -> float:
        return float([r[1] for r in self.data["street_lamps"]["arm"] if watts >= r[0]][-1])

    # ------------------------------------------------------------------ devices
    def yard(self, kv: float) -> dict[str, Any]:
        """Distances and heights in the open yard of a substation."""
        return by_voltage(self.data["substations"]["yards"], kv)

    def yard_transformer(self, mva: float) -> tuple[float, float, float]:
        """Length, width and height of the tank of a substation transformer."""
        table = self.data["substations"]["transformer"]
        row = next((r for r in table if mva <= r[0] * 1.001), table[-1])
        return float(row[1]), float(row[2]), float(row[3])

    def transformer_size(self, phases: int, kva: float) -> tuple[float, float, float]:
        """Height, length and width of the closest rating that is not smaller."""
        table = self.data["transformers"]["three_phase" if phases >= 3 else "single_phase"]
        row = next((r for r in table if kva <= r[0] * 1.001), table[-1])
        return float(row[1]), float(row[2]), float(row[3])


def by_voltage(table: list[dict[str, Any]], kv: float) -> dict[str, Any]:
    """The first row that covers a voltage; the last one also covers everything above it."""
    return next((r for r in table if kv <= r["up_to_kv"]), table[-1])


def interpolate(table: list[list[float]], x: float) -> float:
    """Between the rows of a table; the first or last value outside it."""
    if x <= table[0][0]:
        return float(table[0][1])
    for (x0, y0, *_), (x1, y1, *_) in itertools.pairwise(table):
        if x <= x1:
            return float(y0 + (y1 - y0) * (x - x0) / (x1 - x0))
    return float(table[-1][1])


def conductor_diameter(size: object) -> float | None:
    """Metres, from a cross-section such as ``185MM2``, ``1/0AWG`` or ``336.4MCM``."""
    if (m := _SIZE.match(str(size or ""))) is None:
        return None
    value, unit = float(m[1]), m[3].upper()
    if unit == "AWG":
        gauge = 1 - value if m[2] else value  # 1/0 is gauge 0, 4/0 is gauge -3
        return 0.127e-3 * math.pow(92.0, (36 - gauge) / 39) * _STRANDING
    area = value if unit == "MM2" else value * 0.5067
    return math.sqrt(4 * area / math.pi) * 1e-3 * _STRANDING
