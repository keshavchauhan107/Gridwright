"""Captures on disk, a folder for each: the file they were made from, tiles, the ground, and where they were placed.

Unlike scenes they cannot be made again from the database, so their folder is no cache.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from gridwright_3d import __version__
from gridwright_3d.captures.ground import Grid
from gridwright_3d.captures.place import ENOUGH, Placement, beyond, errors, fit, height_of, write_ground
from gridwright_3d.captures.tiles import Tile
from gridwright_3d.errors import InvalidRequest, NotFound, NotReady
from gridwright_3d.geo import Frame
from gridwright_3d.store import Folders
from gridwright_3d.terrain import ElevationModel

_TILE = re.compile(r"\d{1,20}\.glb")
CAPTURE, TILESET, FLOOR, GROUND = "capture.json", "tileset.json", "floor.npz", "ground.tif"
SPLATS = "KHR_gaussian_splatting"
EDGE = 0.001  # degrees around a capture, in which its ground counts too

Longitude = Field(ge=-180, le=180)
Latitude = Field(ge=-85, le=85)


class Match(BaseModel):
    """A place that was found in the capture and in the network."""

    model_config = ConfigDict(extra="forbid")

    at: tuple[float, float, float]  # in the capture: metres
    lon: float = Longitude
    lat: float = Latitude
    name: str = Field(default="", max_length=200)


class PlaceRequest(BaseModel):
    """Where a capture belongs: from points, or as it is given."""

    model_config = ConfigDict(extra="forbid")

    points: list[Match] = Field(default=[], max_length=200)
    lon: float | None = Field(default=None, ge=-180, le=180)
    lat: float | None = Field(default=None, ge=-85, le=85)
    turn: float | None = Field(default=None, ge=-360, le=360)
    scale: float | None = Field(default=None, gt=1e-4, lt=1e4)


class CaptureStore(Folders):
    thing, status_file = "capture", CAPTURE

    def file(self, capture_id: str, name: str) -> Path:
        """``tileset.json`` or a tile."""
        if name != TILESET and not _TILE.fullmatch(name):
            raise NotFound("No such file")
        path = self.folder(capture_id) / (name if name == TILESET else f"t/{name}")
        if not path.is_file():
            self.ready(capture_id)
            raise NotFound("No such file")
        return path

    def ready(self, capture_id: str) -> dict[str, Any]:
        found = self.status(capture_id)
        if found.get("status") != "done":
            raise NotReady("The capture is not ready yet" if found.get("status") != "failed" else "The import failed")
        return found

    def grounds(self) -> list[Path]:
        """The ground of every capture that has its place, the last one first: it is taken where two overlap."""
        found = [p for f in self.folders() if (p := f / GROUND).is_file()]
        return sorted(found, key=lambda p: p.stat().st_mtime_ns, reverse=True)

    def signature(self, extent: list[float] | None) -> str:
        """Changes when the ground of a capture does that lies in this part of the map; empty if there is none."""
        if not extent:
            return ""
        found = []
        for path in self.grounds():
            low, high = np.array(self.status(path.parent.name)["bounds"]).reshape(2, 2)
            if (low < np.array(extent[2:]) + EDGE).all() and (high > np.array(extent[:2]) - EDGE).all():
                found.append(f"{path.parent.name}:{path.stat().st_mtime_ns}")
        return "+" + hashlib.sha256("|".join(found).encode()).hexdigest()[:12] if found else ""

    # ------------------------------------------------------------------ writing
    def save(self, capture_id: str, root: Tile, floor: Grid) -> None:
        """What an import found, beside the tiles that it has written."""
        folder = self.folder(capture_id)
        at = {"west": floor.west, "south": floor.south, "cell": floor.cell}
        np.savez_compressed(folder / FLOOR, values=floor.values.astype(np.float32), **at)  # type: ignore[arg-type]
        self.write(folder / TILESET, _tileset(root, self.status(capture_id)))

    def floor(self, capture_id: str) -> Grid:
        with np.load(self.folder(capture_id) / FLOOR) as found:
            west, south, cell = (float(found[k]) for k in ("west", "south", "cell"))
            return Grid(west, south, cell, found["values"].astype(np.float64))

    def place(
        self,
        capture_id: str,
        request: PlaceRequest,
        base: ElevationModel | None,
        by: str = "",
        save: bool = True,
    ) -> dict[str, Any]:
        """Puts a capture where the points say, or where it is told to, and joins its ground to the elevation model.
        A single point moves it without turning it. ``by``: who says it, if it is the import, before the capture is
        ready. ``save``: otherwise it stays where it is, and the answer only tells how it would be."""
        known = self.status(capture_id) if by else self.ready(capture_id)
        old = known.get("placement") or {}
        points: list[dict[str, Any]] = []
        found: dict[str, Any] = {}
        turn, scale = (
            v if v is not None else old.get(k, d)
            for k, v, d in (("turn", request.turn, 0.0), ("scale", request.scale, 1.0))
        )
        if request.points:
            at = np.array([p.at for p in request.points], dtype=np.float64)
            lon, lat = (np.array([getattr(p, k) for p in request.points]) for k in ("lon", "lat"))
            given = (scale, turn) if len(at) == 1 else (request.scale, request.turn)
            placed = fit(at[:, :2], lon, lat, *given)
            if not 1e-4 < placed.scale < 1e4:
                raise InvalidRequest("The points do not fit together: is one of them matched wrongly?")
            floor = self.floor(capture_id)
            above = (at[:, 2] - floor.at(at[:, 0], at[:, 1])) * placed.scale
            each = errors(at[:, :2], lon, lat, placed, *given)
            for p, e, h in zip(request.points, each, above, strict=True):
                points.append(p.model_dump() | e | {"above_ground_m": round(float(h), 3)})
            off = np.array([e["error_m"] for e in each])
            found = {
                "rms_m": round(float(np.sqrt((off**2).mean())), 3),
                "worst_m": float(off.max()),
                "enough_points": len(off) >= ENOUGH,
            }
        elif request.lon is not None and request.lat is not None:
            placed = Placement(request.lon, request.lat, turn, scale)
        else:
            raise InvalidRequest("Say where the capture belongs: with points, or with its longitude and latitude")
        floor, outline = self.floor(capture_id), [(x, y) for x, y in known["outline"]]
        placed = replace(placed, height=height_of(floor, outline, placed, base))
        told = _told(placed, outline, {"by": by or ("points" if points else "hand"), "points": points} | found)
        if not save:
            return known | told
        folder = self.folder(capture_id)
        write_ground(folder / GROUND, floor, outline, placed, base)
        tileset = json.loads((folder / TILESET).read_text(encoding="utf-8"))
        tileset["root"]["transform"] = _transform(placed)
        self.write(folder / TILESET, tileset)
        return self.set_status(capture_id, **told)


def _told(placed: Placement, outline: list[tuple[float, float]], more: dict[str, Any]) -> dict[str, Any]:
    """What is said about the place of a capture."""
    lon, lat = placed.on_map(np.array(outline))
    ring = [[round(float(x), 7), round(float(y), 7)] for x, y in zip(lon, lat, strict=True)]
    return {
        "placement": {
            "lon": round(placed.lon, 9),
            "lat": round(placed.lat, 9),
            "height": round(placed.height, 3),
            "turn": round(placed.turn, 5),
            "scale": round(placed.scale, 6),
        }
        | more,
        "bounds": [f(p[k] for p in ring) for f in (min, max) for k in (0, 1)],
        "on_map": [*ring, ring[0]],
    }


def middle(outline: list[tuple[float, float]]) -> tuple[float, float]:
    """The middle of the area, for a capture whose origin lies elsewhere."""
    ring = np.array(outline)
    centre = (ring.min(axis=0) + ring.max(axis=0)) / 2
    if beyond(centre[None], outline)[0] > 0:  # of a bent street
        centre = ring.mean(axis=0)
    return float(centre[0]), float(centre[1])


# ---------------------------------------------------------------------- 3D Tiles
def _tileset(root: Tile, known: dict[str, Any]) -> dict[str, Any]:
    credit = known.get("credit") or known.get("name", "")
    needs = [SPLATS, "KHR_mesh_quantization"]
    return {
        "asset": {"version": "1.1", "generator": f"Gridwright 3D {__version__}", "copyright": credit},
        "extensionsUsed": ["3DTILES_content_gltf"],
        "extensions": {"3DTILES_content_gltf": {"extensionsUsed": needs, "extensionsRequired": needs}},
        "geometricError": round(max(root.error, 0.1) * 2, 3),
        "root": {"refine": "REPLACE", "transform": _transform(None)} | _entry(root),
    }


def _entry(tile: Tile) -> dict[str, Any]:
    low, high = np.array(tile.box[:3]), np.array(tile.box[3:])
    centre, half = ((high + low) / 2).round(3).tolist(), ((high - low) / 2).round(3).tolist()
    found: dict[str, Any] = {
        "boundingVolume": {"box": [*centre, half[0], 0, 0, 0, half[1], 0, 0, 0, half[2]]},
        "geometricError": tile.error,
        "content": {"uri": f"t/{tile.name}.glb"},
        "extras": {"count": tile.count},
    }
    return found | ({"children": [_entry(c) for c in tile.children]} if tile.children else {})


def _transform(placed: Placement | None) -> list[float]:
    """From the axes of a capture to those of the earth, column by column."""
    if placed is None:
        return [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0]
    earth = np.array(Frame(placed.lon, placed.lat).to_ecef(placed.height)).reshape(4, 4).T
    c, s = (placed.scale * f(math.radians(placed.turn)) for f in (math.cos, math.sin))
    own = np.array([[c, -s, 0, 0], [s, c, 0, 0], [0, 0, placed.scale, 0], [0, 0, 0, 1]])
    return [float(v) for v in (earth @ own).T.ravel()]
