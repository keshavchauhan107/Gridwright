"""One run: read a source with its adapter, add what every source can use, check the result."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from gridwright_etl.check import check_consistency
from gridwright_etl.elevation import ElevationModel
from gridwright_etl.model import Extract
from gridwright_etl.selection import rename_region
from gridwright_etl.sources import adapter_for


def add_elevation(result: Extract, elevation: ElevationModel) -> int:
    """Fill the ground elevation of structures that have none. Returns how many were filled."""
    filled = 0
    for structure in result.document.grid.structures:
        if structure.ground_elevation_m is None:
            structure.ground_elevation_m = elevation.at(*structure.lonlat)
            filled += structure.ground_elevation_m is not None
    return filled


def extract(
    path: Path,
    *,
    source: str | None = None,
    substations: Sequence[str] = (),
    region_name: str | None = None,
    elevation: ElevationModel | None = None,
) -> Extract:
    """Read and check ``path``. The report has errors when the result must not be loaded."""
    result = adapter_for(path, source).read(path, list(dict.fromkeys(substations)))
    if region_name:
        rename_region(result.document, region_name)
    if elevation is not None:
        add_elevation(result, elevation)
    check_consistency(result.document, result.report)
    return result
