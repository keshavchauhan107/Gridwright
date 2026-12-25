"""Batch SLD conversion: drawing folder -> unreviewed .nahb files (gridwright sketch convert)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from gridwright.domain.hierarchy import UNASSIGNED
from gridwright.formats.nahb.codec import read_nahb
from gridwright.sketch.batch import convert_drawing, feeder_code_for
from gridwright.sketch.catalogue import builtin_catalogue
from gridwright.sketch.detect import StaticDetector
from tests.fixtures.sketches import feeder_sketch


async def test_drawing_becomes_a_readable_nahb(tmp_path: Path, library: Any) -> None:
    sketch = feeder_sketch()
    drawing = tmp_path / "Feeder sketch.png"
    drawing.write_bytes(sketch.png)
    out = tmp_path / "nahb"

    done = await convert_drawing(
        drawing, StaticDetector(sketch.detections), builtin_catalogue(), library, out,
        provenance={"licence": {"licence": "CC0"}},
    )  # fmt: skip

    assert done.nahb == "Feeder sketch.nahb" and done.error is None
    assert (out / "Feeder sketch.ir.json").exists()
    doc = read_nahb(out / "Feeder sketch.nahb")
    (net,) = doc.networks
    assert net.feeder_code == feeder_code_for(drawing) == "SLD-FEEDER-SKETCH"
    assert net.devices
    (sld,) = doc.diagrams
    assert sld.feeder_code == net.feeder_code and sld.source.value == "sketch" and sld.underlay is None
    assert {e.ref for e in sld.elements} >= {d.uid for d in net.devices if not d.type.is_conductor}
    assert doc.hierarchy.feeders[0].substation_code == UNASSIGNED
    assert {s.code for s in doc.hierarchy.substations} == {UNASSIGNED}
    assert doc.provenance is not None
    assert doc.provenance["licence"] == {"licence": "CC0"}
    assert doc.provenance["drawing"]["file_name"] == "Feeder sketch.png"
    assert len(doc.provenance["open_issues"]) == done.issues
