"""Ground elevation from a digital elevation model tile (GeoTIFF).

Made for the Copernicus GLO-30 tiles (1 x 1 degree, about 30 m, heights above the EGM2008 geoid, free to use with
attribution). It is a *surface* model: in a built-up street it can include part of the buildings and trees, so an
elevation is good to a few metres, not to centimetres.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from gridwright.core.errors import FileFormatError

ATTRIBUTION = (
    "Copernicus DEM GLO-30: (c) DLR e.V. 2010-2014 and (c) Airbus Defence and Space GmbH 2014-2018, provided "
    "under COPERNICUS by the European Union and ESA; all rights reserved"
)
_TILE = re.compile(r"_([NS])(\d{2})_00_([EW])(\d{3})_00_")


class ElevationModel:
    """One or more GLO-30 tiles; the south-west corner of each is read from its file name."""

    def __init__(self, paths: Iterable[Path]) -> None:
        import cv2

        # The tiles carry GeoTIFF tags OpenCV does not know; its warnings about them say nothing useful.
        cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)
        self._tiles: dict[tuple[int, int], Any] = {}
        for path in paths:
            match = _TILE.search(path.name)
            if match is None:
                raise FileFormatError(
                    f"{path.name}: the name of a Copernicus GLO-30 tile gives its corner, e.g. "
                    "Copernicus_DSM_COG_10_S16_00_W049_00_DEM.tif"
                )
            south = int(match[2]) * (1 if match[1] == "N" else -1)
            west = int(match[4]) * (1 if match[3] == "E" else -1)
            grid = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
            if grid is None or grid.ndim != 2:
                raise FileFormatError(f"Cannot read the elevation tile {path.name}")
            self._tiles[(west, south)] = grid

    def at(self, lon: float, lat: float) -> float | None:
        """Elevation in metres (bilinear), or None outside the tiles."""
        west, south = math.floor(lon), math.floor(lat)
        grid = self._tiles.get((west, south))
        if grid is None:
            return None
        rows, cols = grid.shape
        x = (lon - west) * cols
        y = (south + 1 - lat) * rows
        x, y = min(x, cols - 1.0), min(y, rows - 1.0)
        c, r = min(int(x), cols - 2), min(int(y), rows - 2)
        fx, fy = x - c, y - r
        top = float(grid[r, c]) * (1 - fx) + float(grid[r, c + 1]) * fx
        bottom = float(grid[r + 1, c]) * (1 - fx) + float(grid[r + 1, c + 1]) * fx
        return round(top * (1 - fy) + bottom * fy, 1)
