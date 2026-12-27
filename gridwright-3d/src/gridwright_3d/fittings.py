"""Puts devices on their poles, or on the ground where there is none, and joins them to the conductors."""

from __future__ import annotations

import itertools
import math
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from gridwright_3d.circuits import angle
from gridwright_3d.model import Device, Equipment
from gridwright_3d.parts import get_part
from gridwright_3d.rigging import BUNDLE, Fixture, Rigging, Terminal
from gridwright_3d.rules import Rules
from gridwright_3d.scene import PHASES, SURFACES, Lead, Point, Scene, offset, placed
from gridwright_3d.supports import Support

RECLOSER_LIKE = {"recloser", "breaker", "sectionalizer"}
CONTAINERS = {"bess", "generator"}
LARGE = {"transformer", "capacitor_bank"}  # what needs more room on the ground than a cubicle
LEAD_RADIUS = {"hv": 0.010, "mv": 0.006, "lv": 0.009}
JUMPER = 1.3  # metres a high-voltage loop hangs through below an arm


@dataclass(slots=True)
class Piece:
    """A device as it is connected: between two nodes, at one support."""

    device: Device
    feature: int
    supply: str  # node on the side of the source
    load: str
    phases: str
    equipment: Equipment | None = None

    @property
    def is_open(self) -> bool:
        return self.device.state == "open"


@dataclass(slots=True)
class CableEnd:
    """A buried cable that comes up at a pole."""

    node: str
    phases: str
    feature: int
    voltage: str = "mv"
    other: int = -1  # the support at its other end


