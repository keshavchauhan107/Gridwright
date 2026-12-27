"""The assembled street: does it stand, hang and connect as a real one would?"""

from __future__ import annotations

import itertools
import math
from collections import Counter, defaultdict

import numpy as np
import pytest

from gridwright_3d.assemble import build_scene
from gridwright_3d.geo import Frame
from gridwright_3d.parts import get_part
from gridwright_3d.rules import Rules
from gridwright_3d.scene import PHASES, PlacedPart, Point, Scene, Wire, placed
from gridwright_3d.terrain import ElevationModel
from tests import riverside

A, B, C = PHASES["A"], PHASES["B"], PHASES["C"]


def number(scene: Scene, kind: str, id: str, feeder: str = "RVS-01") -> int:
    return scene.features.index((kind, id, "" if kind in ("structure", "support") else feeder))


def parts_of(scene: Scene, kind: str, id: str, feeder: str = "RVS-01") -> list[PlacedPart]:
    n = number(scene, kind, id, feeder)
    return [p for p in scene.parts if p.feature == n]


def wires_of(scene: Scene, kind: str, id: str, feeder: str = "RVS-01") -> list[Wire]:
    n = number(scene, kind, id, feeder)
    return [w for w in scene.wires if w.feature == n]


def support(scene: Scene, id: str) -> int:
    return next(s.index for s in scene.supports if s.id == id)


def ends_at(scene: Scene, pole: str) -> list[tuple[Wire, Point]]:
    i = support(scene, pole)
    return [(w, w.from_ if w.a == i else w.to) for w in scene.wires if i in (w.a, w.b)]


# ---------------------------------------------------------------------- everything is there
def test_every_element_is_drawn_or_counted(scene: Scene) -> None:
    request = riverside.scene_request()
    drawn = {f for i, f in enumerate(scene.features) if any(i == x.feature for x in (*scene.parts, *scene.wires))}
    for network in request.networks:
        for device in network.devices:
            if device.type in ("overhead_line", "cable", "spot_load"):
                continue
            assert ("device", f"{device.type}:{device.id}", network.feeder_code) in drawn, device.id
        for section in network.sections:
            types = {d.type for d in network.devices if d.section_id == section.id}
            if types & {"overhead_line", "cable"}:
                assert ("section", section.id, network.feeder_code) in drawn, section.id
    for segment in request.grid.lv_segments:
        assert ("lv_segment", segment.id, "RVS-01") in drawn, segment.id
    for structure in request.grid.structures:
        assert ("structure", structure.id, "") in drawn, structure.id
    assert scene.skipped == {"loads": 1}


def test_derived_values_are_noted(scene: Scene, rules: Rules) -> None:
    assert set(scene.derived) <= set(rules.assumptions)
    p5 = number(scene, "structure", "P5")  # nothing is known of it but its place
    for rule in ("pole.height", "pole.strength", "pole.shape", "pole.depth"):
        assert p5 in scene.derived[rule], rule
    p4 = number(scene, "structure", "P4")
    assert p4 not in scene.derived["pole.height"]
    assert p4 in scene.derived["pole.depth"]


# ---------------------------------------------------------------------- it stands
def test_poles_stand_on_the_ground_at_their_place(scene: Scene) -> None:
    for s in scene.supports:
        assert s.ground == pytest.approx(float(riverside.hill(s.lon, s.lat)), abs=0.1)  # a point every 30 m
        if s.id in riverside.POLES:
            x, y, *_ = riverside.POLES[s.id]
            assert riverside.metres((s.lon, s.lat), tuple(riverside.place(x, y))) < 0.02


def test_height_of_a_pole(scene: Scene) -> None:
    facts = scene.facts[number(scene, "structure", "P4")]
    assert facts["length_m"] == 11
    assert facts["in_ground_m"] == pytest.approx(1.7)
    assert facts["height_above_ground_m"] == pytest.approx(9.3)


def test_the_usual_pole_length_goes_by_the_voltage(rules: Rules) -> None:
    """Many short poles with low voltage do not make an unknown one with medium voltage short."""
    grid = riverside.request()["grid"]
    short = {f"V{k}": 9.0 for k in range(9)} | {"V9": None}
    grid["structures"] += [
        {"id": id, "kind": "pole", "lonlat": riverside.place(200 + 9 * k, 60), "height_m": length}
        for k, (id, length) in enumerate(short.items())
    ]

    def lengths() -> dict[str | None, float]:
        found = build_scene(riverside.scene_request(grid=grid), rules)
        return {s.id: s.length for s in found.supports if s.is_pole}  # None: those that are assumed

    assert {id: lengths()[id] for id in ("P5", None, "V9")} == {"P5": 11, None: 11, "V9": 9}
    for s in grid["structures"]:
        s["height_m"] = None if s["id"] != "P4" else 12
    assert {id: lengths()[id] for id in ("P5", None, "V9")} == {"P5": 12, None: 12, "V9": 9}
    grid["structures"][3]["height_m"] = None  # P4: now no length is known at all
    assert {id: lengths()[id] for id in ("P5", None, "V9")} == {"P5": 11, None: 11, "V9": 9}


