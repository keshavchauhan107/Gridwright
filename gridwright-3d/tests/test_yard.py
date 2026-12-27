"""The made-up substation: does its yard join what the data joins, and nothing else?"""

from __future__ import annotations

import itertools
import math
from typing import Any

import numpy as np
import pytest

from gridwright_3d.assemble import build_scene
from gridwright_3d.geo import Floats
from gridwright_3d.parts import get_part
from gridwright_3d.rules import Rules
from gridwright_3d.scene import PHASES, PlacedPart, Scene, placed
from gridwright_3d.terrain import ElevationModel
from tests import riverside

KIND = {"T": "power_transformer"}
NAMES = {v: k for k, v in PHASES.items()}


@pytest.fixture(scope="module")
def yard(rules: Rules, ground: ElevationModel) -> Scene:
    return build_scene(riverside.substation_request(), rules, ground)


def number(scene: Scene, id: str) -> int:
    return scene.features.index((KIND.get(id[0], "substation_equipment"), id, ""))


def parts_of(scene: Scene, id: str) -> list[PlacedPart]:
    n = number(scene, id)
    return [p for p in scene.parts if p.feature == n]


def is_drawn(scene: Scene, id: str) -> bool:
    return any(f.id == id and any(p.feature == n for p in scene.parts) for n, f in enumerate(scene.features))


def portals(scene: Scene) -> list[PlacedPart]:
    return [p for p in scene.parts if p.part[0] == "gantry"]


def uv(scene: Scene, x: float, y: float) -> tuple[float, float]:
    """Where a point of the scene lies, along and across the bays."""
    x0, y0 = riverside.in_scene(scene, *riverside.YARD)
    dx, dy, c, n = x - x0, y - y0, math.cos(riverside.TURN), math.sin(riverside.TURN)
    return dx * c + dy * n, dy * c - dx * n


def spot(scene: Scene, support: int) -> tuple[float, float]:
    return uv(scene, scene.supports[support].x, scene.supports[support].y)


# ---------------------------------------------------------------------- what is joined to what
def conductors(scene: Scene) -> list[tuple[str, Floats]]:
    """Every phase conductor around the yard with points along it: its phase, and points x 3."""
    found = []
    t = np.linspace(0, 1, 60)[:, None]
    for w in scene.wires:
        if w.phase and abs(spot(scene, w.a)[0]) < 130 and abs(spot(scene, w.b)[0]) < 130:
            a, b = np.array(scene.world(w.a, w.from_)), np.array(scene.world(w.b, w.to))
            found.append((NAMES[w.phase], a + (b - a) * t - np.array([0, 0, 4 * w.sag]) * t * (1 - t)))
    for lead in scene.leads:
        if lead.phase and abs(spot(scene, lead.support)[0]) < 130:
            a, pull, b = (np.array(scene.world(lead.support, p)) for p in (lead.a, lead.pull, lead.b))
            found.append((NAMES[lead.phase], (1 - t) ** 2 * a + 2 * t * (1 - t) * pull + t**2 * b))
    return found


def distance(p: Floats, q: Floats) -> float:
    return float(np.linalg.norm(p[:, None] - q[None], axis=2).min())


def joined(scene: Scene) -> list[set[str]]:
    """Groups of terminals that conductors join, such as {"D1.a.A", "D3.a.A"}. A conductor may end on another one."""
    lines = conductors(scene)
    group = list(range(len(lines)))

    def root(i: int) -> int:
        while group[i] != i:
            i = group[i]
        return i

    for i, j in itertools.combinations(range(len(lines)), 2):
        (_, p), (_, q) = lines[i], lines[j]
        if min(distance(p[[0, -1]], fine(q)), distance(fine(p), q[[0, -1]])) < 0.03:
            group[root(i)] = root(j)
    found: dict[int, set[str]] = {}
    for id in (*riverside.YARD_DEVICES, "T1", "T2"):
        for part in parts_of(scene, id):
            for name, point in get_part(*part.part).points.items():
                at = np.array([scene.world(part.support, placed(point, part.at, part.yaw))])
                for i, (phase, line) in enumerate(lines):
                    if distance(at, line[[0, -1]]) < 0.01:
                        found.setdefault(root(i), set()).add(f"{id}.{name[0]}.{phase}")
    return list(found.values())


def fine(p: Floats) -> Floats:
    """More points on a curve, between the ones it has."""
    t = np.linspace(0, 1, 12, endpoint=False)[:, None, None]
    return np.concatenate([(p[None, :-1] + (p[1:] - p[:-1])[None] * t).reshape(-1, 3), p[-1:]])


