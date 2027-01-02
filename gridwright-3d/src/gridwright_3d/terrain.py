"""Ground elevation from GeoTIFF models: heights at points, and elevation tiles for the map.

Made for Copernicus GLO-30 (1 x 1 degree tiles, about 30 m, metres above the EGM2008 geoid) but reads any elevation
model in longitude and latitude. Structures and map tiles use the same bilinear interpolation of the same model, so a
pole stands on the drawn ground. GLO-30 is a surface model: near buildings and trees it is some metres too high.
"""

from __future__ import annotations

import hashlib
import threading
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from numpy.typing import NDArray
from rasterio.enums import Resampling
from rasterio.windows import Window

from gridwright_3d.geo import Floats, tile_bounds, tile_lat, tile_lon
from gridwright_3d.png import write_png

TILE_SIZE = 256
MAX_ZOOM = 15  # 4.8 m per pixel at the equator: poles then stand within 0.25 m of the drawn ground
_BLOCK = 512  # pixels of the model that are read and kept together
_BLOCKS_KEPT = 96


@dataclass(frozen=True)
class _Raster:
    path: Path
    west: float  # centre of the first pixel
    north: float
    dx: float
    dy: float
    cols: int
    rows: int
    nodata: float | None
    # the ground of a capture: a small place in detail, with gaps where it says nothing. It is kept in memory, because a
    # capture may be placed anew at any time
    capture: NDArray[np.float32] | None = None

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        return self.west, self.north - self.dy * self.rows, self.west + self.dx * self.cols, self.north


