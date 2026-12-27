"""Distances of conductors to the ground and to buildings, and what is suggested where they are too small."""

from __future__ import annotations

import copy
import itertools
import json
import os
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from gridwright_3d.api import create_app
from gridwright_3d.assemble import build_scene
from gridwright_3d.clearance import ClearanceCheck, Conductors
from gridwright_3d.config import Settings
from gridwright_3d.geo import Frame
from gridwright_3d.model import SceneRequest
from gridwright_3d.rules import Rules
from gridwright_3d.scene import Scene
from gridwright_3d.surroundings import TileSource
from gridwright_3d.wording import advice, distance, doubts, span
from tests import riverside
from tests.map_tiles import URL, MapServer, box

Finding = dict[str, Any]


def street(**lengths: float) -> SceneRequest:
    """The first feeder of the street, with other pole lengths."""
    request = riverside.request()
    for s in request["grid"]["structures"]:
        s["height_m"] = lengths.get(s["id"], s.get("height_m"))
    return riverside.scene_request(networks=request["networks"][:1], grid=request["grid"])


def changed(rules: Rules, **groups: dict[str, Any]) -> Rules:
    """The construction rules with other values."""
    other = copy.copy(rules)
    other.data = {**rules.data, **{name: rules.data[name] | values for name, values in groups.items()}}
    other.mv, other.lv, other.hv = (other.data[f"{level}_voltage"] for level in ("medium", "low", "high"))
    return other


class Look:
    """Checks a request on flat or made-up ground, with or without a map."""

    def __init__(self, rules: Rules, folder: Path) -> None:
        self.rules, self.folder, self.looks = rules, folder, itertools.count()

    def __call__(
        self, request: SceneRequest, server: MapServer | None = None, ground: Any = None, rules: Rules | None = None
    ) -> dict[tuple[str, bool], Finding]:
        """Findings by element, and whether they are about a building."""
        rules = rules or self.rules
        scene = build_scene(request, rules, ground)
        check = ClearanceCheck(Conductors.of(scene), rules, ground)
        found = check.run(
            check.surroundings(TileSource(URL, self.folder / str(next(self.looks)), server)) if server else None
        )
        assert [f["short_m"] for f in found] == sorted((f["short_m"] for f in found), reverse=True)
        return {(f["element"], f["rule"] in ("building", "through")): f for f in (_named(f, scene) for f in found)}


def _named(f: Finding, scene: Scene) -> Finding:
    f["element"] = scene.features[f["element"]].id
    f["ends"] = [scene.features[e["structure"]].id for e in f["ends"]]
    for at in (a for s in f.get("suggestions", []) for a in s["at"] if "structure" in a):
        at["structure"] = scene.features[at["structure"]].id
    return f


@pytest.fixture
def look(rules: Rules, tmp_path: Path) -> Look:
    return Look(rules, tmp_path)


def hot(rules: Rules, kind: str, span: float) -> float:
    return float(rules.hot_sag(kind, np.array(span), np.array(rules.sag(kind, span))))


def hangs(request: SceneRequest, rules: Rules, element: str) -> tuple[float, float]:
    """How high the lowest conductor of an element is at its two supports, on flat ground."""
    scene = build_scene(request, rules)
    wires = [w for w in scene.wires if scene.features[w.feature].id == element]
    lowest = min(wires, key=lambda w: w.from_[2] + w.to[2])
    return lowest.from_[2], lowest.to[2]


def along_street(finding: Finding) -> tuple[float, float]:
    """Where a finding is, in the metres of the made-up street."""
    lon, lat = finding["lonlat"]
    x, y = Frame(*riverside.ORIGIN).to_local(np.array(lon), np.array(lat))
    return float(x), float(y)


# ---------------------------------------------------------------------- sag of hot conductors
@pytest.mark.parametrize(
    ("kind", "warm", "spans", "centimetres"),
    [  # other columns of the stringing tables than the one that gives the sag
        ("bare", 40, [10, 20, 30, 45], [9, 22, 40, 77]),
        ("bare_long", 40, [50, 80, 120, 150], [23, 57, 120, 181]),
        ("compact", 40, [10, 20, 35, 45], [10, 36, 103, 168]),
        ("multiplex", 50, [5, 15, 25, 35, 45], [8, 27, 52, 84, 123]),
    ],
)
def test_sag_of_hot_conductors(rules: Rules, kind: str, warm: int, spans: list[float], centimetres: list[int]) -> None:
    warmer = changed(rules, heat={k: v | {"hot": warm} for k, v in rules.data["heat"].items()})
    cold = np.array([rules.sag(kind, s) for s in spans])
    found = warmer.hot_sag(kind.removesuffix("_long"), np.array(spans, dtype=float), cold)
    assert found * 100 == pytest.approx(centimetres, abs=1.0)


