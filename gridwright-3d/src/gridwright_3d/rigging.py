"""Hangs the conductors on the poles: crossarms, insulators and brackets, circuit below circuit."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field

from gridwright_3d.circuits import Circuit, Joint, Span, angle
from gridwright_3d.rules import Rules
from gridwright_3d.scene import PHASES, SURFACES, Lead, Point, Scene, Strung, Wire, offset
from gridwright_3d.supports import Support

MESSENGER, BUNDLE = "M", "W"  # conductors that are no phase: the carrying wire of a covered line, a bundled cable
MESSENGER_RADIUS = 0.00475  # 9.5 mm steel wire


@dataclass(slots=True)
class Terminal:
    """Where something can be joined to a node of the network at a support."""

    node: str
    points: dict[str, Point]
    feature: int
    out: float | None = None  # direction of the span that ends here; None if there is none
    voltage: str = "mv"
    device: bool = False  # a device or cable end, not a line


@dataclass(slots=True)
class Hung:
    """What a joint takes on its pole."""

    joint: Joint
    arrangement: str
    through: bool  # the conductors pass over insulators; else they are anchored
    side: float
    outs: list[float]
    reference: float = 0.0  # the height that counts as the top of the pole for this level
    levels: list[float] = field(default_factory=list)  # heights of its conductors and crossarm

    @property
    def beside(self) -> bool:
        return self.arrangement in ("vertical", "compact")


@dataclass(slots=True)
class Fixture:
    """Room a device takes on its pole."""

    yaw: float
    low: float
    high: float


@dataclass(slots=True)
class Fitted:
    """A support while it is being equipped."""

    hung: list[Hung] = field(default_factory=list)
    terminals: list[Terminal] = field(default_factory=list)
    top: float | None = None  # where medium voltage may begin, if there is high voltage above it
    low: float | None = None  # lowest medium-voltage conductor or crossarm
    fixtures: list[Fixture] = field(default_factory=list)
    transformers: list[float] = field(default_factory=list)  # the sides they hang on
    racks: list[tuple[float, float, float, int]] = field(default_factory=list)  # side, low, high, circuit


class Rigging:
    def __init__(self, scene: Scene, rules: Rules, structure: dict[int, int]) -> None:
        """``structure``: the feature of each support, which owns its crossarms and insulators."""
        self.scene, self.structure = scene, structure
        self.mv, self.lv, self.sag = rules.mv, rules.lv, rules.sag
        self.fitted: dict[int, Fitted] = defaultdict(Fitted)
        self.arm = (self.mv["crossarm"]["length"], self.mv["crossarm"]["width"], self.mv["crossarm"]["height"])

    # ------------------------------------------------------------------ medium voltage
    def hang(self, support: Support, joints: list[Joint]) -> None:
        """Medium voltage: the first circuit at the top, the next ones below or on the other side."""
        state = self.fitted[support.index]
        for joint in sorted(joints, key=lambda j: (j.circuit, -len(j.ends), j.bend)):
            if support.street is None:
                support.street = joint.ends[0][0].side
            hung = self._find_level(support, state, joint)
            state.hung.append(hung)
            if hung.through:
                self._pass_over(support, state, hung)
            else:
                self._anchor(support, state, hung)
            state.low = min(math.inf if state.low is None else state.low, *hung.levels)

    def _heights(self, hung: Hung, count: int, top: float, at_top: bool) -> list[float]:
        """Heights of conductors and crossarm if ``top`` is the pole top for this joint."""
        a = self.mv["arrangements"][hung.arrangement]
        if hung.arrangement == "vertical":
            return [top - a["first"] - k * a["spacing"] for k in range(count)]
        z = top - a["arm"]
        if hung.arrangement == "compact":
            return [z, z - 0.06 - a["lower"]] if hung.through else [z - 0.25 * k for k in range(count + 1)]
        if not hung.through:
            return [z]
        heights = [z, z + self.arm[2] / 2 + self.mv["pin_insulator"]]
        return (
            [*heights, top + a["top_phase"]] if hung.arrangement == "triangular" and count != 2 and at_top else heights
        )

    def _find_level(self, support: Support, state: Fitted, joint: Joint) -> Hung:
        """The highest place where the joint keeps its distance from everything that hangs already."""
        span = joint.ends[0][0]
        same = next((h for h in state.hung if h.joint.circuit == joint.circuit), None)
        tap = same is not None  # a second level of the same circuit starts at the first one's distance for taps
        top = same.reference if same else support.visible if state.top is None else state.top
        hung = Hung(
            joint,
            span.arrangement,
            through=len(joint.ends) == 2 and math.degrees(joint.bend) <= self.mv["pin_max_deg"],
            side=mean(*(s.side for s, _ in joint.ends)),
            outs=[s.out(e) for s, e in joint.ends],
        )
        while True:
            at_top = abs(top - support.visible) < 1e-6
            if hung.arrangement == "triangular" and not at_top:
                hung.arrangement = "horizontal"  # only the pole top can carry the middle phase
            hung.reference, hung.levels = top, self._heights(hung, len(span.phases), top, at_top)
            if top < 5.0 or all(self._clear(hung, other) for other in state.hung):
                return hung
            top -= self.mv["tap_drop"][hung.arrangement] if tap else 0.1
            tap = False

    def _clear(self, new: Hung, old: Hung) -> bool:
        apart = min(angle(a, b) for a in new.outs for b in old.outs)
        if new.beside and old.beside:
            if new.through and old.through and angle(new.side, old.side) > math.radians(100):
                return True  # one circuit on each side of the pole
            if not new.through and not old.through and apart > math.radians(50):
                return True  # anchored in different directions
            if new.joint.circuit == old.joint.circuit:
                return min(abs(a - b) for a in new.levels for b in old.levels) >= 0.24
        elif not (new.beside or old.beside or new.through or old.through) and apart > math.radians(150):
            return True  # both sides of a double crossarm
        gap = float(self.mv["between_circuits"]) - 0.02
        return min(old.levels) - max(new.levels) >= gap or min(new.levels) - max(old.levels) >= gap

    def _pass_over(self, support: Support, state: Fitted, hung: Hung) -> None:
        """A line that goes on: pin or post insulators, or the bracket of a covered line."""
        i, pole = support.index, self.structure[support.index]
        place = self.scene.place
        phases, side, ahead = hung.joint.ends[0][0].phases, hung.side, hung.side + math.pi / 2
        a = self.mv["arrangements"][hung.arrangement]
        points: dict[str, Point] = {}
        if hung.arrangement == "vertical":
            for phase, z in zip(phases, hung.levels, strict=False):
                face = support.face(z, side)
                place(("post_insulator", a["reach"]), i, offset(side, face, z), side, pole)
                points[phase] = offset(side, face + a["reach"], z)
        elif hung.arrangement == "compact":
            z = hung.levels[0]
            face = support.face(z, side)
            place(("compact_bracket", a["reach"]), i, offset(side, face, z), side, pole)
            points = diamond(a, offset(side, face + a["reach"], z - 0.06), side, phases)
        else:
            z, height = hung.levels[0], self.mv["pin_insulator"]
            distance = support.face(z, ahead) + self.arm[1] / 2
            if len(phases) > 1:
                place(("crossarm", *self.arm), i, offset(ahead, distance, z), ahead, pole)
            for phase, across in self._across(a["offsets"], phases).items():
                if len(hung.levels) == 3 and abs(across) < 0.01:
                    face = support.face(support.visible, ahead)
                    place(("top_bracket", a["top_phase"]), i, offset(ahead, face, support.visible), ahead, pole)
                    points[phase] = offset(ahead, face + 0.07, hung.levels[2])
                else:
                    at = offset(ahead, distance, z + self.arm[2] / 2, side, across)
                    place(("pin_insulator", height), i, at, ahead, pole)
                    points[phase] = (at[0], at[1], at[2] + height)
        for span, end in hung.joint.ends:
            span.ends[end].update(points)
        state.terminals.append(Terminal(hung.joint.node, only_phases(points), hung.joint.ends[0][0].feature))

    def _anchor(self, support: Support, state: Fitted, hung: Hung) -> None:
        """Spans that end here: strain insulators from the pole or from a crossarm."""
        i, pole = support.index, self.structure[support.index]
        place, reach = self.scene.place, self.mv["strain_insulator"]
        for span, end in hung.joint.ends:
            out, points = span.out(end), {}
            if hung.beside:
                heights = hung.levels
                if hung.arrangement == "compact":
                    points[MESSENGER] = offset(out, support.face(heights[0], out) + 0.02, heights[0])
                    heights = heights[1:]
                starts = {p: offset(out, support.face(z, out), z) for p, z in zip(span.phases, heights, strict=False)}
            else:
                z = hung.levels[0]
                square = out  # the crossarm of a single end stands square to its span
                if len(hung.joint.ends) == 2:  # both ends share a double crossarm
                    square = hung.side + math.pi / 2
                    square += math.pi if angle(square, out) > math.pi / 2 else 0.0
                distance = support.face(z, square) + self.arm[1] / 2
                if len(span.phases) > 1:
                    place(("crossarm", *self.arm), i, offset(square, distance, z), square, pole)
                across = self._across(self.mv["arrangements"]["horizontal"]["anchored"], span.phases)
                starts = {p: offset(square, distance + self.arm[1] / 2, z, hung.side, r) for p, r in across.items()}
            live = offset(out, reach, 0.0)
            for phase, start in starts.items():
                place(("strain_insulator", reach), i, start, out, pole)
                points[phase] = (start[0] + live[0], start[1] + live[1], start[2])
            span.ends[end].update(points)
            state.terminals.append(Terminal(hung.joint.node, only_phases(points), span.feature, out))

    def _across(self, offsets: list[float], phases: str) -> dict[str, float]:
        """Where the phases stand on a crossarm."""
        if len(phases) == 1:
            return {phases: 0.0}
        if len(phases) == 2:
            return {phases[0]: offsets[0], phases[1]: offsets[2]}
        return dict(zip(phases, offsets, strict=False))

    # ------------------------------------------------------------------ low voltage
    def hang_low_voltage(self, support: Support, joints: list[Joint]) -> None:
        """Below everything else on this side of the pole."""
        state, rule = self.fitted[support.index], self.lv
        i, pole = support.index, self.structure[support.index]
        limit = support.visible - rule["below_top"]
        if state.low is not None:
            limit = min(limit, state.low - self.mv["to_low_voltage"])
        for joint in sorted(joints, key=lambda j: (j.circuit, -len(j.ends), j.bend)):
            span = joint.ends[0][0]
            side = mean(*(s.side for s, _ in joint.ends))
            if support.street is None:
                support.street = side
            wires = low_voltage_wires(span)
            height = (len(wires) - 1) * rule["rack_spacing"]
            # Devices on the back of the pole leave this side free; all others are above.
            in_the_way = [f.low for f in state.fixtures if angle(f.yaw, side + math.pi) > math.radians(60)]
            limit = min([limit, *(low - 0.3 for low in in_the_way)])
            top = min(limit, rule["height"] + height)
            for other, low, high, circuit in state.racks:
                near = math.radians(45 if circuit == joint.circuit else 100)
                if angle(side, other) < near and top - height < high + 0.1 and top > low - 0.1:
                    top = low - rule["between_circuits"]
            z = max(top - height, min(3.5, support.visible - 0.3))
            state.racks.append((side, z, z + height, joint.circuit))
            face, reach = support.face(z, side), rule["reach"]
            part = ("clamp", reach) if wires == [BUNDLE] else ("rack", len(wires), rule["rack_spacing"], reach)
            self.scene.place(part, i, offset(side, face, z), side, pole)
            points = {w: offset(side, face + reach, z + k * rule["rack_spacing"]) for k, w in enumerate(wires)}
            for own, end in joint.ends:
                own.ends[end].update(points)
            state.terminals.append(Terminal(joint.node, points, span.feature, voltage="lv"))
        if state.racks:
            support.room = max(0.0, limit - max(high for _, _, high, _ in state.racks))

    # ------------------------------------------------------------------ conductors
    def string(self, circuit: Circuit) -> None:
        """The conductors of a circuit with their sag, and the spacers of covered lines."""
        for span in circuit.spans:
            kind = {"compact": "compact", "bundle": "multiplex"}.get(span.arrangement, "bare")
            sag = self.sag(kind, span.length)
            self.scene.facts[span.feature]["sag_m"] = round(sag, 2)
            first = len(self.scene.wires)
            if span.arrangement == "compact":
                self._string_compact(span, sag)
            else:
                self._string_apart(span, sag, low_voltage=circuit.voltage == "lv")
            count = len(self.scene.wires) - first
            self.scene.strung.append(
                Strung(span.feature, span.a, span.b, circuit.voltage, circuit.kv, kind, first, count)
            )

    def _string_apart(self, span: Span, sag: float, *, low_voltage: bool) -> None:
        a, b = span.ends
        surface = SURFACES["covered" if span.arrangement == "bundle" else "aluminium"]
        names = [n for n in a if n in b]
        for k, n in enumerate(names):
            far = span.arrangement != "rack" or k == len(names) // 2  # one of the wires of a rack is enough
            wire = Wire(
                span.a, a[n], span.b, b[n], sag, span.diameter / 2, PHASES.get(n, 0), surface, span.feature, far
            )
            self.scene.wires.append(wire._replace(low_voltage=low_voltage))

    def _string_compact(self, span: Span, sag: float) -> None:
        """The phases follow the messenger wire at the distance the spacers give them."""
        scene, rule, feature = self.scene, self.mv["arrangements"]["compact"], span.feature
        covered, length, radius = SURFACES["covered"], max(span.length, 0.1), span.diameter / 2
        carriers = [end[MESSENGER] for end in span.ends]
        messenger = Wire(
            span.a, carriers[0], span.b, carriers[1], sag, MESSENGER_RADIUS, 0, SURFACES["steel"], feature, True
        )
        scene.wires.append(messenger)
        first = min(rule["first_spacer"], length / 4) / length
        hanging = [diamond(rule, m, span.side, span.phases) for m in carriers]
        limits = [0.0, 1.0]
        for end, sign in ((0, 1), (1, -1)):  # from the first spacer the phases spread to their strain insulators
            if any(math.dist(span.ends[end][p], hanging[end][p]) > 0.05 for p in span.phases):
                limits[end] += sign * min(2 * first, 0.45)
        for p in span.phases:
            wire = Wire(
                span.a,
                hanging[0][p],
                span.b,
                hanging[1][p],
                sag,
                radius,
                PHASES[p],
                covered,
                feature,
                True,
                limits[0],
                limits[1],
            )
            scene.wires.append(wire)
            for end, support in ((0, span.a), (1, span.b)):
                if limits[end] != end:
                    start, stop = span.ends[end][p], scene.on_wire(wire, limits[end], support)
                    scene.leads.append(Lead(support, start, start, stop, 1, radius, PHASES[p], covered, feature))
        low, high = max(limits[0], first), min(limits[1], 1 - first)
        count = max(2, math.ceil((high - low) * length / rule["spacer_every"]) + 1) if length > 6 else 1
        part = ("spacer", rule["side"], rule["upper"], rule["lower"])
        for k in range(count):
            t = low + (high - low) * k / (count - 1) if count > 1 else 0.5
            # A spacer's left is the side of the first phase.
            scene.place(part, span.a, scene.on_wire(messenger, t, span.a), span.side - math.pi / 2, feature)


def diamond(rule: dict[str, float], messenger: Point, side: float, phases: str) -> dict[str, Point]:
    """Conductors under a messenger wire: two beside each other, the third below."""
    x, y, z = messenger
    places = [(rule["side"], rule["upper"]), (0.0, rule["lower"]), (-rule["side"], rule["upper"])]
    points = {MESSENGER: messenger}
    for phase, (r, drop) in zip(phases, places, strict=False):
        points[phase] = (x + math.cos(side) * r, y + math.sin(side) * r, z - drop)
    return points


def low_voltage_wires(span: Span) -> list[str]:
    """Names of the conductors from the lowest to the highest; the neutral is on top."""
    return [BUNDLE] if span.arrangement == "bundle" else [*reversed(span.phases), "N"]


def only_phases(points: dict[str, Point]) -> dict[str, Point]:
    return {k: v for k, v in points.items() if k in PHASES}


def mean(*yaws: float) -> float:
    """Middle of some directions."""
    return math.atan2(sum(map(math.sin, yaws)), sum(map(math.cos, yaws)))
