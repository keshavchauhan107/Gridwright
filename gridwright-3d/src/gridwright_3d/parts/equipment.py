"""Transformers, switchgear and cable parts. Points ``a…`` are on the supply side, ``b…`` on the load side."""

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
    COPPER,
    FIBRE,
    LID,
    OPEN,
    POLYMER,
    PORCELAIN,
    STEEL,
    STEEL_DARK,
    TANK,
    TANK_DARK,
    part,
)
from gridwright_3d.parts.lines import FLAT, sheds

Result = tuple[Builder, Builder | None, dict[str, Vec]]
TERMINATION, GREY, CASE = "#8a4636", "#9aa3a8", "#4c6b57"

# Which strokes of a figure are drawn: top, upper left, upper right, middle, lower left, lower right, bottom
_FIGURES = {"0": "1110111", "1": "0010010", "2": "1011101", "3": "1011011", "4": "0111010", "5": "1101011",
            "6": "1101111", "7": "1010010", "8": "1111111", "9": "1111011"}  # fmt: skip


def lettering(b: Builder, text: str, at: Vec, height: float, colour: str = BLACK) -> None:
    """Figures on a face that looks along x, so they run towards +y for who reads them."""
    w, s = height * 0.52, height * 0.13
    step = w + height * 0.24
    y = at[1] - step * (len(text) - 1) / 2
    for char in text:
        if char == ".":
            b.box((at[0], y - step * 0.05, at[2] - height / 2 + s / 2), (0.004, s, s), colour)
            y += step * 0.55
            continue
        strokes = [(0, height / 2, w, s), (-w / 2, height / 4, s, height / 2), (w / 2, height / 4, s, height / 2),
                   (0, 0, w, s), (-w / 2, -height / 4, s, height / 2), (w / 2, -height / 4, s, height / 2),
                   (0, -height / 2, w, s)]  # fmt: skip
        for drawn, (dy, dz, wy, wz) in zip(_FIGURES[char], strokes, strict=True):
            if drawn == "1":
                b.box((at[0], y + dy, at[2] + dz), (0.004, wy, wz), colour)
        y += step


def chamfered(x: float, y: float, cut: float) -> list[tuple[float, float]]:
    """A rectangle around the origin with cut corners, counter-clockwise."""
    return [(x, cut - y), (x, y - cut), (x - cut, y), (cut - x, y), (-x, y - cut), (-x, cut - y), (cut - x, -y),
            (x - cut, -y)]  # fmt: skip


def bushing(b: Builder, at: Vec, height: float, radius: float, count: int, colour: str = PORCELAIN) -> Vec:
    with b.at(at):
        sheds(b, 0.0, height - 0.04, radius * 0.55, radius, count, colour)
        b.lathe([(0.012, height - 0.04), (0.012, height), (0.0, height)], ALUMINIUM, 6)
    return at[0], at[1], at[2] + height


