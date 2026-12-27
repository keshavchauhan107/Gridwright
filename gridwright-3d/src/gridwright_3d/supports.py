"""Poles and other places that hold something, with their size."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from gridwright_3d.model import Structure
from gridwright_3d.rules import Rules

POLE_KINDS = {"pole", "tower"}


@dataclass(slots=True)
class Support:
    index: int
    lon: float
    lat: float
    id: str | None = None  # the platform's structure; None for a place the data has no structure for
    kind: str = "ground"  # pole | ground | underground
    length: float = 0.0
    visible: float = 0.0  # height above the ground
    shape: str = "circular"  # circular | double_t | rectangular | lattice
    material: str = "concrete"
    strength: float = 0.0
    top: tuple[float, float] = (0.0, 0.0)  # both faces
    taper: tuple[float, float] = (0.0, 0.0)  # what they gain per metre downwards
    waist: float = 0.0  # height of a lattice tower below which it gets wider
    lamps: list[dict[str, Any]] = field(default_factory=list)
    attributes: dict[str, Any] = field(default_factory=dict)
    derived: set[str] = field(default_factory=set)  # rules this support owes something to
    x: float = 0.0  # metres in the frame of the scene
    y: float = 0.0
    ground: float = 0.0
    yaw: float = 0.0  # direction of the line; a double-T pole stands with its wide faces across it
    street: float | None = None  # direction of the side the conductors hang on
    feature: int = -1  # its number among the elements of the scene
    room: float = 0.0  # that far, low voltage could hang higher on it

    @property
    def is_pole(self) -> bool:
        return self.kind == "pole"

    def face(self, z: float, yaw: float) -> float:
        """Distance from the axis to the surface at a height, in a direction."""
        if not self.is_pole:
            return 0.0
        drop = max(0.0, (self.waist or self.visible) - z)
        a, b = (self.top[0] + self.taper[0] * drop) / 2, (self.top[1] + self.taper[1] * drop) / 2
        if self.shape == "circular":
            return a
        c, s = abs(math.cos(yaw - self.yaw)), abs(math.sin(yaw - self.yaw))
        return min(b / c if c > 1e-6 else math.inf, a / s if s > 1e-6 else math.inf)


class SupportSizes:
    """Fills in what a pole's record leaves open."""

    def __init__(self, rules: Rules, structures: list[Structure], voltage: Callable[[Structure], str]) -> None:
        """``voltage``: the highest one on a structure, ``hv``, ``mv`` or ``lv``."""
        self.rules = rules
        found: dict[str, Counter[float]] = defaultdict(Counter)
        for s in structures:
            if s.kind == "pole" and s.height_m:
                found[voltage(s)][s.height_m] += 1
        self.usual_length: dict[str, float] = {
            **rules.data["poles"]["default_length"],
            **{v: lengths.most_common(1)[0][0] for v, lengths in found.items()},
            "hv": rules.hv["default_height"],
        }

    def pole(self, support: Support, record: Structure | None, voltage: str) -> None:
        """Make ``support`` a pole or tower, from its record or from what is usual for the highest voltage on it."""
        poles, towers = self.rules.data["poles"], self.rules.hv
        support.kind = "pole"
        length = record.height_m if record else None
        strength = record.strength_dan if record else None
        shape = record.shape if record else None
        derived = support.derived
        if record is None or record.kind not in POLE_KINDS:
            derived.add("pole.assumed")
        if not length:
            length = self.usual_length[voltage]
            derived.add("pole.height")
        if not strength:
            strength = (towers if voltage == "hv" else poles)["default_strength_dan"]
            derived.add("pole.strength")
        if shape in ("self_supporting", "lattice"):
            derived |= {"tower.size"} | ({"tower.lattice"} if shape == "self_supporting" else set())
            support.length = support.visible = float(length)
            support.strength, support.shape, support.material = float(strength), "lattice", "steel"
            base, cage, support.waist = self.rules.lattice(support.visible, support.strength)
            support.top, support.taper = (cage, cage), ((base - cage) / support.waist,) * 2
            return
        if shape not in ("circular", "double_t", "rectangular"):
            derived.add("pole.shape")
            shape = "circular"
        support.length, support.strength, support.shape = float(length), float(strength), shape
        support.material = (record.material if record else None) or "concrete"
        if record and record.kind == "tower":  # its height is the visible one
            support.visible = support.length
        else:
            support.visible = support.length - self.rules.depth(support.length)
            derived.add("pole.depth")
        support.top = self.rules.pole_top(shape, support.strength)
        taper = poles["circular" if shape == "circular" else "double_t"]["taper"]
        support.taper = (taper[0], taper[1]) if isinstance(taper, list) else (taper, taper)
        derived.add("pole.size")
