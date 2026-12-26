"""Reading GIS files: shapes, coordinate systems, filters."""

from __future__ import annotations

import struct
from pathlib import Path

import numpy as np
import pyogrio.raw
import pytest
from gridwright.core.errors import FileFormatError

from gridwright_etl.gis import VectorSource, number, parse_wkb


def line(*points: tuple[float, ...]) -> bytes:
    kind = 2 if len(points[0]) == 2 else 1002
    return struct.pack("<BII", 1, kind, len(points)) + b"".join(
        struct.pack(f"<{len(p)}d", *p) for p in points
    )


def write(path: Path, layer: str, crs: str, shapes: list[bytes], names: list[str]) -> None:
    pyogrio.raw.write(
        path,
        geometry=np.array(shapes, dtype=object),
        field_data=[np.array(names, dtype=object)],
        fields=np.array(["NAME"], dtype=object),
        geometry_type="LineString",
        layer=layer,
        crs=crs,
        driver="GPKG",
    )


def test_well_known_binary() -> None:
    assert parse_wkb(struct.pack("<BI2d", 1, 1, -48.0, -15.0)) == [(-48.0, -15.0)]
    assert parse_wkb(struct.pack(">BI2d", 0, 1, -48.0, -15.0)) == [(-48.0, -15.0)]
    assert parse_wkb(line((0, 0, 9), (1, 1, 9))) == [(0, 0), (1, 1)]
    multi = struct.pack("<BII", 1, 5, 2) + line((0, 0), (1, 1)) + line((1, 1), (2, 2))
    assert parse_wkb(multi) == [(0, 0), (1, 1), (2, 2)]


def test_projected_positions_become_wgs84(tmp_path: Path) -> None:
    path = tmp_path / "lines.gpkg"
    # The central meridian of UTM zone 31N is 3 degrees east, at 500 km east and 0 km north on the equator.
    write(path, "lines", "EPSG:32631", [line((500_000, 0), (500_000, 110_000))], ["L1"])
    (row,) = VectorSource(path).rows("lines")
    assert row["NAME"] == "L1"
    assert row["geometry"][0] == pytest.approx((3.0, 0.0), abs=1e-7)
    assert row["geometry"][1] == pytest.approx((3.0, 0.9952), abs=1e-3)


def test_sirgas_2000_is_used_as_it_is(tmp_path: Path) -> None:
    path = tmp_path / "lines.gpkg"
    write(path, "lines", "EPSG:4674", [line((-10.123456789, 1.0), (-10.0, 1.0))], ["L1"])
    assert VectorSource(path).rows("lines")[0]["geometry"][0] == (-10.123456789, 1.0)


def test_columns_and_rows_can_be_chosen(tmp_path: Path) -> None:
    path = tmp_path / "lines.gpkg"
    write(path, "lines", "EPSG:4326", [line((0, 0), (1, 1)), line((1, 1), (2, 2))], ["L1", "L2"])
    source = VectorSource(path)
    assert source.layers() == ["lines"]
    assert source.rows("lines", where="NAME = 'L2'", geometry=False) == [{"NAME": "L2"}]
    assert source.rows("lines", columns=[], where="NAME = 'L2'", geometry=False) == [{"NAME": "L2"}]
    with pytest.raises(FileFormatError, match="layer nothing"):
        source.rows("nothing")


def test_a_file_that_is_no_gis_file(tmp_path: Path) -> None:
    path = tmp_path / "broken.gpkg"
    path.write_text("not a database")
    with pytest.raises(FileFormatError):
        VectorSource(path).layers()


def test_numbers() -> None:
    assert number("1.5") == 1.5 and number(None) == 0 and number(float("nan"), 3) == 3
