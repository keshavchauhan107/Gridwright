"""Import the real CYME databases from ``training data/``. Skipped where the Access ODBC driver or files are missing."""

from __future__ import annotations

import io

import pytest

from gridwright.domain.enums import DeviceType
from gridwright.formats.nahb import NahbDocument, nahb_bytes, read_nahb
from gridwright.importers.cyme import CymeImportResult, import_cyme
from gridwright.knowledge.profile import build_design_profile
from tests.conftest import TRAINING_DATA_DIR

EQP = TRAINING_DATA_DIR / "EQP.mdb"
NET = TRAINING_DATA_DIR / "NET.mdb"


def _driver_available() -> bool:
    try:
        import pyodbc
    except ImportError:
        return False
    return "Microsoft Access Driver (*.mdb, *.accdb)" in pyodbc.drivers()


pytestmark = [
    pytest.mark.mdb,
    pytest.mark.skipif(
        not (EQP.is_file() and NET.is_file() and _driver_available()),
        reason="needs EQP.mdb and NET.mdb in 'training data/' and the Access ODBC driver",
    ),
]


@pytest.fixture(scope="module")
def real() -> CymeImportResult:
    return import_cyme(EQP, NET)


def test_counts_match_source(real: CymeImportResult) -> None:
    counts = real.network_report.counts
    assert counts["feeders"] == 63
    assert counts["sections"] == 35_106
    assert counts["devices"] == 49_454
    assert counts["devices.transformer"] == 6_794
    assert counts["devices.fuse"] == 6_555
    assert counts["customer_loads"] == 6_813
    assert len(real.hierarchy.sub_regions) == 3


def test_no_integrity_errors(real: CymeImportResult) -> None:
    assert real.hierarchy.integrity_errors() == []
    assert real.network_report.issue("REFERENCE_ERROR") is None
    assert real.network_report.issue("EQUIPMENT_NOT_IN_LIBRARY") is None
    assert all(not n.reference_errors() for n in real.networks)


def test_geometry_in_service_territory(real: CymeImportResult) -> None:
    points = [n.lonlat for net in real.networks for n in net.nodes if n.lonlat]
    assert len(points) > 35_000
    assert all(77.15 < lon < 77.40 and 28.60 < lat < 28.85 for lon, lat in points)


def test_known_data_quality_issues_are_reported(real: CymeImportResult) -> None:
    report = real.network_report
    assert report.issue("SUBSTATION_ALIAS_MERGED") is not None
    assert report.issue("PLACEHOLDER_EQUIPMENT") is not None
    assert report.issue("SHARED_NODE").count == 120  # type: ignore[union-attr]


def test_open_points(real: CymeImportResult) -> None:
    open_switches = sum(
        1 for n in real.networks for d in n.devices if d.type is DeviceType.SWITCH and d.is_open
    )
    assert open_switches == 76


def test_nahb_round_trip(real: CymeImportResult) -> None:
    doc = NahbDocument(hierarchy=real.hierarchy, networks=real.networks, equipment=real.library)
    data = nahb_bytes(doc)
    assert len(data) < 10_000_000
    back = read_nahb(io.BytesIO(data))
    assert back.hierarchy == real.hierarchy
    original = {n.feeder_code: n for n in real.networks}
    for net in back.networks:
        assert net == original[net.feeder_code]


def test_profile_learns_practice(real: CymeImportResult) -> None:
    profile = build_design_profile(real.networks, real.library)
    typical = profile["typical"]
    assert typical["trunk_cable_3p"] == "11KV_3P_300_AL_XLPE"
    assert typical["tap_cable_1p"] == "6.35KV_1P_1C X 95 SQ.MM"
    assert typical["dt_1p"] == "1P_6.35/0.24KV_25KVA"
    assert typical["dt_fuse"] == "11KV_3P_10A"
