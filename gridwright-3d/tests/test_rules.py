"""Sizes from the construction rules, places on the earth, and the direction of circuits."""

from __future__ import annotations

import itertools
import math

import numpy as np
import pytest

from gridwright_3d.circuits import Span, choose_sides, directed, joints
from gridwright_3d.geo import Frame, tile_bounds, tile_lat, tile_lon, tile_x, tile_y
from gridwright_3d.rules import Rules, conductor_diameter


# ---------------------------------------------------------------------- rules
def test_every_assumption_is_explained(rules: Rules) -> None:
    for name, entry in rules.assumptions.items():
        assert len(entry["text"]) > 20, name
        assert "source" not in entry or entry["source"] in rules.sources, name
    for name, source in rules.sources.items():
        assert source["url"].startswith("https://"), name
        assert source["title"], name
        assert source["publisher"], name


def test_part_of_a_pole_in_the_ground(rules: Rules) -> None:
    assert rules.depth(11.0) == pytest.approx(1.7)


@pytest.mark.parametrize(
    ("size", "millimetres"),
    [("336.4MCM", 16.8), ("4/0AWG", 13.3), ("1/0AWG", 9.4), ("4AWG", 5.9), ("185MM2", 17.5), ("35 mm2", 7.6)],
)
def test_diameter_of_a_conductor(size: str, millimetres: float) -> None:
    diameter = conductor_diameter(size)
    assert diameter is not None
    assert diameter * 1000 == pytest.approx(millimetres, abs=0.1)


@pytest.mark.parametrize("size", ["", None, "LARGE", "0"])
def test_unknown_conductor_size(size: str | None) -> None:
    assert conductor_diameter(size) is None


@pytest.mark.parametrize("kind", ["bare", "compact", "multiplex"])
def test_longer_spans_sag_more(rules: Rules, kind: str) -> None:
    sags = [rules.sag(kind, span) for span in range(1, 200)]
    assert all(b >= a for a, b in itertools.pairwise(sags))
    assert sags[34] < 1.2  # a street span of 35 m
    assert max(b - a for a, b in itertools.pairwise(sags)) < 0.12  # no jump between two tables


def test_a_transformer_gets_the_next_larger_size(rules: Rules) -> None:
    assert rules.transformer_size(3, 45) == rules.transformer_size(3, 44)
    assert rules.transformer_size(3, 45.1) >= rules.transformer_size(3, 45)
    assert rules.transformer_size(1, 10) != rules.transformer_size(3, 10)


# ---------------------------------------------------------------------- places
def test_local_frame_and_back() -> None:
    frame = Frame(-50.0, -20.0)
    lon, lat = frame.to_lonlat(np.array([120.0, -80.0]), np.array([-40.0, 310.0]))
    x, y = frame.to_local(lon, lat)
    assert np.allclose(x, [120, -80])
    assert np.allclose(y, [-40, 310])


def test_earth_centred_frame() -> None:
    # Corners of the WGS84 ellipsoid
    assert Frame(0, 0).to_ecef()[12:15] == pytest.approx([6378137.0, 0, 0])
    assert Frame(0, 90).to_ecef()[12:15] == pytest.approx([0, 0, 6356752.3142], abs=1e-3)
    m = np.array(Frame(-50.0, -20.0).to_ecef(1000.0)).reshape(4, 4).T
    assert np.allclose(m[:3, :3] @ m[:3, :3].T, np.eye(3))  # it turns, but does not stretch
    assert np.linalg.det(m[:3, :3]) == pytest.approx(1)
    up = m[:3, 2]
    assert np.allclose(m[:3, 3] - np.array(Frame(-50.0, -20.0).to_ecef(0.0))[12:15], up * 1000)


def test_map_tiles() -> None:
    assert float(tile_x(-50.0, 16)) == pytest.approx((130 / 360) * 65536)
    assert float(tile_lon(tile_x(-50.0, 16), 16)) == pytest.approx(-50.0)
    assert float(tile_lat(tile_y(-20.0, 16), 16)) == pytest.approx(-20.0)
    west, south, east, north = tile_bounds(1, 0, 1)
    assert (west, east, north) == pytest.approx((-180, 0, 0))
    assert south == pytest.approx(-85.0511, abs=1e-4)


# ---------------------------------------------------------------------- circuits
def test_edges_follow_the_current() -> None:
    edges = [("b", "c"), ("b", "a"), ("d", "c"), ("x", "y")]
    order = directed(edges, ["a"])
    assert order == [(1, True), (0, False), (2, True), (3, False)]


def _span(a: int, b: int, yaw: float, *, node_a: str = "", node_b: str = "") -> Span:
    return Span(0, 0, a, b, node_a or f"n{a}", node_b or f"n{b}", "ABC", "compact", 0.02, 35.0, yaw)


def test_spans_that_go_on_are_held_together() -> None:
    come, go, tap = _span(0, 1, 0.0), _span(1, 2, 0.1), _span(1, 3, math.pi / 2)
    found = joints([(come, 1), (go, 0), (tap, 0)], math.radians(60))
    assert [[s for s, _ in j.ends] for j in found] == [[come, go], [tap]]
    assert found[0].bend == pytest.approx(0.1)


def test_conductors_stay_on_one_side_and_leave_the_other_to_the_next_circuit() -> None:
    first = [_span(0, 1, 0.0), _span(1, 2, 0.0)]
    second = [_span(0, 1, 0.0), _span(2, 1, math.pi)]  # the second span is stored the other way round
    at = {1: joints([(first[0], 1), (first[1], 0)], 1.0) + joints([(second[0], 1), (second[1], 1)], 1.0)}
    from gridwright_3d.circuits import Circuit

    sides: dict[int, list[float]] = {}
    circuits = [Circuit("1", "1", "mv", first), Circuit("2", "2", "mv", second)]
    choose_sides(circuits, at, sides, together=False)
    assert math.cos(first[0].side - first[1].side) == pytest.approx(1)
    assert math.cos(second[0].side - second[1].side) == pytest.approx(1)
    assert math.cos(first[0].side - second[0].side) == pytest.approx(-1)
