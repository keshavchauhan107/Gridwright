"""Substations: devices where the data has them, and between them what a yard needs to connect them.

The data gives a device a place and two nodes. How it stands and what carries the conductors follows from what it is
connected to: the devices of a bay stand along it, the conductors to something far away hang between portals, and what
shares a busbar is joined to three conductors across the bays. Up to 40 kV, switchgear stands in cubicles and is joined
by buried cables.
"""

from __future__ import annotations

import itertools
import math
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, NamedTuple

import numpy as np

from gridwright_3d.circuits import Circuit, Span
from gridwright_3d.geo import Frame
from gridwright_3d.model import LonLat, PowerTransformer, SubstationEquipment
from gridwright_3d.parts import get_part
from gridwright_3d.parts.towers import string_length
from gridwright_3d.rules import Rules
from gridwright_3d.scene import PHASES, SURFACES, Lead, Point, Scene, Wire, offset, placed

XY = tuple[float, float]
SLOTS = {"A": -1, "B": 0, "C": 1}  # the phases side by side: the same order along each axis of the yard
QUARTER = math.pi / 2
UPSTAND = 1.5  # metres between the last device at a busbar and the string that ends it


@dataclass(slots=True, eq=False)
class Side:
    """One side of a device, with the points where its conductors are joined."""

    unit: Unit
    node: str
    kv: float
    out: float = 0.0  # direction away from the device
    points: dict[str, Point] = field(default_factory=dict)

    @property
    def middle(self) -> XY:
        x, y, _ = self.points["B"]
        return self.unit.at[0] + x, self.unit.at[1] + y


@dataclass(slots=True, eq=False)
class Unit:
    """A device or transformer that stands in the open."""

    record: PowerTransformer | SubstationEquipment
    feature: int
    support: int
    at: XY  # metres in the frame of the yard
    sides: list[Side] = field(default_factory=list)
    way: float = 0.0  # direction from its first side to its second


@dataclass(slots=True, eq=False)
class Portal:
    """Two columns and a beam on which conductors end."""

    support: int
    facing: float  # across the beam
    height: float
    kv: float
    order: str = "ABC"  # the phases along its beam


@dataclass(slots=True, eq=False)
class Busbar:
    """Three conductors over the bays they join."""

    way: float
    across: float  # where it lies, measured across its direction
    low: float  # from where to where along it
    high: float
    portals: list[Portal]
    sides: list[Side]
    record: SubstationEquipment | None


class LineEnd(NamedTuple):
    """The last span of a high-voltage line, and which of its ends nothing is joined to."""

    circuit: Circuit
    span: Span
    end: int
    lonlat: LonLat


def shared_places(places: list[LonLat]) -> list[LonLat]:
    """The same places, but those about a metre apart or less become one."""
    found: list[LonLat] = []
    for lon, lat in places:
        near = (p for p in found if abs(p[0] - lon) < 1e-5 and abs(p[1] - lat) < 1e-5)
        found.append(next(near, (lon, lat)))
    return found


def direction(a: XY, b: XY) -> float:
    return math.atan2(b[1] - a[1], b[0] - a[0])


def along(p: XY, way: float) -> float:
    return p[0] * math.cos(way) + p[1] * math.sin(way)


def mean4(yaws: Iterable[float]) -> float | None:
    """The common direction of lines that are parallel or square to each other."""
    turns = [4 * y for y in yaws]
    return math.atan2(sum(map(math.sin, turns)), sum(map(math.cos, turns))) / 4 if turns else None


