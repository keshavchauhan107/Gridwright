"""What holds the conductors: crossarms, insulators, brackets, spacers and racks."""

from __future__ import annotations

import math

from gridwright_3d.mesh import Builder, Vec
from gridwright_3d.parts import POLYMER, PORCELAIN, STEEL, STEEL_DARK, WOOD, part

Result = tuple[Builder, Builder | None, dict[str, Vec]]
FLAT = -math.pi / 2  # as pitch: turns the axis of a turned part from upwards to x
SPACER = "#4c5157"


def sheds(b: Builder, z0: float, z1: float, core: float, rim: float, count: int, colour: str, sides: int = 8) -> None:
    """The ribbed body of an insulator."""
    step = (z1 - z0) / count
    profile = [(core, z0)]
    for k in range(count):
        profile += [(rim, z0 + (k + 0.25) * step), (core, z0 + (k + 1) * step)]
    b.lathe(profile, colour, sides)


@part
def crossarm(length: float, width: float, height: float, braced: bool = True) -> Result:
    """Across the line (along y). The origin is the middle of the arm; the pole is behind it (-x)."""
    b = Builder()
    b.box((0, 0, 0), (width, length, height), WOOD)
    if braced:
        for side in (1, -1):
            b.beam((-width / 2, 0.40 * side, 0.0), (-width / 2, 0.03 * side, -0.40), 0.008, 0.035, STEEL)
    b.box((-width / 2 - 0.01, 0, 0), (0.02, 0.12, 0.10), STEEL_DARK)
    far = Builder()
    far.box((0, 0, 0), (width, length, height), WOOD)
    return b, far, {}


@part
def pin_insulator(height: float) -> Result:
    """Stands on a crossarm; the conductor lies in the groove at ``height``."""
    b = Builder()
    b.lathe([(0.022, 0.0), (0.022, 0.05)], STEEL_DARK, 6)
    sheds(b, 0.05, height - 0.04, 0.036, 0.072, 4, POLYMER)
    b.lathe([(0.036, height - 0.04), (0.030, height - 0.01), (0.036, height + 0.02), (0.0, height + 0.03)], POLYMER, 8)
    return b, None, {"wire": (0.0, 0.0, height)}


@part
def post_insulator(reach: float) -> Result:
    """Fixed sideways to the pole; the conductor runs across its end."""
    b = Builder()
    b.box((0.01, 0, 0), (0.02, 0.09, 0.09), STEEL_DARK)
    with b.at((0, 0, 0), pitch=FLAT):
        sheds(b, 0.02, reach - 0.05, 0.036, 0.075, 5, POLYMER)
        b.lathe([(0.036, reach - 0.05), (0.030, reach), (0.036, reach + 0.025), (0.0, reach + 0.03)], POLYMER, 8)
    return b, None, {"wire": (reach, 0.0, 0.0)}


@part
def strain_insulator(length: float) -> Result:
    """Holds the end of a conductor: from the pole or crossarm along the line."""
    b = Builder()
    with b.at((0, 0, 0), pitch=FLAT):
        b.lathe([(0.012, 0.0), (0.012, 0.10)], STEEL, 6)
        sheds(b, 0.10, length - 0.14, 0.020, 0.048, 5, POLYMER)
    b.beam((length - 0.14, 0, 0), (length, 0, 0), 0.025, 0.045, STEEL)
    return b, None, {"wire": (length, 0.0, 0.0)}


@part
def top_bracket(rise: float) -> Result:
    """Middle phase of a triangular line: beside the pole top. The origin is the face of the pole at its top."""
    b = Builder()
    b.box((0.07, 0, -0.15), (0.14, 0.11, 0.18), STEEL)
    b.lathe([(0.02, -0.06), (0.02, -0.02)], STEEL_DARK, 6)
    with b.at((0.07, 0, 0)):
        sheds(b, -0.06, rise - 0.04, 0.036, 0.072, 4, POLYMER)
        b.lathe([(0.036, rise - 0.04), (0.030, rise - 0.01), (0.036, rise + 0.02), (0.0, rise + 0.03)], POLYMER, 8)
    return b, None, {"wire": (0.07, 0.0, rise)}


@part
def compact_bracket(reach: float) -> Result:
    """L-shaped arm that carries the messenger wire of a covered line. The origin is on the face of the pole."""
    b = Builder()
    b.box((0.01, 0, -0.10), (0.02, 0.06, 0.32), STEEL)
    b.beam((0.0, 0, 0.0), (reach + 0.03, 0, 0.0), 0.045, 0.045, STEEL)
    b.beam((0.01, 0, -0.22), (reach * 0.75, 0, -0.01), 0.03, 0.03, STEEL)
    b.box((reach, 0, -0.045), (0.05, 0.12, 0.045), STEEL_DARK)
    return b, None, {"wire": (reach, 0.0, -0.06)}


@part
def spacer(side: float, upper: float, lower: float) -> Result:
    """Diamond that keeps three covered conductors apart under the messenger. Across the line; origin at the wire."""
    b = Builder()
    top, left, right, low = (0, 0, -0.05), (0, side, -upper), (0, -side, -upper), (0, 0, -lower)
    b.box((0, 0, -0.02), (0.035, 0.035, 0.08), SPACER)
    for p, q in ((top, left), (left, low), (low, right), (right, top), (left, right)):
        b.beam(p, q, 0.018, 0.018, SPACER)
    for p in (left, right, low):
        b.box(p, (0.06, 0.04, 0.04), SPACER)
    return b, None, {"a": left, "b": low, "c": right}


@part
def rack(wires: int, spacing: float, reach: float) -> Result:
    """Bare low-voltage conductors one above the other. The origin is on the pole at the lowest conductor."""
    b = Builder()
    top = (wires - 1) * spacing
    b.box((0.012, 0, top / 2), (0.024, 0.045, top + 0.18), STEEL)
    for k in range(wires):
        z = k * spacing
        b.box((reach / 2, 0, z - 0.045), (reach + 0.03, 0.03, 0.008), STEEL)
        with b.at((reach, 0, z)):
            b.lathe([(0.0, -0.035), (0.042, -0.03), (0.026, 0.0), (0.042, 0.03), (0.0, 0.035)], PORCELAIN, 6)
    return b, None, {f"w{k}": (reach, 0.0, k * spacing) for k in range(wires)}


@part
def clamp(reach: float) -> Result:
    """Holds a bundle of insulated low-voltage conductors."""
    b = Builder()
    b.box((0.01, 0, 0.03), (0.02, 0.05, 0.16), STEEL)
    b.beam((0.0, 0, 0.07), (reach, 0, 0.07), 0.02, 0.02, STEEL)
    b.box((reach, 0, 0.03), (0.04, 0.10, 0.10), SPACER)
    return b, None, {"w0": (reach, 0.0, 0.0)}


@part
def bracket(reach: float) -> Result:
    """Two arms with a brace that carry a switch frame. The origin is the face of the pole."""
    b = Builder()
    for y in (0.16, -0.16):
        b.beam((0, y, -0.03), (reach, y, -0.03), 0.05, 0.05, STEEL)
        b.beam((0, y, -0.42), (reach * 0.8, y, -0.05), 0.035, 0.035, STEEL)
    b.box((0.01, 0, -0.22), (0.02, 0.40, 0.46), STEEL_DARK)
    return b, None, {}
