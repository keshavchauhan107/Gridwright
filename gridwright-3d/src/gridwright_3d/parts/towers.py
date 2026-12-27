"""High-voltage lines: lattice towers, the arms that hold the conductors, and strings of disc insulators."""

from __future__ import annotations

import itertools
import math

from gridwright_3d.mesh import Builder, Vec
from gridwright_3d.parts import CONCRETE, CONCRETE_DARK, GLASS, STEEL, STEEL_DARK, part
from gridwright_3d.parts.lines import FLAT, sheds

Result = tuple[Builder, Builder | None, dict[str, Vec]]
DOWN = math.pi  # as pitch: turns the axis of a turned part from upwards to downwards
DISC = 0.146  # length one disc adds to a string
CHORD = 0.9  # height of a lattice arm at the tower
PEAK = 1.0  # height of the point that holds the earth wire


def string_length(discs: int, strain: bool) -> float:
    """A string of insulators with its fittings; those at the end of a line are longer."""
    return round(discs * DISC + (0.55 if strain else 0.30), 3)


@part
def lattice_tower(height: float, base: float, cage: float, waist: float) -> Result:
    """Four legs with crossed bracing: getting narrower up to the waist, straight above it, with a peak on top."""
    shoulder = height - PEAK

    def corner(k: int, z: float) -> Vec:
        half = (cage + (base - cage) * max(0.0, waist - z) / waist) / 2
        if z > shoulder:
            half += (0.07 - half) * (z - shoulder) / PEAK
        return half * (1, -1, -1, 1)[k % 4], half * (1, 1, -1, -1)[k % 4], z

    def panels(low: float, high: float, share: float) -> list[float]:
        """Heights at which the bracing changes: a panel is about ``share`` times as high as it is wide."""
        found = [low]
        while found[-1] < high - 0.01:
            found.append(found[-1] + 2 * corner(0, found[-1])[0] * share)
        return [low + (z - low) * (high - low) / (found[-1] - low) for z in found]

    def frame(share: float, leg: float, brace: float, *, crossed: bool) -> Builder:
        b = Builder()
        levels = [*panels(0.0, waist, share), *panels(waist, shoulder, share)[1:]]
        for k in range(4):
            for low, high in itertools.pairwise((-1.0, waist, shoulder, height)):
                b.beam(corner(k, low), corner(k, high), leg, leg, STEEL)
            for n, (low, high) in enumerate(itertools.pairwise(levels)):
                if crossed or n % 2:
                    b.beam(corner(k, low), corner(k + 1, high), brace, brace, STEEL)
                if crossed or not n % 2:
                    b.beam(corner(k + 1, low), corner(k, high), brace, brace, STEEL)
            for z in (waist, shoulder) if crossed else ():
                b.beam(corner(k, z), corner(k + 1, z), brace, brace, STEEL)
        return b

    near, far = frame(0.95, 0.14, 0.06, crossed=True), frame(2.0, 0.17, 0.10, crossed=False)
    for k in range(4):
        x, y, _ = corner(k, 0.0)
        near.box((x, y, -0.4), (0.8, 0.8, 1.2), CONCRETE_DARK)
    return near, far, {"earth": (0.0, 0.0, height)}


@part
def lattice_arm(reach: float, cage: float) -> Result:
    """One arm of a lattice tower. The origin is on the axis of the tower, at the height of the tip."""

    def at(side: int, height: float, share: float) -> Vec:
        """A point on one of the four chords, from the tower to the tip."""
        half = cage / 2 + (0.06 - cage / 2) * share
        return cage / 2 + (reach - cage / 2) * share, side * half, height * (1 - share)

    near, far = Builder(), Builder()
    for side in (1, -1):
        for height in (0.0, CHORD):
            near.beam(at(side, height, 0.0), at(side, height, 1.0), 0.075, 0.075, STEEL)
            far.beam(at(side, height, 0.0), at(side, height, 1.0), 0.10, 0.10, STEEL)
        for a, b in ((0.0, 0.36), (0.36, 0.70)):
            near.beam(at(side, CHORD, a), at(side, 0.0, b), 0.045, 0.045, STEEL)
            near.beam(at(side, 0.0, b), at(side, CHORD, b), 0.045, 0.045, STEEL)
            near.beam(at(side, 0.0, a), at(-side, 0.0, b), 0.045, 0.045, STEEL)
    near.box((reach, 0, -0.02), (0.16, 0.18, 0.10), STEEL_DARK)
    return near, far, {"wire": (reach, 0.0, 0.0)}


@part
def pole_arm(length: float) -> Result:
    """Tapered arm of a concrete pole. The origin is on the face of the pole, at the height of the tip."""
    b = Builder()
    with b.at((0, 0, 0), pitch=FLAT):  # here z runs along the arm, x downwards
        root = [(-0.06, -0.13), (0.30, -0.13), (0.30, 0.13), (-0.06, 0.13)]
        tip = [(-0.06, -0.08), (0.08, -0.08), (0.08, 0.08), (-0.06, 0.08)]
        b.loft(root, -0.05, tip, length + 0.10, CONCRETE, cap=True)
    b.box((0.03, 0, -0.10), (0.10, 0.44, 0.10), STEEL_DARK)
    b.box((length, 0, -0.10), (0.07, 0.05, 0.12), STEEL_DARK)
    return b, b, {"wire": (length, 0.0, -0.10)}


@part
def insulator_string(discs: int, strain: bool) -> Result:
    """Glass discs, one behind the other. They hang from an arm (the origin); at the end of a line (``strain``) they
    lie along x."""
    b, far = Builder(), Builder()
    length = string_length(discs, strain)
    start = 0.25 if strain else 0.12
    with b.at((0, 0, 0), pitch=FLAT if strain else DOWN):
        b.lathe([(0.022, 0.0), (0.022, start)], STEEL_DARK, 6)
        sheds(b, start, start + discs * DISC, 0.040, 0.127, discs, GLASS)
        b.lathe([(0.020, start + discs * DISC), (0.020, length)], STEEL_DARK, 6)
    with far.at((0, 0, 0), pitch=FLAT if strain else DOWN):
        far.lathe([(0.09, start), (0.09, start + discs * DISC)], GLASS, 4)
    end = (length, 0.0, 0.0) if strain else (0.0, 0.0, -length)
    b.box(end, (0.30, 0.05, 0.06), STEEL)  # the clamp
    return b, far, {"wire": end}
