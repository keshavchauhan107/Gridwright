"""What stands in the open yard of a substation. The current runs along x: points ``a…`` at -x, ``b…`` at +x."""

from __future__ import annotations

import math

from gridwright_3d.mesh import Builder, Vec
from gridwright_3d.parts import (
    ALUMINIUM,
    BLACK,
    CABINET,
    CLOSED,
    CONCRETE,
    CONCRETE_DARK,
    LID,
    OPEN,
    PORCELAIN,
    STEEL,
    STEEL_DARK,
    TANK,
    TANK_DARK,
    part,
)
from gridwright_3d.parts.equipment import bushing, chamfered, lettering
from gridwright_3d.parts.lines import FLAT, sheds

Result = tuple[Builder, Builder | None, dict[str, Vec]]
SHED = 0.12  # distance of the ribs of a large insulator


def _ribs(height: float) -> int:
    return max(4, round(height / SHED))


@part
def gantry(width: float, height: float) -> Result:
    """Concrete portal: two columns and a beam along y, on which conductors end at ``height``."""
    b = Builder()
    for side in (1, -1):
        y = side * width / 2
        foot, tip = ([(r, y - r), (r, y + r), (-r, y + r), (-r, y - r)] for r in (0.22, 0.13))
        b.loft(foot, -1.0, tip, height + 1.4, CONCRETE, cap=True)
        b.box((0, y, 0), (0.9, 0.9, 0.3), CONCRETE_DARK)
    b.box((0, 0, height + 0.12), (0.26, width + 0.5, 0.36), CONCRETE)
    return b, b, {"beam": (0.0, 0.0, height)}


@part
def disconnector_pole(live: float, post: float, gap: float, is_open: bool) -> Result:
    """One phase of a centre-break disconnector: two turning posts, whose arms meet halfway at the height ``live``.
    Open: both arms are turned aside."""
    b, far = Builder(), Builder()
    base, half = live - post, gap / 2
    b.box((0, 0, 0), (0.8, 0.8, 0.3), CONCRETE_DARK)
    b.box((0, 0, base / 2), (0.24, 0.24, base - 0.10), STEEL)
    b.box((0, 0, base - 0.07), (gap + 0.4, 0.20, 0.14), STEEL)
    for side in (1, -1):
        with b.at((side * half, 0, base)):
            sheds(b, 0.0, post - 0.05, 0.055, 0.115, _ribs(post), PORCELAIN, 7)
            b.box((0, 0, post - 0.02), (0.15, 0.15, 0.08), ALUMINIUM)
        tip = (side * half, side * (half - 0.05), live) if is_open else (0.0, 0.0, live)
        b.beam((side * half, 0, live), tip, 0.07, 0.05, ALUMINIUM)
        b.beam((side * half, 0, live), (side * (half + 0.3), 0, live), 0.10, 0.02, ALUMINIUM)
        far.box((side * half, 0, base + post / 2), (0.18, 0.18, post), PORCELAIN)
    b.box((0, -0.24, 1.2), (0.32, 0.24, 0.45), CABINET)
    b.box((0, -0.37, 1.25), (0.12, 0.02, 0.12), OPEN if is_open else CLOSED)
    far.box((0, 0, base / 2), (0.3, 0.3, base), STEEL)
    return b, far, {"a0": (-half - 0.3, 0.0, live), "b0": (half + 0.3, 0.0, live)}


@part
def breaker_pole(frame: float, support: float, chamber: float, is_open: bool) -> Result:
    """One phase of a live-tank circuit breaker: the switching chamber stands on a hollow insulator. The current enters
    at its lower end and leaves at the top."""
    b, far = Builder(), Builder()
    joint = frame + support
    top = joint + 0.22 + chamber
    b.box((0, 0, 0), (0.9, 0.9, 0.3), CONCRETE_DARK)
    for side in (1, -1):
        b.box((0, side * 0.24, frame / 2), (0.12, 0.10, frame), STEEL)
    b.box((0, 0, frame - 0.05), (0.46, 0.60, 0.10), STEEL)
    b.box((0, 0, 1.35), (0.50, 0.36, 0.90), CABINET)
    b.box((0.26, 0, 1.45), (0.02, 0.14, 0.14), OPEN if is_open else CLOSED)
    with b.at((0, 0, frame)):
        sheds(b, 0.0, support, 0.085, 0.145, _ribs(support), PORCELAIN)
        b.lathe([(0.15, support), (0.15, support + 0.22), (0.0, support + 0.22)], ALUMINIUM, 8)
        sheds(b, support + 0.22, support + 0.22 + chamber, 0.105, 0.17, _ribs(chamber), PORCELAIN)
    with b.at((0, 0, top)):
        b.lathe([(0.15, 0.0), (0.15, 0.10), (0.08, 0.18), (0.0, 0.18)], ALUMINIUM, 8)
    b.box((-0.22, 0, joint + 0.11), (0.22, 0.10, 0.03), ALUMINIUM)
    b.box((0.22, 0, top + 0.05), (0.22, 0.10, 0.03), ALUMINIUM)
    far.box((0, 0, frame / 2), (0.45, 0.5, frame), STEEL)
    far.box((0, 0, frame + (top - frame) / 2), (0.26, 0.26, top - frame), PORCELAIN)
    return b, far, {"a0": (-0.30, 0.0, joint + 0.11), "b0": (0.30, 0.0, top + 0.05)}


