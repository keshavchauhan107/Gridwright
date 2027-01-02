"""Clearance reports of finished scenes, and of single feeders in them, which take less time: made when someone asks for
the first time, then kept with the scene."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
import structlog

from gridwright_3d.clearance import BUILDING, THROUGH, VOLTAGES, ClearanceCheck, Conductors
from gridwright_3d.rules import Rules
from gridwright_3d.store import SceneStore
from gridwright_3d.surroundings import USUAL_HEIGHT, TileSource
from gridwright_3d.terrain import Elevations
from gridwright_3d.wording import advice, distance, doubts, span

log = structlog.get_logger("gridwright_3d.reports")

REPORT_FORMAT = 1  # raise it when the same scene gives another report than before
_INCOMPLETE = 600  # seconds after which a report without all map tiles is made again


@lru_cache(maxsize=4)
def _read(path: Path, changed: float) -> dict[str, Any]:
    found: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return found


class ClearanceReports:
    def __init__(self, store: SceneStore, rules: Rules, elevations: Elevations, source: TileSource | None) -> None:
        self.store, self.rules, self.elevations, self.source = store, rules, elevations, source
        self.one_at_a_time = threading.Lock()  # a check keeps the processor busy for seconds

    def page(
        self, scene_id: str, *, online: bool, feeder: str | None, rule: str | None, offset: int, limit: int
    ) -> dict[str, Any]:
        """The report on a scene, or on one of its feeders, with a part of its findings: all, or those of one rule.
        ``online``: map tiles may be fetched."""
        report = dict(self.report(scene_id, feeder, online=online))
        spans, found = report.pop("spans"), report["findings"]
        if feeder is not None:
            spans = {feeder: spans.get(feeder, {})}
            found = [f for f in found if f["element"]["feeder"] == feeder]
        report["checked"] = {v: sum(s.get(v, 0) for s in spans.values()) for v in VOLTAGES}
        report["rules"] = self._rules(found)
        found = [f for f in found if rule in (None, f["rule"])]
        return report | {"total": len(found), "offset": offset, "findings": found[offset : offset + limit]}

    def report(self, scene_id: str, feeder: str | None, *, online: bool) -> dict[str, Any]:
        """A report that has the findings of this feeder, or all of them without one."""
        source = self.source if online else None
        name = "clearances" if source else "clearances-offline"
        whole = self.store.folder(scene_id) / f"{name}.json"
        path = whole
        if feeder is not None:
            path = whole.with_stem(f"{name}-{hashlib.sha256(feeder.encode()).hexdigest()[:12]}")
        made_with = f"{REPORT_FORMAT}|{self.rules.version}"

        def kept() -> dict[str, Any] | None:
            for file in dict.fromkeys((whole, path)):
                if file.is_file():
                    made_at = file.stat().st_mtime
                    old = _read(file, made_at)
                    stale = old["surroundings"]["missing"] and time.time() - made_at > _INCOMPLETE
                    if not stale and old["made_with"] == made_with:
                        return old
            return None

        if (report := kept()) is None:
            with self.one_at_a_time:
                if (report := kept()) is None:
                    report = self._make(scene_id, feeder, source) | {"made_with": made_with}
                    self.store.write(path, report)
        return report

    def _make(self, scene_id: str, feeder: str | None, source: TileSource | None) -> dict[str, Any]:
        started = time.perf_counter()
        conductors, names = Conductors.load(self.store.conductors(scene_id)), self.store.names(scene_id)
        if feeder is not None:
            its = [names[n]["feeder"] == feeder for n in conductors.feature.tolist()]
            conductors = conductors.only(np.flatnonzero(np.array(its, dtype=bool)))
        ground, _ = self.elevations.now()
        check = ClearanceCheck(conductors, self.rules, ground)
        near = check.surroundings(source) if source and len(conductors.feature) else None
        found = check.run(near) if len(conductors.feature) else []
        for f in found:
            f["element"] = names[f["element"]]
            f["ends"] = [names[e["structure"]] | {"height_known": e["height_known"]} for e in f["ends"]]
            for s in f.get("suggestions", []):
                for place in (p for p in s["at"] if "structure" in p):
                    place["structure"] = names[place["structure"]]
                s["text"] = advice(s, f["voltage"])
            f |= {"span": span(f), "text": distance(f), "doubts": doubts(f, USUAL_HEIGHT)}
        found.sort(key=lambda f: (f["rule"] == THROUGH, bool(f["doubts"])))  # the surest ones first
        spans: dict[str, Counter[str]] = {}  # by feeder; high voltage belongs to none
        for feature, voltage in zip(conductors.feature.tolist(), conductors.voltage.tolist(), strict=True):
            spans.setdefault(names[feature]["feeder"], Counter())[[*VOLTAGES][voltage]] += 1
        report = {
            "scene": scene_id,
            "seconds": round(time.perf_counter() - started, 1),
            "spans": spans,
            "terrain": bool(ground),
            "surroundings": {"used": bool(near and near.tiles), "missing": near.missing if near else 0},
            "sources": {v: self.rules.sources[s] for v, s in self.rules.data["clearances"]["sources"].items()},
            "notes": self._notes(bool(near and near.tiles), terrain=bool(ground)),
            "findings": found,
        }
        log.info("clearances checked", scene_id=scene_id, feeder=feeder, seconds=report["seconds"], findings=len(found))
        return report

    def _rules(self, found: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The rules that are broken, in their own order, with how often, how often that is doubtful, and by how much at
        most."""
        table = self.rules.data["clearances"]
        texts = {name: row["text"] for name, row in table["ground"].items()}
        texts |= {name: table[name]["text"] for name in (BUILDING, THROUGH)}
        count, doubtful = Counter(f["rule"] for f in found), Counter(f["rule"] for f in found if f["doubts"])
        worst: dict[str, float] = {}
        for f in found:
            worst[f["rule"]] = max(f["short_m"], worst.get(f["rule"], 0.0))
        return [
            {"rule": n, "text": text, "findings": count[n], "doubtful": doubtful[n], "worst_m": worst[n]}
            for n, text in texts.items()
            if n in count
        ]

    def _notes(self, surroundings: bool, *, terrain: bool) -> list[str]:
        """What the distances rest on."""
        low, high = (self.rules.data["heat"][kind]["hot"] for kind in ("bare", "high"))
        notes = [
            f"Counted at the greatest sag, so lower than the lines are drawn: conductors at {low} °C, those of "
            f"high voltage at {high} °C",
            "Where a line hangs on its poles, and how much it sags, comes from construction standards",
        ]
        if terrain:
            notes.append(
                "The ground comes from an elevation model of about 30 m resolution, which is some metres too high near "
                "trees and houses"
            )
        else:
            notes.append("There is no elevation model for this place: the ground counts as even between two poles")
        notes.append(
            "Buildings, streets and railways are those of OpenStreetMap. A building without a known height counts as "
            f"{USUAL_HEIGHT:g} m high"
            if surroundings
            else "Without map data there are no buildings, and all ground counts as open ground"
        )
        return notes