@part
def transformer(phases: int, height: float, length: float, width: float, rating: str) -> Result:
    """Hangs on the pole (the origin is its face at the upper support). Three phases: a box with cooling fins."""
    b, far = Builder(), Builder()
    points: dict[str, Vec] = {}
    lid = 0.12
    body = height - 0.30
    if phases >= 3:
        half_x, half_y = width * 0.33, length * 0.33
        x = 0.14 + half_x
        low = lid - body
        outline = [(px + x, py) for px, py in chamfered(half_x, half_y, 0.07)]
        rim = [(px + x, py) for px, py in chamfered(half_x + 0.025, half_y + 0.025, 0.07)]
        b.loft(outline, low, outline, lid - 0.03, TANK)
        b.loft(rim, lid - 0.03, rim, lid, LID, cap=True)
        fins = 3 if length < 0.92 else 4 if length < 1.1 else 5
        reach = length / 2 - half_y
        for side in (1, -1):
            for k in range(fins):
                fx = x + (k - (fins - 1) / 2) * (2 * half_x - 0.12) / fins
                b.box((fx, side * (half_y + reach / 2), lid - body * 0.52), (0.022, reach, body * 0.66), TANK_DARK)
        for i, y in enumerate((0.72, 0.0, -0.72)):
            points[f"a{i}"] = bushing(b, (x - half_x * 0.25, y * half_y, lid), 0.30, 0.055, 4)
        for i in range(4):
            y = (0.66 - 0.44 * i) * half_y
            with b.at((x + half_x, y, lid - 0.14), pitch=math.radians(-62)):
                b.lathe([(0.030, 0.0), (0.036, 0.05), (0.022, 0.07), (0.022, 0.10), (0.0, 0.10)], PORCELAIN, 6)
                b.lathe([(0.009, 0.10), (0.009, 0.15), (0.0, 0.15)], COPPER, 5)
            points[f"b{i}"] = (x + half_x + 0.13, y, lid - 0.07)
        for y in (0.72, 0.0, -0.72):  # surge arresters on the edge of the lid
            with b.at((x + half_x * 0.72, y * half_y, lid)):
                sheds(b, 0.0, 0.19, 0.018, 0.036, 4, POLYMER, 6)
        lettering(
            b, rating, (x + half_x + 0.003, 0.0, lid - body * 0.55), min(0.16, 0.9 * half_y / max(2, len(rating)))
        )
        far.box((x, 0, lid - body / 2), (2 * half_x, length * 0.9, body), TANK)
    else:
        r = width * 0.36
        x = 0.14 + r
        low = lid - body
        with b.at((x, 0, 0)):
            b.lathe([(r * 0.96, low), (r, low + 0.03), (r, lid - 0.05)], TANK, 14)
            b.lathe([(r + 0.02, lid - 0.05), (r + 0.02, lid - 0.02), (r * 0.5, lid + 0.02), (0.0, lid + 0.02)], LID, 14)
        points["a0"] = bushing(b, (x, 0, lid), 0.30, 0.055, 4)
        for i, y in enumerate((0.45, 0.0, -0.45)):
            edge = x + math.sqrt(1 - y * y) * r
            with b.at((edge, y * r, lid - 0.16), pitch=FLAT):
                b.lathe([(0.026, 0.0), (0.030, 0.04), (0.016, 0.06), (0.016, 0.10), (0.0, 0.10)], PORCELAIN, 6)
            points[f"b{i}"] = (edge + 0.10, y * r, lid - 0.16)
        with b.at((x + r * 0.9, 0.10, lid - 0.05)):
            sheds(b, 0.0, 0.17, 0.016, 0.034, 4, POLYMER, 6)
        far.box((x, 0, lid - body / 2), (2 * r, 2 * r, body), TANK)
    for z in (0.0, -body * 0.55):  # supports
        b.box((0.07, 0, z), (0.15, 0.22, 0.06), STEEL)
    return b, far, points


@part
def cabin(length: float, width: float, height: float) -> Result:
    """A small masonry building for a transformer."""
    b = Builder()
    b.box((0, 0, 0.0), (length + 0.4, width + 0.4, 0.24), CONCRETE_DARK)
    b.box((0, 0, 0.12 + height / 2), (length, width, height), "#d6c9b2")
    b.box((0, 0, 0.12 + height + 0.07), (length + 0.35, width + 0.35, 0.14), CONCRETE)
    door = -width / 2 - 0.012
    for x in (-0.46, 0.46):
        b.box((x, door, 0.12 + 1.05), (0.88, 0.03, 2.1), "#56707f")
        for k in range(4):
            b.box((x, door - 0.018, 0.55 + k * 0.09), (0.60, 0.012, 0.035), STEEL_DARK)
    for side in (1, -1):
        b.box((side * (length / 2 + 0.012), 0, 0.12 + height * 0.72), (0.03, width * 0.45, 0.45), STEEL_DARK)
    b.box((0, door - 0.02, 0.12 + 1.62), (0.26, 0.012, 0.23), "#f2c037")  # warning sign
    return b, b, {"a0": (0.0, 0.0, 0.2)}


