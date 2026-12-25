"""Set-of-Mark recognition with an ensemble vote.

Every numbered mark is classified by several independent readings: the whole sheet, plus overlapping full-
resolution tiles on large sheets, each repeated ``votes`` times spread over the configured models. Per mark the
weighted majority wins and the agreement becomes its confidence. Wiring claims from the model are voted the same
way and only used to cross-check the traced wires.
"""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from gridwright_vision import catalogue
from gridwright_vision.config import Settings
from gridwright_vision.image import Prepared
from gridwright_vision.ink import InkLayers, Mark, draw_marks
from gridwright_vision.vlm.client import Request, VisionClient, VisionError, is_local
from gridwright_vision.vlm.prompts import CLASSIFY_SCHEMA, SYSTEM, classify_text

log = logging.getLogger(__name__)


@dataclass
class SymbolReading:
    cls: str
    name: str | None = None
    text: str = ""
    normally_open: bool = False


@dataclass
class MarkReading:
    id: str
    kind: str  # symbol | text | other
    symbols: list[SymbolReading] = field(default_factory=list)
    confidence: float = 0.0


@dataclass
class LineReading:
    id: str
    is_busbar: bool
    label: str | None = None
    kv: float | None = None


@dataclass
class Reading:
    marks: dict[str, MarkReading] = field(default_factory=dict)
    lines: dict[str, LineReading] = field(default_factory=dict)
    connections: dict[frozenset[str], float] = field(default_factory=dict)  # pair -> share of readings
    missed: list[dict[str, Any]] = field(default_factory=list)
    title: str | None = None
    voltages_kv: list[float] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    calls: int = 0


@dataclass
class _Job:
    marks: list[Mark]  # marks to answer
    image: np.ndarray
    clean: np.ndarray
    tile: bool
    weight: float
    model: str
    temperature: float
    tag: str
    origin: tuple[int, int, int, int] = (0, 0, 0, 0)  # the region of the prepared image this job shows


def _crop(img: np.ndarray, box: tuple[int, int, int, int]) -> np.ndarray:
    return img[box[1] : box[3], box[0] : box[2]]


def _tiles(w: int, h: int, size: int, overlap: int) -> list[tuple[int, int, int, int]]:
    def starts(total: int) -> list[int]:
        if total <= size:
            return [0]
        n = int(np.ceil((total - overlap) / (size - overlap)))
        step = (total - size) / max(1, n - 1)
        return [round(i * step) for i in range(n)]

    return [(x, y, min(w, x + size), min(h, y + size)) for y in starts(h) for x in starts(w)]


def _shift(marks: list[Mark], dx: int, dy: int) -> list[Mark]:
    return [Mark(m.id, m.kind, (m.box[0] - dx, m.box[1] - dy, m.box[2] - dx, m.box[3] - dy), m.touches_wire) for m in marks]


