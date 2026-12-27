"""Builds the content of a scene from networks, grid model and equipment."""

from __future__ import annotations

import itertools
import math
from collections import Counter, defaultdict
from collections.abc import Iterable
from functools import cached_property

import numpy as np

from gridwright_3d.circuits import Circuit, Joint, Span, choose_sides, directed, joints, measure
from gridwright_3d.errors import NothingToShow
from gridwright_3d.fittings import CONTAINERS, CableEnd, Fitter, Piece
from gridwright_3d.geo import Floats, Frame, metres
from gridwright_3d.model import (
    Device,
    Equipment,
    Grid,
    HvSegment,
    LonLat,
    LvSegment,
    Network,
    Node,
    PowerTransformer,
    SceneRequest,
    Section,
    Structure,
    SubstationEquipment,
)
from gridwright_3d.rigging import Rigging
from gridwright_3d.rules import Rules, conductor_diameter
from gridwright_3d.scene import Point, Scene, offset
from gridwright_3d.supports import POLE_KINDS, Support, SupportSizes
from gridwright_3d.terrain import ElevationModel
from gridwright_3d.transmission import Transmission, passing
from gridwright_3d.yard import LineEnd, Yard

CONDUCTORS = {"overhead_line", "cable"}
HANGING = {"shunt_capacitor", *CONTAINERS}  # joined to one node only
NOT_DRAWN = {"spot_load": "loads", "pv": "photovoltaic systems"}
_ORDER = {"from": 0, "body": 1, "to": 2}
_THICKEST = 0.040  # no overhead conductor is thicker; larger sizes in the data are placeholders
_AT_YARD = 30.0  # metres around the start of a feeder that count as its substation
_STUB = 3.5  # metres: what is shorter, and not between two poles of the data, is a busbar or a jumper, not a span


def build_scene(request: SceneRequest, rules: Rules, ground: ElevationModel | None = None) -> Scene:
    return _Assembler(request, rules, ground).run()


