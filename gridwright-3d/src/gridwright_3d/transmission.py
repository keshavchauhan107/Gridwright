"""Hangs high-voltage lines on their towers and poles: arms, strings of insulators, and an earth wire on top."""

from __future__ import annotations

import itertools
import math
from typing import Any, NamedTuple

from gridwright_3d.circuits import Circuit, Joint, angle
from gridwright_3d.parts.towers import string_length
from gridwright_3d.rigging import Rigging, Terminal, mean
from gridwright_3d.rules import Rules
from gridwright_3d.scene import PHASES, SURFACES, Point, Scene, Strung, Wire, offset
from gridwright_3d.supports import Support

UNDER = 2.0  # medium voltage on the same structure hangs that far below (celg-lt: least distance of crossing lines)


def passing(joint: Joint) -> float:
    """Direction in which a line passes its structure, or in which it leaves the one where it starts."""
    outs = [span.out(end) for span, end in joint.ends]
    return outs[0] if len(outs) == 1 else mean(outs[0] + math.pi, outs[1])


class Spot(NamedTuple):
    """Where a circuit hangs on its structure."""

    joint: Joint
    way: float  # direction of the line
    arm: float  # direction of its arms
    through: bool  # the conductors hang from strings; else they are anchored, and higher by the length of a string
    below: float  # how far below the usual height, in distances between two phases

    def crosses(self, other: Spot, reach: float) -> bool:
        """Do conductors of both meet in one of their spans, seen from above?"""
        dx, dy = (reach * (f(other.arm) - f(self.arm)) for f in (math.cos, math.sin))
        for (s, e), (t, f) in itertools.product(self.joint.ends, other.joint.ends):
            u, v = s.out(e), t.out(f)
            turn = math.sin(v - u)
            if abs(turn) > 0.05:  # else they run beside each other
                x = (dx * math.sin(v) - dy * math.cos(v)) / turn
                y = (dx * math.sin(u) - dy * math.cos(u)) / turn
                if 0 < x < s.length and 0 < y < t.length:
                    return True
        return False


