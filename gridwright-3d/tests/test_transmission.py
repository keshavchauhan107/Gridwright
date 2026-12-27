"""High-voltage lines past the made-up street: do they hang from their towers as real ones would?"""

from __future__ import annotations

import itertools
import math
from collections import Counter, defaultdict

import numpy as np
import pytest

from gridwright_3d.assemble import build_scene
from gridwright_3d.parts import get_part
from gridwright_3d.rules import Rules
from gridwright_3d.scene import PHASES, Point, Scene, Wire, placed
from gridwright_3d.terrain import ElevationModel
from tests import riverside

A, B, C = PHASES["A"], PHASES["B"], PHASES["C"]


@pytest.fixture(scope="module")
def lines(rules: Rules, ground: ElevationModel) -> Scene:
    return build_scene(riverside.high_voltage_request(), rules, ground)


def number(scene: Scene, id: str, kind: str = "hv_segment") -> int:
    return scene.features.index((kind, id, ""))


def support(scene: Scene, id: str) -> int:
    return next(s.index for s in scene.supports if s.id == id)


def ends_at(scene: Scene, segment: str, tower: str) -> dict[int, Point]:
    """By phase, where the conductors of a segment are held at a tower."""
    n, i = number(scene, segment), support(scene, tower)
    return {w.phase: w.from_ if w.a == i else w.to for w in scene.wires if w.feature == n and w.phase}


def high(scene: Scene) -> list[Wire]:
    return [w for w in scene.wires if scene.features[w.feature].kind == "hv_segment"]


def names_at(scene: Scene, tower: str) -> Counter[str]:
    i = support(scene, tower)
    return Counter(p.part[0] for p in scene.parts if p.support == i)


# ---------------------------------------------------------------------- where they hang
def test_two_lines_hang_on_one_side_each(lines: Scene) -> None:
    first, second = ends_at(lines, "H1-1", "T1"), ends_at(lines, "H2-1", "T1")
    assert set(first) == set(second) == {A, B, C}
    assert len({round(p[1], 2) for p in first.values()}) == 1  # the line runs east, so north or south of the tower
    for phase in (A, B, C):
        assert first[phase][1] == pytest.approx(-second[phase][1])
        assert abs(first[phase][1]) == pytest.approx(3.15)
    assert first[B][2] > first[A][2] > first[C][2]


def test_a_single_line_hangs_in_a_triangle(lines: Scene, rules: Rules) -> None:
    held = ends_at(lines, "H1-2", "T3")
    assert held[B][1] == pytest.approx(held[C][1], abs=0.1)
    assert held[A][1] == pytest.approx(-held[B][1], abs=0.1)
    assert abs(held[A][1]) == pytest.approx(2.2, abs=0.06)
    top = lines.supports[support(lines, "T3")].visible
    assert [round(top - held[p][2], 2) for p in (B, A, C)] == [4.1, 5.8, 7.5]
    assert ends_at(lines, "H1-3", "T3") == held  # the next span goes on from the same insulators


def test_a_line_that_turns_is_anchored(lines: Scene) -> None:
    """H2 turns at T2 by 60 degrees: strings along both spans, and a loop below the arm between them."""
    here, on = ends_at(lines, "H2-1", "T2"), ends_at(lines, "H2-2", "T2")
    i = support(lines, "T2")
    owners = {number(lines, "H2-1"), number(lines, "H2-2")}
    loops = {lead.phase: lead for lead in lines.leads if lead.support == i and lead.feature in owners}
    assert set(loops) == {A, B, C}
    for phase, loop in loops.items():
        assert here[phase] != on[phase]
        assert {loop.a, loop.b} == {here[phase], on[phase]}
        assert loop.pull[2] < min(loop.a[2], loop.b[2]) - 1.5  # half of that is how far it hangs through
    assert names_at(lines, "T2")["insulator_string"] == 3 + 6  # H1 passes, H2 is anchored


