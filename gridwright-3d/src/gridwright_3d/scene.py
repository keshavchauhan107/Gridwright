"""The content of a scene: placed parts, conductors, and what each belongs to.

Positions are metres from the ground point of a support (x east, y north, z up), so that every tile can place its
supports in its own frame without loss.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any, NamedTuple

import numpy as np
from numpy.typing import NDArray

from gridwright_3d.geo import Floats
from gridwright_3d.supports import Support

Ints = NDArray[np.int64]

Point = tuple[float, float, float]
PHASES = {"A": 1, "B": 2, "C": 3, "N": 4}  # 0: a conductor that carries no phase of its own, or several
SURFACES = {"aluminium": 0, "covered": 1, "steel": 2, "copper": 3, "concrete": 4, "wood": 5}


class Feature(NamedTuple):
    """An element of the platform that can be selected in the scene."""

    kind: str  # gltf.KINDS; support: something assumed that carries others, as the data has nothing here
    id: str
    feeder: str


class PlacedPart(NamedTuple):
    part: tuple[Any, ...]  # name and sizes (parts.get_part)
    support: int
    at: Point
    yaw: float
    feature: int


class Wire(NamedTuple):
    """A sagging conductor between two supports, drawn from ``start`` to ``end`` (shares of the span)."""

    a: int
    from_: Point
    b: int
    to: Point
    sag: float
    radius: float
    phase: int
    surface: int
    feature: int
    far: bool  # also drawn from a distance
    start: float = 0.0
    end: float = 1.0
    low_voltage: bool = False


class Strung(NamedTuple):
    """The conductors that a circuit has between two supports. They follow each other in ``Scene.wires``."""

    feature: int
    a: int
    b: int
    voltage: str  # lv | mv | hv
    kv: float  # 0 if it is not known
    kind: str  # how they sag: a key of ``heat`` in the construction rules
    first: int
    number: int


class Lead(NamedTuple):
    """A short connection at one support: a curve from ``a`` to ``b`` that is drawn towards ``pull`` on its way."""

    support: int
    a: Point
    pull: Point
    b: Point
    steps: int  # straight pieces it is made of
    radius: float
    phase: int
    surface: int
    feature: int
    low_voltage: bool = False


def columns(items: list[Any], kind: Any) -> dict[str, tuple[Any, ...]]:
    """The fields of many named tuples, each as one column, so that they can be worked on all at once."""
    fields = zip(*items, strict=True) if items else ((),) * len(kind._fields)
    return dict(zip(kind._fields, fields, strict=True))


def points(column: tuple[Any, ...]) -> Floats:
    return np.array(column, dtype=float).reshape(-1, 3)


@dataclass(frozen=True)
class Curves:
    """All wires in the frame of the scene. Each runs from ``a`` to ``b`` and hangs ``sag`` below in the middle."""

    a: Floats
    b: Floats
    sag: Floats
    feature: Ints

    def at(self, shares: Floats) -> Floats:
        """Points at some shares of the spans: wires x shares x 3."""
        p = self.a[:, None] + (self.b - self.a)[:, None] * shares[:, None]
        p[..., 2] -= 4 * self.sag[:, None] * shares * (1 - shares)
        return p


@dataclass
class Scene:
    lon: float = 0.0  # origin of the frame the supports are measured in
    lat: float = 0.0
    supports: list[Support] = field(default_factory=list)
    features: list[Feature] = field(default_factory=list)
    parts: list[PlacedPart] = field(default_factory=list)
    wires: list[Wire] = field(default_factory=list)
    strung: list[Strung] = field(default_factory=list)
    leads: list[Lead] = field(default_factory=list)
    derived: dict[str, set[int]] = field(default_factory=lambda: defaultdict(set))  # rule -> features it was used for
    facts: dict[int, dict[str, Any]] = field(default_factory=lambda: defaultdict(dict))
    skipped: dict[str, int] = field(default_factory=lambda: defaultdict(int))  # reason -> elements not drawn
    _index: dict[tuple[str, str, str], int] = field(default_factory=dict)

    def feature(self, kind: str, id: str, feeder: str = "") -> int:
        """The number of an element. Ids are unique per feeder, except those of structures, which feeders share."""
        key = (kind, id, "" if kind == "structure" else feeder)
        if (i := self._index.get(key)) is None:
            i = self._index[key] = len(self.features)
            self.features.append(Feature(kind, id, feeder))
        return i

    def note(self, feature: int, *rules: str) -> None:
        for rule in rules:
            self.derived[rule].add(feature)

    def place(self, part: tuple[Any, ...], support: int, at: Point, yaw: float, feature: int) -> None:
        self.parts.append(PlacedPart(part, support, at, yaw, feature))

    @cached_property
    def curves(self) -> Curves:
        """The wires, once all of them hang."""
        w = columns(self.wires, Wire)
        foot = np.array([(s.x, s.y, s.ground) for s in self.supports]).reshape(-1, 3)
        a, b = foot[np.array(w["a"], dtype=int)], foot[np.array(w["b"], dtype=int)]
        sag, feature = np.array(w["sag"], dtype=float), np.array(w["feature"], dtype=int)
        return Curves(a + points(w["from_"]), b + points(w["to"]), sag, feature)

    def world(self, support: int, p: Point) -> Point:
        s = self.supports[support]
        return p[0] + s.x, p[1] + s.y, p[2] + s.ground

    def relative(self, support: int, p: Point) -> Point:
        s = self.supports[support]
        return p[0] - s.x, p[1] - s.y, p[2] - s.ground

    def on_wire(self, wire: Wire, t: float, support: int) -> Point:
        """A point of a conductor at a share of its span, seen from a support."""
        a, b = self.world(wire.a, wire.from_), self.world(wire.b, wire.to)
        x, y, z = (u + (v - u) * t for u, v in zip(a, b, strict=True))
        return self.relative(support, (x, y, z - 4 * wire.sag * t * (1 - t)))


def offset(yaw: float, distance: float, z: float, side: float = 0.0, across: float = 0.0) -> Point:
    """A point at a distance in one direction and, optionally, another one ``across`` in the direction ``side``."""
    if not across:
        return math.cos(yaw) * distance, math.sin(yaw) * distance, z
    return (
        math.cos(yaw) * distance + math.cos(side) * across,
        math.sin(yaw) * distance + math.sin(side) * across,
        z,
    )


def placed(point: Point, at: Point, yaw: float) -> Point:
    """A point of a part after the part was placed."""
    c, s = math.cos(yaw), math.sin(yaw)
    return at[0] + point[0] * c - point[1] * s, at[1] + point[0] * s + point[1] * c, at[2] + point[2]