def test_heat_never_lifts_a_conductor(rules: Rules) -> None:
    spans = np.array([0.0, 0.5, 5.0, 30.0, 400.0])
    for kind in ("bare", "compact", "multiplex", "high"):
        cold = np.array([rules.high_sag(s) if kind == "high" else rules.sag(kind, s) for s in spans])
        found = rules.hot_sag(kind, spans, cold)
        assert np.isfinite(found).all()
        assert (found >= cold).all(), kind


# ---------------------------------------------------------------------- the conductors that are checked
def test_every_conductor_belongs_to_a_span(scene: Scene, tmp_path: Path) -> None:
    assert sum(s.number for s in scene.strung) == len(scene.wires)
    c = Conductors.of(scene)
    kinds = [scene.features[n].kind for n in c.feature]
    assert [("lv", "mv", "hv")[v] for v in c.voltage] == ["lv" if k == "lv_segment" else "mv" for k in kinds]
    # Three phases, but not the wire that carries a covered line; the four wires of a rack, or one bundle
    assert {(k, n) for k, n in zip(kinds, np.bincount(c.span).tolist(), strict=True)} == {
        ("section", 3), ("lv_segment", 4), ("lv_segment", 1)
    }  # fmt: skip
    assert set(c.kv[c.voltage == 1].tolist()) == {13.8, 0.0}  # nothing is said about the voltage of the second feeder
    c.save(tmp_path / "c.npz")
    again = Conductors.load(tmp_path / "c.npz")
    assert all((getattr(again, k) == getattr(c, k)).all() for k in ("ends", "span", "start", "sag", "foot", "room"))


def test_conductors_of_a_substation_are_not_checked(rules: Rules) -> None:
    scene = build_scene(riverside.substation_request(), rules)
    c = Conductors.of(scene)
    assert {scene.features[n].kind for n in c.feature} == {"section", "hv_segment"}
    assert len(scene.wires) > len(c.span) + 20  # there are others


# ---------------------------------------------------------------------- over the ground
def test_a_conductor_that_hangs_too_low(look: Look, rules: Rules) -> None:
    """The finding names the span, the distance and the rule; the distance follows from the poles and the sag."""
    assert ("V1", False) not in look(street())
    low = street(P7=5.5)
    found = look(low)["V1", False]
    first, last = hangs(low, rules, "V1")  # below the transformer of P5, and just below the top of P7
    assert last == pytest.approx(5.5 - rules.depth(5.5) - 0.2)
    share = np.linspace(0, 1, 1001)
    line = first + (last - first) * share - 4 * hot(rules, "multiplex", 35.0) * share * (1 - share)
    assert found["distance_m"] == pytest.approx(line.min(), abs=0.02)
    assert (found["rule"], found["voltage"], found["required_m"]) == ("open", "lv", 4.5)
    assert found["short_m"] == pytest.approx(4.5 - line.min(), abs=0.02)
    assert found["ends"] == ["P5", "P7"]
    assert found["span_m"] == pytest.approx(35.0, abs=0.1)
    assert found["direction_deg"] == pytest.approx(90.0, abs=0.1)  # eastwards
    assert found["ground_rise_m"] == 0
    x, y = along_street(found)
    assert (x - 105, y) == pytest.approx((found["from_start_m"], 35.0), abs=0.6)
    assert x - 105 == pytest.approx(35 * share[line.argmin()], abs=2.5)


def test_a_line_of_assumed_poles_keeps_the_distances(look: Look) -> None:
    """What the construction rules make up themselves passes the check, on even ground and over streets."""
    request = riverside.draft("overhead_line")
    for street in ([(0.0, 0.0), (500.0, 0.0)], [(125.0, -20.0), (125.0, 20.0)]):  # along the line, and across it
        assert not look(request, MapServer([], [(street, {"class": "primary"})]))