def test_loops_stay_clear_of_the_tower(lines: Scene) -> None:
    for lead in lines.leads:
        if lines.features[lead.feature].kind == "hv_segment":
            s = lines.supports[lead.support]
            for t in np.linspace(0.0, 1.0, 13):
                p = (1 - t) ** 2 * np.array(lead.a) + 2 * t * (1 - t) * np.array(lead.pull) + t * t * np.array(lead.b)
                assert math.hypot(p[0], p[1]) > s.face(p[2], math.atan2(p[1], p[0])) + 0.5


def test_conductors_hang_from_their_insulators(lines: Scene) -> None:
    strings = [p for p in lines.parts if p.part[0] == "insulator_string"]
    clamps = [(p.support, placed(get_part(*p.part).points["wire"], p.at, p.yaw)) for p in strings]
    ends = [(i, p) for w in high(lines) if w.phase for i, p in ((w.a, w.from_), (w.b, w.to))]
    for i, clamp in clamps:
        assert min(math.dist(clamp, p) for k, p in ends if k == i) < 0.01
    for i, p in ends:
        assert min(math.dist(clamp, p) for k, clamp in clamps if k == i) < 0.01


def test_no_two_conductors_come_close(lines: Scene) -> None:
    spans: dict[frozenset[int], list[Wire]] = defaultdict(list)
    for w in high(lines):
        spans[frozenset((w.a, w.b))].append(w)
    for wires in spans.values():
        for v, w in itertools.combinations(wires, 2):
            for t in np.linspace(0, 1, 11):
                there = t if v.a == w.a else 1 - t
                assert math.dist(lines.on_wire(v, t, v.a), lines.on_wire(w, there, v.a)) > 1.6


@pytest.mark.parametrize("y", [220.0, -100.0])
def test_lines_part_without_touching(rules: Rules, y: float) -> None:
    """H2 leaves T2 to its own side, or across H1: then its conductors pass between those of H1."""
    grid = riverside.high_voltage()
    grid["structures"][-1]["lonlat"] = riverside.place(120, y)
    grid["hv_segments"][-1]["path"][1] = riverside.place(120, y)
    found = build_scene(riverside.high_voltage_request(**grid), rules)
    straight, away = ([w for w in high(found) if w.phase and w.feature == number(found, s)] for s in ("H1-2", "H2-2"))
    for v, w in itertools.product(straight, away):
        p, q = (np.array([found.world(x.a, found.on_wire(x, t, x.a)) for t in np.linspace(0, 1, 400)]) for x in (v, w))
        assert np.linalg.norm(p[:, None] - q[None], axis=-1).min() > 1.0


def test_one_earth_wire_from_top_to_top(lines: Scene) -> None:
    earth = [w for w in high(lines) if not w.phase]
    assert len(earth) == 4  # H1 and H2 share the one between T1 and T2
    for w in earth:
        assert w.from_ == (0, 0, lines.supports[w.a].visible)
        assert w.to == (0, 0, lines.supports[w.b].visible)


# ---------------------------------------------------------------------- what they stand on
def test_self_supporting_towers_are_lattices(lines: Scene, rules: Rules) -> None:
    for tower, base in (("T1", 6.7), ("T2", 3.9)):  # the one for the higher load stands wider
        (part,) = (p.part for p in lines.parts if p.support == support(lines, tower) and p.part[0] == "lattice_tower")
        assert part[1:3] == (28.0, base)
        n = number(lines, tower, "structure")
        assert n in lines.derived["tower.lattice"]
        assert lines.facts[n]["shape"] == "lattice"
        assert lines.facts[n]["height_above_ground_m"] == 28
        assert "in_ground_m" not in lines.facts[n]
    assert names_at(lines, "T3")["pole_round"] == 1
    assert names_at(lines, "T5")["pole_double_t"] == 1


def test_a_lattice_tower_gets_narrower_upwards(lines: Scene) -> None:
    s = lines.supports[support(lines, "T1")]
    widths = [2 * s.face(z, s.yaw) for z in (0.0, 8.0, 17.4, 25.0)]
    assert widths[0] == pytest.approx(6.7, abs=0.1)
    assert widths == sorted(widths, reverse=True)
    assert widths[2] == widths[3] == pytest.approx(1.2)