class _Assembler:
    def __init__(self, request: SceneRequest, rules: Rules, ground: ElevationModel | None) -> None:
        self.request, self.rules, self.ground = request, rules, ground
        self.scene = Scene()
        self.equipment = {(e.type, e.id): e for e in request.equipment}
        self.records = {s.id: s for s in request.grid.structures}
        self.structure: dict[int, int] = {}  # support -> its feature
        self.known: dict[str | tuple[float, float], int] = {}  # structure or place -> support
        self.pieces: dict[int, list[Piece]] = defaultdict(list)
        self.cables: dict[int, list[CableEnd]] = defaultdict(list)
        self.heads: dict[str, int] = {}  # feeder -> support of its first node
        self.joined: dict[str, str] = {}  # node behind a busbar or a jumper -> the one before it
        self.circuits: list[Circuit] = []
        self.yards: list[Yard] = []
        self.taken: list[tuple[float, float, float]] = []  # room on the ground that is used: x, y, radius
        self.towers = {i for s in request.grid.hv_segments for i in (s.from_structure, s.to_structure) if i}
        self.medium = {n.structure_id for network in request.networks for n in network.nodes if n.structure_id}
        self.sizes = SupportSizes(rules, request.grid.structures, self._voltage)

    def run(self) -> Scene:
        for record in self.request.grid.structures:
            self._support(record.id, record.lonlat)
        for network in self.request.networks:
            self._network(network)
        self._low_voltage(self.request.grid.lv_segments)
        self._high_voltage(self.request.grid)
        self._substations(self.request.grid)
        if not self.scene.supports:
            raise NothingToShow("Nothing in this network has a position on the map")
        self._finish_supports()
        self._equip()
        self._facts()
        return self.scene

    # ------------------------------------------------------------------ supports
    def _support(self, structure: str | None, lonlat: LonLat) -> int:
        """The support for a structure or, without one, for a place."""
        record = self.records.get(structure or "")
        key = record.id if record else (round(lonlat[0], 6), round(lonlat[1], 6))
        if (i := self.known.get(key)) is not None:
            return i
        i = self.known[key] = len(self.scene.supports)
        lon, lat = record.lonlat if record else lonlat
        support = Support(i, lon, lat, id=record.id if record else None)
        if record:
            support.attributes = record.attributes
            support.lamps = [x for x in record.attributes.get("lamps") or [] if isinstance(x, dict)]
            if record.kind in POLE_KINDS:
                self.sizes.pole(support, record, self._voltage(record))
            elif record.kind == "underground":
                support.kind = "underground"
        self.scene.supports.append(support)
        return i

    def _pole(self, i: int, circuit: Circuit) -> int:
        """Something hangs here, so there is a pole, whether the data has one or not."""
        support = self.scene.supports[i]
        if not support.is_pole:
            self.sizes.pole(support, self.records.get(support.id or ""), circuit.voltage)
        return i

    def _voltage(self, record: Structure) -> str:
        """The highest one on a structure."""
        if record.kind == "tower" or record.id in self.towers:
            return "hv"
        return "mv" if record.id in self.medium else "lv"

    def _finish_supports(self) -> None:
        supports = self.scene.supports
        lon, lat = np.array([s.lon for s in supports]), np.array([s.lat for s in supports])
        self.scene.lon, self.scene.lat = float(lon.min() + lon.max()) / 2, float(lat.min() + lat.max()) / 2
        x, y = Frame(self.scene.lon, self.scene.lat).to_local(lon, lat)
        heights = self.ground.at(lon, lat) if self.ground else np.zeros(len(supports))
        for s, sx, sy, height in zip(supports, x, y, heights, strict=True):
            record = self.records.get(s.id or "")
            s.x, s.y = float(sx), float(sy)
            if math.isnan(height):
                height = (record.ground_elevation_m if record else None) or 0.0
            s.ground = float(height)
            kind = "structure" if s.id else "support"
            place = s.id or f"{s.lon:.6f},{s.lat:.6f}"
            self.structure[s.index] = s.feature = self.scene.feature(kind, place)
            if s.is_pole:
                self.scene.note(
                    self.structure[s.index], *s.derived, "ground.elevation" if self.ground else "ground.flat"
                )

    # ------------------------------------------------------------------ medium voltage
    def _network(self, network: Network) -> None:
        feeder = network.feeder_code
        nodes = _places(network)
        held: dict[str, list[Device]] = defaultdict(list)
        for device in network.devices:
            held[device.section_id].append(device)
        head = network.head_node_id or (network.source.node_id if network.source else None)
        if head in nodes and (lonlat := nodes[head].lonlat):
            self.heads[feeder] = self._support(nodes[head].structure_id, lonlat)
        circuit = Circuit(feeder, feeder, "mv", kv=(network.source.kvll if network.source else None) or 0.0)
        self.circuits.append(circuit)
        edges = [(s.from_node, s.to_node) for s in network.sections]
        for index, turned in directed(edges, [head] if head else []):
            section = network.sections[index]
            ends = [nodes.get(section.from_node), nodes.get(section.to_node)]
            places = [self._support(n.structure_id, n.lonlat) for n in ends if n and n.lonlat]
            if len(places) == 2:
                self._section(circuit, section, held.get(section.id, []), places, turned)
            else:
                self.scene.skipped["sections without a position"] += 1

    def _section(self, circuit: Circuit, section: Section, devices: list[Device], at: list[int], turned: bool) -> None:
        """Splits a section into its devices and its conductor, one after the other between virtual nodes."""
        feeder, phases = circuit.feeder, _phases(section.phase)
        chain = sorted((d for d in devices if d.type not in NOT_DRAWN), key=lambda d: _ORDER.get(d.location, 1))
        for d in devices:
            if d.type in NOT_DRAWN:
                self.scene.skipped[NOT_DRAWN[d.type]] += 1
        ends = [self._node(f"{feeder}/{n}") for n in (section.from_node, section.to_node)]
        path = [self._lonlat(at[0]), *section.vertices, self._lonlat(at[1])]
        series = [d for d in chain if d.type not in HANGING]
        for d in chain:
            if d.type in HANGING:
                end = 0 if d.location == "from" else 1
                self.pieces[at[end]].append(self._piece(d, feeder, ends[end], "", phases))
        if turned:
            series, ends, at, path = series[::-1], ends[::-1], at[::-1], path[::-1]
        conductor = next((k for k, d in enumerate(series) if d.type in CONDUCTORS), None)
        nodes = [ends[0], *(f"{feeder}/{section.id}#{k}" for k in range(1, len(series))), ends[1]]
        feature = self.scene.feature("section", section.id, feeder)
        if conductor is not None and series[conductor].type != "cable" and at[0] == at[1] and len(path) == 2:
            # on one pole or in one row of cubicles: no span, and both its ends are the same node
            self.scene.skipped["busbars and jumpers"] += 1
            if conductor == len(series) - 1 and ends[1] != nodes[conductor]:
                self.joined[ends[1]] = nodes[conductor]
            del series[conductor], nodes[conductor + 1]
            conductor = None
        for k, d in enumerate(series):
            if d.type in CONDUCTORS:
                equipment = self.equipment.get((d.type, d.equipment_id or ""))
                if d.type == "cable":
                    self._cable(at, nodes[k], nodes[k + 1], phases, feature)
                else:
                    self._overhead(circuit, path, at, (nodes[k], nodes[k + 1]), phases, equipment, feature)
            else:
                here = at[0] if conductor is None or k < conductor else at[1]
                self.pieces[here].append(self._piece(d, feeder, nodes[k], nodes[k + 1], phases))
        if conductor is None and at[0] != at[1] and (series or not devices):  # in two places, and not only for a load
            self._cable(at, nodes[-1], nodes[-1], phases, feature)  # a buried cable is between them

    def _node(self, name: str) -> str:
        while name in self.joined:
            name = self.joined[name]
        return name

    def _piece(self, device: Device, feeder: str, supply: str, load: str, phases: str) -> Piece:
        feature = self.scene.feature("device", f"{device.type}:{device.id}", feeder)
        equipment = self.equipment.get((device.type, device.equipment_id or ""))
        return Piece(device, feature, supply, load, _phases(device.phase, phases), equipment)

    def _lonlat(self, support: int) -> LonLat:
        s = self.scene.supports[support]
        return s.lon, s.lat

    def _cable(self, at: list[int], node_a: str, node_b: str, phases: str, feature: int, voltage: str = "mv") -> None:
        for support, node, other in ((at[0], node_a, at[1]), (at[1], node_b, at[0])):
            self.cables[support].append(CableEnd(node, phases, feature, voltage, other))

    def _overhead(self, circuit: Circuit, path: list[LonLat], at: list[int], nodes: tuple[str, str], phases: str,
                  equipment: Equipment | None, feature: int) -> None:  # fmt: skip
        """The spans of a line. Where the path has no supports in the data, poles are assumed."""
        arrangement, diameter = self._conductor(circuit, equipment, phases, feature)
        assumed = (self.rules.hv if circuit.voltage == "hv" else self.rules.data["poles"])["assumed_span"]
        stops = [self._pole(at[0], circuit)]
        both = all(self.scene.supports[i].id for i in at)
        for k, (a, b) in enumerate(itertools.pairwise(path)):
            if not both or len(path) > 2:
                stops += [self._pole(self._support(None, p), circuit) for p in self._divide(a, b, assumed)]
            stops.append(self._pole(at[1] if k == len(path) - 2 else self._support(None, b), circuit))
        stops = [s for k, s in enumerate(stops) if not k or s != stops[k - 1]]
        for k, (u, v) in enumerate(itertools.pairwise(stops)):
            circuit.spans.append(
                Span(
                    feature, len(self.circuits) - 1, u, v,
                    nodes[0] if k == 0 else f"{nodes[0]}~{feature}.{k}",
                    nodes[1] if k == len(stops) - 2 else f"{nodes[0]}~{feature}.{k + 1}",
                    phases, arrangement, diameter,
                )
            )  # fmt: skip

    def _divide(self, a: LonLat, b: LonLat, span: float) -> list[LonLat]:
        """Places between two corners of a line that are too far apart for one span."""
        x, y = Frame(*a).to_local(np.array([b[0]]), np.array([b[1]]))
        count = math.ceil(math.hypot(float(x[0]), float(y[0])) / (span * 1.3))
        return [(a[0] + (b[0] - a[0]) * k / count, a[1] + (b[1] - a[1]) * k / count) for k in range(1, count)]

    def _conductor(self, circuit: Circuit, equipment: Equipment | None, phases: str, feature: int) -> tuple[str, float]:
        """How the conductors are arranged, and the diameter of one (or of the bundle)."""
        params = equipment.params if equipment else {}
        geometry, covering = str(params.get("geometry") or ""), str(params.get("insulation") or "bare").lower()
        rule = self.rules.mv
        bare = conductor_diameter(params.get("size"))
        self.scene.note(feature, "high_voltage.sag" if circuit.voltage == "hv" else "line.sag", "line.diameter")
        diameter = min(bare or 0.0117, _THICKEST)  # 0.0117: 1/0 AWG
        if circuit.voltage == "hv":
            return "high", diameter
        if circuit.voltage == "lv":
            self.scene.note(feature, "low_voltage.position")
            if geometry == "multiplex" or covering != "bare":
                return "bundle", (diameter + 0.0028) * (2.41 if len(phases) == 3 else 2.0)
            return "rack", diameter
        self.scene.note(feature, "line.position")
        if geometry not in rule["arrangements"]:
            geometry = "compact" if "cover" in covering else rule["default"]
            self.scene.note(feature, "line.arrangement")
        return geometry, diameter + (0.006 if geometry == "compact" else 0.0)

    # ------------------------------------------------------------------ low voltage
    def _low_voltage(self, segments: list[LvSegment]) -> None:
        groups: dict[tuple[str, str], list[LvSegment]] = defaultdict(list)
        for s in segments:
            if len(s.path) >= 2:
                groups[s.feeder_code, s.transformer_id].append(s)
            else:
                self.scene.skipped["low-voltage segments without a position"] += 1
        fed = {p.feature: p.load for held in self.pieces.values() for p in held if p.device.type == "transformer"}
        for (feeder, transformer), group in groups.items():
            circuit = Circuit(transformer, feeder, "lv")
            self.circuits.append(circuit)
            start = fed.get(self.scene.feature("device", f"transformer:{transformer}", feeder))
            edges = [(f"{feeder}/{s.from_node}", f"{feeder}/{s.to_node}") for s in group]
            for index, turned in directed(edges, [start] if start else []):
                s, (a, b) = group[index], edges[index]
                feature = self.scene.feature("lv_segment", s.id, feeder)
                at = [self._support(s.from_structure, s.path[0]), self._support(s.to_structure, s.path[-1])]
                phases, path = _phases(s.phase), [self._lonlat(at[0]), *s.path[1:-1], self._lonlat(at[1])]
                if turned:
                    at, path, a, b = at[::-1], path[::-1], b, a
                if s.underground:
                    self._cable(at, a, b, phases, feature, "lv")
                    continue
                equipment = self.equipment.get(("overhead_line", s.equipment_id or ""))
                self._overhead(circuit, path, at, (a, b), phases, equipment, feature)

    # ------------------------------------------------------------------ high voltage
    def _high_voltage(self, grid: Grid) -> None:
        lines = {line.id: line for line in grid.hv_lines}
        groups: dict[str, list[HvSegment]] = defaultdict(list)
        for s in grid.hv_segments:
            if len(s.path) < 2:
                self.scene.skipped["high-voltage segments without a position"] += 1
            elif s.underground:
                self.scene.skipped["high-voltage cables"] += 1
            else:
                groups[s.line_id].append(s)
        for line_id, group in groups.items():
            line = lines.get(line_id)
            circuit = Circuit(
                (line.name if line else "") or line_id, "", "hv", kv=(line.nominal_kv if line else 0) or 138.0
            )
            self.circuits.append(circuit)
            edges = [(f"hv/{s.from_node}", f"hv/{s.to_node}") for s in group]
            for index, turned in directed(edges, []):
                s, (a, b) = group[index], edges[index]
                feature = self.scene.feature("hv_segment", s.id)
                at = [self._support(s.from_structure, s.path[0]), self._support(s.to_structure, s.path[-1])]
                path = [self._lonlat(at[0]), *s.path[1:-1], self._lonlat(at[1])]
                if turned:
                    at, path, a, b = at[::-1], path[::-1], b, a
                equipment = self.equipment.get(("overhead_line", s.equipment_id or ""))
                self._overhead(circuit, path, at, (a, b), _phases(s.phase), equipment, feature)
                self.scene.facts[feature] |= {"line": circuit.name, "nominal_kv": circuit.kv}

    def _line_ends(self) -> list[LineEnd]:
        """Where high-voltage lines end."""
        found = []
        for circuit in (c for c in self.circuits if c.voltage == "hv"):
            joined = Counter(span.node(end) for span in circuit.spans for end in (0, 1))
            found += [
                LineEnd(circuit, span, end, self._lonlat(span.support(end)))
                for span in circuit.spans
                for end in (0, 1)
                if joined[span.node(end)] == 1
            ]
        return found

    # ------------------------------------------------------------------ substations
    def _substations(self, grid: Grid) -> None:
        everything: list[PowerTransformer | SubstationEquipment] = [
            *grid.power_transformers,
            *grid.substation_equipment,
        ]
        groups: dict[str, list[PowerTransformer | SubstationEquipment]] = defaultdict(list)
        for record in everything:
            groups[record.substation_code].append(record)
        ends = self._line_ends() if groups else []
        for records in groups.values():
            yard = Yard(self.scene, self.rules, records, lambda at: self._support(None, at), ends)
            self.yards.append(yard)
            for i, held in yard.rows.items():
                for r in held:
                    device = Device(id=r.id, type=r.kind, section_id="", state=r.state)
                    self.pieces[i].append(Piece(device, yard.feature(r), "", "", "ABC"))

    # ------------------------------------------------------------------ putting it together
    def _equip(self) -> None:
        scene, supports = self.scene, self.scene.supports
        rigging = Rigging(scene, self.rules, self.structure)
        fitter = Fitter(scene, self.rules, rigging, self.structure)
        transmission = Transmission(scene, self.rules, rigging, self.structure)
        held: dict[str, dict[int, list[Joint]]] = {}
        for voltage, rule in (("hv", self.rules.hv), ("mv", self.rules.mv), ("lv", self.rules.mv)):
            ends: dict[int, dict[int, list[tuple[Span, int]]]] = defaultdict(lambda: defaultdict(list))
            for circuit in self.circuits:
                if circuit.voltage == voltage:
                    measure(circuit.spans, supports)
                    for span in circuit.spans:
                        ends[span.a][span.circuit].append((span, 0))
                        ends[span.b][span.circuit].append((span, 1))
            limit = math.radians(rule["pair_max_deg"])
            held[voltage] = {i: [j for e in by.values() for j in joints(e, limit)] for i, by in ends.items()}
        self._align(held["hv"], held["mv"], held["lv"])

        choose_sides([c for c in self.circuits if c.voltage == "hv"], held["hv"], {}, together=False)
        for yard in self.yards:
            yard.arrange(self.circuits)
        sides: dict[int, list[float]] = {}
        choose_sides([c for c in self.circuits if c.voltage == "mv"], held["mv"], sides, together=False)
        choose_sides([c for c in self.circuits if c.voltage == "lv"], held["lv"], sides, together=True)
        on_poles, on_ground = self._sort_pieces()
        for yard in self.yards:
            self.taken += [(supports[i].x, supports[i].y, radius) for i, radius in yard.footprint()]
            for i in (*yard.rows, *self.heads.values()):
                if yard.distance(i) < _AT_YARD:
                    supports[i].yaw = yard.row_way
        for s in supports:
            i = s.index
            if i in on_ground:
                plan = fitter.ground_plan(s, on_ground[i])
                fitter.on_ground(s, plan, self._free_spot(s, [(at, radius) for _, at, radius in plan]))
            if not s.is_pole:
                if s.kind == "underground":
                    scene.place(("cover", 1.2), i, (0.0, 0.0, 0.0), s.yaw, self.structure[i])
                continue
            scene.place(_pole_part(s), i, (0.0, 0.0, 0.0), s.yaw, self.structure[i])
            cables = self.cables.get(i, [])
            transmission.hang(s, held["hv"].get(i, []), self.circuits)
            rigging.hang(s, held["mv"].get(i, []))
            for cable in cables:
                if cable.voltage == "mv":
                    fitter.cable_end(s, cable)
            fitter.equip(s, on_poles.get(i, []))
            rigging.hang_low_voltage(s, held["lv"].get(i, []))
            for cable in cables:
                if cable.voltage == "lv":
                    fitter.cable_end(s, cable)
            fitter.street_lamps(s)
            fitter.join(s)
        for yard in self.yards:
            yard.draw(self.structure)
        for circuit in self.circuits:
            (transmission if circuit.voltage == "hv" else rigging).string(circuit)

    def _align(self, high: dict[int, list[Joint]], medium: dict[int, list[Joint]], low: dict[int, list[Joint]]) -> None:
        """Poles stand along their line; at a corner, halfway between its two directions. What stands on the ground is
        beside its cable, or at the end of one with the front to it."""
        for s in self.scene.supports:
            if s.index in high:
                s.yaw = passing(high[s.index][0])
                continue
            yaws = [span.yaw for j in medium.get(s.index) or low.get(s.index) or [] for span, _ in j.ends]
            if yaws:
                s.yaw = math.atan2(sum(math.sin(2 * y) for y in yaws), sum(math.cos(2 * y) for y in yaws)) / 2
            elif ways := [c.other for c in self.cables.get(s.index, []) if c.other != s.index]:
                other = self.scene.supports[ways[0]]
                s.yaw = math.atan2(other.y - s.y, other.x - s.x) + (math.pi / 2 if len(ways) == 1 else 0.0)

    def _sort_pieces(self) -> tuple[dict[int, list[Piece]], dict[int, list[Piece]]]:
        """Devices by support. Those of a substation without own places stand together where the feeder starts."""
        on_poles: dict[int, list[Piece]] = {}
        on_ground: dict[int, list[Piece]] = defaultdict(list)
        for i, pieces in self.pieces.items():
            support = self.scene.supports[i]
            for piece in pieces:
                owner = self.scene.features[piece.feature]
                if support.is_pole and owner.kind == "device":
                    on_poles.setdefault(i, []).append(piece)
                    continue
                head = self.scene.supports[self.heads.get(owner.feeder, i)]
                placed = support.id or support.is_pole or head.is_pole
                near = math.hypot(support.x - head.x, support.y - head.y) < _AT_YARD
                on_ground[head.index if near and not placed else i].append(piece)
        for pieces in on_ground.values():
            pieces.sort(key=lambda p: self.scene.features[p.feature].feeder)
        return on_poles, on_ground

    @cached_property
    def _poles(self) -> Floats:
        return np.array([(s.x, s.y) for s in self.scene.supports if s.is_pole]).reshape(-1, 2)

    def _free_spot(self, support: Support, group: list[tuple[Point, float]]) -> Point:
        """The closest place for some things on the ground, each with its place in the group and its radius, that is
        clear of poles and of what stands there already. Takes the place."""
        away = self._poles - (support.x, support.y)
        around = [(x, y, 1.2) for x, y in away[(np.abs(away) < 40).all(axis=1)].tolist()]
        around += [(x - support.x, y - support.y, r) for x, y, r in self.taken]
        spots = [offset(k * math.pi / 6, distance, 0.0) for distance in range(1, 21) for k in range(12)]
        for x, y, _ in [(0.0, 0.0, 0.0), *spots]:
            mine = [(x + at[0], y + at[1], radius) for at, radius in group]
            if all(math.hypot(a - c, b - d) >= r + q for a, b, r in mine for c, d, q in around):
                break
        else:
            x, y = 0.0, 0.0
        self.taken += [(support.x + x + at[0], support.y + y + at[1], radius) for at, radius in group]
        return x, y, 0.0

    # ------------------------------------------------------------------ what the scene can tell about its elements
    def _facts(self) -> None:
        scene = self.scene
        for s in scene.supports:
            if s.is_pole:
                facts = scene.facts[self.structure[s.index]]
                facts |= {
                    "shape": s.shape,
                    "height_above_ground_m": round(s.visible, 2),
                    "top_size_m": [round(v, 3) for v in s.top],
                    "ground_elevation_m": round(s.ground, 1) if self.ground else None,
                    "assumed": s.id is None or "pole.assumed" in s.derived,
                }
                if s.visible < s.length:
                    facts |= {"length_m": round(s.length, 2), "in_ground_m": round(s.length - s.visible, 2)}
        spans: Counter[int] = Counter(span.feature for c in self.circuits for span in c.spans)
        for circuit in self.circuits:
            for span in circuit.spans:
                fact = scene.facts[span.feature]
                fact["span_m"] = round(max(fact.get("span_m", 0.0), span.length), 1)
                if circuit.voltage != "hv":  # there it depends on the structure
                    fact["arrangement"] = span.arrangement
                fact["conductor_diameter_mm"] = round(span.diameter * 1000, 1)
                if spans[span.feature] > 1:
                    fact["spans"] = spans[span.feature]
        self._lowest_points()

    def _lowest_points(self) -> None:
        """Height of the lowest conductor of every line over the ground below it."""
        if not self.scene.wires:
            return
        x, y, z = np.moveaxis(self.scene.curves.at(np.linspace(0.0, 1.0, 9)), -1, 0)
        if self.ground:
            lon, lat = Frame(self.scene.lon, self.scene.lat).to_lonlat(x, y)
            floor = self.ground.at(lon, lat)
            z = z - np.where(np.isnan(floor), 0.0, floor)
        lowest = np.full(len(self.scene.features), np.inf)
        np.minimum.at(lowest, self.scene.curves.feature, z.min(axis=1))
        for n in np.flatnonzero(np.isfinite(lowest)).tolist():
            self.scene.facts[n]["lowest_conductor_m"] = round(float(lowest[n]), 2)


