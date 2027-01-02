"""Finished scenes on disk, one folder each: tiles, and what is known about every element (SQLite)."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import sqlite3
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

import numpy as np

from gridwright_3d.clearance import Conductors
from gridwright_3d.errors import NotFound, NotReady
from gridwright_3d.geo import Frame
from gridwright_3d.rules import Rules
from gridwright_3d.scene import PlacedPart, Scene, Wire, columns, points
from gridwright_3d.tiles import TileSet

_ID = re.compile(r"[0-9a-f]{20}")
_TILE = re.compile(r"\d{1,2}-\d{1,8}-\d{1,8}\.glb")
STATUS, ELEMENTS, REQUEST, CONDUCTORS = "scene.json", "elements.sqlite", "request.json", "conductors.npz"


def put(new: Path, path: Path) -> None:
    """Puts a finished file in the place of an older one: readers see the old or the new content, never half of it."""
    for attempt in range(50):
        try:
            new.replace(path)
            return
        except PermissionError:  # Windows: someone is reading the old one at this moment
            if attempt == 49:
                raise
            time.sleep(0.05)


class Folders:
    """A folder for each scene or capture, with a file that says what is known about it."""

    thing, status_file = "scene", STATUS

    def __init__(self, root: Path) -> None:
        self.root = root

    def folder(self, id_: str) -> Path:
        if not _ID.fullmatch(id_):
            raise NotFound(f"No such {self.thing}")
        return self.root / id_

    def status(self, id_: str) -> dict[str, Any]:
        try:
            found: dict[str, Any] = json.loads((self.folder(id_) / self.status_file).read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            raise NotFound(f"No such {self.thing}") from None
        return found

    def exists(self, id_: str) -> bool:
        try:
            return bool(self.status(id_))
        except NotFound:
            return False

    def set_status(self, id_: str, **values: Any) -> dict[str, Any]:
        path = self.folder(id_) / self.status_file
        path.parent.mkdir(parents=True, exist_ok=True)
        old = self.status(id_) if path.exists() else {"id": id_, "created_at": int(time.time())}
        new = old | values
        self.write(path, new)
        return new

    @staticmethod
    def write(path: Path, data: dict[str, Any]) -> None:
        waiting = path.with_suffix(".tmp")
        waiting.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        put(waiting, path)

    def folders(self) -> list[Path]:
        """Of all, the one that was used last first."""
        found = [p for p in self.root.iterdir() if _ID.fullmatch(p.name)] if self.root.is_dir() else []
        return sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)

    def all(self) -> Iterator[dict[str, Any]]:
        """What is known about each, beginning with the one that was used last."""
        for folder in self.folders():
            try:
                yield self.status(folder.name)
            except NotFound:
                continue

    def delete(self, id_: str) -> None:
        folder = self.folder(id_)
        if not folder.is_dir():
            raise NotFound(f"No such {self.thing}")
        shutil.rmtree(folder, ignore_errors=True)


class SceneStore(Folders):
    def __init__(self, root: Path, keep: int = 30) -> None:
        super().__init__(root)
        self.keep = keep

    # ------------------------------------------------------------------ writing
    def save(self, scene_id: str, scene: Scene, tiles: TileSet, rules: Rules) -> None:
        folder = self.folder(scene_id)
        (folder / "t").mkdir(parents=True, exist_ok=True)
        for name, data in tiles.files.items():
            (folder / name).write_bytes(data)
        missing = set(scene.derived) - set(rules.assumptions)
        if missing:
            raise ValueError(f"Rules without an explanation: {sorted(missing)}")
        names = sorted(scene.derived)  # each rule is one bit of element.rules; a row holds 63
        used = np.zeros(len(scene.features), dtype=np.int64)
        for bit, name in enumerate(names):
            used[list(scene.derived[name])] |= 1 << bit
        path = folder / ELEMENTS
        path.unlink(missing_ok=True)
        places = _places(scene)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                "CREATE TABLE element (n INTEGER PRIMARY KEY, kind TEXT, id TEXT, feeder TEXT, lon REAL, lat REAL,"
                " height REAL, tile TEXT, facts TEXT, rules INTEGER)"
            )
            db.execute("CREATE TABLE rule (bit INTEGER PRIMARY KEY, name TEXT)")
            db.executemany("INSERT INTO rule VALUES (?,?)", enumerate(names))
            db.executemany(
                "INSERT INTO element VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    (n, *f, *places[n], tiles.tile_of.get(n), json.dumps(scene.facts.get(n, {})), bits)
                    for n, (f, bits) in enumerate(zip(scene.features, used.tolist(), strict=True))
                    if n in places
                ),
            )
            db.execute("CREATE INDEX element_id ON element (id, kind)")
        Conductors.of(scene).save(folder / CONDUCTORS)

    def prune(self) -> None:
        """Deletes the scenes that were not opened for the longest time."""
        for old in self.folders()[self.keep :]:
            shutil.rmtree(old, ignore_errors=True)

    # ------------------------------------------------------------------ reading
    def file(self, scene_id: str, name: str) -> Path:
        """``tileset.json``, ``parts.bin`` or a tile."""
        folder = self.folder(scene_id)
        if name not in ("tileset.json", "parts.bin") and not _TILE.fullmatch(name):
            raise NotFound("No such file")
        path = folder / ("t/" + name if name.endswith(".glb") else name)
        if not path.is_file():
            self._ready(scene_id)
            raise NotFound("No such tile")
        if name == "tileset.json":  # someone opens the scene: it is not one to delete (see prune)
            os.utime(folder)
        return path

    def _ready(self, scene_id: str) -> None:
        if (status := self.status(scene_id).get("status")) != "done":
            raise NotReady(f"The scene is {status}")

    @contextmanager
    def _elements(self, scene_id: str) -> Iterator[sqlite3.Connection]:
        self._ready(scene_id)
        path = self.folder(scene_id) / ELEMENTS
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            yield db

    def conductors(self, scene_id: str) -> Path:
        """What a clearance check needs of a scene."""
        self._ready(scene_id)
        path = self.folder(scene_id) / CONDUCTORS
        if not path.is_file():
            raise NotFound("This scene was made by an older version: open it again to check its clearances")
        return path

    def names(self, scene_id: str) -> dict[int, dict[str, str]]:
        """Kind, id and feeder of every element by its number."""
        with self._elements(scene_id) as db:
            return {
                n: {"kind": k, "id": i, "feeder": f}
                for n, k, i, f in db.execute("SELECT n, kind, id, feeder FROM element")
            }

    def element(self, scene_id: str, kind: str, element_id: str, feeder: str | None, rules: Rules) -> dict[str, Any]:
        """Place, sizes and derived values of one element."""
        with self._elements(scene_id) as db:
            row = db.execute(
                "SELECT * FROM element WHERE id = ? AND kind = ? AND (? IS NULL OR feeder IN (?, '')) LIMIT 1",
                (element_id, kind, feeder, feeder),
            ).fetchone()
            if row is None:
                raise NotFound(f"The scene does not show {kind.replace('_', ' ')} {element_id}")
            names = [r["name"] for r in db.execute("SELECT * FROM rule ORDER BY name") if row["rules"] >> r["bit"] & 1]
        return _element(row) | {"facts": json.loads(row["facts"]), "derived": [_rule(n, rules) for n in names]}

    def assumptions(self, scene_id: str, rules: Rules) -> list[dict[str, Any]]:
        """Every rule that filled a gap in the data, and for how many elements."""
        found: dict[str, Counter[str]] = {}
        with self._elements(scene_id) as db:
            names = [(r["bit"], r["name"]) for r in db.execute("SELECT * FROM rule")]
            for r in db.execute("SELECT kind, rules, COUNT(*) AS n FROM element GROUP BY kind, rules"):
                for bit, name in names:
                    if r["rules"] >> bit & 1:
                        found.setdefault(name, Counter())[r["kind"]] += r["n"]
        return [_rule(name, rules) | {"elements": k.total(), "by_kind": dict(k)} for name, k in sorted(found.items())]

    def derived(self, scene_id: str, rule: str, offset: int, limit: int) -> dict[str, Any]:
        """The elements a rule was used for."""
        with self._elements(scene_id) as db:
            known = db.execute("SELECT bit FROM rule WHERE name = ?", (rule,)).fetchone()
            mask = 1 << known["bit"] if known else 0
            total = db.execute("SELECT COUNT(*) FROM element WHERE rules & ?", (mask,)).fetchone()[0]
            rows = db.execute(
                "SELECT * FROM element WHERE rules & ? ORDER BY n LIMIT ? OFFSET ?", (mask, limit, offset)
            ).fetchall()
        return {"rule": rule, "total": total, "offset": offset, "elements": [_element(r) for r in rows]}


def _element(row: sqlite3.Row) -> dict[str, Any]:
    found = {k: row[k] for k in ("kind", "id", "feeder", "tile")}
    return found | {"lonlat": [round(row["lon"], 7), round(row["lat"], 7)], "height_m": round(row["height"], 2)}


def _rule(name: str, rules: Rules) -> dict[str, Any]:
    entry = rules.assumptions.get(name, {"text": name})
    source = rules.sources.get(entry.get("source", ""))
    return {"rule": name, "text": entry["text"], "source": source}


def _places(scene: Scene) -> dict[int, tuple[float, float, float]]:
    """Longitude, latitude and height above the ground of every element that is drawn: of its middle, but what holds
    others stands where its foot is."""
    count = len(scene.features)
    foot = np.array([(s.x, s.y) for s in scene.supports]).reshape(-1, 2)
    p, w = columns(scene.parts, PlacedPart), columns(scene.wires, Wire)
    parts, starts, ends = points(p["at"]), points(w["from_"]), points(w["to"])
    parts[:, :2] += foot[np.array(p["support"], dtype=int)]
    starts[:, :2] += foot[np.array(w["a"], dtype=int)]
    ends[:, :2] += foot[np.array(w["b"], dtype=int)]
    middles = (starts + ends) / 2
    middles[:, 2] -= np.array(w["sag"], dtype=float)
    owner = np.array([*p["feature"], *w["feature"]], dtype=int)
    places = np.concatenate([parts, middles])
    weight = np.bincount(owner, minlength=count)
    total = np.stack([np.bincount(owner, places[:, k], count) for k in range(3)], axis=-1)
    middle = total / np.maximum(weight, 1)[:, None]
    middle[[s.feature for s in scene.supports], :2] = foot
    drawn = np.flatnonzero(weight)
    x, y, z = middle[drawn].T
    lon, lat = Frame(scene.lon, scene.lat).to_lonlat(x, y)
    return {int(n): (float(e), float(b), float(h)) for n, e, b, h in zip(drawn, lon, lat, z, strict=True)}


def summary(scene: Scene, tiles: TileSet, *, terrain: bool) -> dict[str, Any]:
    """What a viewer needs to know before it opens a scene."""
    west, south, east, north = tiles.bounds
    kinds = Counter(f.kind for f in scene.features)
    return {
        "bounds": [round(v, 6) for v in (west, south, east, north)],
        "centre": [round((west + east) / 2, 6), round((south + north) / 2, 6)],
        "terrain": terrain,
        "counts": {
            **{k: kinds[k] for k in ("structure", "section", "lv_segment", "device")},
            "assumed_poles": sum(s.is_pole and (s.id is None or "pole.assumed" in s.derived) for s in scene.supports),
            "parts": len(scene.parts),
            "conductors": len(scene.wires),
            "tiles": sum(n.endswith(".glb") for n in tiles.files),
        },
        "bytes": sum(len(d) for d in tiles.files.values()),
        "not_drawn": dict(scene.skipped),
        "lowest_conductor_m": _lowest(scene),
    }


def _lowest(scene: Scene) -> float | None:
    found = [f["lowest_conductor_m"] for f in scene.facts.values() if "lowest_conductor_m" in f]
    lowest = min(found, default=math.nan)
    return None if math.isnan(lowest) else lowest