@part
def pad_transformer(length: float, width: float, height: float) -> Result:
    """A transformer for buried cables in a locked steel case on a slab, doors towards -y."""
    b = Builder()
    b.box((0, 0, 0.0), (length + 0.3, width + 0.3, 0.24), CONCRETE_DARK)
    b.box((0, -width / 4, 0.12 + height / 2), (length, width / 2, height), CASE)
    b.box((0, width / 4, 0.12 + height * 0.42), (length * 0.88, width / 2, height * 0.84), CASE)
    for k in range(7):  # cooling fins
        b.box(((k - 3) * length * 0.12, width / 2 + 0.05, 0.12 + height * 0.42), (0.02, 0.10, height * 0.6), CASE)
    door = -width / 2 - 0.01
    b.box((0, door, 0.12 + height * 0.5), (0.015, 0.012, height * 0.92), STEEL_DARK)
    b.box((0.07, door - 0.01, 0.12 + height * 0.5), (0.03, 0.03, 0.16), STEEL_DARK)
    b.box((-length / 4, door, 0.12 + height * 0.68), (0.26, 0.012, 0.23), "#f2c037")  # warning sign
    return b, b, {"a0": (0.0, 0.0, 0.2)}


@part
def cutout(is_open: bool) -> Result:
    """Fuse cut-out of one phase, on a crossarm (the origin). Open: the fuse tube hangs down."""
    b = Builder()
    b.beam((0, 0, -0.03), (0.17, 0, -0.03), 0.045, 0.012, STEEL)
    with b.at((0.19, 0, -0.03), pitch=math.radians(14)):
        with b.at((0, 0, -0.19)):
            sheds(b, 0.0, 0.38, 0.026, 0.058, 6, POLYMER)
        b.box((0.07, 0, 0.20), (0.18, 0.03, 0.02), ALUMINIUM)
        b.box((0.06, 0, -0.20), (0.16, 0.05, 0.02), ALUMINIUM)
        if is_open:
            b.tube([(0.14, 0, -0.21), (0.26, 0, -0.52)], 0.014, FIBRE, 6, capped=True)
        else:
            b.tube([(0.14, 0, -0.21), (0.15, 0, 0.19)], 0.014, FIBRE, 6, capped=True)
    return b, None, {"a0": (0.18, 0.0, 0.18), "b0": (0.26, 0.0, -0.25)}


@part
def knife_switch(is_open: bool) -> Result:
    """Single-phase disconnector, leaning outward from a crossarm (the origin). Open: the blade hangs out."""
    b = Builder()
    with b.at((0.10, 0, -0.10), pitch=math.radians(20)):  # here z runs along the switch, x away from the pole
        b.box((0, 0, 0), (0.04, 0.07, 0.66), STEEL)
        for z in (0.24, -0.24):
            with b.at((0.02, 0, z), pitch=FLAT):
                sheds(b, 0.0, 0.20, 0.030, 0.056, 3, POLYMER)
            b.box((0.24, 0, z), (0.05, 0.05, 0.10), ALUMINIUM)
        if is_open:
            b.beam((0.26, 0, -0.24), (0.72, 0, -0.42), 0.022, 0.022, COPPER)
        else:
            b.beam((0.26, 0, -0.27), (0.26, 0, 0.29), 0.022, 0.022, COPPER)
    c, s = math.cos(math.radians(20)), math.sin(math.radians(20))

    def out(x: float, z: float) -> Vec:
        return 0.10 + x * c - z * s, 0.0, -0.10 + x * s + z * c

    return b, None, {"a0": out(0.24, 0.31), "b0": out(0.24, -0.31)}


@part
def load_break_switch(is_open: bool, spacing: float) -> Result:
    """Three-phase switch on a frame, one drive for all phases. The current runs along x."""
    b = Builder()
    points: dict[str, Vec] = {}
    for x in (-0.24, 0.24):
        b.beam((x, -spacing - 0.15, 0), (x, spacing + 0.15, 0), 0.06, 0.06, STEEL)
    for i, y in enumerate((spacing, 0.0, -spacing)):
        for x in (-0.24, 0.24):
            with b.at((x, y, 0.03)):
                sheds(b, 0.0, 0.26, 0.032, 0.065, 4, POLYMER)
                b.box((0, 0, 0.28), (0.09, 0.05, 0.04), ALUMINIUM)
        end = (-0.24 + 0.33, y, 0.28 + 0.40) if is_open else (0.24, y, 0.31)
        b.beam((-0.24, y, 0.31), end, 0.022, 0.022, COPPER)
        points |= {f"a{i}": (-0.29, y, 0.31), f"b{i}": (0.29, y, 0.31)}
    b.box((0.0, spacing + 0.18, -0.10), (0.10, 0.05, 0.10), OPEN if is_open else CLOSED)
    far = Builder()
    far.box((0, 0, 0.12), (0.55, 2 * spacing + 0.2, 0.3), STEEL)
    return b, far, points