def test_poles_are_assumed_where_the_data_has_none(scene: Scene) -> None:
    assumed = [s for s in scene.supports if s.is_pole and s.id is None]
    assert [round(riverside.metres(riverside.ORIGIN, (s.lon, s.lat))) for s in assumed] == [185, 145]
    spans = {(w.a, w.b) for w in wires_of(scene, "section", "S9")}
    assert len(spans) == 2
    assert all(number(scene, "support", f"{s.lon:.6f},{s.lat:.6f}") in scene.derived["pole.assumed"] for s in assumed)


# ---------------------------------------------------------------------- it hangs
def test_conductors_end_near_their_poles(scene: Scene) -> None:
    for w in scene.wires:
        for i, p in ((w.a, w.from_), (w.b, w.to)):
            assert math.hypot(p[0], p[1]) < 1.8
            assert 3.0 < p[2] < scene.supports[i].visible + 0.7


def test_low_voltage_hangs_below_medium_voltage(scene: Scene) -> None:
    for pole in ("P4", "P5"):
        medium = [p[2] for w, p in ends_at(scene, pole) if not w.low_voltage]
        low = [p[2] for w, p in ends_at(scene, pole) if w.low_voltage]
        assert min(medium) - max(low) >= 0.79, pole


def test_two_feeders_keep_their_distance(scene: Scene) -> None:
    first, second = number(scene, "section", "S2"), number(scene, "section", "S1", "RVS-02")
    for pole in ("P1", "P2"):
        a = [p for w, p in ends_at(scene, pole) if w.feature == first]
        b = [p for w, p in ends_at(scene, pole) if w.feature == second]
        assert min(math.dist(p, q) for p, q in itertools.product(a, b)) > 0.35, pole


def test_no_two_conductors_touch(scene: Scene) -> None:
    """Also in the middle of a span, where conductors that cross would meet."""
    spans: dict[frozenset[int], list[Wire]] = defaultdict(list)
    for w in scene.wires:
        spans[frozenset((w.a, w.b))].append(w)
    for wires in spans.values():
        for v, w in itertools.combinations(wires, 2):
            for t in np.linspace(max(v.start, 0.15), min(v.end, 0.85), 9):
                there = t if v.a == w.a else 1 - t
                p, q = scene.on_wire(v, t, v.a), scene.on_wire(w, there, v.a)
                assert math.dist(p, q) > 0.12, (scene.features[v.feature], scene.features[w.feature])


def test_a_line_goes_on_where_it_came_from(scene: Scene) -> None:
    """At a pole that is only passed, both spans hang on the same insulators, phase by phase."""
    come = {w.phase: w for w in wires_of(scene, "section", "S1", "RVS-02") if w.phase}
    go = {w.phase: w for w in wires_of(scene, "section", "S2", "RVS-02") if w.phase}
    assert set(come) == set(go) == {A, B, C}
    pole = support(scene, "P2")
    for phase in come:
        ends = [w.from_ if w.a == pole else w.to for w in (come[phase], go[phase])]
        assert ends[0] == pytest.approx(ends[1], abs=1e-6)


def test_covered_lines_have_spacers(scene: Scene) -> None:
    names = Counter(p.part[0] for p in parts_of(scene, "section", "S2"))
    assert names["spacer"] == 5  # 35 m: 1 m from both ends and at most 9 m apart
    assert "spacer" not in Counter(p.part[0] for p in parts_of(scene, "section", "S5"))


def test_sag_and_lowest_point(rules: Rules) -> None:
    """On flat ground the lowest point is that of the lowest curve; with uneven ends it is not in the middle."""
    flat = build_scene(riverside.scene_request(), rules)
    n = number(flat, "section", "S5")
    facts = flat.facts[n]
    assert facts["span_m"] == pytest.approx(35.0, abs=0.1)
    assert facts["sag_m"] == pytest.approx(rules.sag("bare", 35.0), abs=0.01)
    curves = [flat.on_wire(w, t, w.a)[2] for w in flat.wires if w.feature == n for t in np.linspace(0, 1, 50)]
    assert facts["lowest_conductor_m"] == pytest.approx(min(curves), abs=0.02)
    assert facts["conductor_diameter_mm"] == pytest.approx(16.8, abs=0.1)