class Fitter:
    def __init__(self, scene: Scene, rules: Rules, rigging: Rigging, structure: dict[int, int]) -> None:
        self.scene, self.rules, self.rigging, self.structure = scene, rules, rigging, structure
        self.gear: dict[str, Any] = rules.data["switchgear"]
        self.arm = (rigging.arm[1], rigging.arm[2])

    # ------------------------------------------------------------------ on a pole
    def equip(self, support: Support, pieces: list[Piece]) -> None:
        """Devices of a pole, in the order in which they are fed."""
        for piece in pieces:
            kind = piece.device.type
            if kind == "transformer":
                self._transformer(support, piece)
            elif kind in ("fuse", "switch"):
                self._switch(support, piece)
            elif kind in RECLOSER_LIKE:
                self._recloser(support, piece)
            elif kind == "regulator":
                self._regulator(support, piece)
            elif kind == "shunt_capacitor":
                self._capacitors(support, piece)
            elif kind in CONTAINERS:
                self._container(support, piece)
            self.scene.note(piece.feature, "device.position", "device.size")

    def _start(self, support: Support) -> float:
        """Height of the first device under the line."""
        low = self.rigging.fitted[support.index].low
        return low - self.gear["below_line"] if low is not None else support.visible - 0.6

    def _room(self, support: Support, yaw: float, top: float, below: float, above: float) -> float:
        """The highest free place on one side of the pole for something this high; takes the place."""
        fixtures = self.rigging.fitted[support.index].fixtures
        z = top
        while z - below > 3.0 and any(
            angle(f.yaw, yaw) < math.radians(60) and z - below < f.high + 0.12 and z + above > f.low - 0.12
            for f in fixtures
        ):
            z -= 0.1
        fixtures.append(Fixture(yaw, z - below, z + above))
        return z

    def _facing(self, support: Support, piece: Piece) -> float | None:
        """Direction of the span a device feeds, or of the one that feeds it."""
        for node in (piece.load, piece.supply):
            for t in self.rigging.fitted[support.index].terminals:
                if t.node == node and t.out is not None:
                    return t.out
        return None

    def _order(self, support: Support, piece: Piece, spots: list[Point]) -> str:
        """Phases from left to right, the way round that keeps the connections short."""
        phases = piece.phases[: len(spots)]
        for node in (piece.supply, piece.load):
            for t in self.rigging.fitted[support.index].terminals:
                if t.node == node and all(p in t.points for p in phases):
                    there, back = (
                        sum(math.dist(t.points[p], spot) for p, spot in zip(way, spots, strict=False))
                        for way in (phases, phases[::-1])
                    )
                    return phases if there <= back else phases[::-1]
        return phases

    def _connect(
        self, support: Support, piece: Piece, side: str, points: dict[str, Point], voltage: str = "mv"
    ) -> None:
        node = piece.supply if side == "a" else piece.load
        if points:
            self.rigging.fitted[support.index].terminals.append(
                Terminal(node, points, piece.feature, voltage=voltage, device=True)
            )

    def _three_phase(self, support: Support, piece: Piece, part: tuple[Any, ...], at: Point, yaw: float) -> None:
        """Places a part with one set of terminals per phase and joins it on both sides."""
        self.scene.place(part, support.index, at, yaw, piece.feature)
        ends = {n: placed(p, at, yaw) for n, p in get_part(*part).points.items()}
        spots = [ends[f"a{i}"] for i in range(3) if f"a{i}" in ends]
        order = self._order(support, piece, spots)
        for side in "ab":
            points = {p: ends[f"{side}{i}"] for i, p in enumerate(order) if f"{side}{i}" in ends}
            self._connect(support, piece, side, points)
        self._height(piece, at[2])

    def _height(self, piece: Piece, z: float) -> None:
        self.scene.facts[piece.feature]["height_above_ground_m"] = round(z, 2)

    def _back(self, support: Support) -> float:
        """The side away from the conductors."""
        return (support.street if support.street is not None else support.yaw + math.pi / 2) + math.pi

    def _switch(self, support: Support, piece: Piece) -> None:
        """Fuse cut-outs or knife switches side by side on a crossarm, or one load-break switch for all phases."""
        facing = self._facing(support, piece)
        yaw = self._back(support) if facing is None else facing
        i, spacing = support.index, self.gear["phase_spacing"]
        load_break = piece.device.type == "switch" and "LOAD_BREAK" in f"{piece.device.equipment_id}".upper()
        if load_break or piece.device.attributes.get("cim_type") == "LoadBreakSwitch":
            z = self._room(support, yaw, self._start(support) - 0.2, 0.2, 0.5)
            at = offset(yaw, support.face(z, yaw) + 0.40, z)
            self.scene.place(("bracket", 0.62), i, offset(yaw, support.face(z, yaw), z), yaw, self.structure[i])
            self._three_phase(support, piece, ("load_break_switch", piece.is_open, spacing), at, yaw)
            return
        name = "cutout" if piece.device.type == "fuse" else "knife_switch"
        part = (name, piece.is_open)
        z = self._room(support, yaw, self._start(support), 0.5, 0.35)
        distance = support.face(z, yaw) + self.arm[0] / 2
        count = len(piece.phases)
        self.scene.place(
            ("crossarm", spacing * max(count - 1, 1) + 0.4, *self.arm, False), i, offset(yaw, distance, z), yaw,
            self.structure[i],
        )  # fmt: skip
        spots = [
            offset(yaw, distance + self.arm[0] / 2, z, yaw + math.pi / 2, ((count - 1) / 2 - k) * spacing)
            for k in range(count)
        ]
        ends = get_part(*part).points
        sides: dict[str, dict[str, Point]] = {"a": {}, "b": {}}
        for phase, at in zip(self._order(support, piece, spots), spots, strict=False):
            self.scene.place(part, i, at, yaw, piece.feature)
            for side in "ab":
                sides[side][phase] = placed(ends[f"{side}0"], at, yaw)
        for side in "ab":
            self._connect(support, piece, side, sides[side])
        self._height(piece, z)

    def _recloser(self, support: Support, piece: Piece) -> None:
        size, box = self.gear["recloser"], self.gear["control_box"]
        above = size["height"] - size["box"]
        yaw = self._back(support)
        z = self._room(support, yaw, self._start(support) - above, size["box"] + 0.05, above)
        at = offset(yaw, support.face(z, yaw), z)
        part = ("recloser", piece.is_open, *(size[k] for k in ("width", "depth", "box", "height", "bushing", "pitch")))
        self._three_phase(support, piece, part, at, yaw)
        low = box["above_ground"]
        if z - size["box"] - low > 1.0:
            conduit = z - size["box"] - low - box["height"] / 2
            part = ("control_box", box["width"], box["depth"], box["height"], round(conduit, 1))
            self.scene.place(part, support.index, offset(yaw, support.face(low, yaw), low), yaw, piece.feature)

    def _regulator(self, support: Support, piece: Piece) -> None:
        """One single-phase regulator per phase, side by side."""
        yaw = self._back(support)
        kva = (piece.equipment.rated_kva if piece.equipment else None) or 100.0
        height, length, width = self.rules.transformer_size(1, kva)
        z = self._room(support, yaw, self._start(support) - 0.42, height - 0.3, 0.42)
        part = ("transformer", 1, height, length, width, "")
        ends = get_part(*part).points
        face, sides = support.face(z, yaw), {"a": {}, "b": {}}  # type: ignore[var-annotated]
        self.scene.place(("crossarm", 2.4, *self.arm, False), support.index, offset(yaw, face, z), yaw, piece.feature)
        for k, phase in enumerate(piece.phases):
            at = offset(yaw, face, z, yaw + math.pi / 2, (1 - k) * 0.95)
            self.scene.place(part, support.index, at, yaw, piece.feature)
            sides["a"][phase], sides["b"][phase] = placed(ends["a0"], at, yaw), placed(ends["b1"], at, yaw)
        for side in "ab":
            self._connect(support, piece, side, sides[side])
        self._height(piece, z)

    def _capacitors(self, support: Support, piece: Piece) -> None:
        yaw = self._back(support)
        z = self._room(support, yaw, self._start(support) - 0.2, 0.6, 0.25)
        self._three_phase(support, piece, ("capacitor_bank", 6), offset(yaw, support.face(z, yaw), z), yaw)

    def _transformer(self, support: Support, piece: Piece) -> None:
        rule, state = self.rules.data["transformers"], self.rigging.fitted[support.index]
        kva = (piece.equipment.rated_kva if piece.equipment else None) or 45.0
        phases = (piece.equipment.phases if piece.equipment else None) or len(piece.phases)
        if piece.device.attributes.get("mounting") == "cabin" or kva > rule["pole_max_kva"]:
            back = self._back(support)
            self._on_foot(support, piece, offset(back, 4.0, 0.0), back + math.pi / 2)
            self.cable_end(support, CableEnd(piece.supply, piece.phases, piece.feature))
            return
        height, length, width = self.rules.transformer_size(phases, kva)
        above = 0.42  # lid and bushings over the upper support
        back = self._back(support)
        taken = [t for t in state.transformers if angle(t, back) < 1.0]
        yaw = back if not taken else back + math.pi / 2 * (1 if len(state.transformers) == 1 else -1)
        state.transformers.append(yaw)
        top = support.visible - rule["below_top"]
        if state.low is not None:
            top = min(top, state.low - 0.6 - above)
        z = self._room(support, yaw, max(top, 3.5 + height - above), height - above, above)
        at = offset(yaw, support.face(z, yaw), z)
        part = ("transformer", 3 if phases >= 3 else 1, height, length, width, f"{kva:g}")
        self.scene.place(part, support.index, at, yaw, piece.feature)
        ends = {n: placed(p, at, yaw) for n, p in get_part(*part).points.items()}
        spots = [ends[f"a{i}"] for i in range(3) if f"a{i}" in ends]
        order = self._order(support, piece, spots)
        self._connect(support, piece, "a", dict(zip(order, spots, strict=False)))
        low = [ends[f"b{i}"] for i in range(4) if f"b{i}" in ends]
        self._connect(support, piece, "b", dict(zip("NABC" if phases >= 3 else "ANB", low, strict=False)), "lv")
        self._height(piece, z)
        self.scene.facts[piece.feature]["size_m"] = [height, length, width]
        self.scene.note(piece.feature, "transformer.size", "transformer.position")

    # ------------------------------------------------------------------ on the ground
    def _housing(self, support: Support, piece: Piece) -> tuple[tuple[Any, ...], str]:
        """What a transformer stands in that does not hang on a pole, and why."""
        size = self.rules.data["transformers"]
        if piece.device.attributes.get("mounting") == "cabin":
            return ("cabin", *size["cabin"]), "transformer.cabin"
        if support.is_pole:
            return ("cabin", *size["cabin"]), "transformer.heavy"
        return ("pad_transformer", *size["pad"]), "transformer.pad"

    def _on_foot(self, support: Support, piece: Piece, at: Point, yaw: float) -> None:
        part, rule = self._housing(support, piece)
        self.scene.place(part, support.index, at, yaw, piece.feature)
        self.scene.note(piece.feature, rule)

    def _container(self, support: Support, piece: Piece) -> None:
        yaw = self._back(support)
        self.scene.place(("container", piece.device.type), support.index, offset(yaw, 5.0, 0.0), yaw, piece.feature)

    def ground_plan(self, support: Support, pieces: list[Piece]) -> list[tuple[Piece, Point, float]]:
        """Devices without a pole as a group, each with its place in it and the radius of the room it needs:
        transformers and racks of capacitors, and before them everything else as a row of cubicles."""
        width, depth, _ = self.gear["cubicle"]
        along, front = support.yaw, support.yaw - math.pi / 2
        large = [p for p in pieces if p.device.type in LARGE]
        row = [p for p in pieces if p.device.type not in LARGE and p.device.type not in CONTAINERS]
        distance = depth / 2 + 2.1 if large else 0.0
        found = []
        for k, p in enumerate(large):
            length, broad = self._housing(support, p)[0][1:3] if p.device.type == "transformer" else (4.0, 3.0)
            found.append((p, offset(along, k * 5.5, 0.0), math.hypot(length, broad) / 2 + 0.1))
        found += [
            (p, offset(along, (k - (len(row) - 1) / 2) * width, 0.0, front, distance), depth / 2 + 0.1)
            for k, p in enumerate(row)
        ]
        return found + [(p, (0.0, 0.0, 0.0), 0.0) for p in pieces if p.device.type in CONTAINERS]

    def on_ground(self, support: Support, plan: list[tuple[Piece, Point, float]], middle: Point) -> None:
        """Places a group from :meth:`ground_plan` around a point."""
        width, depth, height = self.gear["cubicle"]
        for piece, (x, y, _), _ in plan:
            at, kind = (middle[0] + x, middle[1] + y, 0.0), piece.device.type
            if kind == "transformer":
                self._on_foot(support, piece, at, support.yaw)
                continue
            if kind in CONTAINERS:
                self._container(support, piece)
                continue
            part: tuple[Any, ...] = ("cubicle", "breaker" if kind in RECLOSER_LIKE else "switch", width, depth, height)
            yaw = support.yaw
            if kind == "capacitor_bank":
                part, yaw = ("capacitor_rack", self.rules.data["substations"]["capacitor_tiers"]), yaw + math.pi / 2
            else:
                part = (*part, piece.is_open)
            self.scene.place(part, support.index, at, yaw, piece.feature)
            self.scene.note(piece.feature, "device.ground", "device.size")

    # ------------------------------------------------------------------ cables
    def cable_end(self, support: Support, cable: CableEnd) -> None:
        """Terminations on a small crossarm, and a conduit down to the ground."""
        i, state = support.index, self.rigging.fitted[support.index]
        back = self._back(support)
        used = [f.yaw for f in state.fixtures]
        free = [y for y in (back, back + math.pi / 2, back - math.pi / 2) if all(angle(y, u) > 0.8 for u in used)]
        yaw = free[0] if free else back
        if cable.voltage == "lv":
            z = min(self.rules.lv["height"], support.visible - 0.4)
            z = min([z, *(low for _, low, _, _ in state.racks)])
            face = support.face(z, yaw)
            points = {n: offset(yaw, face + 0.06, z, yaw + math.pi / 2, k * 0.05) for k, n in enumerate("CBAN", -2)}
        else:
            z = self._room(support, yaw, self._start(support), 0.6, 0.45)
            distance = support.face(z, yaw) + self.arm[0] / 2
            count = len(cable.phases)
            self.scene.place(
                ("crossarm", 0.3 * (count - 1) + 0.3, *self.arm, False), i, offset(yaw, distance, z), yaw,
                self.structure[i],
            )  # fmt: skip
            points = {}
            for k, phase in enumerate(cable.phases):
                at = offset(yaw, distance, z + self.arm[1] / 2, yaw + math.pi / 2, ((count - 1) / 2 - k) * 0.3)
                self.scene.place(("termination", 0.35), i, at, yaw, cable.feature)
                points[phase] = (at[0], at[1], at[2] + 0.35)
        foot, conduit = support.face(0.5, yaw), min(self.gear["riser"]["conduit"], z - 1.2)
        top, reach, spread = z, support.face(z, yaw) + 0.06 - foot, 0.05
        if cable.voltage == "mv":
            top, reach, spread = z + self.arm[1] / 2, support.face(z, yaw) + self.arm[0] / 2 - foot, 0.3
        part = ("riser", round(conduit, 1), round(top, 2), round(reach, 2), spread)
        self.scene.place(part, i, offset(yaw, foot, 0.0), yaw, cable.feature)
        state.terminals.append(Terminal(cable.node, points, cable.feature, voltage=cable.voltage, device=True))
        self.scene.note(cable.feature, "cable.riser")

    # ------------------------------------------------------------------ street lamps
    def street_lamps(self, support: Support) -> None:
        rule, state = self.rules.data["street_lamps"], self.rigging.fitted[support.index]
        lamps = [lamp for lamp in support.lamps for _ in range(int(lamp.get("count") or 1))][:6]
        if not lamps:
            return
        towards = support.street if support.street is not None else support.yaw + math.pi / 2
        lows = [low - rule["below_low_voltage"] for _, low, _, _ in state.racks]
        lows += [f.low - 0.3 for f in state.fixtures if angle(f.yaw, towards) < math.radians(75)]
        z = max(min([rule["height"], support.visible - 0.4, *lows]), min(3.5, support.visible - 0.4))
        feature = self.structure[support.index]
        for k, lamp in enumerate(lamps):
            # One to the street, the next one opposite, further ones between them
            yaw = towards + (0.0, math.pi, math.pi / 4, -math.pi / 4, math.pi * 3 / 4, -math.pi * 3 / 4)[k]
            arm = self.rules.lamp_arm(float(lamp.get("watts") or 0))
            part = ("street_lamp", arm, lamp.get("type") == "led")
            self.scene.place(part, support.index, offset(yaw, support.face(z, yaw), z), yaw, feature)
        self.scene.note(feature, "street_lamp.arm")

    # ------------------------------------------------------------------ connections
    def join(self, support: Support) -> None:
        """Short leads between everything at the same node of the network."""
        nodes: dict[str, list[Terminal]] = defaultdict(list)
        for t in self.rigging.fitted[support.index].terminals:
            nodes[t.node].append(t)
        for terminals in nodes.values():
            joined, rest = terminals[:1], terminals[1:]
            while rest:  # always the closest pair next
                a, b = min(itertools.product(joined, rest), key=lambda pair: _distance(*pair))
                rest.remove(b)
                joined.append(b)
                self.lead(support, a, b)

    def lead(self, support: Support, a: Terminal, b: Terminal) -> None:
        owner = b if b.device or not a.device else a
        low_voltage, high = "lv" in (a.voltage, b.voltage), a.voltage == "hv"
        radius = LEAD_RADIUS["lv" if low_voltage else a.voltage]
        surface = SURFACES["covered" if low_voltage else "aluminium"]
        for n, p, q in _pairs(a, b):
            pull = _around(support, p, q, JUMPER if high else 0.12)
            steps = 2 if math.dist(p, q) < 0.4 else 12 if high else 6
            self.scene.leads.append(
                Lead(support.index, p, pull, q, steps, radius, PHASES.get(n, 0), surface, owner.feature, low_voltage)
            )


