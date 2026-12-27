"""Buildings and ways around the lines, from OpenStreetMap: vector tiles in the OpenMapTiles schema, kept on disk.

The tiles come from the internet (GRIDWRIGHT_3D_SURROUNDINGS_URL), so whoever serves them learns which places are looked
at, as with every map. Without them, distances to the ground are checked as if nothing else were there.
"""

from __future__ import annotations

import concurrent.futures as cf
import gzip
import hashlib
import json
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import structlog

from gridwright_3d.geo import Floats, Frame, tile_lat, tile_lon, tile_x, tile_y
from gridwright_3d.nearby import boxes_with
from gridwright_3d.scene import Ints
from gridwright_3d.vector_tiles import LINE, POLYGON, TileFeature, read_layers

log = structlog.get_logger("gridwright_3d.surroundings")

ZOOM = 14  # the most detailed tiles of the schema
USUAL_HEIGHT = 5.0  # metres; what the tiles say of a building about which nothing is known
MARGIN = 20.0  # metres around the lines that are looked at
_KEPT = 30 * 86400  # seconds until a tile is asked for again; the description of the tiles is asked for every day
_MOST = 3000  # tiles that are kept
_PAUSE = 60  # seconds without a new attempt after one that failed


def _download(url: str) -> bytes:
    if not url.startswith(("https://", "http://")):
        raise ValueError("Map tiles need an address that begins with https://")
    headers = {"User-Agent": "grid-planner", "Accept-Encoding": "gzip"}
    request = urllib.request.Request(url, headers=headers)  # noqa: S310 - the scheme is checked above
    with urllib.request.urlopen(request, timeout=10) as answer:  # noqa: S310
        data: bytes = answer.read()
    return gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data


class TileSource:
    """The tiles that a TileJSON document describes."""

    def __init__(self, url: str, folder: Path, download: Callable[[str], bytes] | None = None) -> None:
        self.url, self.download = url, download or _download
        self.folder = folder / hashlib.sha256(url.encode()).hexdigest()[:12]
        self.again = 0.0  # when the next attempt makes sense

    def _get(self, name: str, url: str, keep: float) -> bytes | None:
        """A file from the disk, or from its address if it is not there or too old. None if neither has it."""
        path = self.folder / name
        old = path.read_bytes() if path.is_file() else None
        if (old is not None and time.time() - path.stat().st_mtime < keep) or time.time() < self.again:
            return old
        try:
            data = self.download(url)
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                return self._failed(name, exc, old)
            data = b""  # nothing is there, as at sea
        except (OSError, ValueError, EOFError) as exc:  # of the network, the address or the compression
            return self._failed(name, exc, old)
        path.parent.mkdir(parents=True, exist_ok=True)
        waiting = path.with_name(f"{name}.{threading.get_ident()}")  # another thread may want the same file
        waiting.write_bytes(data)
        waiting.replace(path)
        return data

    def _failed(self, name: str, error: Exception, old: bytes | None) -> bytes | None:
        log.warning("map tile not available", name=name, error=str(error))
        self.again = time.time() + _PAUSE
        return old

    def tiles(self, wanted: list[tuple[int, int]]) -> dict[tuple[int, int], bytes]:
        """The wanted tiles (column and row), without those that cannot be had."""
        about = self._get("tiles.json", self.url, 86400)
        if not about:
            return {}
        template = json.loads(about)["tiles"][0].replace("{z}", str(ZOOM))

        def one(place: tuple[int, int]) -> bytes | None:
            x, y = map(str, place)
            return self._get(f"{x}-{y}.pbf", template.replace("{x}", x).replace("{y}", y), _KEPT)

        with cf.ThreadPoolExecutor(6) as pool:
            found = dict(zip(wanted, pool.map(one, wanted), strict=True))
        for old in sorted(self.folder.glob("*.pbf"), key=lambda p: p.stat().st_mtime)[:-_MOST]:
            old.unlink(missing_ok=True)
        return {place: data for place, data in found.items() if data is not None}


@dataclass(frozen=True)
class Surroundings:
    """What is close to the lines. Metres in the frame of a scene."""

    sides: Floats  # of the outlines of the buildings: x1, y1, x2, y2
    owner: Ints  # the building a side belongs to, in order
    height: Floats  # of each building
    centre: Floats
    ways: Floats  # straight pieces: x1, y1, x2, y2
    place: Ints  # what each piece is: the number its class was given
    tiles: int
    missing: int  # tiles that could not be had


