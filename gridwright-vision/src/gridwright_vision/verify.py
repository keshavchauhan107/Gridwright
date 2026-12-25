"""Render-and-critique: show the model the original next to our reconstruction and let it list mistakes.

Several critics run independently; a patch is applied only when ``critic_votes`` of them propose the same one, so
a single hallucinating critic cannot damage a good reading. ``disconnect`` never cuts a traced wire (geometry is
trusted over the model); it is reported for review instead.
"""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from gridwright_vision import catalogue
from gridwright_vision.config import Settings
from gridwright_vision.diagram import Diagram, Issue
from gridwright_vision.image import Prepared
from gridwright_vision.ink import InkLayers, draw_marks
from gridwright_vision.recognise import MarkReading, Reading, SymbolReading
from gridwright_vision.render import render_diagram
from gridwright_vision.vlm.client import Request, VisionClient, VisionError
from gridwright_vision.vlm.prompts import CRITIC_SCHEMA, SYSTEM, critic_text


def _key(p: dict[str, Any]) -> tuple:
    op = p.get("op")
    mark = str(p.get("mark", ""))
    if op == "set_class":
        return (op, mark, int(p.get("index") or 0), p.get("class"))
    if op == "set_open":
        return (op, mark, int(p.get("index") or 0), bool(p.get("value")))
    if op in ("connect", "disconnect"):
        return (op, *sorted((mark, str(p.get("other", "")))))
    return ("?",)


def critique(
    prep: Prepared, layers: InkLayers, d: Diagram, reading: Reading, client: VisionClient, s: Settings, rnd: int
) -> tuple[list[dict[str, Any]], list[Issue]]:
    original = draw_marks(prep.color, layers.marks)
    recon = render_diagram(d)
    k = max(1, s.critic_votes)
    reqs = [
        Request(name="critic", system=SYSTEM, text=critic_text(), images=[original, recon], schema=CRITIC_SCHEMA,
                model=s.models[i % len(s.models)], temperature=s.temperature if i < len(s.models) else 0.4,
                tag=f"r{rnd}c{i}", meta={"diagram": d})  # fmt: skip
        for i in range(k)
    ]

    def run(req: Request) -> dict[str, Any] | None:
        try:
            return client.ask(req)
        except VisionError:
            return None

    with ThreadPoolExecutor(max_workers=k) as pool:
        results = [r for r in pool.map(run, reqs) if r is not None]
    votes: Counter = Counter()
    example: dict[tuple, dict[str, Any]] = {}
    for r in results:
        seen = set()
        for p in r.get("patches") or []:
            key = _key(p)
            if key[0] == "?" or key in seen:
                continue
            seen.add(key)
            votes[key] += 1
            example.setdefault(key, p)
    need = min(k, len(results)) if results else k + 1
    applied: list[dict[str, Any]] = []
    issues: list[Issue] = []
    for key, n in votes.items():
        p = example[key]
        if n < need:
            if n >= 1 and len(results) > 1:
                issues.append(Issue("critic_doubt", f"{n}/{len(results)} critics: {key[0]} {key[1:]} — "
                                    f"{p.get('reason', '')}", refs=[str(x) for x in key[1:3]], severity="info"))  # fmt: skip
            continue
        if _apply(key, reading):
            applied.append({"round": rnd, "patch": list(key), "reason": p.get("reason", ""), "votes": n})
        if key[0] == "disconnect":
            issues.append(Issue("critic_disconnect", f"Critics say marks {key[1]} and {key[2]} are not wired: "
                                f"{p.get('reason', '')}", refs=[key[1], key[2]], severity="warning"))  # fmt: skip
    return applied, issues


def _apply(key: tuple, reading: Reading) -> bool:
    op = key[0]
    if op == "set_class":
        _, mark, idx, cls = key
        if cls not in catalogue.SYMBOLS:
            return False
        mr = reading.marks.get(mark)
        if mr is None:
            return False
        if mr.kind != "symbol" or not mr.symbols:
            reading.marks[mark] = MarkReading(mark, "symbol", [SymbolReading(cls)], confidence=0.5)
            return True
        if idx < len(mr.symbols) and mr.symbols[idx].cls != cls:
            mr.symbols[idx].cls = cls
            mr.confidence = min(mr.confidence, 0.6)
            return True
        return False
    if op == "set_open":
        _, mark, idx, value = key
        mr = reading.marks.get(mark)
        if mr and idx < len(mr.symbols) and mr.symbols[idx].normally_open != value:
            mr.symbols[idx].normally_open = value
            return True
        return False
    if op == "connect":
        pair = frozenset(key[1:])
        if reading.connections.get(pair, 0) < 1.0:
            reading.connections[pair] = 1.0
            return True
    if op == "disconnect":
        pair = frozenset(key[1:])
        if pair in reading.connections:
            reading.connections[pair] = 0.0
    return False