def _around(support: Support, p: Point, q: Point, most: float) -> Point:
    """What a connection that hangs through by up to ``most`` has to be drawn towards so that it does not go through the
    pole."""
    (px, py, pz), (qx, qy, qz) = p, q
    dx, dy, z = qx - px, qy - py, min(pz, qz)
    flat = dx * dx + dy * dy
    x, y = (px + qx) / 2, (py + qy) / 2  # where the middle of the connection comes to lie
    if support.is_pole and z < support.visible:
        t = min(1.0, max(0.0, -(px * dx + py * dy) / flat)) if flat > 1e-6 else 0.0
        nx, ny = px + dx * t, py + dy * t  # where it is closest to the axis
        near = math.hypot(nx, ny)
        keep = support.face(z, support.yaw) + 0.10
        if near < keep:
            if near < 0.01:  # exactly through the axis: pass on the side of the conductors
                side = support.street if support.street is not None else support.yaw + math.pi / 2
                if abs(math.sin(side - math.atan2(dy, dx))) < 0.3:
                    side += math.pi / 2
                nx, ny, near = math.cos(side), math.sin(side), 1.0
            x, y = nx / near * (keep + 0.15), ny / near * (keep + 0.15)
    slack = min(most, 0.08 * math.sqrt(flat) if most < 1.0 else 0.4 * math.sqrt(flat))
    return 2 * x - (px + qx) / 2, 2 * y - (py + qy) / 2, (pz + qz) / 2 - 2 * slack


def _pairs(a: Terminal, b: Terminal) -> list[tuple[str, Point, Point]]:
    """Which points of two terminals are joined. All conductors of a device go to a bundled cable."""
    if BUNDLE in a.points and BUNDLE not in b.points:
        return [(n, a.points[BUNDLE], q) for n, q in b.points.items()]
    if BUNDLE in b.points and BUNDLE not in a.points:
        return [(n, p, b.points[BUNDLE]) for n, p in a.points.items()]
    return [(n, p, b.points[n]) for n, p in a.points.items() if n in b.points]


def _distance(a: Terminal, b: Terminal) -> float:
    pairs = _pairs(a, b)
    return sum(math.dist(p, q) for _, p, q in pairs) / len(pairs) if pairs else 1e9