def test_heights_and_sag(rules: Rules) -> None:
    """On flat ground the lowest point is that of the lowest curve."""
    flat = build_scene(riverside.high_voltage_request(), rules)
    facts = flat.facts[number(flat, "H1-1")]
    assert facts["line"] == "Riverside - North"
    assert facts["nominal_kv"] == 138
    assert facts["span_m"] == pytest.approx(180, abs=0.1)
    assert facts["sag_m"] == pytest.approx(180**2 / (8 * 1800), abs=0.01)
    curves = [
        flat.on_wire(w, t, w.a)[2]
        for w in high(flat)
        for t in np.linspace(0, 1, 50)
        if w.feature == number(flat, "H1-1")
    ]
    assert facts["lowest_conductor_m"] == pytest.approx(min(curves), abs=0.03)
    assert 14 < facts["lowest_conductor_m"] < 28 - 10.8
    assert facts["conductor_diameter_mm"] == pytest.approx(20.0, abs=0.1)


# ---------------------------------------------------------------------- lines of other kinds
def test_a_lower_voltage_has_shorter_strings(rules: Rules) -> None:
    small = build_scene(riverside.high_voltage_request(69.0), rules)
    assert {p.part[1] for p in small.parts if p.part[0] == "insulator_string"} == {5}
    held = ends_at(small, "H1-1", "T1")
    assert abs(held[A][1]) == pytest.approx(2.2)


def test_on_low_structures_everything_moves_together(rules: Rules) -> None:
    grid = riverside.high_voltage()
    for s in grid["structures"]:
        s |= {"height_m": 17.0, "kind": "tower", "shape": "circular"}
    low = build_scene(riverside.high_voltage_request(structures=grid["structures"]), rules)
    held = ends_at(low, "H1-1", "T2")
    assert held[C][2] == pytest.approx(9.0, abs=0.01)
    assert held[B][2] > held[A][2] > held[C][2]


def test_towers_are_assumed_where_the_data_has_none(rules: Rules) -> None:
    """A line of 1,100 m of which only both ends are known."""
    segment = {"id": "H9", "line_id": "H9", "from_node": "a", "to_node": "b"}
    path = [riverside.place(-500, 100), riverside.place(600, 100)]
    found = build_scene(riverside.high_voltage_request(structures=[], hv_segments=[segment | {"path": path}]), rules)
    wires = [w for w in high(found) if w.phase == A]
    assert len(wires) == 5
    assert all(found.supports[w.a].visible > 20 for w in wires)
    assert found.facts[number(found, "H9")]["span_m"] == pytest.approx(220, abs=0.5)


def test_buried_lines_are_counted(rules: Rules) -> None:
    segments = riverside.high_voltage()["hv_segments"]
    segments[0]["underground"] = True
    found = build_scene(riverside.high_voltage_request(hv_segments=segments), rules)
    assert found.skipped["high-voltage cables"] == 1


def test_medium_voltage_on_the_same_towers_hangs_below(rules: Rules) -> None:
    request = riverside.high_voltage_request().model_dump()
    line = {"type": "overhead_line", "equipment_id": "OHL-BARE"}
    feeder = {
        "feeder_code": "RVS-03",
        "head_node_id": "K-T1",
        "nodes": [
            {"id": f"K-{t}", "structure_id": t, "lonlat": riverside.place(*riverside.TOWERS[t][:2])}
            for t in ("T1", "T2")
        ],
        "sections": [{"id": "K0", "from_node": "K-T1", "to_node": "K-T2"}],
        "devices": [line | {"id": "L0", "section_id": "K0"}],
    }
    request["networks"].append(feeder)
    found = build_scene(riverside.scene_request(**request), rules)
    section = found.features.index(("section", "K0", "RVS-03"))
    medium = [max(w.from_[2], w.to[2]) for w in found.wires if w.feature == section]
    assert len(medium) == 3
    assert max(medium) < ends_at(found, "H1-1", "T1")[C][2] - 1.9