def test_what_is_below_decides_how_high_a_conductor_must_be(look: Look) -> None:
    ways = {"minor": ("street", 5.5), "trunk": ("highway", 7.0), "path": ("footpath", 4.5), "track": ("track", 6.0)}
    for kind, (rule, least) in ways.items():
        server = MapServer([], [([(122.0, 0.0), (122.0, 80.0)], {"class": kind})])  # across the cable from P5 to P7
        found = look(street(P7=5.5), server)["V1", False]
        if kind == "path":  # the lowest place is beside it
            rule, least = "open", 4.5
        assert (found["rule"], found["required_m"]) == (rule, least)
    both = MapServer([], [([(122.0, 0.0), (122.0, 80.0)], {"class": kind}) for kind in ("minor", "trunk", "path")])
    assert look(street(P7=5.5), both)["V1", False]["rule"] == "highway"
    machines = MapServer([], [([(122.0, 0.0), (122.0, 80.0)], {"class": kind}) for kind in ("track", "minor")])
    assert look(street(P7=5.5), machines)["V1", False]["rule"] == "track"
    for kind, away, rule in (("minor", 6.0, "open"), ("motorway", 6.0, "highway"), ("minor", 3.0, "street"),
                             ("path", 3.0, "open")):  # fmt: skip
        beside = MapServer([], [([(100.0, 35.0 + away), (150.0, 35.0 + away)], {"class": kind})])  # to its middle
        assert look(street(P7=5.5), beside)["V1", False]["rule"] == rule, (kind, away)
    medium = look(street(P4=9.0, P5=9.0), MapServer([], [([(90.0, 17.0), (120.0, 17.0)], {"class": "rail"})]))
    assert (medium["S6", False]["rule"], medium["S6", False]["required_m"]) == ("railway", 9.0)


class Bump:
    """Flat ground with a mound under the middle of the cable from P5 to P7."""

    def __init__(self, height: float) -> None:
        self.height = height

    def at(self, lon: Any, lat: Any) -> Any:
        x, y = Frame(*riverside.ORIGIN).to_local(np.asarray(lon), np.asarray(lat))
        return 1000.0 + self.height * np.clip(1 - np.hypot(x - 122.5, y - 35.0) / 10, 0, 1)


def test_a_finding_says_what_comes_from_the_ground(look: Look, rules: Rules) -> None:
    assert ("V1", False) not in look(street(), ground=Bump(1.0))
    found = look(street(), ground=Bump(3.0))["V1", False]
    assert found["ground_rise_m"] == pytest.approx(3.0, abs=0.3)
    middle = sum(hangs(street(), rules, "V1")) / 2 - hot(rules, "multiplex", 35.0)
    assert found["distance_m"] == pytest.approx(middle - 3.0, abs=0.1)
    assert found["distance_m"] + found["ground_rise_m"] > found["required_m"]  # even ground would be fine


# ---------------------------------------------------------------------- suggestions, tried out
def suggested(finding: Finding) -> dict[str, list[dict[str, Any]]]:
    return {s["kind"]: s["at"] for s in finding["suggestions"]}


@pytest.mark.parametrize(
    ("lengths", "element"),
    [({"P7": 6.0}, "V1"), ({"P7": 5.5}, "V1"), ({"P5": 8.0, "P7": 6.5}, "V1"), ({"P4": 8.5}, "S6"), ({"P2": 8.0}, "S2"),
     ({"P2": 7.5, "P3": 7.5}, "S4"), ({"P1": 6.0, "P2": 8.5}, "S2")],
)  # fmt: skip
def test_longer_poles_are_enough_and_not_longer_than_needed(
    look: Look, rules: Rules, lengths: dict[str, float], element: str
) -> None:
    new = {
        at["structure"]: at["new_length_m"] for at in suggested(look(street(**lengths))[element, False])["longer_poles"]
    }
    made = rules.data["clearances"]["pole_lengths"]
    assert new
    assert set(new.values()) <= set(made)
    rules = changed(rules, low_voltage={"height": 20.0})  # low voltage hangs as high as the pole allows
    assert (element, False) not in look(street(**lengths | new), rules=rules)
    for pole, length in new.items():
        shorter = [n for n in made if lengths.get(pole, 0) < n < length]
        if shorter:
            less = street(**lengths | new | {pole: float(shorter[-1])})
            assert (element, False) in look(less, rules=rules), (pole, length)


