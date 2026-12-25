from __future__ import annotations

from gridwright.importers.cyme import CymeImportResult
from gridwright.knowledge.profile import build_design_profile, feeder_metrics


def test_feeder_metrics(cyme_result: CymeImportResult) -> None:
    net = next(n for n in cyme_result.networks if n.feeder_code == "RVSD-11KV-000001")
    m = feeder_metrics(net, cyme_result.library)
    assert m["transformers"] == 1
    assert m["installed_kva"] == 25.0
    assert m["length_1p_m"] == 35.0
    assert m["length_3p_m"] == 124.0  # 120.5 trunk + 2.0 + 1.5 busbar jumpers
    assert m["open_points"] == 1
    assert m["connected_kva"] == 21.5


def test_profile(cyme_result: CymeImportResult) -> None:
    profile = build_design_profile(cyme_result.networks, cyme_result.library, source="fixture")
    assert profile["feeders"] == 2
    assert profile["typical"]["trunk_cable_3p"] == "11KV_3P_300_AL_XLPE"
    assert profile["typical"]["tap_cable_1p"] == "6.35KV_1P_1C X 95 SQ.MM"
    assert profile["typical"]["dt_1p"] == "1P_6.35/0.24KV_25KVA"
    assert profile["typical"]["feeder_breaker"] == "11KV_3P_1250A"
    patterns = {p["pattern"] for p in profile["section_patterns"]}
    assert "cable@body + fuse@from + transformer@to" in patterns
    assert profile["fuse_transformer_pairs"][0] == {
        "fuse": "11KV_3P_10A",
        "transformer": "1P_6.35/0.24KV_25KVA",
        "count": 1,
    }
    assert profile["feeder_head_devices"] == {"breaker:11KV_3P_1250A": 1}
    assert profile["envelope"]["transformers"]["max"] == 1