class Transmission:
    def __init__(self, scene: Scene, rules: Rules, rigging: Rigging, structure: dict[int, int]) -> None:
        self.scene, self.rules, self.rigging, self.structure = scene, rules, rigging, structure
        self.rule: dict[str, Any] = rules.hv
        self.earthed: set[frozenset[int]] = set()  # pairs of structures that have their earth wire

    # ------------------------------------------------------------------ on a structure
    def hang(self, support: Support, joints: list[Joint], circuits: list[Circuit]) -> None:
        """One circuit in a triangle, two on one side each, further ones below them."""
        if not joints:
            return
        kv = max(circuits[j.circuit].kv for j in joints)
        kind = "steel" if support.shape == "lattice" else "concrete"
        if kv <= self.rule["small_up_to_kv"]:
            kind = "small"
        size = self.rule["structures"][kind]["single" if len(joints) == 1 else "double"]
        spots = self._spots(joints, size["reach"])
        first, *_, last = size["down"]
        apart = (last - first) / 2
        depth = last + apart * max(s.below for s in spots)
        squeeze = min(1.0, max(0.5, (support.visible - self.rule["lowest"]) / depth))
        discs = int(self.rules.insulation(kv)["discs"])
        low = support.visible - depth * squeeze
        for spot in spots:
            heights = [support.visible - (down + apart * spot.below) * squeeze for down in size["down"]]
            order = circuits[spot.joint.circuit].order
            self._hang(support, spot, order, size["reach"], heights, discs, triangle=len(spots) == 1)
        self.rigging.fitted[support.index].top = low - UNDER
        self.scene.note(self.structure[support.index], "high_voltage.position", "high_voltage.insulators")

    def _spots(self, joints: list[Joint], reach: float) -> list[Spot]:
        """Every circuit takes the side it has everywhere, or else the other one, or hangs below those in the way. Where
        one leaves across another, its conductors pass between those of the other: anchored ones are about halfway
        anyway, others are hung lower."""
        found: list[Spot] = []
        for joint in sorted(joints, key=lambda j: (j.circuit, -len(j.ends), j.bend)):
            way = passing(joint)
            left = angle(mean(*(span.side for span, _ in joint.ends)), way + math.pi / 2) < math.pi / 2
            arm = way + (math.pi / 2 if left else -math.pi / 2)
            for level in itertools.count():
                here = [s for s in found if s.below // 3 == level]
                free = [a for a in (arm, arm + math.pi) if all(angle(a, s.arm) > 1.0 for s in here)]
                if free:
                    through = len(joint.ends) == 2 and math.degrees(joint.bend) <= self.rule["suspension_max_deg"]
                    spot = Spot(joint, way, free[0], through, 3.0 * level)
                    if any(spot.crosses(s, reach) for s in here if s.through is through):
                        spot = spot._replace(below=spot.below + 0.5)
                    found.append(spot)
                    break
        return found

    def _hang(
        self,
        support: Support,
        spot: Spot,
        order: str,
        reach: float,
        heights: list[float],
        discs: int,
        *,
        triangle: bool,
    ) -> None:
        """The arms of one circuit with its insulators."""
        i, owner = support.index, self.structure[support.index]
        ends, place = spot.joint.ends, self.scene.place
        length = string_length(discs, not spot.through)
        points: list[dict[str, Point]] = [{} for _ in ends]
        phases = [p for p in order if p in ends[0][0].phases]
        for k, (phase, height) in enumerate(zip(phases, heights, strict=False)):
            side = spot.arm + (math.pi if triangle and k == 1 else 0.0)
            z = height + string_length(discs, strain=False)
            if support.shape == "lattice":
                tip = reach
                place(("lattice_arm", reach, support.top[0]), i, (0.0, 0.0, z), side, owner)
            else:
                face = support.face(z, side)
                arm = round(reach - face, 1)
                tip = face + arm
                place(("pole_arm", arm), i, offset(side, face, z), side, owner)
            x, y, _ = offset(side, tip, 0.0)
            if spot.through:
                place(("insulator_string", discs, False), i, (x, y, z), spot.way, owner)
                for held in points:
                    held[phase] = (x, y, height)
                continue
            for held, (span, end) in zip(points, ends, strict=True):
                out = span.out(end)
                place(("insulator_string", discs, True), i, (x, y, z - 0.1), out, owner)
                held[phase] = offset(out, length, z - 0.1, side, tip)
        terminals = self.rigging.fitted[i].terminals
        for held, (span, end) in zip(points, ends, strict=True):
            span.ends[end].update(held)
            if end == ends[0][1] or not spot.through:
                terminals.append(Terminal(spot.joint.node, held, span.feature, span.out(end), voltage="hv"))

    # ------------------------------------------------------------------ from structure to structure
    def string(self, circuit: Circuit) -> None:
        """The conductors with their sag, and an earth wire between the tops."""
        earth, steel = self.rule["earth_wire"], SURFACES["steel"]
        for span in circuit.spans:
            sag = self.rules.high_sag(span.length)
            fact = self.scene.facts[span.feature]
            fact["sag_m"] = round(max(sag, fact.get("sag_m", 0.0)), 2)
            a, b = span.ends
            phases = [p for p in a if p in b]
            self.scene.strung.append(
                Strung(span.feature, span.a, span.b, "hv", circuit.kv, "high", len(self.scene.wires), len(phases))
            )
            for p in phases:
                self.scene.wires.append(
                    Wire(
                        span.a, a[p], span.b, b[p], sag, span.diameter / 2, PHASES[p], SURFACES["aluminium"],
                        span.feature, True,
                    )
                )  # fmt: skip
            pair = frozenset((span.a, span.b))
            if pair in self.earthed:
                continue
            self.earthed.add(pair)
            top, other = ((0.0, 0.0, self.scene.supports[i].visible) for i in (span.a, span.b))
            radius = earth["diameter"] / 2
            self.scene.wires.append(
                Wire(span.a, top, span.b, other, sag * earth["sag"], radius, 0, steel, span.feature, True)
            )
            self.scene.note(span.feature, "high_voltage.earth_wire")