def test_the_longest_poles_only_if_nothing_else_helps(look: Look) -> None:
    """Over a railway one pole of 16 m would do, but so do two usual ones."""
    server = MapServer([], [([(87.0, -40.0), (87.0, 40.0)], {"class": "rail"})])
    ways = suggested(look(street(P3=9.0, P4=9.0), server)["S5", False])
    assert {at["structure"]: at["new_length_m"] for at in ways["longer_poles"]} == {"P3": 12.0, "P4": 14.0}


def test_hanging_it_higher_comes_before_a_longer_pole(look: Look, rules: Rules) -> None:
    """Under a trunk road 7 m are needed, and the poles have room above the cable."""
    server = MapServer([], [([(122.0, 0.0), (122.0, 80.0)], {"class": "trunk"})])
    high = street(P5=14.0, P7=14.0)
    ways = suggested(look(high, server)["V1", False])
    assert set(ways) == {"attach_higher"}
    assert [at["structure"] for at in ways["attach_higher"]] == ["P5", "P7"]
    raised = max(at["raise_m"] for at in ways["attach_higher"])
    assert 0.8 < raised < 1.1
    height = rules.data["low_voltage"]["height"]
    assert ("V1", False) not in look(high, server, rules=changed(rules, low_voltage={"height": height + raised}))
    assert ("V1", False) in look(high, server, rules=changed(rules, low_voltage={"height": height + raised - 0.2}))


def test_one_more_pole(look: Look) -> None:
    """The cable crosses a long gap: with a pole in the middle it hangs high enough."""

    def crossing(*between: list[float]) -> SceneRequest:
        request = riverside.request()
        grid = request["grid"]
        next(s for s in grid["structures"] if s["id"] == "P7")["lonlat"] = riverside.place(185, 35)
        path = [riverside.place(105, 35), *between, riverside.place(185, 35)]
        next(s for s in grid["lv_segments"] if s["id"] == "V1")["path"] = path
        return riverside.scene_request(networks=request["networks"][:1], grid=grid)

    found = look(crossing())["V1", False]
    ways = suggested(found)
    assert ways["pole_between"][0]["lonlat"] == pytest.approx(riverside.place(145, 35), abs=1e-6)
    assert "longer_poles" in ways
    assert ("V1", False) not in look(crossing(ways["pole_between"][0]["lonlat"]))


def test_no_suggestion_that_would_not_help(look: Look) -> None:
    """Under a railway a second pole does not help, and no pole is long enough."""
    server = MapServer([], [([(122.0, 0.0), (122.0, 80.0)], {"class": "transit"})])
    assert look(street(), server)["V1", False]["suggestions"] == []


@pytest.mark.parametrize("heights", [{"T3": 13.0, "T4": 13.0}, {"T3": 11.0}, {"T4": 8.0}])
def test_a_line_on_towers_is_to_be_higher(look: Look, rules: Rules, heights: dict[str, float]) -> None:
    """At both of them in the middle of the span, and near one of them only there."""
    rules = changed(rules, high_voltage={"lowest": 12.0})  # so that the line goes up as much as a short tower does

    def line(raised: dict[str, float]) -> dict[tuple[str, bool], Finding]:
        request = riverside.high_voltage_request()
        for s in request.grid.structures:
            if s.id in heights:
                s.height_m = heights[s.id] + raised.get(s.id, 0.0) / (0.9 if s.kind == "pole" else 1.0)
        return look(request, rules=rules)

    found = line({})["H1-3", False]
    assert (found["voltage"], found["nominal_kv"], found["required_m"]) == ("hv", 138, 6.8)
    (places,) = suggested(found).values()
    raised = {place["structure"]: place["raise_m"] for place in places}
    assert set(raised) == set(heights)
    assert ("H1-3", False) not in line(raised)
    assert ("H1-3", False) in line({tower: more - 0.2 for tower, more in raised.items()})