@part
def power_transformer(
    length: float, width: float, height: float, high: float, spacing: float, low: float, rating: str
) -> Result:
    """The high-voltage bushings, ``high`` long and ``spacing`` apart, stand in a row at -x. At +x are the bushings of
    the lower voltage, or, if ``low`` is 0, a box where cables come up. Coolers at both ends of the tank, along y."""
    b, far = Builder(), Builder()
    x, y, floor = width / 2, length / 2, 0.45
    b.box((0, 0, 0.0), (width + 2.2, length + 3.0, 0.4), CONCRETE_DARK)
    b.box((0, 0, 0.32), (width * 0.9, length * 0.9, 0.26), STEEL_DARK)
    tank, rim = chamfered(x, y, 0.16), chamfered(x + 0.07, y + 0.07, 0.16)
    b.loft(tank, floor, tank, height - 0.06, TANK)
    b.loft(rim, height - 0.06, rim, height, LID, cap=True)
    for k in range(4):  # ribs of the long sides
        for side in (1, -1):
            at = (side * (x + 0.03), (k - 1.5) * length * 0.22, (floor + height) / 2)
            b.box(at, (0.07, 0.10, height - floor - 0.25), TANK_DARK)
    fins, tall = 9, (height - floor) * 0.78
    for side in (1, -1):
        for k in range(fins):
            at = ((k / (fins - 1) - 0.5) * width * 0.92, side * (y + 0.70), height - 0.25 - tall / 2)
            b.box(at, (0.05, 0.90, tall), TANK_DARK)
        for z in (height - 0.35, height - 0.15 - tall):
            b.box((0, side * (y + 0.18), z), (width * 0.8, 0.36, 0.14), TANK)
        far.box((0, side * (y + 0.70), height - 0.25 - tall / 2), (width * 0.9, 0.9, tall), TANK_DARK)
    drum = width * 0.62  # half the length of the conservator, which lies over the coolers of one end
    with b.at((-drum, y + 0.60, height + 0.75), pitch=FLAT):
        b.lathe([(0.0, 0.0), (0.34, 0.0), (0.34, 2 * drum), (0.0, 2 * drum)], TANK, 14)
    for side in (1, -1):
        b.beam((side * drum * 0.6, y - 0.1, height), (side * drum * 0.6, y + 0.5, height + 0.5), 0.08, 0.08, STEEL)
    far.box((0, y + 0.60, height + 0.75), (2 * drum, 0.62, 0.62), TANK)
    points: dict[str, Vec] = {}
    for i in range(3):
        at = (-x * 0.55, (1 - i) * spacing, height)
        points[f"a{i}"] = bushing(b, at, high, 0.14 if high > 1 else 0.10, _ribs(high))
        far.box((at[0], at[1], height + high / 2), (0.2, 0.2, high), PORCELAIN)
        if low:
            points[f"b{i}"] = bushing(b, (x * 0.55, at[1], height), low, 0.10, _ribs(low))
            far.box((x * 0.55, at[1], height + low / 2), (0.16, 0.16, low), PORCELAIN)
    if not low:
        b.box((x + 0.35, 0, floor + 1.05), (0.60, 1.5, 0.95), TANK_DARK)
        for k in range(6):
            foot = (x + 0.35, (k - 2.5) * 0.22)
            b.tube([(*foot, floor + 0.6), (*foot, 0.0)], 0.035, BLACK, 5)
    if rating:
        for side in (1, -1):
            with b.at((side * (x + 0.075), 0, height - 0.50), yaw=0.0 if side > 0 else math.pi):
                lettering(b, rating, (0.0, 0.0, 0.0), 0.34)
    far.box((0, 0, (floor + height) / 2), (width, length, height - floor), TANK)
    return b, far, points


@part
def capacitor_rack(tiers: int) -> Result:
    """Capacitors of a substation: a steel rack on insulators for each phase, side by side along y."""
    b, far = Builder(), Builder()
    top = 0.95 + tiers * 0.85
    b.box((0, 0, 0), (1.5, 5.0, 0.3), CONCRETE_DARK)
    for phase in (1.6, 0.0, -1.6):
        for x in (0.40, -0.40):
            for y in (phase + 0.48, phase - 0.48):
                with b.at((x, y, 0.15)):
                    sheds(b, 0.0, 0.45, 0.05, 0.09, 4, PORCELAIN, 6)
                b.box((x, y, (0.6 + top) / 2), (0.07, 0.07, top - 0.6), STEEL)
        for k in range(tiers):
            z = 0.95 + k * 0.85
            for x in (0.40, -0.40):
                b.box((x, phase, z - 0.03), (0.07, 1.0, 0.06), STEEL)
            for y in (0.32, 0.0, -0.32):
                b.box((0, phase + y, z + 0.27), (0.62, 0.15, 0.50), CABINET)
                for x in (0.16, -0.16):
                    b.box((x, phase + y, z + 0.60), (0.05, 0.05, 0.16), PORCELAIN)
        far.box((0, phase, (0.6 + top) / 2), (0.8, 1.0, top - 0.6), CABINET)
    return b, far, {}