def around(source: TileSource, frame: Frame, points: Floats, classes: Mapping[str, int]) -> Surroundings:
    """What there is close to some points, which are at most MARGIN from each other along a line. ``classes``: the ways
    that matter, by their class in the schema."""
    wanted: set[tuple[int, int]] = set()
    for dx, dy in ((-MARGIN, -MARGIN), (-MARGIN, MARGIN), (MARGIN, -MARGIN), (MARGIN, MARGIN)):
        lon, lat = frame.to_lonlat(points[:, 0] + dx, points[:, 1] + dy)
        places = np.unique(tile_x(lon, ZOOM).astype(int) * 2**ZOOM + tile_y(lat, ZOOM).astype(int))
        wanted |= {divmod(place, 2**ZOOM) for place in places.tolist()}
    tiles = source.tiles(sorted(wanted))
    sides, owner, height, centre = [np.zeros((0, 4))], [np.zeros(0, dtype=int)], [np.zeros(0)], [np.zeros((0, 2))]
    ways, place = [np.zeros((0, 4))], [np.zeros(0, dtype=int)]
    count = 0
    for corner, data in tiles.items():
        layers = read_layers(data, {"building", "transportation"})
        shown = [
            (f, float(f.properties.get("render_height") or 0.0))
            for f in layers.get("building", [])
            if f.kind == POLYGON and not f.properties.get("hide_3d")
        ]
        if shown:
            outline, own, tall, middle = _buildings(_Paths.of(shown, frame, corner), points)
            sides.append(outline)
            owner.append(own + count)
            height.append(tall)
            centre.append(middle)
            count += len(tall)
        used = [
            (f, float(classes[f.properties["class"]]))
            for f in layers.get("transportation", [])
            if f.kind == LINE and f.properties.get("class") in classes and f.properties.get("brunnel") != "tunnel"
        ]
        if used:
            p = _Paths.of(used, frame, corner)
            goes_on = np.arange(len(p.points)) < p.next
            ways.append(p.sides[goes_on])
            place.append(p.value[goes_on].astype(int))
    return Surroundings(
        sides=np.concatenate(sides),
        owner=np.concatenate(owner),
        height=np.concatenate(height),
        centre=np.concatenate(centre),
        ways=np.concatenate(ways),
        place=np.concatenate(place),
        tiles=len(tiles),
        missing=len(wanted) - len(tiles),
    )


@dataclass(frozen=True)
class _Paths:
    """The paths of many features, one after the other."""

    points: Floats  # metres
    next: Ints  # the point after each one; after the last one of a path, its first
    value: Floats  # what belongs to the feature of each point
    first: Ints  # where each path begins

    @classmethod
    def of(cls, features: list[tuple[TileFeature, float]], frame: Frame, corner: tuple[int, int]) -> _Paths:
        size = [len(f.points) for f, _ in features]
        begin = np.cumsum([0, *size[:-1]]).tolist()
        first = np.concatenate([f.first + n for (f, _), n in zip(features, begin, strict=True)])
        at = np.concatenate([f.points for f, _ in features]) + corner
        points = np.stack(frame.to_local(tile_lon(at[:, 0], ZOOM), tile_lat(at[:, 1], ZOOM)), axis=1)
        after = np.arange(1, len(points) + 1)
        after[np.append(first[1:], len(points)) - 1] = first
        return cls(points, after, np.repeat([v for _, v in features], size), first)

    @property
    def sides(self) -> Floats:
        return np.concatenate([self.points, self.points[self.next]], axis=1)


def _buildings(p: _Paths, lines: Floats) -> tuple[Floats, Ints, Floats, Floats]:
    """The buildings that are close to a line: their sides, the building of each side, and height and middle of each. An
    outline and the holes after it are one building; they turn in opposite directions, which tells them apart."""
    size = np.diff(p.first, append=len(p.points))
    x, y = (p.points - np.repeat(p.points[p.first], size, axis=0)).T
    area = np.add.reduceat(x * y[p.next] - x[p.next] * y, p.first)
    building = np.repeat(np.cumsum(area < 0), size)  # 0: holes without an outline before them, if a tile has such
    start = np.flatnonzero(np.diff(building, prepend=-1))
    low, high = np.minimum.reduceat(p.points, start), np.maximum.reduceat(p.points, start)
    near = boxes_with(lines, np.concatenate([low - MARGIN, high + MARGIN], axis=1)) & (building[start] > 0)
    here = np.repeat(np.arange(len(start)), np.diff(start, append=len(building)))
    kept = near[here]
    return p.sides[kept], (np.cumsum(near) - 1)[here[kept]], p.value[start][near], ((low + high) / 2)[near]