# ---------------------------------------------------------------------- near buildings
def test_a_wall_beside_a_line(look: Look, rules: Rules) -> None:
    """The outer conductors of the bare line from P3 to P4 are 0.9 m beside the poles."""
    across = look(street(), MapServer([([box(75, -9, 95, -1.5)], {"render_height": 8})], []))["S5", True]
    assert across["distance_m"] == pytest.approx(0.6, abs=0.3)
    wall = [([box(75, 1.5, 95, 9)], {"render_height": 8})]
    assert ("S5", True) not in look(street(), MapServer([([box(75, 2.2, 95, 9)], {"render_height": 8})], []))
    found = look(street(), MapServer(wall, []))["S5", True]
    assert (found["required_m"], found["required_above_m"], found["voltage"]) == (1.0, 3.0, "mv")
    assert found["distance_m"] == pytest.approx(0.6, abs=0.3)
    assert found["short_m"] == pytest.approx(1.0 - found["distance_m"], abs=0.011)
    (first, last), share = hangs(street(), rules, "S5"), found["from_start_m"] / found["span_m"]
    height = first + (last - first) * share - 4 * hot(rules, "bare", 35.0) * share * (1 - share)
    assert found["above_m"] == pytest.approx(height - 8, abs=0.03)
    assert found["building_height_m"] == 8
    assert "suggestions" not in found
    # A low building under the same line is no matter, and one that is higher is beside it
    assert ("S5", True) not in look(street(), MapServer([(wall[0][0], {"render_height": 4})], []))
    higher = look(street(), MapServer([(wall[0][0], {"render_height": 20})], []))["S5", True]
    assert higher["above_m"] < -8
    assert higher["short_m"] == found["short_m"]


def test_a_line_over_a_roof(look: Look) -> None:
    server = MapServer([([box(75, -6, 95, 6)], {"render_height": 7})], [])
    found = look(street(), server)["S5", True]
    assert (found["rule"], found["distance_m"]) == ("building", 0)
    assert found["above_m"] == pytest.approx(found["required_above_m"] - found["short_m"], abs=0.011)
    x, y = along_street(found)
    assert 75 < x < 95
    assert abs(y) < 1.5


def test_a_line_through_a_building(look: Look) -> None:
    """The roof is higher than the line that crosses it: one of the two is somewhere else."""
    found = look(street(), MapServer([([box(75, -6, 95, 6)], {"render_height": 15})], []))["S5", True]
    assert (found["rule"], found["distance_m"]) == ("through", 0)
    assert found["above_m"] < -5


def test_no_building_in_the_right_of_way(look: Look) -> None:
    """The middle of the line H1 is 60 m north of the street; 8 m on both sides of it are kept free."""
    for north, away in ((66.0, 6.0), (68.5, None)):
        server = MapServer([([box(100, north, 120, north + 20)], {"render_height": 4})], [])
        found = look(riverside.high_voltage_request(), server).get(("H1-2", True))
        if away is None:
            assert found is None
        else:
            assert found is not None
            assert (found["rule"], found["required_m"]) == ("building", 8.0)
            assert found["distance_m"] == pytest.approx(away, abs=0.5)
            assert "above_m" not in found


def test_roofs_stand_on_the_ground(look: Look) -> None:
    """Everything on a hillside is as far apart as on flat ground."""

    class Slope:
        def at(self, lon: Any, lat: Any) -> Any:
            x, _ = Frame(*riverside.ORIGIN).to_local(np.asarray(lon), np.asarray(lat))
            return 500.0 + 0.1 * x

    server = MapServer([([box(75, 1.5, 95, 9)], {"render_height": 8})], [])
    flat, hill = look(street(), server)["S5", True], look(street(), server, ground=Slope())["S5", True]
    assert hill["distance_m"] == flat["distance_m"]
    assert hill["above_m"] == pytest.approx(flat["above_m"], abs=1.1)  # the roof is level, the line is not

    class Bank:  # the houses stand higher than the street
        def at(self, lon: Any, lat: Any) -> Any:
            _, y = Frame(*riverside.ORIGIN).to_local(np.asarray(lon), np.asarray(lat))
            return 500.0 + 0.4 * np.maximum(y, 0.0)

    up = look(street(), server, ground=Bank())["S5", True]
    assert up["above_m"] == pytest.approx(flat["above_m"] - 0.4 * 5.25, abs=0.05)  # the middle of the house