def test_conductors_join_what_the_data_joins(yard: Scene) -> None:
    """Terminal a is at the first node of a record, terminal b at the second: every node of the open yard with two or
    more of them is one piece of metal per phase, and no phase touches another one."""
    ends: dict[str, list[str]] = {}
    for id, (_, _, _, kv, a, b) in riverside.YARD_DEVICES.items():
        if kv > 40:
            for node, side in ((a, "a"), (b, "b")):
                ends.setdefault(node, []).append(f"{id}.{side}")
    ends["P1"].append("T1.a")
    ends["P2"].append("T2.a")
    ends["S2"].append("T2.b")
    expected = {frozenset(f"{t}.{phase}" for t in at) for at in ends.values() if len(at) > 1 for phase in "ABC"}
    # the third bay is joined to the line that ends beside it
    expected |= {frozenset({f"D6.a.{phase}"}) for phase in "ABC"}
    assert {frozenset(g) for g in joined(yard)} == expected


def test_phases_keep_their_distance(yard: Scene) -> None:
    lines = conductors(yard)
    near = min(distance(p, q) for (a, p), (b, q) in itertools.combinations(lines, 2) if a != b)
    assert near > 1.2


def test_a_line_is_led_to_the_open_bay_of_its_voltage(yard: Scene) -> None:
    line = yard.features.index(("hv_segment", "H9-1", ""))
    towers = {s.index for s in yard.supports if s.id}
    last = [w for w in yard.wires if w.feature == line and w.phase and not {w.a, w.b} <= towers]
    assert sorted(NAMES[w.phase] for w in last) == ["A", "B", "C"]
    (portal,) = {i for w in last for i in (w.a, w.b)} - towers
    u, v = spot(yard, portal)
    assert (u, v) == pytest.approx((-54.5 + 1.1 + 2.5, 11.0), abs=0.2)  # behind the bay: the line passes over it
    assert number(yard, "D6") in yard.derived["substation.line_end"]
    other = yard.features.index(("hv_segment", "H8-1", ""))  # ends closer to the bay, but has 69 kV
    assert {i for w in yard.wires if w.feature == other for i in (w.a, w.b)} <= towers


# ---------------------------------------------------------------------- how it stands
def test_devices_stand_along_their_bay(yard: Scene) -> None:
    for id, (_, _, _, kv, _, _) in riverside.YARD_DEVICES.items():
        if kv > 40:
            for part in parts_of(yard, id):
                assert abs(math.sin(part.yaw - riverside.TURN)) < 0.02, id
    # K3 is recorded against the direction of its bay, so its supply side is on the other side than that of K1
    first, third = parts_of(yard, "K1")[0], parts_of(yard, "K3")[0]
    assert math.cos(first.yaw - third.yaw) < -0.99


def test_phases_lie_in_the_same_order_everywhere(yard: Scene) -> None:
    order: dict[tuple[str, int], dict[str, float]] = {}
    for w in yard.wires:
        id = yard.features[w.feature].id
        if id in ("D1", "K1", "D3", "K2", "D5", "K3") and not w.far:  # from device to device
            _, v = uv(yard, *yard.world(w.a, w.from_)[:2])
            order.setdefault((id, w.b), {})[NAMES[w.phase]] = v - riverside.YARD_DEVICES[id][1]
    assert len(order) == 6
    for held in order.values():
        assert held == pytest.approx({"A": held["A"], "B": 0.0, "C": -held["A"]}, abs=0.02)
        assert abs(held["A"]) == pytest.approx(2.5, abs=0.02)
    assert len({h["A"] > 0 for h in order.values()}) == 1


def test_a_busbar_lies_across_the_bays(yard: Scene) -> None:
    n = number(yard, "B1")
    wires = [w for w in yard.wires if w.feature == n]
    assert len(wires) >= 3
    ends = [spot(yard, i) for w in wires for i in (w.a, w.b)]
    assert {round(u, 1) for u, _ in ends} == {-69.1}  # in front of the disconnectors, clear of their nearest phase
    assert min(v for _, v in ends) < -13.5
    assert max(v for _, v in ends) > 13.5
    assert yard.facts[n]["what"] == "busbar"
    for w in wires:
        assert w.from_[2] == pytest.approx(8.0)


def test_far_apart_means_between_portals(yard: Scene) -> None:
    """The transformers stand 55 m behind their bays: a portal at each end, and no conductor below 6 m on the way."""
    places = [spot(yard, p.support) for p in portals(yard)]
    for v in (-11.0, 0.0):
        assert any(math.dist(p, (-50.9, v)) < 0.3 for p in places)
        assert any(-5 < u < -2 and abs(w - v) < 0.3 for u, w in places)
    long = [w for w in yard.wires if w.phase and math.dist(spot(yard, w.a), spot(yard, w.b)) > 40]
    owners = {yard.features[w.feature].id for w in long} - {"H9-1", "H8-1"}
    assert owners == {"D2", "D4"}
    for id in owners:
        assert yard.facts[number(yard, id)]["lowest_conductor_m"] > 6


def test_live_parts_are_out_of_reach(yard: Scene) -> None:
    least = {138: 4.2 - 0.25, 69: 3.0}  # the lower terminal of a breaker is a little below the contacts beside it
    for id, (_, _, _, kv, _, _) in riverside.YARD_DEVICES.items():
        if kv > 40:
            for part in parts_of(yard, id):
                assert all(z >= least[int(kv)] for _, _, z in get_part(*part.part).points.values()), id