@part
def recloser(
    is_open: bool, width: float, depth: float, box: float, height: float, side_at: float, pitch: float
) -> Result:
    """Three-phase vacuum recloser on a bracket. The origin is the face of the pole at the top of its box."""
    b = Builder()
    points: dict[str, Vec] = {}
    x = 0.20 + depth / 2
    b.box((x, 0, -box / 2), (depth * 0.9, width * 0.80, box * 0.86), TANK)
    b.box((x, 0, -0.02), (depth, width, 0.055), TANK_DARK)
    b.box((x, 0, -box - 0.02), (0.09, 0.09, 0.07), OPEN if is_open else CLOSED)
    for side in (1, -1):
        b.beam((0.0, side * 0.14, -0.10), (0.20, side * 0.14, -0.10), 0.05, 0.08, STEEL)
    for i, y in enumerate((pitch, 0.0, -pitch)):
        with b.at((x, y, 0.0)):
            b.lathe([(0.085, 0.0), (0.070, 0.12), (0.070, side_at + 0.09)], GREY, 10)
            sheds(b, side_at + 0.09, height - box - 0.05, 0.040, 0.075, 4, POLYMER)
            b.lathe([(0.014, height - box - 0.05), (0.014, height - box), (0.0, height - box)], ALUMINIUM, 6)
            with b.at((0.05, 0, side_at), pitch=FLAT):
                sheds(b, 0.0, 0.22, 0.036, 0.068, 4, POLYMER)
                b.lathe([(0.014, 0.22), (0.014, 0.27), (0.0, 0.27)], ALUMINIUM, 6)
        points |= {f"a{i}": (x, y, height - box), f"b{i}": (x + 0.32, y, side_at)}
    far = Builder()
    far.box((x, 0, (height - box) / 2 - box / 2), (depth, width * 0.9, height * 0.9), TANK)
    return b, far, points


@part
def control_box(width: float, depth: float, height: float, conduit: float) -> Result:
    """Control cabinet of a switch, on the pole. A conduit leads up to the switch."""
    b = Builder()
    b.box((0.05 + depth / 2, 0, 0), (depth, width, height), CABINET)
    b.box((0.055 + depth, 0, 0), (0.012, width * 0.9, height * 0.92), "#d8dbd8")
    b.box((0.07 + depth, -width * 0.36, 0), (0.02, 0.03, 0.10), STEEL_DARK)
    b.box((0.05 + depth / 2, 0, height / 2 + 0.02), (depth + 0.06, width + 0.06, 0.03), STEEL)
    b.tube([(0.04, 0.12, height / 2), (0.04, 0.12, height / 2 + conduit)], 0.02, STEEL_DARK, 6)
    return b, None, {}


@part
def capacitor_bank(units: int) -> Result:
    """Capacitors in a frame. The origin is the face of the pole at the top of the frame."""
    b = Builder()
    per_side = max(1, math.ceil(units / 2))
    width = 0.22 * units + 0.3
    points: dict[str, Vec] = {}
    for z in (0.0, -0.5):
        b.beam((0.30, -width / 2, z), (0.30, width / 2, z), 0.05, 0.05, STEEL)
        b.beam((0.0, 0, z), (0.30, 0, z), 0.06, 0.06, STEEL)
    for k in range(units):
        y = (k - (units - 1) / 2) * 0.22
        b.box((0.42, y, -0.27), (0.34, 0.13, 0.50), CABINET)
        for x in (0.34, 0.50):
            bushing(b, (x, y, -0.02), 0.20, 0.038, 3)
    for i in range(3):
        y = (1 - i) * 0.22 * per_side * 0.66
        points[f"a{i}"] = (0.34, y, 0.18)
    far = Builder()
    far.box((0.42, 0, -0.2), (0.34, width, 0.6), CABINET)
    return b, far, points