# ---------------------------------------------------------------------- it is connected
def joined(scene: Scene, pole: int, start: Point, *devices: str) -> set[tuple[float, ...]]:
    """The points at a pole that leads and devices of some kinds join to one of them."""
    at: dict[tuple[float, ...], set[tuple[float, ...]]] = defaultdict(set)

    def join(p: Point, q: Point) -> None:
        a, b = tuple(np.round(p, 3)), tuple(np.round(q, 3))
        at[a].add(b)
        at[b].add(a)

    for lead in scene.leads:
        if lead.support == pole:
            join(lead.a, lead.b)
    for part in scene.parts:  # a device conducts between its own terminals
        if part.support == pole and part.part[0] in devices:
            ends = [placed(p, part.at, part.yaw) for p in get_part(*part.part).points.values()]
            for p, q in itertools.pairwise(ends):
                join(p, q)
    seen, todo = set(), [tuple(np.round(start, 3))]
    while todo:
        p = todo.pop()
        if p not in seen:
            seen.add(p)
            todo += at[p]
    return seen


def test_leads_join_what_is_electrically_joined(scene: Scene) -> None:
    """From the line through fuse and transformer to the low voltage: every phase is one chain."""
    pole = support(scene, "P5")
    for phase in (A, B, C):
        line = next(
            p for w, p in ends_at(scene, "P5") if w.feature == number(scene, "section", "S6") and w.phase == phase
        )
        low = next(
            p for w, p in ends_at(scene, "P5") if w.feature == number(scene, "lv_segment", "V2") and w.phase == phase
        )
        assert tuple(np.round(low, 3)) in joined(scene, pole, line, "cutout", "transformer"), phase


def test_leads_go_around_the_pole(scene: Scene) -> None:
    for lead in scene.leads:
        s = scene.supports[lead.support]
        for t in np.linspace(0.0, 1.0, lead.steps + 1)[1:-1]:
            x, y, z = (1 - t) ** 2 * np.array(lead.a) + 2 * t * (1 - t) * np.array(lead.pull) + t * t * np.array(lead.b)
            if s.is_pole and z < s.visible:
                assert math.hypot(x, y) > s.face(z, math.atan2(y, x)) - 0.01


def test_devices_show_their_state(scene: Scene, rules: Rules) -> None:
    assert {p.part for p in parts_of(scene, "device", "fuse:F1")} == {("cutout", False)}
    assert {p.part for p in parts_of(scene, "device", "switch:SW1")} == {("knife_switch", True)}
    request = riverside.request()
    next(d for d in request["networks"][0]["devices"] if d["id"] == "F1")["state"] = "open"
    again = build_scene(riverside.scene_request(**request), rules)
    assert {p.part for p in parts_of(again, "device", "fuse:F1")} == {("cutout", True)}


def test_devices_hang_on_their_pole_one_below_the_other(scene: Scene) -> None:
    on_pole = {"cutout", "knife_switch", "transformer", "recloser", "capacitor_bank", "load_break_switch"}
    for p in scene.parts:
        if p.part[0] in on_pole:
            assert math.hypot(p.at[0], p.at[1]) < 1.8
            assert 3.0 < p.at[2] < scene.supports[p.support].visible
    fuse = parts_of(scene, "device", "fuse:F1")[0]
    (transformer,) = parts_of(scene, "device", "transformer:T1")
    assert fuse.support == transformer.support == support(scene, "P5")
    line = min(p[2] for w, p in ends_at(scene, "P5") if not w.low_voltage)
    assert line > fuse.at[2] > transformer.at[2]


def test_the_cable_of_the_substation_comes_up_the_pole(scene: Scene) -> None:
    names = Counter(p.part[0] for p in parts_of(scene, "section", "S1") if p.support == support(scene, "P1"))
    assert names == {"termination": 3, "riser": 1}
    (cubicle,) = parts_of(scene, "device", "breaker:B1")
    assert cubicle.part[0] == "cubicle"
    assert cubicle.at[2] == 0


def test_street_lamps(scene: Scene) -> None:
    lamps = [p for p in scene.parts if p.part[0] == "street_lamp"]
    assert Counter(scene.supports[p.support].id for p in lamps) == {"P5": 1, "P7": 1}