def _places(network: Network) -> dict[str, Node]:
    """Every node that has a place, with the one at whose place it is drawn: two that are joined by a busbar or a jumper
    are at the same."""
    nodes = {n.id: n for n in network.nodes if n.lonlat}
    before: dict[str, str] = {}

    def first(node: str) -> Node:
        while node in before:
            node = before[node]
        return nodes[node]

    for s in network.sections:
        p, q = (nodes[i].lonlat if i in nodes else None for i in (s.from_node, s.to_node))
        if p and q and metres(p, q) < _STUB:
            a, b = first(s.from_node), first(s.to_node)
            if a is not b and not (a.structure_id and b.structure_id):
                a, b = (b, a) if b.structure_id else (a, b)
                before[b.id] = a.id
    return {i: first(i) for i in nodes}


def _phases(*values: Iterable[str] | None) -> str:
    """The first value that names phases, in the order A, B, C."""
    for value in values:
        if value and (found := "".join(p for p in "ABC" if p in value)):
            return found
    return "ABC"


def _pole_part(s: Support) -> tuple[object, ...]:
    height = round(s.visible, 2)
    if s.shape == "lattice":
        return "lattice_tower", height, round(s.top[0] + s.taper[0] * s.waist, 1), s.top[0], s.waist
    if s.shape != "circular":
        return "pole_double_t", height, *s.top, *s.taper, s.shape == "rectangular"
    return "pole_round", height, s.top[0], s.taper[0], s.material
