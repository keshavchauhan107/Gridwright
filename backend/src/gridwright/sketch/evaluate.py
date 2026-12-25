"""Evaluation of sketch recognition against hand-made golden networks (docs/sld-sketch-import.md, step 0).

A dataset folder holds drawings and their truth::

    feeder-07.jpg
    feeder-07.golden.json   {"symbols": [{"id": "CB1", "symbol": "breaker", "box": [x0, y0, x1, y1]}, ...],
                             "connections": [["GRID", "CB1"], ["CB1", "BUS"], ...]}

Boxes are pixels of the *preprocessed* image (the review panel's "Cleaned" view). ``connections`` lists pairs of
symbol ids that are wired together (directly or through wires and junctions).

Measured per drawing and in total: symbol precision / recall (same type, IoU >= 0.5), connection precision /
recall (pairs of matched symbols sharing a connectivity node), how many connections were confirmed vs only
proposed, and the number of open issues. Accuracy targets are set once a baseline exists, not before.
"""

from __future__ import annotations

import json
from itertools import combinations
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from gridwright.sketch.ir import BBox, ConnStatus, SketchIR

IOU_MATCH = 0.5


class GoldenSymbol(BaseModel):
    id: str
    symbol: str
    box: tuple[float, float, float, float]

    @property
    def bbox(self) -> BBox:
        x0, y0, x1, y1 = self.box
        return BBox(x0=x0, y0=y0, x1=x1, y1=y1)


class Golden(BaseModel):
    symbols: list[GoldenSymbol]
    connections: list[tuple[str, str]] = Field(default_factory=list)


class Score(BaseModel):
    name: str = ""
    symbols_true: int = 0
    symbols_found: int = 0
    symbols_matched: int = 0
    connections_true: int = 0
    connections_found: int = 0
    connections_matched: int = 0
    confirmed: int = 0
    proposed: int = 0
    open_issues: int = 0

    @staticmethod
    def _ratio(a: int, b: int) -> float:
        return round(a / b, 3) if b else 1.0

    @property
    def symbol_precision(self) -> float:
        return self._ratio(self.symbols_matched, self.symbols_found)

    @property
    def symbol_recall(self) -> float:
        return self._ratio(self.symbols_matched, self.symbols_true)

    @property
    def connection_precision(self) -> float:
        return self._ratio(self.connections_matched, self.connections_found)

    @property
    def connection_recall(self) -> float:
        return self._ratio(self.connections_matched, self.connections_true)

    def add(self, other: Score) -> Score:
        fields = [f for f in Score.model_fields if f != "name"]
        return Score(name="total", **{f: getattr(self, f) + getattr(other, f) for f in fields})

    def report(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "symbol_precision": self.symbol_precision,
            "symbol_recall": self.symbol_recall,
            "connection_precision": self.connection_precision,
            "connection_recall": self.connection_recall,
            "confirmed": self.confirmed,
            "proposed": self.proposed,
            "open_issues": self.open_issues,
        }


def _match_symbols(golden: Golden, ir: SketchIR) -> dict[str, str]:
    """Golden symbol id -> IR equipment id (greedy by IoU, same type)."""
    pairs = []
    for g in golden.symbols:
        for e in ir.equipment:
            if e.bbox is not None and e.symbol == g.symbol:
                iou = g.bbox.iou(e.bbox)
                if iou >= IOU_MATCH:
                    pairs.append((iou, g.id, e.id))
    matched: dict[str, str] = {}
    used: set[str] = set()
    for _, gid, eid in sorted(pairs, reverse=True):
        if gid not in matched and eid not in used:
            matched[gid] = eid
            used.add(eid)
    return matched


def _connected_pairs(ir: SketchIR) -> set[frozenset[str]]:
    members: dict[str, set[str]] = {}
    for terminal_id, conn in ir.terminal_nodes().items():
        members.setdefault(conn.node_id, set()).add(terminal_id.rsplit(".T", 1)[0])
    pairs: set[frozenset[str]] = set()
    for eqs in members.values():
        pairs |= {frozenset(p) for p in combinations(sorted(eqs), 2)}
    return pairs


def score(golden: Golden, ir: SketchIR, name: str = "") -> Score:
    matched = _match_symbols(golden, ir)
    found_pairs = _connected_pairs(ir)
    true_pairs = {
        frozenset((matched[a], matched[b])) for a, b in golden.connections if a in matched and b in matched
    }
    reachable = {frozenset(p) for p in found_pairs if set(p) <= set(matched.values())}
    return Score(
        name=name,
        symbols_true=len(golden.symbols),
        symbols_found=len(ir.equipment),
        symbols_matched=len(matched),
        connections_true=len(golden.connections),
        connections_found=len(reachable),
        connections_matched=len(true_pairs & found_pairs),
        confirmed=sum(1 for c in ir.connections if c.status is ConnStatus.CONFIRMED),
        proposed=sum(1 for c in ir.connections if c.status is ConnStatus.PROPOSED),
        open_issues=len(ir.open_issues()),
    )


def load_dataset(folder: Path) -> list[tuple[Path, Golden]]:
    out = []
    for golden_file in sorted(folder.glob("*.golden.json")):
        stem = golden_file.name[: -len(".golden.json")]
        image = next(
            (
                p
                for p in folder.glob(f"{stem}.*")
                if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".pdf")
            ),
            None,
        )
        if image is not None:
            out.append((image, Golden.model_validate(json.loads(golden_file.read_text(encoding="utf-8")))))
    return out
