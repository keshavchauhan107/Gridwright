from __future__ import annotations

import pytest

from gridwright.geo.crs import CYME_INDIA_LCC_PROJ, CoordinateTransformer, crs_from_cyme_parameter
from gridwright.importers.cyme.naming import (
    canonical_substation_name,
    is_admin_placeholder,
    parse_network_id,
    parse_voltage_kv,
    to_code,
)
from tests.fixtures.cyme_tables import LCC_WKT


class TestCrs:
    def test_cyme_point_lands_where_expected(self) -> None:
        lon, lat = CoordinateTransformer().to_lonlat(-505310.0, 3191090.0)
        assert lon == pytest.approx(77.283, abs=1e-3)
        assert lat == pytest.approx(28.704, abs=1e-3)

    def test_round_trip_is_millimetre_accurate(self) -> None:
        t = CoordinateTransformer()
        x, y = t.to_source(*t.to_lonlat(-510083.52, 3200167.443))
        assert x == pytest.approx(-510083.52, abs=0.02)
        assert y == pytest.approx(3200167.443, abs=0.02)

    def test_wkt_from_cyme_parameter_matches_default(self) -> None:
        wkt = crs_from_cyme_parameter(LCC_WKT)
        assert wkt.startswith("PROJCS[")
        a = CoordinateTransformer(wkt).to_lonlat(-505310.0, 3191090.0)
        b = CoordinateTransformer(CYME_INDIA_LCC_PROJ).to_lonlat(-505310.0, 3191090.0)
        assert a == pytest.approx(b, abs=1e-6)

    @pytest.mark.parametrize("value", [None, "", "garbage", "PROJCS[unterminated"])
    def test_bad_parameter_falls_back(self, value: str | None) -> None:
        assert crs_from_cyme_parameter(value) == CYME_INDIA_LCC_PROJ

    def test_many(self) -> None:
        t = CoordinateTransformer()
        assert t.many_to_lonlat([]) == []
        pts = t.many_to_lonlat([(-505310.0, 3191090.0), (-505300.0, 3191100.0)])
        assert pts[0] == t.to_lonlat(-505310.0, 3191090.0)


class TestNaming:
    @pytest.mark.parametrize(
        ("network_id", "code", "name", "station"),
        [
            ("RVSD-11KV-013272 - RIVERSIDE-6", "RVSD-11KV-013272", "RIVERSIDE-6", "RVSD"),
            ("ASHB-11KV-014619_E-BLOCK ASHBOURNE V", "ASHB-11KV-014619", "E-BLOCK ASHBOURNE V", "ASHB"),
            ("2LK1-11KV-081929_WESTBROOK", "2LK1-11KV-081929", "WESTBROOK", "2LK1"),
            ("hltp-11kv-012098_PARK S/STN-5  HLT", "HLTP-11KV-012098", "PARK S/STN-5 HLT", "HLTP"),
            ("BRKV-11KV-009652", "BRKV-11KV-009652", "009652", "BRKV"),
        ],
    )
    def test_parse_network_id(self, network_id: str, code: str, name: str, station: str) -> None:
        parsed = parse_network_id(network_id)
        assert parsed is not None
        assert parsed.feeder_code == code
        assert parsed.name == name
        assert parsed.substation_code == station

    def test_parse_network_id_rejects_free_text(self) -> None:
        assert parse_network_id("MY FEEDER") is None

    def test_helpers(self) -> None:
        assert to_code("Hilltop") == "HILLTOP"
        assert to_code("  ") == "UNNAMED"
        assert canonical_substation_name("RIVERSIDE GRID SSTN") == "RIVERSIDE GRID"
        assert canonical_substation_name("ashbourne  grid s/stn") == "ASHBOURNE GRID"
        assert parse_voltage_kv("6.35KV_1P_1C X 95") == 6.35
        assert parse_voltage_kv("DEFAULT") is None
        assert is_admin_placeholder("AAA132ADMINISTRATOR")
        assert is_admin_placeholder("SHUNT~B1885BA7")
        assert not is_admin_placeholder("DT-2762")