class Yard:
    def __init__(
        self,
        scene: Scene,
        rules: Rules,
        records: list[PowerTransformer | SubstationEquipment],
        support: Callable[[LonLat], int],
        lines: list[LineEnd],
    ) -> None:
        """Decides where everything stands. ``support`` gives a place its number; ``lines`` that end near an open bay
        are led to it."""
        self.scene, self.rules, self.support = scene, rules, support
        self.rule: dict[str, Any] = rules.data["substations"]
        self.units: list[Unit] = []
        self.rows: dict[int, list[SubstationEquipment]] = defaultdict(list)  # support -> what cables lead to there
        self.nodes: dict[str, list[Side]] = defaultdict(list)
        self.portals: list[Portal] = []
        self.busbars: list[Busbar] = []
        self.pairs: list[tuple[Side, Side]] = []  # joined directly
        self.strung: list[tuple[Side, Portal, Portal, Side]] = []
        self.landed: list[tuple[Span, Portal, Side]] = []  # lines that end here
        records = [r for r in records if not _is(r, "bay")]
        bars = [r for r in records if isinstance(r, SubstationEquipment) and r.kind == "busbar"]
        self.bars = {r.from_node or r.to_node: r for r in reversed(bars)}  # node -> busbar
        standing = self._standing(records)
        lonlats = [at for _, at in standing]
        self.frame = Frame(*np.mean(lonlats, axis=0).tolist()) if standing else Frame(0.0, 0.0)
        for record, at in standing:
            self._stand(record, at)
        self.axis = self._axis()
        for unit in self.units:
            self._turn(unit)
        self._connect()
        self._land(lines)
        if hidden := len(bars) - sum(b.record is not None for b in self.busbars):
            self.scene.skipped["busbars of a substation"] += hidden

    # ------------------------------------------------------------------ what stands where
    def _open(self, kv: float | None) -> bool:
        return (kv or 0.0) > float(self.rule["indoor_up_to_kv"])

    def _standing(
        self, records: list[PowerTransformer | SubstationEquipment]
    ) -> list[tuple[PowerTransformer | SubstationEquipment, LonLat]]:
        """Devices with a place of their own. The place of a busbar stands for the whole substation, so several devices
        there have none; and two devices in the open cannot stand on one spot."""
        known = [(r, r.lonlat) for r in records if r.lonlat]
        places = shared_places([at for _, at in known])
        centre = {at for (r, _), at in zip(known, places, strict=True) if _is(r, "busbar")}
        devices = [(r, at) for (r, _), at in zip(known, places, strict=True) if not _is(r, "busbar")]
        everything = Counter(at for _, at in devices)
        in_the_open = Counter(at for r, at in devices if isinstance(r, PowerTransformer) or self._open(r.nominal_kv))
        found = [(r, at) for r, at in devices if everything[at] == 1 or (at not in centre and in_the_open[at] < 2)]
        if missing := sum(not _is(r, "busbar") for r in records) - len(found):
            self.scene.skipped["substation devices without a place of their own"] += missing
        return found

    def feature(self, record: PowerTransformer | SubstationEquipment) -> int:
        kind = "power_transformer" if isinstance(record, PowerTransformer) else "substation_equipment"
        return self.scene.feature(kind, record.id)

    def _stand(self, record: PowerTransformer | SubstationEquipment, lonlat: LonLat) -> None:
        support = self.support(lonlat)
        if isinstance(record, SubstationEquipment) and (
            record.kind == "capacitor_bank" or not self._open(record.nominal_kv)
        ):
            self.rows[support].append(record)
            return
        unit = Unit(record, self.feature(record), support, self._xy(lonlat))
        if isinstance(record, PowerTransformer):
            ends = [(record.primary_node, record.primary_kv), (record.secondary_node, record.secondary_kv)]
        else:
            ends = [(record.from_node, record.nominal_kv), (record.to_node, record.nominal_kv)]
        unit.sides = [Side(unit, node or "", kv or 0.0) for node, kv in ends]
        for side in unit.sides:
            if side.node and self._open(side.kv) and ends[0][0] != ends[1][0]:
                self.nodes[side.node].append(side)
        self.units.append(unit)

    def _xy(self, lonlat: LonLat) -> XY:
        x, y = self.frame.to_local(np.array(lonlat[0]), np.array(lonlat[1]))
        return float(x), float(y)

    def _is_busbar(self, node: str) -> bool:
        return len(self.nodes[node]) > (1 if node in self.bars else 2)

    # ------------------------------------------------------------------ directions
    def _axis(self) -> float:
        """The direction of the bays, up to right angles, from devices behind each other; else from the next ones."""
        yaws = [
            direction(a.unit.at, b.unit.at)
            for node, sides in self.nodes.items()
            if len(sides) == 2 and not self._is_busbar(node)
            for a, b in [sides]
        ]
        if not yaws and len(self.units) > 1:
            nearest = [
                min((o for o in self.units if o is not u), key=lambda o: math.dist(o.at, u.at)) for u in self.units
            ]
            yaws = [direction(u.at, o.at) for u, o in zip(self.units, nearest, strict=True)]
        first = mean4(yaws)
        if first is None:
            return 0.0
        # once more without those that stand askew
        return mean4(y for y in yaws if math.cos(4 * (y - first)) > 0.8) or first

    def _snap(self, yaw: float) -> float:
        return self.axis + round((yaw - self.axis) / QUARTER) * QUARTER

    def _side_by_side(self, way: float) -> float:
        """The axis across a direction. Phases lie along it from A to C, whichever way a device looks, so that they do
        not change places within a bay."""
        return self.axis + (round((way - self.axis) / QUARTER) + 1) % 2 * QUARTER

    def _turn(self, unit: Unit) -> None:
        """A device looks with each side towards what is connected there, above all towards what is near. What only
        shares a busbar with it counts if there is nothing else."""
        unit.way = self.axis
        for shared in (False, True):
            x = y = 0.0
            for sign, side in zip((-1, 1), unit.sides, strict=True):
                if side.node not in self.nodes or (self._is_busbar(side.node) and not shared):
                    continue
                for other in (o.unit for o in self.nodes[side.node] if o.unit is not unit):
                    dx, dy = other.at[0] - unit.at[0], other.at[1] - unit.at[1]
                    near = max(dx * dx + dy * dy, 0.01)
                    x, y = x + sign * dx / near, y + sign * dy / near
            if math.hypot(x, y) > 1e-6:
                unit.way = self._snap(math.atan2(y, x))
                break
        self._measure(unit)

    def _part(self, unit: Unit) -> tuple[Any, ...]:
        record = unit.record
        size = self.rules.yard(unit.sides[0].kv)
        if isinstance(record, PowerTransformer):
            length, width, height = self.rules.yard_transformer(record.rated_mva or 0.0)
            low = self.rules.yard(record.secondary_kv or 0.0)["bushing"] if self._open(record.secondary_kv) else 0.0
            spacing = round(min(size["phases"] * 0.7, length * 0.36), 2)
            rating = f"{record.rated_mva:g}" if record.rated_mva else ""
            return "power_transformer", length, width, height, size["bushing"], spacing, low, rating
        if record.kind == "breaker":
            return "breaker_pole", *size["breaker"], record.state == "open"
        return "disconnector_pole", size["live"], size["post"], size["gap"], record.state == "open"

    def _copies(self, unit: Unit) -> list[tuple[str, Point]]:
        """What of a device stands where: one pole per phase, or a transformer as a whole."""
        if isinstance(unit.record, PowerTransformer):
            return [("", (0.0, 0.0, 0.0))]
        across, apart = self._side_by_side(unit.way), self.rules.yard(unit.sides[0].kv)["phases"]
        return [(phase, offset(across, slot * apart, 0.0)) for phase, slot in SLOTS.items()]

    def _measure(self, unit: Unit) -> None:
        """Where conductors can be joined to a device."""
        first, second = unit.sides
        first.out, second.out = unit.way + math.pi, unit.way
        points = get_part(*self._part(unit)).points
        for phase, at in self._copies(unit):
            for side, letter in ((first, "a"), (second, "b")):
                if phase:
                    side.points[phase] = placed(points[f"{letter}0"], at, unit.way)
                    continue
                left = math.cos(unit.way + QUARTER - self._side_by_side(unit.way)) > 0  # its left is where C belongs
                for i, name in enumerate("CBA" if left else "ABC"):
                    if f"{letter}{i}" in points:
                        side.points[name] = placed(points[f"{letter}{i}"], at, unit.way)

    # ------------------------------------------------------------------ what joins them
    def _connect(self) -> None:
        for node, sides in self.nodes.items():
            if self._is_busbar(node):
                self._busbar(node, sides)
            elif len(sides) == 2:
                a, b = sides
                if math.dist(a.middle, b.middle) <= self.rule["direct"]:
                    self.pairs.append((a, b))
                else:
                    self.strung.append((a, self._beside(a, b.unit.at), self._beside(b, a.unit.at), b))

    def _portal(self, at: XY, facing: float, height: float, kv: float) -> Portal:
        lon, lat = self.frame.to_lonlat(np.array(at[0]), np.array(at[1]))
        portal = Portal(self.support((float(lon), float(lat))), facing, height, kv)
        self.portals.append(portal)
        return portal

    def _beside(self, side: Side, other: XY) -> Portal:
        """The portal at which the conductors from something far away come down to a device."""
        way, size = self._snap(direction(side.unit.at, other)), self.rules.yard(side.kv)
        if math.cos(way - side.out) < -0.5:  # they come from behind it and pass over it
            way = side.out
        distance = max(along((x, y), way) for x, y, _ in side.points.values()) + self.rule["beside"]
        ahead = 0.0
        if math.cos(way - side.out) < 0.5:  # from its side: the beam begins in front of its terminals
            ahead = max(along((x, y), side.out) for x, y, _ in side.points.values()) + size["phases"] + 1.0
        x, y, _ = offset(way, distance, 0.0, side.out, ahead)
        return self._portal((side.unit.at[0] + x, side.unit.at[1] + y), way, size["gantry"], side.kv)

    def _busbar(self, node: str, sides: list[Side]) -> None:
        """Across most of its bays: over a device that stands in its line, or else in front of them."""
        kv = sides[0].kv
        size = self.rules.yard(kv)
        way = Counter(self._side_by_side(s.unit.way) for s in sides).most_common(1)[0][0]
        cross = self._side_by_side(way)
        in_line = [along(s.unit.at, cross) for s in sides if self._side_by_side(s.unit.way) != way]
        forward = [along(s.middle, cross) for s in sides if math.cos(s.out - cross) > 0.5]
        backward = [along(s.middle, cross) for s in sides if math.cos(s.out - cross) < -0.5]
        step = 1 if len(forward) >= len(backward) else -1
        if in_line:
            at = sum(in_line) / len(in_line)
        elif forward and backward and max(forward) < min(backward):
            at = (max(forward) + min(backward)) / 2
        else:
            at = (max(forward) if step > 0 else min(backward)) + step * (size["phases"] + UPSTAND)
        reach = [along((s.unit.at[0] + x, s.unit.at[1] + y), way) for s in sides for x, y, _ in s.points.values()]
        room = UPSTAND + string_length(int(self.rules.insulation(kv)["discs"]), strain=True)
        low, high = min(reach) - room, max(reach) + room
        width = 2 * size["phases"] + 2.0
        while not in_line and any(
            b.way == way and abs(b.across - at) < width and b.low < high and low < b.high for b in self.busbars
        ):
            at += step * width
        stops = [low, *self._between(sorted({along(s.middle, way) for s in sides}), low, high), high]
        portals = []
        for stop in stops:
            (x, y, _), (dx, dy, _) = offset(cross, at, 0.0), offset(way, stop, 0.0)
            portals.append(self._portal((x + dx, y + dy), way, size["bus"], kv))
        self.busbars.append(Busbar(way, at, low, high, portals, sides, self.bars.get(node)))

    def _between(self, bays: list[float], low: float, high: float) -> list[float]:
        """Where a long busbar gets further portals: halfway between two bays, clear of their conductors."""
        count = math.ceil((high - low) / self.rule["bus_span"])
        free = [(a + b) / 2 for a, b in itertools.pairwise(bays) if b - a > 4.0]
        wanted = [low + (high - low) * k / count for k in range(1, count)]
        return sorted({min(free, key=lambda f: abs(f - w)) for w in wanted} if free else set(wanted))

    def _land(self, lines: list[LineEnd]) -> None:
        """Lines end at the closest bay of their voltage that nothing is joined to."""
        open_sides = [s[0] for node, s in self.nodes.items() if len(s) == 1 and node not in self.bars]
        found: list[tuple[float, int, LineEnd, Side, XY]] = []
        for line, side in itertools.product(lines, open_sides):
            if abs(line.circuit.kv - side.kv) > 0.1 * side.kv:
                continue
            at = self._xy(line.lonlat)
            away = math.dist(at, side.unit.at)
            if away <= self.rule["line_end"]:
                named = line.span.node(line.end) == f"hv/{side.node}"
                found.append((0.0 if named else away, len(found), line, side, at))
        taken: set[int] = set()
        for _, _, line, side, at in sorted(found, key=lambda f: f[:2]):
            if id(line.span) in taken or id(side) in taken:
                continue
            taken |= {id(line.span), id(side)}
            portal, last = self._beside(side, at), line.span
            if math.cos(portal.facing - side.out) < 0.5:  # beside the device: the phase next to it ends closest
                nearest = max(side.points, key=lambda p: along(side.points[p][:2], portal.facing))
                outwards = math.cos(self._side_by_side(portal.facing) - side.out) > 0
                portal.order = "ABC" if (nearest == "A") is outwards else "CBA"
            node = last.node(line.end)
            span = Span(
                last.feature, last.circuit, last.support(line.end), portal.support, node, f"{node}~yard", last.phases,
                "high", last.diameter,
            )  # fmt: skip
            line.circuit.spans.append(span)
            self.landed.append((span, portal, side))
            if line.span.node(line.end) != f"hv/{side.node}":
                self.scene.note(side.unit.feature, "substation.line_end")

    # ------------------------------------------------------------------ drawing
    def draw(self, structure: dict[int, int]) -> None:
        """Places the devices, portals and conductors, once every support has its height."""
        for record in (r for row in self.rows.values() for r in row):
            self.scene.facts[self.feature(record)] |= describe(record)
        for unit in self.units:
            self._draw_unit(unit)
        for portal in self.portals:
            self._draw_portal(portal, structure[portal.support])
        for a, b in self.pairs:
            self._join(a, b)
        for a, first, second, b in self.strung:
            way = self._heading(first, second)
            ends = self._anchor(first, way, structure), self._anchor(second, way + math.pi, structure)
            owner = b.unit if isinstance(a.unit.record, PowerTransformer) else a.unit
            for wire in self._string(first, ends[0], second, ends[1], owner.feature):
                self.scene.wires.append(wire)
            for side, portal, held in ((a, first, ends[0]), (b, second, ends[1])):
                self._drop(side, portal.support, held)
        for busbar in self.busbars:
            self._draw_busbar(busbar, structure)
        for span, portal, side in self.landed:
            held = self._anchor(portal, span.out(1), structure)
            span.ends[1].update(held)
            self._drop(side, portal.support, held)

    def _heading(self, a: Portal, b: Portal) -> float:
        p, q = self.scene.supports[a.support], self.scene.supports[b.support]
        return direction((p.x, p.y), (q.x, q.y))

    def _draw_unit(self, unit: Unit) -> None:
        part, record = self._part(unit), unit.record
        for _, at in self._copies(unit):
            self.scene.place(part, unit.support, at, unit.way, unit.feature)
        facts = self.scene.facts[unit.feature]
        if isinstance(record, PowerTransformer):
            forced = [m for m in (record.rated_mva, *record.forced_mva) if m]
            facts |= {
                "what": "power_transformer",
                "name": record.name,
                "voltages_kv": " / ".join(f"{v:g}" for v in (record.primary_kv, record.secondary_kv) if v),
                "ratings_mva": " / ".join(f"{m:g}" for m in forced),
                "size_m": [part[3], part[1], part[2]],
            }
        else:
            facts |= describe(record)
        self.scene.note(unit.feature, "substation.direction", "substation.size", "substation.spacing")

    def _draw_portal(self, portal: Portal, feature: int) -> None:
        apart = self.rules.yard(portal.kv)["phases"]
        part = ("gantry", round(2 * apart + 3.5, 2), portal.height)
        self.scene.place(part, portal.support, (0.0, 0.0, 0.0), portal.facing, feature)
        self.scene.supports[portal.support].visible = portal.height  # where an earth wire ends
        self.scene.facts[feature] |= {"shape": "portal", "height_above_ground_m": portal.height, "assumed": True}
        self.scene.note(feature, "substation.portal")

    def _anchor(self, portal: Portal, out: float, structure: dict[int, int]) -> dict[str, Point]:
        """Strings of insulators on the beam, for conductors that leave in a direction. Returns where those begin."""
        across, apart = self._side_by_side(portal.facing), self.rules.yard(portal.kv)["phases"]
        discs = int(self.rules.insulation(portal.kv)["discs"])
        held = {}
        for phase, slot in zip(portal.order, SLOTS.values(), strict=True):
            at = offset(across, slot * apart, portal.height)
            self.scene.place(("insulator_string", discs, True), portal.support, at, out, structure[portal.support])
            held[phase] = offset(out, string_length(discs, strain=True), portal.height, across, slot * apart)
        return held

    def _string(self, a: Portal, start: dict[str, Point], b: Portal, stop: dict[str, Point], owner: int) -> list[Wire]:
        """Three conductors from portal to portal."""
        p, q = self.scene.supports[a.support], self.scene.supports[b.support]
        sag = self.rule["sag"] * math.hypot(q.x - p.x, q.y - p.y)
        radius, surface = self.rule["conductor"] / 2, SURFACES["aluminium"]
        return [
            Wire(a.support, start[n], b.support, stop[n], sag, radius, PHASES[n], surface, owner, True) for n in SLOTS
        ]

    def _join(self, a: Side, b: Side) -> None:
        """Slack conductors between two devices beside each other."""
        i, j, radius = a.unit.support, b.unit.support, self.rule["conductor"] / 2
        for phase, start in a.points.items():
            stop = b.points[phase]
            sag = 0.05 * math.dist(self.scene.world(i, start), self.scene.world(j, stop))
            self.scene.wires.append(
                Wire(i, start, j, stop, sag, radius, PHASES[phase], SURFACES["aluminium"], a.unit.feature, False)
            )

    def _drop(self, side: Side, support: int, points: dict[str, Point]) -> None:
        """Conductors that hang down from points of another support and then run level to a device, so that they pass
        well below the other phases."""
        i, radius = side.unit.support, self.rule["conductor"] / 2
        for phase, end in points.items():
            start = side.points[phase]
            top = self.scene.relative(i, self.scene.world(support, end))
            pull = (top[0], top[1], min(start[2], top[2]))
            self.scene.leads.append(
                Lead(i, start, pull, top, 10, radius, PHASES[phase], SURFACES["aluminium"], side.unit.feature)
            )

    def _draw_busbar(self, busbar: Busbar, structure: dict[int, int]) -> None:
        owner = structure[busbar.portals[0].support]
        if busbar.record:
            owner = self.feature(busbar.record)
            self.scene.facts[owner] |= describe(busbar.record)
            self.scene.note(owner, "substation.portal", "substation.spacing")
        wires: dict[str, list[Wire]] = defaultdict(list)
        before: dict[str, Point] | None = None
        for a, b in itertools.pairwise(busbar.portals):
            start = self._anchor(a, busbar.way, structure)
            stop = self._anchor(b, busbar.way + math.pi, structure)
            for phase, wire in zip(SLOTS, self._string(a, start, b, stop, owner), strict=True):
                wires[phase].append(wire)
                self.scene.wires.append(wire)
                if before:  # past the portal between two spans
                    p, q = before[phase], start[phase]
                    pull = ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2, p[2] - 2.0)
                    lead = Lead(a.support, p, pull, q, 8, wire.radius, wire.phase, wire.surface, owner)
                    self.scene.leads.append(lead)
            before = stop
        for side in busbar.sides:
            for phase, point in side.points.items():
                support, end = self._nearest(wires[phase], side.unit.support, point, busbar.way)
                self._drop(side, support, {phase: end})

    def _nearest(self, wires: list[Wire], support: int, point: Point, way: float) -> tuple[int, Point]:
        """The point of a busbar's conductor beside a device, seen from the support where that conductor begins."""
        x, y, _ = self.scene.world(support, point)
        best: tuple[float, Wire, float] | None = None
        for wire in wires:
            a, b = self.scene.world(wire.a, wire.from_), self.scene.world(wire.b, wire.to)
            low, high, here = (along(p, way) for p in (a[:2], b[:2], (x, y)))
            share = min(1.0, max(0.0, (here - low) / (high - low)))
            away = abs(low + share * (high - low) - here)
            if best is None or away < best[0]:
                best = (away, wire, share)
        assert best  # noqa: S101  (a busbar has at least one span)
        _, wire, share = best
        return wire.a, self.scene.on_wire(wire, share, wire.a)

    def arrange(self, circuits: list[Circuit]) -> None:
        """The phases of a line that ends here hang on its towers so that they do not cross on the last span: where a
        structure holds one circuit, the middle conductor is alone on its side."""
        for span, portal, _ in self.landed:
            first = self._side_by_side(portal.facing) + (math.pi if portal.order == "ABC" else 0.0)
            circuits[span.circuit].order = "BCA" if math.cos(span.side - first) > 0 else "BAC"

    # ------------------------------------------------------------------ room for what stands in rows
    @property
    def row_way(self) -> float:
        """Direction of the rows of cubicles: along the side of the yard on which most of them are."""
        places = [self._local(i) for i in self.rows]
        if len(places) < 2:
            return self.axis
        spans = {w: max(v) - min(v) for w in (self.axis, self.axis + QUARTER) if (v := [along(p, w) for p in places])}
        return max(spans, key=lambda w: spans[w])

    def _local(self, support: int) -> XY:
        s = self.scene.supports[support]
        return self._xy((s.lon, s.lat))

    def distance(self, support: int) -> float:
        """From a place to the closest thing of the yard."""
        here = self._local(support)
        places = [u.at for u in self.units] + [self._local(i) for i in self.rows]
        return min((math.dist(here, p) for p in places), default=math.inf)

    def footprint(self) -> list[tuple[int, float]]:
        """Supports of what stands in the open, each with the radius of the circle it needs."""
        found = [(p.support, self.rules.yard(p.kv)["phases"] + 2.2) for p in self.portals]
        for unit in self.units:
            if isinstance(unit.record, PowerTransformer):
                found.append((unit.support, self.rules.yard_transformer(unit.record.rated_mva or 0.0)[0] / 2 + 1.6))
            else:
                found.append((unit.support, self.rules.yard(unit.sides[0].kv)["phases"] + 0.8))
        return found


def _is(record: PowerTransformer | SubstationEquipment, kind: str) -> bool:
    return isinstance(record, SubstationEquipment) and record.kind == kind


def describe(record: SubstationEquipment) -> dict[str, Any]:
    """What the scene can tell about a device of a substation."""
    facts = {"what": record.kind, "name": record.name, "nominal_kv": record.nominal_kv}
    if record.kind not in ("busbar", "capacitor_bank"):
        facts |= {"state": record.state, "rated_current_a": record.rated_current_a}
    return facts