# ---------------------------------------------------------------------- in words
def pole(name: str, known: bool = True) -> dict[str, Any]:
    return {
        "kind": "structure" if name else "support",
        "id": name or "-47.1,-15.2",
        "feeder": "",
        "height_known": known,
    }


def test_a_finding_says_what_it_rests_on() -> None:
    sure = {
        "rule": "open",
        "distance_m": 3.0,
        "required_m": 4.5,
        "ground_rise_m": 1.4,
        "ends": [pole("P1"), pole("P2")],
    }
    assert doubts(sure, 5.0) == []
    (text,) = doubts(sure | {"ground_rise_m": 1.52}, 5.0)
    assert "even ground" in text
    assert "1.5 m" in text
    assert doubts(sure | {"ends": [pole("P1"), pole("", known=False)]}, 5.0) == [
        "The height of the assumed pole is not in the data"
    ]
    assert "both poles" in doubts(sure | {"ends": [pole("P1", known=False), pole("P2", known=False)]}, 5.0)[0]
    roof = {"rule": "building", "distance_m": 0.0, "required_m": 1.0, "above_m": 2.0, "ends": sure["ends"]}
    assert doubts(roof | {"building_height_m": 4.0}, 5.0) == []
    assert "5 m is also" in doubts(roof | {"building_height_m": 5.0}, 5.0)[0]
    beside_a_tower_line = {"building_height_m": 5.0, "distance_m": 6.0, "ends": [pole("T1", known=False), pole("T2")]}
    assert doubts(beside_a_tower_line, 5.0) == []


def test_a_span_in_words() -> None:
    finding = {"nominal_kv": 13.8, "voltage": "mv", "span_m": 35.0, "ends": [pole("P1"), pole("")]}
    assert span(finding) == "13.8 kV, 35 m between P1 and the assumed pole"
    ends = [pole(""), pole("")]
    assert span(finding | {"nominal_kv": None, "ends": ends}) == "Medium voltage, 35 m between two assumed poles"


@pytest.mark.parametrize(
    ("values", "text"),
    [
        ({"distance_m": 3.49, "required_m": 6.0}, "3.49 m above the ground, 6 m needed"),
        ({"distance_m": -0.5, "required_m": 6.8}, "0.5 m below the ground, 6.8 m needed"),
        ({"distance_m": 6.2, "required_m": 8.0, "building_height_m": 5.0},
         "A building 6.2 m from the middle of the line, 8 m needed"),
        ({"distance_m": 0.0, "above_m": 1.4}, "1.4 m above a roof, 2.5 m needed"),
        ({"distance_m": 0.0, "above_m": -3.2}, "3.2 m below a roof"),
        ({"distance_m": 0.4, "above_m": -3.2}, "0.4 m beside a building, 1 m needed"),
        ({"distance_m": 0.4, "above_m": 2.1}, "0.4 m beside and 2.1 m above a building, 1 m or 2.5 m needed"),
    ],
)  # fmt: skip
def test_distances_in_words(values: dict[str, float], text: str) -> None:
    roof = {"required_m": 1.0, "required_above_m": 2.5, "building_height_m": 6.0} if "above_m" in values else {}
    assert distance(roof | values) == text


@pytest.mark.parametrize(
    ("kind", "at", "voltage", "text"),
    [
        ("attach_higher", [{"raise_m": 0.4}, {"raise_m": 0.4}], "lv", "Hang it 0.4 m higher at both ends"),
        ("attach_higher", [{"raise_m": 0.4}, {"raise_m": 0.2}], "lv",
         "Hang it 0.4 m higher at P1 and 0.2 m higher at P2"),
        ("raise", [{"raise_m": 1.3}], "hv", "Raise the line by 1.3 m at P1"),
        ("longer_poles", [{"length_m": 10.0, "new_length_m": 12.0}], "mv", "Longer poles: 12 m instead of 10 m at P1"),
        ("longer_poles", [{"length_m": 9.5, "new_length_m": 12.0}, {"length_m": 10.0, "new_length_m": 12.0}], "lv",
         "Longer poles: 12 m instead of 9.5 m at P1 and 12 m instead of 10 m at P2, "
         "with the line as high as they allow"),
        ("pole_between", [{}], "mv", "One more pole in the middle of the span"),
    ],
)  # fmt: skip
def test_advice_in_words(kind: str, at: list[dict[str, Any]], voltage: str, text: str) -> None:
    places = [{"structure": pole(name)} | place for name, place in zip(("P1", "P2"), at, strict=False)]
    assert advice({"kind": kind, "at": places}, voltage) == text


