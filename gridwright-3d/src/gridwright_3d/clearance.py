"""Checks how far the conductors of a scene are from the ground and from buildings, and suggests what would help.

Counted is the distance of the hottest conductors, which hang lowest (``heat`` in the construction rules), to the ground
of the elevation model and to the buildings of OpenStreetMap. Both are approximate, and much of a scene is assumed: a
finding says where to look, not that something is wrong.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np

from gridwright_3d.geo import Floats, Frame
from gridwright_3d.nearby import close, counted, inside
from gridwright_3d.rules import Rules
from gridwright_3d.scene import SURFACES, Ints, Scene, Strung, columns
from gridwright_3d.surroundings import Surroundings, TileSource, around
from gridwright_3d.terrain import ElevationModel

VOLTAGES = {"lv": (0.0, 1.0), "mv": (1.0, 36.2), "hv": (36.2, math.inf)}  # above and up to that many kV
KINDS = ("bare", "compact", "multiplex", "high")  # keys of ``heat``
OPEN, BUILDING, THROUGH = "open", "building", "through"  # rules that the check names itself
_STEP, _FINE, _COARSE = 2.5, 1.0, 10.0  # metres between the points that are looked at: over the ground, near buildings,
# and to find out what there is around the lines
_LEAST = 0.01  # less than that is not too little
_RESERVE = 0.05  # that a suggestion gains more than needed
_ALONE = 1.5  # one end alone is raised if that takes at most so many times as much as raising both


@dataclass(frozen=True)
class Conductors:
    """What the check needs of a finished scene, kept with it: metres in the frame of the scene, heights over sea."""

    origin: Floats  # longitude and latitude of the frame
    # Of each span
    feature: Ints
    ends: Ints  # its two supports
    voltage: Ints  # number in VOLTAGES
    kv: Floats  # 0 if it is not known
    kind: Ints  # number in KINDS
    # Of each conductor, those of a span one after the other. Wires that only carry or protect others are left out
    span: Ints
    start: Floats
    stop: Floats
    sag: Floats
    # Of each support
    foot: Floats
    owner: Ints  # its feature
    pole: Ints  # 1 if it is a pole and not a lattice tower
    known: Ints  # 1 if its height is in the data
    length: Floats
    room: Floats  # that far, low voltage could hang higher

    @classmethod
    def of(cls, scene: Scene) -> Conductors:
        s = columns(scene.strung, Strung)
        count = np.array(s["number"], dtype=int)
        wire = np.repeat(np.array(s["first"], dtype=int), count) + counted(count)
        live = np.array([w.surface != SURFACES["steel"] for w in scene.wires], dtype=bool)[wire]
        used, span = np.unique(np.repeat(np.arange(len(count)), count)[live], return_inverse=True)
        curves, wire, supports = scene.curves, wire[live], scene.supports
        return cls(
            origin=np.array([scene.lon, scene.lat]),
            feature=np.array(s["feature"], dtype=int)[used],
            ends=np.array([s["a"], s["b"]], dtype=int).T[used],
            voltage=np.array([[*VOLTAGES].index(v) for v in s["voltage"]], dtype=int)[used],
            kv=np.array(s["kv"], dtype=float)[used],
            kind=np.array([KINDS.index(k) for k in s["kind"]], dtype=int)[used],
            span=span,
            start=curves.a[wire],
            stop=curves.b[wire],
            sag=curves.sag[wire],
            foot=np.array([(p.x, p.y, p.ground) for p in supports], dtype=float).reshape(-1, 3),
            owner=np.array([p.feature for p in supports], dtype=int),
            pole=np.array([p.is_pole and p.shape != "lattice" for p in supports], dtype=int),
            known=np.array(["pole.height" not in p.derived for p in supports], dtype=int),
            length=np.array([p.length for p in supports], dtype=float),
            room=np.array([p.room for p in supports], dtype=float),
        )

    def only(self, spans: Ints) -> Conductors:
        """The same with some of its spans, given by their numbers in order."""
        here = np.isin(self.span, spans)
        of_span = {n: getattr(self, n)[spans] for n in ("feature", "ends", "voltage", "kv", "kind")}
        of_conductor = {n: getattr(self, n)[here] for n in ("start", "stop", "sag")}
        return replace(self, span=np.searchsorted(spans, self.span[here]), **of_span, **of_conductor)

    def save(self, path: Path) -> None:
        np.savez(path, **{f.name: getattr(self, f.name) for f in fields(self)})

    @classmethod
    def load(cls, path: Path) -> Conductors:
        with np.load(path) as found:
            return cls(**{f.name: found[f.name] for f in fields(cls)})


class Points(NamedTuple):
    """Places along some lines, those of a line one after the other."""

    line: Ints
    share: Floats  # of the way from its start to its end
    at: Floats


class ClearanceCheck:
    def __init__(self, conductors: Conductors, rules: Rules, ground: ElevationModel | None) -> None:
        self.c = c = conductors
        self.rules, self.ground = rules, ground
        self.table: dict[str, Any] = rules.data["clearances"]
        self.frame = Frame(*c.origin.tolist())
        self.a, self.b = c.foot[c.ends[:, 0]], c.foot[c.ends[:, 1]]
        self.length = np.hypot(*(self.b - self.a)[:, :2].T)
        self.sag = c.sag.copy()
        for number, kind in enumerate(KINDS):
            rows = c.kind[c.span] == number
            self.sag[rows] = rules.hot_sag(kind, self.length[c.span[rows]], c.sag[rows])
        middle = (c.start[:, 2] + c.stop[:, 2]) / 2 - self.sag
        self.lowest = np.lexsort((middle, c.span))[_firsts(c.span)]  # conductor of each span
        kinds, which = np.unique(np.stack([c.voltage, c.kv], axis=1), axis=0, return_inverse=True)
        self.column = np.array([self._column(int(v), kv) for v, kv in kinds.tolist()], dtype=int)[which.ravel()]

    def _column(self, voltage: int, kv: float) -> int:
        """The column of the tables for a voltage. Without its value, the first one of its level."""
        low, high = [*VOLTAGES.values()][voltage]
        limits = self.table["up_to_kv"]
        level = [k for k, limit in enumerate(limits) if low < limit <= high]
        return next((k for k in level if kv <= limits[k]), level[-1])

    def surroundings(self, source: TileSource) -> Surroundings:
        """What there is around the lines."""
        lines = _along(self.a, self.b, np.zeros(len(self.a)), self.length, _COARSE)
        classes = {way: k for k, row in enumerate(self.table["ground"].values()) for way in row.get("ways", [])}
        return around(source, self.frame, lines.at[:, :2], classes)

    def run(self, near: Surroundings | None) -> list[dict[str, Any]]:
        """Of every span the worst place over the ground and the worst one near a building, if they are too close; those
        that are short of most first."""
        found = [*self._over_ground(near), *(self._near_buildings(near) if near else [])]
        return sorted(found, key=lambda f: -f["short_m"])

    # ------------------------------------------------------------------ over the ground
    def _over_ground(self, near: Surroundings | None) -> list[dict[str, Any]]:
        table, c, w = self.table["ground"], self.c, self.lowest
        p = _along(c.start[w], c.stop[w], self.sag[w], self.length, _STEP)
        even = self._even(p.line, p.share)
        floor = self._floor(p.at, even)
        least, names = np.array([row["least"] for row in table.values()]), list(table)
        place = np.full(len(p.line), names.index(OPEN))
        if near:
            half = np.array([row.get("half", 0.0) for row in table.values()])
            i, way, _ = close(p.at[:, :2], near.ways, half[near.place])
            here = near.place[way]
            order = np.argsort(least[here, self.column[p.line[i]]], kind="stable")
            place[i[order]] = here[order]  # where ways meet, the strictest is written last
        need = least[place, self.column[p.line]]
        distance = p.at[:, 2] - floor
        short = need - distance
        first = _firsts(p.line)
        worst = np.lexsort((-short, p.line))[first]
        ends = np.append(first, len(p.line))
        found = []
        for span in np.flatnonzero(short[worst] > _LEAST).tolist():
            k, rows = worst[span], slice(ends[span], ends[span + 1])
            found.append(
                self._finding(names[place[k]], p, k, span, float(short[k]))
                | {
                    "distance_m": round(float(distance[k]), 2),
                    "required_m": float(need[k]),
                    "ground_rise_m": round(float(floor[k] - even[k]), 2),
                    "suggestions": self._suggest(span, p.share[rows], floor[rows], need[rows], short[rows]),
                }
            )
        return found

    def _even(self, span: Ints, share: Floats) -> Floats:
        """Height of the straight line between the feet of the supports."""
        a, b = self.a[span, 2], self.b[span, 2]
        return np.asarray(a + (b - a) * share)

    def _floor(self, at: Floats, other: Floats) -> Floats:
        """Height of the ground; ``other`` where the elevation model has none."""
        if not self.ground:
            return other
        found = self.ground.at(*self.frame.to_lonlat(at[:, 0], at[:, 1]))
        return np.where(np.isnan(found), other, found)

    # ------------------------------------------------------------------ near buildings
    def _near_buildings(self, near: Surroundings) -> list[dict[str, Any]]:
        """Conductors beside and above buildings. Of low voltage the lowest one, as the others hang right above it; of
        high voltage the middle of the line."""
        c, level = self.c, np.array([*VOLTAGES])[self.c.voltage]
        w = np.concatenate([np.flatnonzero(level[c.span] == "mv"), self.lowest[level == "lv"]])
        s = np.flatnonzero(level == "hv")
        conductors = _along(c.start[w], c.stop[w], self.sag[w], self.length[c.span[w]], _FINE)
        middles = _along(self.a[s], self.b[s], np.zeros(len(s)), self.length[s], _STEP)
        return self._too_close(near, c.span[w], conductors) + self._too_close(near, s, middles)

    def _too_close(self, near: Surroundings, span: Ints, p: Points) -> list[dict[str, Any]]:
        """``span``: the one of each line in ``p``."""
        if not len(span) or not len(near.height):
            return []
        beside, above = np.array(self.table[BUILDING]["beside"]), np.array(self.table[BUILDING]["above"])
        reach = np.full(len(near.sides), beside[self.column[span]].max())
        i, side, away = close(p.at[:, :2], near.sides, reach)
        j, over = inside(p.at[:, :2], near.sides, near.owner)
        point, building = np.concatenate([i, j]), np.concatenate([near.owner[side], over])
        away = np.concatenate([away, np.zeros(len(j))])
        roof = np.arange(len(point)) >= len(i)  # the building is under the line, not beside it
        own = span[p.line[point]]
        beside, above = beside[self.column[own]], above[self.column[own]]
        foot = self._floor(near.centre[building], self._even(own, p.share[point]))
        higher = p.at[point, 2] - foot - near.height[building]
        short = np.where(roof & np.isfinite(above), above - higher, np.minimum(beside - away, above - higher))
        rows = np.flatnonzero(short > _LEAST)
        rows = rows[np.lexsort((higher[rows], -short[rows].round(2), own[rows]))]
        found = []
        for k in rows[_firsts(own[rows])].tolist():
            rule = THROUGH if roof[k] and math.isfinite(above[k]) and higher[k] < 0 else BUILDING
            finding = self._finding(rule, p, int(point[k]), int(own[k]), float(short[k]))
            finding |= {"distance_m": round(float(away[k]), 2), "required_m": float(beside[k])}
            finding["building_height_m"] = float(near.height[building[k]])
            if math.isfinite(above[k]):
                finding |= {"above_m": round(float(higher[k]), 2), "required_above_m": float(above[k])}
            found.append(finding)
        return found

    # ------------------------------------------------------------------ what a finding says
    def _finding(self, rule: str, p: Points, k: int, span: int, short: float) -> dict[str, Any]:
        c, ends = self.c, self.c.ends[span].tolist()
        east, north, _ = (self.b[span] - self.a[span]).tolist()
        return {
            "rule": rule,
            "element": int(c.feature[span]),
            "voltage": [*VOLTAGES][c.voltage[span]],
            "nominal_kv": float(c.kv[span]) or None,
            "ends": [{"structure": int(c.owner[i]), "height_known": bool(c.known[i])} for i in ends],
            "span_m": round(float(self.length[span]), 1),
            "from_start_m": round(float(p.share[k] * self.length[span]), 1),
            "direction_deg": round(math.degrees(math.atan2(east, north)) % 360, 1),  # clockwise from north
            "lonlat": self._lonlat(p.at[k]),
            "short_m": round(short, 2),
        }

    def _lonlat(self, at: Floats) -> list[float]:
        lon, lat = self.frame.to_lonlat(at[0], at[1])
        return [round(float(lon), 7), round(float(lat), 7)]

    # ------------------------------------------------------------------ what would help
    def _suggest(self, span: int, share: Floats, floor: Floats, need: Floats, short: Floats) -> list[dict[str, Any]]:
        """Ways to lift a conductor that hangs too low, the simplest first. Given are the points along its span: the
        ground there, the height over it that is needed, and what is missing."""
        c, ends = self.c, self.c.ends[span].tolist()
        level = [*VOLTAGES][c.voltage[span]]
        low = short > 0
        lift, weight = short[low] + _RESERVE, np.stack([1.0 - share[low], share[low]])

        def enough(raised: Floats) -> bool:
            """Is every point high enough if both ends are lifted by so much?"""
            return bool((raised @ weight >= lift).all())

        if level == "hv" or not all(c.pole[i] for i in ends):
            with np.errstate(divide="ignore"):
                alone = (lift / weight).max(axis=1)  # if only one of them is lifted
            both, near = float(lift.max()), int(alone.argmin())
            raised = {near: float(alone[near])} if alone[near] <= _ALONE * both else {0: both, 1: both}
            return [{"kind": "raise", "at": [self._at(ends[k], raise_m=_up(r)) for k, r in raised.items()]}]
        room = c.room[ends] if level == "lv" else np.zeros(2)
        found = []
        if enough(room):
            more = next(k / 10 for k in itertools.count(1) if enough(np.minimum(k / 10, room)))
            raised = np.minimum(more, room).tolist()
            at = [self._at(i, raise_m=_up(r)) for i, r in zip(ends, raised, strict=True) if r > 0]
            found.append({"kind": "attach_higher", "at": at})
        else:
            now = c.length[ends].round(2)
            if new := self._longer_poles(now.tolist(), lambda more: enough(room + more)):
                at = [
                    self._at(i, length_m=old, new_length_m=float(length))
                    for i, old, length in zip(ends, now.tolist(), new, strict=True)
                    if length > old
                ]
                found.append({"kind": "longer_poles", "at": at})
        if self._pole_between(span, share, floor, need):
            found.append({"kind": "pole_between", "at": [{"lonlat": self._lonlat((self.a[span] + self.b[span]) / 2)}]})
        return found

    def _at(self, support: int, **values: float) -> dict[str, Any]:
        return {"structure": int(self.c.owner[support]), "lonlat": self._lonlat(self.c.foot[support])} | values

    def _longer_poles(self, now: list[float], enough: Callable[[Floats], bool]) -> tuple[float, ...] | None:
        """The new lengths of two poles: as few new poles as possible, and the shortest ones that are enough."""
        lengths = self.table["pole_lengths"]
        gain = 1.0 - self.rules.data["poles"]["depth"]["per_length"]  # the longer a pole, the deeper it stands
        choices = []
        for new in itertools.product(*([old, *(n for n in lengths if n > old)] for old in now)):
            bought = [n for n, old in zip(new, now, strict=True) if n > old]
            choices.append((lengths[-1] in bought, len(bought), sum(bought), new))
        return next((new for *_, new in sorted(choices) if enough(gain * (np.array(new) - now))), None)

    def _pole_between(self, span: int, share: Floats, floor: Floats, need: Floats) -> bool:
        """Would one more pole in the middle be enough, on which the conductors hang as high as on the others?"""
        wire, half = self.lowest[span], self.length[span] / 2
        kind = KINDS[self.c.kind[span]]
        sag = self.rules.hot_sag(kind, half, np.asarray(self.rules.sag(kind, half)))
        first, last = self.c.start[wire, 2], self.c.stop[wire, 2]
        above = (first - self.a[span, 2] + last - self.b[span, 2]) / 2
        z = np.interp(share, [0.0, 0.5, 1.0], [first, np.interp(0.5, share, floor) + above, last])
        within = 2 * share % 1.0
        return bool((z - 4 * sag * within * (1 - within) - floor >= need).all())


def _along(start: Floats, stop: Floats, sag: Floats, length: Floats, step: float) -> Points:
    """Points on hanging lines, at most ``step`` metres from each other."""
    pieces = np.maximum(8, np.ceil(length / step)).astype(int)
    line = np.repeat(np.arange(len(pieces)), pieces + 1)
    share = counted(pieces + 1) / pieces[line]
    at = start[line] + (stop - start)[line] * share[:, None]
    at[:, 2] -= 4 * sag[line] * share * (1 - share)
    return Points(line, share, at)


def _firsts(groups: Ints) -> Ints:
    """Where each group begins in a sorted list."""
    return np.flatnonzero(np.diff(groups, prepend=-1))


def _up(metres: float) -> float:
    """To the next ten centimetres."""
    return math.ceil(metres * 10 - 1e-6) / 10