class ElevationModel:
    """Every GeoTIFF of a folder, and before them the ground of captures. Safe to use from several threads."""

    def __init__(self, folder: Path | None, captures: Sequence[Path] = ()) -> None:
        self._rasters: list[_Raster] = []
        self._blocks: OrderedDict[tuple[int, int, int, int], NDArray[np.float32]] = OrderedDict()
        self._lock = threading.Lock()
        files = sorted([*folder.glob("*.tif"), *folder.glob("*.tiff")]) if folder and folder.is_dir() else []
        for path in (*captures, *files):
            with rasterio.open(path) as src:
                if src.crs is None or not src.crs.is_geographic or src.count < 1:
                    continue  # not in longitude and latitude
                t = src.transform
                corner, size = (t.c + t.a / 2, t.f + t.e / 2), (src.width, src.height)
                own = src.read(1).astype(np.float32) if path in captures else None
                self._rasters.append(_Raster(path, *corner, t.a, -t.e, *size, src.nodata, own))
        self._wide = [r for r in self._rasters if r.capture is None]

    def __bool__(self) -> bool:
        return bool(self._rasters)

    @property
    def wide(self) -> bool:
        """Whether there is more than the ground of captures."""
        return bool(self._wide)

    @property
    def bounds(self) -> tuple[float, float, float, float] | None:
        """West, south, east, north of all models together. Captures count where there is nothing else."""
        if not self._rasters:
            return None
        b = [r.bounds for r in self._wide or self._rasters]
        return min(v[0] for v in b), min(v[1] for v in b), max(v[2] for v in b), max(v[3] for v in b)

    # ------------------------------------------------------------------ heights at points
    def at(self, lon: Floats, lat: Floats) -> Floats:
        """Metres above the geoid at each point; NaN outside the model. In the gaps of a raster the next one counts."""
        lon, lat = np.asarray(lon, dtype=float), np.asarray(lat, dtype=float)
        out = np.full(lon.shape, np.nan)
        for index, r in enumerate(self._rasters):
            c, w = (lon - r.west) / r.dx, (r.north - lat) / r.dy
            inside = np.isnan(out) & (c >= -0.5) & (c < r.cols - 0.5) & (w >= -0.5) & (w < r.rows - 0.5)
            if inside.any():
                out[inside] = self._bilinear(index, r, c[inside], w[inside])
        return out

    def _bilinear(self, index: int, r: _Raster, c: Floats, w: Floats) -> Floats:
        c0, w0 = np.floor(c).astype(int), np.floor(w).astype(int)
        fc, fw = c - c0, w - w0
        p = [self._corner(index, r, c0 + i, w0 + j) for j in (0, 1) for i in (0, 1)]
        top, bottom = p[0] * (1 - fc) + p[1] * fc, p[2] * (1 - fc) + p[3] * fc
        return np.asarray(top * (1 - fw) + bottom * fw)

    def _corner(self, index: int, r: _Raster, col: NDArray[Any], row: NDArray[Any]) -> Floats:
        """Pixels of a model. Just outside it, those of the model next to it; where there is none, those at its edge."""
        out = self._pixels(index, r, np.clip(col, 0, r.cols - 1), np.clip(row, 0, r.rows - 1))
        beside = np.flatnonzero((col < 0) | (col >= r.cols) | (row < 0) | (row >= r.rows))
        if len(beside) and r.capture is None and len(self._wide) > 1:
            lon, lat = r.west + col[beside] * r.dx, r.north - row[beside] * r.dy
            for i, other in enumerate(self._rasters):
                if other.capture is not None:
                    continue
                c = np.round((lon - other.west) / other.dx).astype(int)
                w = np.round((other.north - lat) / other.dy).astype(int)
                found = (i != index) & (c >= 0) & (c < other.cols) & (w >= 0) & (w < other.rows)
                if found.any():
                    out[beside[found]] = self._pixels(i, other, c[found], w[found])
        return out

    def _pixels(self, index: int, r: _Raster, col: NDArray[Any], row: NDArray[Any]) -> Floats:
        if r.capture is not None:
            return np.asarray(r.capture[row, col], dtype=np.float64)
        out = np.empty(col.shape)
        bc, br = col // _BLOCK, row // _BLOCK
        for b in np.unique(br * 100_000 + bc):
            by, bx = divmod(int(b), 100_000)
            here = (bc == bx) & (br == by)
            out[here] = self._block(index, r, bx, by, 1)[row[here] - by * _BLOCK, col[here] - bx * _BLOCK]
        return out

    def _block(self, index: int, r: _Raster, bx: int, by: int, step: int) -> NDArray[np.float32]:
        """A square of the model, every ``step``-th pixel (averaged)."""
        key = (index, bx, by, step)
        with self._lock:
            if key in self._blocks:
                self._blocks.move_to_end(key)
                return self._blocks[key]
        size = _BLOCK * step
        width, height = min(size, r.cols - bx * size), min(size, r.rows - by * size)
        with rasterio.open(r.path) as src:
            data: NDArray[np.float32] = src.read(
                1,
                window=Window(bx * size, by * size, width, height),
                out_shape=(-(-height // step), -(-width // step)),
                resampling=Resampling.average if step > 1 else Resampling.nearest,
            ).astype(np.float32)
        if r.nodata is not None:
            data[data == r.nodata] = 0.0
        with self._lock:
            self._blocks[key] = data
            while len(self._blocks) > _BLOCKS_KEPT:
                self._blocks.popitem(last=False)
        return data

    # ------------------------------------------------------------------ map tiles
    def tile(self, zoom: int, x: int, y: int) -> NDArray[np.float64]:
        """Elevations of a map tile. Pixel (i, j) holds the ground at its north-west corner, which is where MapLibre
        takes it to be. Outside the model the ground continues at the height of its edge, so no cliff appears."""
        n = np.arange(TILE_SIZE) / TILE_SIZE
        lon, lat = np.meshgrid(tile_lon(x + n, zoom), tile_lat(y + n, zoom))
        if self._wide:
            west, south, east, north = self.bounds or (0.0, 0.0, 0.0, 0.0)
            margin = 1e-9
            lon = np.clip(lon, west - margin, east - margin)
            lat = np.clip(lat, south + margin, north)
        step = max(1, 2 ** (11 - zoom))  # far views read a coarser copy
        heights = self.at(lon, lat) if step == 1 else self._coarse(lon, lat, step)
        if not self._wide:  # a capture on a flat world
            return np.where(np.isnan(heights), 0.0, heights)
        return np.where(np.isnan(heights), np.nanmean(heights) if np.isfinite(heights).any() else 0.0, heights)

    def _coarse(self, lon: Floats, lat: Floats, step: int) -> Floats:
        out = np.full(lon.shape, np.nan)
        step = min(step, _BLOCK)
        for index, r in enumerate(self._rasters):
            if r.capture is not None:  # from so far away it is smaller than a pixel
                continue
            c, w = np.floor((lon - r.west) / r.dx + 0.5), np.floor((r.north - lat) / r.dy + 0.5)
            inside = np.isnan(out) & (c >= 0) & (c < r.cols) & (w >= 0) & (w < r.rows)
            col, row = (c[inside] // step).astype(int), (w[inside] // step).astype(int)
            values = np.empty(col.shape)
            bc, br = col // _BLOCK, row // _BLOCK
            for b in np.unique(br * 100_000 + bc):
                by, bx = divmod(int(b), 100_000)
                here = (bc == bx) & (br == by)
                values[here] = self._block(index, r, bx, by, step)[row[here] - by * _BLOCK, col[here] - bx * _BLOCK]
            out[inside] = values
        return out

    def covers(self, zoom: int, x: int, y: int) -> bool:
        if (b := self.bounds) is None:
            return False
        west, south, east, north = tile_bounds(zoom, x, y)
        return west < b[2] and east > b[0] and south < b[3] and north > b[1]


def terrain_signature(folder: Path | None) -> str:
    """Changes when the elevation model does."""
    files = sorted(folder.glob("*.tif*")) if folder and folder.is_dir() else []
    return hashlib.sha256("|".join(f"{p.name}:{p.stat().st_size}" for p in files).encode()).hexdigest()[:12]


class Elevations:
    """The elevation model as it is now, with the ground of the captures that have their place by now."""

    def __init__(self, folder: Path | None, captures: Callable[[], Sequence[Path]] = tuple) -> None:
        self._folder, self._captures = folder, captures
        self._base = terrain_signature(folder)
        self._lock = threading.Lock()
        self._files: list[tuple[Path, int]] | None = None
        self._model: ElevationModel | None = None
        self._signature = self._base

    def now(self) -> tuple[ElevationModel | None, str]:
        """The model, or nothing if there is none, and a signature that changes with it."""
        files = [(p, p.stat().st_mtime_ns) for p in self._captures()]
        with self._lock:
            if files != self._files:
                found = ElevationModel(self._folder, [p for p, _ in files])
                own = "|".join(f"{p.parent.name}:{changed}" for p, changed in files)
                self._signature = hashlib.sha256(f"{self._base}|{own}".encode()).hexdigest()[:12] if own else self._base
                self._files, self._model = files, found if found else None
            return self._model, self._signature


def terrarium(heights: NDArray[np.float64]) -> bytes:
    """A PNG in the "terrarium" encoding: metres + 32768 as red * 256 + green + blue / 256."""
    v = np.round((heights + 32768.0) * 256.0).astype(np.uint32)
    return write_png(np.stack([(v >> 16) & 255, (v >> 8) & 255, v & 255], axis=-1).astype(np.uint8))


def decode_terrarium(rgb: NDArray[np.uint8]) -> NDArray[np.float64]:
    v = rgb.astype(np.float64)
    return np.asarray(v[..., 0] * 256.0 + v[..., 1] + v[..., 2] / 256.0 - 32768.0)