def test_portals_do_not_stand_on_devices(yard: Scene) -> None:
    columns = []
    for p in portals(yard):
        (u, v), half = spot(yard, p.support), p.part[1] / 2
        across = p.yaw - riverside.TURN + math.pi / 2
        columns += [(u + side * half * math.cos(across), v + side * half * math.sin(across)) for side in (1, -1)]
    for id in (*riverside.YARD_DEVICES, "T1", "T2"):
        for part in parts_of(yard, id):
            u, v = spot(yard, part.support)
            c, s = math.cos(-riverside.TURN), math.sin(-riverside.TURN)
            u, v = u + part.at[0] * c - part.at[1] * s, v + part.at[0] * s + part.at[1] * c
            room = 2.0 if id[0] == "T" else 0.9
            assert all(math.dist((u, v), column) > room for column in columns), id
    for a, b in itertools.combinations(columns, 2):
        assert math.dist(a, b) > 0.8


# ---------------------------------------------------------------------- the rest of the substation
def test_switchgear_of_medium_voltage_stands_in_cubicles(yard: Scene) -> None:
    (first,), (second,) = parts_of(yard, "K5"), parts_of(yard, "K6")
    assert first.part[:2] == second.part[:2] == ("cubicle", "breaker")
    assert first.support == second.support
    assert math.dist(first.at, second.at) == pytest.approx(0.8)
    assert parts_of(yard, "Q1")[0].part[0] == "capacitor_rack"
    assert not [w for w in yard.wires if w.feature in {number(yard, i) for i in ("K5", "K6", "Q1")}]


def test_devices_at_the_place_of_the_whole_substation_are_only_counted(yard: Scene) -> None:
    assert yard.skipped["substation devices without a place of their own"] == 2
    assert not is_drawn(yard, "X1")
    assert not is_drawn(yard, "BAY")
    assert "busbars of a substation" not in yard.skipped


def test_the_scene_tells_what_a_device_is(yard: Scene) -> None:
    assert yard.facts[number(yard, "T2")] | {"size_m": None} == {
        "what": "power_transformer", "name": "RVS T2", "voltages_kv": "138 / 69", "ratings_mva": "20 / 26 / 32",
        "size_m": None,
    }  # fmt: skip
    device = yard.facts[number(yard, "K1")]
    assert (device["what"], device["name"], device["nominal_kv"], device["state"]) == (
        "breaker",
        "RVS K1",
        138,
        "closed",
    )
    portal = yard.facts[next(p.feature for p in portals(yard))]
    assert (portal["shape"], portal["assumed"]) == ("portal", True)


@pytest.mark.parametrize("count", [1, 2])
def test_a_substation_of_which_only_the_place_is_known(rules: Rules, count: int) -> None:
    """One transformer can stand there; of several, none has a place."""
    whole = riverside.substation()
    at = whole["substation_equipment"][-1]["lonlat"]
    grid: dict[str, Any] = {
        "power_transformers": [t | {"lonlat": at} for t in whole["power_transformers"][:count]],
        "substation_equipment": [e for e in whole["substation_equipment"] if e["kind"] == "busbar"],
        "structures": [], "hv_lines": [], "hv_segments": [],
    }  # fmt: skip
    scene = build_scene(riverside.substation_request(**grid), rules, None)
    assert is_drawn(scene, "T1") is (count == 1)
    assert scene.skipped.get("substation devices without a place of their own", 0) == (0 if count == 1 else 2)
    assert scene.skipped["busbars of a substation"] == 1
    assert not portals(scene)


def test_a_coupler_carries_the_end_of_the_busbars_it_joins(rules: Rules) -> None:
    """A device in the line of a busbar: the busbar passes over it instead of in front of the bays."""
    whole = riverside.substation()

    def device(id: str, kind: str, v: float, a: str, b: str) -> dict[str, Any]:
        at = riverside.place(*riverside.in_yard(-73.5, v))
        return {"id": id, "substation_code": "RVS", "kind": kind, "nominal_kv": 138, "lonlat": at, "from_node": a,
                "to_node": b}  # fmt: skip

    coupler = [device("D8", "disconnector", 18.0, "BUS", "c1"), device("K8", "breaker", 25.0, "c1", "c2")]
    grid = {"substation_equipment": [*whole["substation_equipment"], *coupler]}
    scene = build_scene(riverside.substation_request(**grid), rules, None)
    wires = [w for w in scene.wires if w.feature == number(scene, "B1")]
    assert {round(spot(scene, i)[0], 1) for w in wires for i in (w.a, w.b)} == {-73.5}
    part = parts_of(scene, "D8")[0]
    assert abs(math.cos(part.yaw - riverside.TURN)) < 0.02
    groups = joined(scene)
    assert any({"D1.a.A", "D3.a.A", "D5.b.A"} <= g for g in groups)
