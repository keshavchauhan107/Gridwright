"""Things on poles and in the street that are not part of the power line itself."""

from __future__ import annotations

import math

from gridwright_3d.mesh import Builder, Vec
from gridwright_3d.parts import CONCRETE_DARK, STEEL, STEEL_DARK, part

Result = tuple[Builder, Builder | None, dict[str, Vec]]


@part
def street_lamp(arm: float, led: bool) -> Result:
    """Arm and lamp. The origin is where the arm is fixed to the pole."""
    b = Builder()
    rise = 0.25 + 0.12 * arm
    path = [(arm * (1 - math.cos(a)), 0.0, rise * math.sin(a)) for a in [math.pi / 2 * k / 5 for k in range(6)]]
    b.tube([(0.0, 0.0, -0.25), *path], 0.024, STEEL, 6)
    if led:
        b.box((arm + 0.26, 0, rise + 0.02), (0.56, 0.24, 0.07), STEEL_DARK)
        b.box((arm + 0.30, 0, rise - 0.018), (0.40, 0.18, 0.01), "#fff4dc")
    else:
        b.box((arm + 0.22, 0, rise + 0.05), (0.50, 0.22, 0.13), STEEL)
        with b.at((arm + 0.28, 0, rise - 0.10)):
            b.lathe([(0.0, 0.0), (0.09, 0.03), (0.13, 0.09)], "#ffcf87", 8, soft=True)
    return b, None, {"light": (arm + 0.3, 0.0, rise)}


@part
def cover(size: float) -> Result:
    """Lid of an underground box."""
    b = Builder()
    b.box((0, 0, 0.0), (size, size, 0.10), CONCRETE_DARK)
    b.box((0, 0, 0.055), (size * 0.72, size * 0.72, 0.02), STEEL_DARK)
    return b, None, {}