# ---------------------------------------------------------------------- requests of other kinds
def test_a_network_without_a_grid_model_gets_poles(rules: Rules, ground: ElevationModel) -> None:
    """A feeder that was drawn on the map has nodes and lines, but no structures."""
    networks = riverside.request()["networks"]
    for network in networks:
        for node in network["nodes"]:
            node["structure_id"] = None
    alone = build_scene(riverside.scene_request(networks=networks, grid={}), rules, ground)
    poles = [s for s in alone.supports if s.is_pole]
    assert len(poles) >= 8
    assert all(s.id is None for s in alone.supports)
    assert {f.kind for f in alone.features} == {"section", "device", "support"}
    assert len({(round(s.lon, 6), round(s.lat, 6)) for s in alone.supports}) == len(alone.supports)


def in_street(scene: Scene, device: str) -> tuple[float, float]:
    """Where a device of the draft is, in metres from the substation."""
    (part, *_) = parts_of(scene, "device", device)
    s = scene.supports[part.support]
    x, y = Frame(*riverside.ORIGIN).to_local(np.array(s.lon), np.array(s.lat))
    return float(x) + part.at[0], float(y) + part.at[1]


def test_a_draft_with_cables(rules: Rules) -> None:
    """Everything stands on the ground at its own place, the ring main unit as one row of cubicles."""
    scene = build_scene(riverside.draft("cable"), rules)
    assert not scene.wires
    assert not any(s.is_pole for s in scene.supports)
    assert math.dist(in_street(scene, "breaker:B1"), (0, 0)) < 2
    assert math.dist(in_street(scene, "transformer:T1"), (250, 30)) < 2
    row = sorted(in_street(scene, name) for name in ("switch:SW1", "switch:SW2", "fuse:F1"))
    assert math.dist(row[1], (250, 0)) < 2
    steps = [(b[0] - a[0], b[1] - a[1]) for a, b in itertools.pairwise(row)]
    assert np.allclose(steps, [(0.8, 0.0), (0.8, 0.0)], atol=0.01)  # along the street
    (transformer,) = parts_of(scene, "device", "transformer:T1")
    assert transformer.part[0] == "pad_transformer"
    assert number(scene, "device", "transformer:T1") in scene.derived["transformer.pad"]
    front = transformer.yaw - math.pi / 2
    assert (math.cos(front), math.sin(front)) == pytest.approx((0, -1), abs=0.01)  # its doors look to the street
    assert scene.skipped == {"loads": 1, "busbars and jumpers": 2}


def test_a_draft_with_overhead_lines(rules: Rules) -> None:
    """The ring main unit is one pole with its switches, and the line goes on behind them."""
    scene = build_scene(riverside.draft("overhead_line"), rules)
    frame = Frame(*riverside.ORIGIN)
    poles = {round(float(frame.to_local(np.array(s.lon), np.array(s.lat))[0])) for s in scene.supports if s.is_pole}
    assert 250 in poles
    assert not {252, 254} & poles
    (pole,) = {p.support for name in ("switch:SW1", "switch:SW2", "fuse:F1") for p in parts_of(scene, "device", name)}
    assert parts_of(scene, "device", "transformer:T1")[0].part[0] == "transformer"
    assert not {p.part[0] for p in scene.parts} & {"riser", "termination"}  # there is no cable to a load
    for phase in (A, B, C):
        come, go = (
            next(
                w.to if w.b == pole else w.from_
                for w in wires_of(scene, "section", s)
                if pole in (w.a, w.b) and w.phase == phase
            )
            for s in ("S1", "S4")
        )
        assert tuple(np.round(go, 3)) in joined(scene, pole, come, "knife_switch"), phase


def test_a_connection_without_a_device_is_a_cable(rules: Rules) -> None:
    networks = riverside.request()["networks"][:1]
    networks[0]["devices"] = [d for d in networks[0]["devices"] if d["section_id"] != "S9"]
    found = build_scene(riverside.scene_request(networks=networks), rules)
    assert {p.part[0] for p in parts_of(found, "section", "S9")} == {"riser", "termination"}


def test_one_and_two_phase_branches(rules: Rules) -> None:
    networks = riverside.request()["networks"][:1]
    for section in networks[0]["sections"]:
        section["phase"] = {"S8": "B", "S6": "AC", "S7": "AC"}.get(section["id"], "ABC")
    found = build_scene(riverside.scene_request(networks=networks), rules)
    assert {w.phase for w in wires_of(found, "section", "S8")} == {B}
    assert {w.phase for w in wires_of(found, "section", "S6")} == {A, C}
    assert len(parts_of(found, "device", "fuse:F1")) == 2


def test_a_place_is_kept_to_the_centimetre(scene: Scene) -> None:
    frame = Frame(scene.lon, scene.lat)
    for s in scene.supports:
        lon, lat = frame.to_lonlat(np.array([s.x]), np.array([s.y]))
        assert riverside.metres((s.lon, s.lat), (float(lon[0]), float(lat[0]))) < 0.01