# ---------------------------------------------------------------------- the report
@pytest.fixture
def online(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, MapServer]:
    server = MapServer(
        [([box(75, 1.5, 95, 9)], {"render_height": 8})], [([(122.0, 0.0), (122.0, 80.0)], {"class": "trunk"})]
    )
    monkeypatch.setattr("gridwright_3d.surroundings._download", server)
    return TestClient(create_app(settings.model_copy(update={"surroundings_url": URL}), inline=True)), server


def ordered(client: TestClient) -> str:
    answer = client.post("/v1/scenes?wait=60", json=riverside.request()).json()
    assert answer["status"] == "done"
    return str(answer["id"])


def test_a_report(online: tuple[TestClient, MapServer]) -> None:
    client, server = online
    scene = ordered(client)
    report = client.get(f"/v1/scenes/{scene}/clearances").json()
    assert report["checked"] == {"lv": 2, "mv": 10, "hv": 0}
    assert report["surroundings"] == {"used": True, "missing": 0}
    assert report["total"] == len(report["findings"]) == sum(r["findings"] for r in report["rules"])
    assert {r["rule"] for r in report["rules"]} >= {"highway", "building", "open"}
    for rule in report["rules"]:
        assert len(rule["text"]) > 10
        its = [f for f in report["findings"] if f["rule"] == rule["rule"]]
        assert rule["worst_m"] == max(f["short_m"] for f in its)
        assert rule["doubtful"] == sum(bool(f["doubts"]) for f in its)
    assert "spans" not in report
    cable = next(f for f in report["findings"] if f["element"]["id"] == "V1" and f["rule"] == "highway")
    assert cable["element"] == {"kind": "lv_segment", "id": "V1", "feeder": "RVS-01"}
    assert cable["ends"] == [
        {"kind": "structure", "id": "P5", "feeder": "", "height_known": False},
        {"kind": "structure", "id": "P7", "feeder": "", "height_known": True},
    ]
    assert cable["suggestions"][0]["at"][0]["structure"]["id"] in ("P5", "P7")
    assert cable["suggestions"][0]["text"].startswith("Longer poles: ")
    assert cable["doubts"] == ["The height of P5 is not in the data"]
    assert cable["text"] == f"{cable['distance_m']:g} m above the ground, 7 m needed"
    assert cable["span"] == "Low voltage, 35 m between P5 and P7"
    order = [(f["rule"] == "through", bool(f["doubts"]), -f["short_m"]) for f in report["findings"]]
    assert order == sorted(order)
    assert report["sources"]["lv"]["url"].startswith("https://")
    assert any("50 °C" in note for note in report["notes"])
    assert any("OpenStreetMap" in note for note in report["notes"])
    # The same answer again, and parts of it, without a new check
    asked = len(server.asked)
    part = client.get(f"/v1/scenes/{scene}/clearances?rule=building&limit=1").json()
    assert part["total"] == next(r["findings"] for r in report["rules"] if r["rule"] == "building")
    assert part["findings"] == [f for f in report["findings"] if f["rule"] == "building"][:1]
    assert client.get(f"/v1/scenes/{scene}/clearances?offset=2").json()["findings"] == report["findings"][2:]
    assert len(server.asked) == asked


def test_a_report_on_one_feeder(online: tuple[TestClient, MapServer]) -> None:
    client, _ = online
    address = f"/v1/scenes/{ordered(client)}/clearances"
    whole = client.get(address).json()
    parts = [client.get(f"{address}?feeder={code}").json() for code in ("RVS-01", "RVS-02", "RVS-09")]
    for code, part in zip(("RVS-01", "RVS-02"), parts, strict=False):
        assert part["findings"] == [f for f in whole["findings"] if f["element"]["feeder"] == code]
        assert part["total"] == sum(r["findings"] for r in part["rules"])
    assert [sum(p["checked"][v] for p in parts) for v in ("lv", "mv", "hv")] == [2, 10, 0]
    assert 0 < sum(parts[0]["checked"].values()) < 12
    assert (parts[2]["checked"], parts[2]["rules"], parts[2]["total"]) == ({"lv": 0, "mv": 0, "hv": 0}, [], 0)