@part
def termination(height: float) -> Result:
    """End of one phase of a medium-voltage cable; the overhead conductor is joined on top."""
    b = Builder()
    b.lathe([(0.026, 0.0), (0.034, 0.05), (0.024, 0.10)], BLACK, 8, soft=True)
    sheds(b, 0.10, height - 0.05, 0.020, 0.050, 4, TERMINATION)
    b.lathe([(0.011, height - 0.05), (0.011, height), (0.0, height)], ALUMINIUM, 6)
    return b, None, {"a0": (0.0, 0.0, height)}


@part
def riser(conduit: float, top: float, reach: float, spread: float) -> Result:
    """Cables that come out of the ground and climb a pole in a conduit. The origin is on the pole at the ground.
    At the top they lie ``spread`` apart, ``reach`` from the origin."""
    b = Builder()
    b.tube([(0.07, 0, -0.5), (0.07, 0, conduit)], 0.055, "#d4d2ca", 8, capped=True)
    for y in (0.045, 0.0, -0.045):
        fan = [(0.03, y, top - 0.6), (reach, y / 0.045 * spread, top - 0.15), (reach, y / 0.045 * spread, top)]
        b.tube([(0.07, y * 0.5, conduit), (0.05, y, conduit + 0.3), *fan], 0.018, BLACK, 5)
    for z in (1.0, conduit - 0.4):
        b.box((0.06, 0, z), (0.13, 0.13, 0.03), STEEL)
    return b, None, {}


@part
def cubicle(kind: str, width: float, depth: float, height: float, is_open: bool) -> Result:
    """One panel of metal-clad switchgear on the ground, front towards -y."""
    b = Builder()
    b.box((0, 0, 0.04), (width, depth, 0.08), CONCRETE_DARK)
    b.box((0, 0, 0.08 + height / 2), (width - 0.02, depth, height), CABINET)
    front = -depth / 2 - 0.008
    b.box((0, front, 0.08 + height * 0.40), (width * 0.88, 0.02, height * 0.56), "#dcdfdc")
    b.box((0, front, 0.08 + height * 0.84), (width * 0.88, 0.02, height * 0.24), "#dcdfdc")
    b.box((0, front - 0.015, 0.08 + height * 0.86), (0.10, 0.02, 0.10), OPEN if is_open else CLOSED)
    b.box((width * 0.32, front - 0.015, 0.08 + height * 0.42), (0.03, 0.03, 0.16), STEEL_DARK)
    if kind == "breaker":
        b.box((0, front - 0.012, 0.08 + height * 0.50), (width * 0.45, 0.012, 0.22), "#5b7382")
    return b, b, {"a0": (0.0, 0.0, 0.3)}


@part
def container(kind: str) -> Result:
    """Battery system or generator set in a 20-foot container, on a slab. Long side along y."""
    b = Builder()
    length, width, height = 6.06, 2.44, 2.59
    colour = "#dfe3e2" if kind == "bess" else "#7d8f86"
    b.box((0, 0, 0.0), (width + 0.8, length + 0.8, 0.24), CONCRETE_DARK)
    b.box((0, 0, 0.12 + height / 2), (width, length, height), colour)
    for k in range(9):  # ribs of the side walls
        for x in (-width / 2, width / 2):
            b.box((x, (k - 4) * 0.66, 0.12 + height / 2), (0.05, 0.16, height * 0.92), colour)
    for k in range(3):  # air intakes
        b.box((width / 2 + 0.03, (k - 1) * 1.9, 0.12 + height * 0.62), (0.03, 1.1, 0.8), STEEL_DARK)
    if kind == "generator":
        b.tube([(0, 2.2, height), (0, 2.2, height + 1.1)], 0.11, STEEL_DARK, 8, capped=True)
    far = Builder()
    far.box((0, 0, 0.12 + height / 2), (width, length, height), colour)
    return b, far, {"a0": (0.0, 0.0, 0.2)}
