"""The made-up network for the demonstration capture of the 3D view."""

from __future__ import annotations

import math
from pathlib import Path

import pytest
from typer.testing import CliRunner

from gridwright.cli import app
from gridwright.demo import MEASURED, ORIGIN, demo_document, place
from gridwright.formats.nahb import read_nahb


def test_places_are_metres_from_the_origin() -> None:
    lon, lat = place(100, 50)
    assert (lon - ORIGIN[0]) * 111_320 * math.cos(math.radians(ORIGIN[1])) == pytest.approx(100, rel=0.005)
    assert (lat - ORIGIN[1]) * 111_132 == pytest.approx(50, rel=0.005)


def test_all_parts_fit_together() -> None:
    doc = demo_document()
    (network,) = doc.networks
    nodes, items = {n.id for n in network.nodes}, {(e.type.value, e.id) for e in doc.equipment.items}
    assert all({s.from_node, s.to_node} <= nodes for s in network.sections)
    assert all((d.type.value, d.equipment_id) in items for d in network.devices if d.equipment_id)
    structures = {s.id: s.lonlat for s in doc.grid.structures}
    # the lamp is seen in 3D only because a cable goes there
    (cable,) = doc.grid.lv_segments
    assert cable.to_structure == "LAMP-1"
    assert cable.path[-1] == structures["LAMP-1"] == place(*MEASURED["LAMP-1"])
    assert cable.path[0] == next(n.lonlat for n in network.nodes if n.id == cable.transformer_id)


def test_the_command_writes_a_file_that_can_be_imported(tmp_path: Path) -> None:
    out = tmp_path / "demo.nahb"
    done = CliRunner().invoke(app, ["demo-network", "--out", str(out)])
    assert done.exit_code == 0, done.output
    assert read_nahb(out).networks[0].feeder_code == "MDW-01"
