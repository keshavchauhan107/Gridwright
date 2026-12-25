from __future__ import annotations

from gridwright.importers.cyme import CymeImportResult
from gridwright.services.geojson import View, feeder_to_geojson


def test_feeder_geojson(cyme_result: CymeImportResult) -> None:
    net = next(n for n in cyme_result.networks if n.feeder_code == "RVSD-11KV-000001")
    fc = feeder_to_geojson(net)
    assert fc["type"] == "FeatureCollection"
    sections = {f["properties"]["id"]: f for f in fc["features"] if f["properties"]["layer"] == "section"}
    assert set(sections) == {"S1", "S2", "S3", "S4", "S5"}
    s1 = sections["S1"]
    assert len(s1["geometry"]["coordinates"]) == 4  # from + 2 vertices + to
    assert s1["properties"]["kind"] == "breaker"
    assert s1["properties"]["equipment_id"] == "11KV_3P_300_AL_XLPE"
    assert sections["S5"]["properties"]["open"] is True
    assert sections["S3"]["properties"]["kind"] == "transformer"

    devices = {f["id"]: f for f in fc["features"] if f["properties"]["layer"] == "device"}
    dt = devices["transformer:DT-3"]
    assert dt["geometry"]["coordinates"] == sections["S3"]["geometry"]["coordinates"][-1]  # at the to-end
    assert devices["fuse:FU-3"]["geometry"]["coordinates"] == sections["S3"]["geometry"]["coordinates"][0]
    assert any(f["properties"]["layer"] == "source" for f in fc["features"])
    assert fc["properties"]["transformers"] == 1


def test_schematic_view_lays_out_imported_feeder(cyme_result: CymeImportResult) -> None:
    """Imported feeders have only map coordinates; the schematic view lays out their SLD on the fly."""
    net = next(n for n in cyme_result.networks if n.feeder_code == "RVSD-11KV-000001")
    fc = feeder_to_geojson(net, View.SCHEMATIC)
    sections = [f for f in fc["features"] if f["properties"]["layer"] == "section"]
    assert len(sections) == len(net.sections)
    assert fc["bbox"] is not None