@pytest.mark.parametrize("internet", ["true", "false"])
def test_one_feeder_is_checked_alone(
    online: tuple[TestClient, MapServer], monkeypatch: pytest.MonkeyPatch, internet: str
) -> None:
    """Without the others that takes less time and gives the same, unless there is a report on all of them already."""
    client, _ = online
    address = f"/v1/scenes/{ordered(client)}/clearances?online={internet}"
    checked = []
    run = ClearanceCheck.run
    monkeypatch.setattr(ClearanceCheck, "run", lambda self, near: checked.append(len(self.length)) or run(self, near))
    codes = ("RVS-01", "RVS-02", "RVS-09")
    alone = [client.get(f"{address}&feeder={code}").json() for code in codes]
    assert (len(checked), sum(checked)) == (2, 12)  # there is nothing to check in a feeder without overhead lines
    whole = client.get(address).json()
    assert checked[2:] == [12]
    for code, part in zip(codes, alone, strict=True):
        assert part["findings"] == [f for f in whole["findings"] if f["element"]["feeder"] == code]
        again = client.get(f"{address}&feeder={code}").json()
        assert again["findings"] == part["findings"]
        assert (again["checked"], again["rules"], again["total"]) == (part["checked"], part["rules"], part["total"])
    assert len(checked) == 3


def test_a_feeder_of_a_checked_scene_is_not_checked_again(
    online: tuple[TestClient, MapServer], settings: Settings
) -> None:
    client, _ = online
    address = f"/v1/scenes/{ordered(client)}/clearances"
    whole = client.get(address).json()
    assert 0 < client.get(f"{address}?feeder=RVS-01").json()["total"] < whole["total"]
    assert [p.name for p in settings.scenes_dir.rglob("clearances*.json")] == ["clearances.json"]


def test_a_report_without_the_internet(online: tuple[TestClient, MapServer]) -> None:
    client, server = online
    scene = ordered(client)
    report = client.get(f"/v1/scenes/{scene}/clearances?online=false").json()
    assert server.asked == []
    assert report["surroundings"] == {"used": False, "missing": 0}
    assert {r["rule"] for r in report["rules"]} == {"open"}
    assert any("Without map data" in note for note in report["notes"])


def test_an_incomplete_report_is_made_again_later(
    online: tuple[TestClient, MapServer], settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, server = online
    scene = ordered(client)
    server.down = True
    address = f"/v1/scenes/{scene}/clearances"
    report = client.get(address).json()
    assert report["surroundings"]["used"] is False
    assert report["surroundings"]["missing"] > 0
    server.down = False
    assert client.get(address).json() == report  # not at once
    (path,) = settings.scenes_dir.rglob("clearances.json")
    os.utime(path, (time.time() - 3600,) * 2)
    monkeypatch.setattr("gridwright_3d.surroundings._PAUSE", 0)
    monkeypatch.setattr(time, "time", lambda now=time.time: now() + 100)
    assert client.get(address).json()["surroundings"] == {"used": True, "missing": 0}


def test_other_rules_give_another_report(online: tuple[TestClient, MapServer], settings: Settings) -> None:
    client, _ = online
    scene = ordered(client)
    before = client.get(f"/v1/scenes/{scene}/clearances?online=false").json()
    (path,) = settings.scenes_dir.rglob("clearances-offline.json")
    path.write_text(json.dumps(before | {"made_with": "older", "total": 0, "findings": []}), encoding="utf-8")
    os.utime(path, (time.time() + 5,) * 2)
    assert client.get(f"/v1/scenes/{scene}/clearances?online=false").json()["total"] == before["total"] > 0


def test_a_scene_of_an_older_version(online: tuple[TestClient, MapServer], settings: Settings) -> None:
    client, _ = online
    scene = ordered(client)
    (path,) = settings.scenes_dir.rglob("conductors.npz")
    path.unlink()
    answer = client.get(f"/v1/scenes/{scene}/clearances")
    assert answer.status_code == 404
    assert "open it again" in answer.json()["message"]
    assert client.get(f"/v1/scenes/{'0' * 20}/clearances").status_code == 404
