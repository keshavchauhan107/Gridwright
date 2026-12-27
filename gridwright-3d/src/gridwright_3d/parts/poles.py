"""Poles. The origin is where the pole leaves the ground."""

from __future__ import annotations

import math

from gridwright_3d.mesh import Builder, Vec
from gridwright_3d.parts import CONCRETE, CONCRETE_DARK, STEEL, WOOD, Post, part

BELOW = 0.8  # drawn below the ground, so that no gap shows on a slope
COLOURS = {"wood": WOOD, "steel": STEEL}
Result = tuple[Builder, Post, dict[str, Vec]]


@part
def pole_round(visible: float, top: float, taper: float, material: str = "concrete") -> Result:
    colour = COLOURS.get(material, CONCRETE)
    b = Builder()
    r = top / 2
    b.lathe([(r + taper * (visible + BELOW) / 2, -BELOW), (r, visible)], colour, 14)
    b.lathe([(r, visible), (0.0, visible + 0.01)], colour, 14)
    return b, Post(visible, top + taper * visible / 2, material if material in COLOURS else "concrete"), {}


@part
def pole_double_t(
    visible: float, face_a: float, face_b: float, taper_a: float, taper_b: float, plain: bool = False
) -> Result:
    """Two flanges joined by a web: the wide faces, seen along the line, are recessed panels between ribs. A ``plain``
    one is a rectangular pole."""

    def half(z: float) -> tuple[float, float]:
        return (face_a + taper_a * (visible - z)) / 2, (face_b + taper_b * (visible - z)) / 2

    def outline(z: float) -> list[tuple[float, float]]:
        a, b = half(z)
        flange, web = a * 0.52, b * 0.35
        return [(b, -a), (b, -flange), (web, -flange), (web, flange), (b, flange), (b, a),
                (-b, a), (-b, flange), (-web, flange), (-web, -flange), (-b, -flange), (-b, -a)]  # fmt: skip

    def block(z: float) -> list[tuple[float, float]]:
        a, b = half(z)
        return [(b, -a), (b, a), (-b, a), (-b, -a)]

    b = Builder()
    post = Post(visible, sum(half(visible / 2)), "concrete")
    if plain:
        b.loft(block(-BELOW), -BELOW, block(visible), visible, CONCRETE, cap=True)
        return b, post, {}
    solid = max(visible - 2.0, visible * 0.5)  # the drilled head and the foot are not recessed
    foot = min(1.2, visible * 0.15)
    b.loft(block(-BELOW), -BELOW, block(foot), foot, CONCRETE)
    b.loft(outline(foot), foot, outline(solid), solid, CONCRETE)
    b.loft(block(solid), solid, block(visible), visible, CONCRETE, cap=True)
    ribs = max(1, math.floor((solid - foot) / 1.6))
    for k in range(1, ribs):
        z = foot + (solid - foot) * k / ribs
        a, half_b = half(z)
        b.box((0.0, 0.0, z), (half_b * 1.9, a * 1.06, 0.12), CONCRETE_DARK)
    return b, post, {}