def plan_jobs(prep: Prepared, layers: InkLayers, s: Settings) -> list[_Job]:
    w, h = prep.size
    marks = layers.marks
    votes = max(1, s.votes)
    jobs: list[_Job] = []

    def add(sel: list[Mark], image: np.ndarray, clean: np.ndarray, tile: bool, weight: float,
            origin: tuple[int, int, int, int] = (0, 0, w, h)) -> None:  # fmt: skip
        for v in range(max(votes, sum(1 for m in s.models if is_local(m)))):
            model = s.models[v % len(s.models)]
            if is_local(model) and v >= len(s.models):
                continue  # the local reader is deterministic: a repeat adds weight, not information
            temp = s.temperature if v < len(s.models) else max(s.temperature, 0.4)
            jobs.append(_Job(sel, image, clean, tile, weight, model, temp, f"v{v}", origin))

    tiled = max(w, h) > s.tile_px * 1.3 or len([m for m in marks if m.kind == "symbol"]) > 60
    whole = draw_marks(prep.color, marks)
    add(marks, whole, prep.color, False, 0.6 if tiled else 1.0)
    if tiled:
        big = max((max(m.box[2] - m.box[0], m.box[3] - m.box[1]) for m in marks if m.kind == "symbol"), default=0)
        overlap = int(min(s.tile_px // 2, max(200, big * 1.5)))
        for tb in _tiles(w, h, s.tile_px, overlap):
            x0, y0, x1, y1 = tb
            inside = [m for m in marks if x0 <= m.box[0] and m.box[2] <= x1 and y0 <= m.box[1] and m.box[3] <= y1]
            mine = [m for m in inside if m.kind == "symbol"]
            if not mine:
                continue
            local = _shift(inside, x0, y0)
            # marks cut by the tile edge are drawn grey for context
            cut = [m for m in marks if m not in inside and m.box[0] < x1 and m.box[2] > x0 and m.box[1] < y1 and m.box[3] > y0]
            image = draw_marks(_crop(prep.color, tb), local + _shift(cut, x0, y0), only={m.id for m in local})
            add(inside, image, _crop(prep.color, tb), True, 1.0, tb)
    return jobs


def _norm(s: str | None) -> str:
    return " ".join((s or "").upper().split())


def _local_meta(job: _Job, prep: Prepared, layers: InkLayers) -> dict[str, Any]:
    """What the local reader needs besides the image: the ink, the stroke and the writing, in job pixels."""
    x0, y0, x1, y1 = job.origin
    texts = [(b[0] - x0, b[1] - y0, b[2] - x0, b[3] - y0) for b in layers.text_boxes
             if x0 <= b[0] and b[2] <= x1 and y0 <= b[1] and b[3] <= y1]  # fmt: skip
    return {"ink": prep.ink[y0:y1, x0:x1], "stroke": prep.stroke, "texts": texts,
            "loose": [m.id for m in job.marks if m.kind == "symbol" and not m.touches_wire]}  # fmt: skip


def read_marks(prep: Prepared, layers: InkLayers, client: VisionClient, s: Settings) -> Reading:
    jobs = plan_jobs(prep, layers, s)

    def run(job: _Job) -> tuple[_Job, dict[str, Any] | None, str | None]:
        sym_ids = [m.id for m in job.marks if m.kind == "symbol"]
        line_ids = [m.id for m in job.marks if m.kind == "line"]
        local = is_local(job.model)
        images = [job.image, job.clean] if (s.send_clean_image or local) else [job.image]
        req = Request(
            name="classify",
            system=SYSTEM,
            text=classify_text(sym_ids, line_ids, tile=job.tile),
            images=images,
            schema=CLASSIFY_SCHEMA,
            model=job.model,
            temperature=job.temperature,
            tag=job.tag,
            meta={"marks": {m.id: (m.kind, m.box) for m in job.marks}, "tile": job.tile,
                  **(_local_meta(job, prep, layers) if local else {})},
        )
        try:
            return job, client.ask(req), None
        except VisionError as exc:
            return job, None, str(exc)

    with ThreadPoolExecutor(max_workers=min(8, len(jobs) or 1)) as pool:
        results = list(pool.map(run, jobs))
    reading = Reading(calls=len(jobs))
    ok = [(j, r) for j, r, err in results if r is not None]
    reading.failures = sorted({err for _, _, err in results if err})
    if not ok:
        raise VisionError("every vision call failed: " + "; ".join(reading.failures)[:800])

    # ---------------------------------------------------------------- vote
    coverage: dict[str, float] = defaultdict(float)
    kind_votes: dict[str, Counter] = defaultdict(Counter)
    seq_votes: dict[str, Counter] = defaultdict(Counter)
    detail: dict[tuple[str, tuple[str, ...]], list[tuple[float, list[dict[str, Any]]]]] = defaultdict(list)
    line_votes: dict[str, list[tuple[float, dict[str, Any]]]] = defaultdict(list)
    pair_votes: dict[frozenset[str], float] = defaultdict(float)
    pair_cover: dict[frozenset[str], float] = defaultdict(float)
    reported: dict[str, list[tuple[float, float]]] = defaultdict(list)  # mark -> (weight, reader's own confidence)
    titles: Counter = Counter()
    volts: Counter = Counter()
    for job, r in ok:
        ids = {m.id for m in job.marks}
        for mid in ids:
            coverage[mid] += job.weight
        for e in r.get("marks") or []:
            mid = str(e.get("id", "")).strip()
            if mid not in ids:
                continue
            kind = e.get("kind") if e.get("kind") in ("symbol", "text", "other") else "other"
            kind_votes[mid][kind] += job.weight
            if isinstance(e.get("confidence"), int | float):
                reported[mid].append((job.weight, min(1.0, max(0.0, float(e["confidence"])))))
            if kind == "symbol":
                syms = [x for x in (e.get("symbols") or []) if isinstance(x, dict)]
                seq = tuple(x.get("class") if x.get("class") in catalogue.SYMBOLS else "unknown" for x in syms) or ("unknown",)
                seq_votes[mid][seq] += job.weight
                detail[(mid, seq)].append((job.weight, syms))
        for e in r.get("lines") or []:
            if str(e.get("id")) in ids:
                line_votes[str(e["id"])].append((job.weight, e))
        sym_or_line = ids
        for a in sym_or_line:
            for b in sym_or_line:
                if a < b:
                    pair_cover[frozenset((a, b))] += job.weight
        for c in r.get("connections") or []:
            a, b = str(c.get("a", "")), str(c.get("b", ""))
            if a != b and a in ids and b in ids:
                pair_votes[frozenset((a, b))] += job.weight
        for m in r.get("missed") or []:
            reading.missed.append(m)
        if r.get("title"):
            titles[_norm(r["title"])] += job.weight
        for v in r.get("voltages_kv") or []:
            if isinstance(v, int | float) and v > 0:
                volts[float(v)] += job.weight

    for mid, kinds in kind_votes.items():
        kind, kw = kinds.most_common(1)[0]
        cover = max(coverage[mid], sum(kinds.values()))
        mr = MarkReading(mid, kind, confidence=round(kw / cover, 3))
        if kind == "symbol":
            seq, sw = seq_votes[mid].most_common(1)[0]
            mr.confidence = round(min(kw, sw) / cover, 3)
            entries = detail[(mid, seq)]
            for k, cls in enumerate(seq):
                names: Counter = Counter()
                texts: Counter = Counter()
                open_w = closed_w = 0.0
                for w, syms in entries:
                    x = syms[k] if k < len(syms) else {}
                    if x.get("name"):
                        names[str(x["name"]).strip()] += w
                    if x.get("text"):
                        texts[str(x["text"]).strip()] += w
                    if x.get("normally_open"):
                        open_w += w
                    else:
                        closed_w += w
                name = names.most_common(1)[0][0] if names else None
                # writing: the most agreed, ties to the longest (more complete reading)
                text = max(texts.items(), key=lambda t: (t[1], len(t[0])))[0] if texts else ""
                mr.symbols.append(SymbolReading(cls, name, text, open_w > closed_w))
        if reported.get(mid):  # readers that report their own certainty (the local reader) scale the agreement
            wsum = sum(w for w, _ in reported[mid])
            mr.confidence = round(mr.confidence * sum(w * c for w, c in reported[mid]) / wsum, 3)
        reading.marks[mid] = mr
    for lid, votes in line_votes.items():
        total = sum(w for w, _ in votes)
        bus_w = sum(w for w, e in votes if e.get("is_busbar"))
        labels = Counter(str(e["label"]).strip() for w, e in votes if e.get("label"))
        kvs = Counter(float(e["kv"]) for w, e in votes if isinstance(e.get("kv"), int | float))
        reading.lines[lid] = LineReading(
            lid, bus_w > total / 2, labels.most_common(1)[0][0] if labels else None,
            kvs.most_common(1)[0][0] if kvs else None,
        )  # fmt: skip
    for pair, wv in pair_votes.items():
        reading.connections[pair] = round(wv / max(pair_cover[pair], wv), 3)
    reading.title = titles.most_common(1)[0][0] if titles else None
    reading.voltages_kv = sorted(volts, reverse=True)
    return reading
