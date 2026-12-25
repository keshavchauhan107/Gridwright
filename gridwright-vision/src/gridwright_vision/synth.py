"""Synthetic single-line diagrams with exact ground truth, for tests and for measuring the deterministic stages.

A drawing: grid source -> incomer breaker -> busbar -> N bays (breaker or isolator, transformer, load), a tie
with a normally-open switch between the first two bays (junction dots), and a capacitor spur that crosses a
neighbouring bay WITHOUT a dot (must stay unconnected). ``extras=True`` adds symbols the network has no device
for: a CT in the first bay's line and a surge arrester on a tap of the incomer. ``hand=True`` wobbles every stroke, uses a script font and
adds uneven lighting and sensor noise, like a phone photo of a sketch (geometry is kept, so the gold boxes stay
valid; rotation and perspective are tested separately).

``oracle(gold)`` answers classification requests like a perfect vision model would, from the ground truth, so a
pipeline run without any model measures exactly the CV + fusion + build stages.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

from gridwright_vision.build import build_network
from gridwright_vision.diagram import Box, Component, Diagram, Net, box_center
from gridwright_vision.vlm.client import Request


@dataclass
class Gold:
    diagram: Diagram
    texts: list[Box] = field(default_factory=list)
    busbar: Box | None = None
    bus_label: str = "11 kV BUS"

    def network(self, code: str = "SLD") -> dict[str, Any]:
        return build_network(self.diagram, feeder_code=code)[0]


class _Pen:
    def __init__(self, img: np.ndarray, rng: random.Random, hand: bool) -> None:
        self.img, self.rng, self.hand = img, rng, hand
        self.t = 3

    def line(self, p, q, t: int | None = None) -> None:
        t = t or self.t
        if not self.hand:
            cv2.line(self.img, p, q, (20, 20, 20), t, cv2.LINE_AA)
            return
        n = max(2, int(np.hypot(q[0] - p[0], q[1] - p[1]) // 25))
        dx, dy = q[0] - p[0], q[1] - p[1]
        length = max(1.0, float(np.hypot(dx, dy)))
        nx, ny = -dy / length, dx / length
        pts = []
        for i in range(n + 1):
            f = i / n
            off = 0 if i in (0, n) else self.rng.uniform(-1.6, 1.6)
            pts.append((int(p[0] + dx * f + nx * off), int(p[1] + dy * f + ny * off)))
        cv2.polylines(self.img, [np.array(pts, np.int32)], False, (25, 25, 25), t, cv2.LINE_AA)

    def circle(self, c, r) -> None:
        cv2.circle(self.img, c, r, (20, 20, 20), self.t, cv2.LINE_AA)

    def text(self, s: str, org) -> Box:
        font = cv2.FONT_HERSHEY_SCRIPT_SIMPLEX if self.hand else cv2.FONT_HERSHEY_SIMPLEX
        scale = 0.75
        (w, h), base = cv2.getTextSize(s, font, scale, 2)
        cv2.putText(self.img, s, org, font, scale, (30, 30, 30), 2, cv2.LINE_AA)
        return (org[0], org[1] - h, org[0] + w, org[1] + base)


def make_sld(seed: int = 0, n_bays: int = 4, *, hand: bool = False, tie: bool = True, spur: bool = True,
             extras: bool = False) -> tuple[np.ndarray, Gold]:  # fmt: skip
    rng = random.Random(seed)
    W, H = 1600, 1100
    img = np.full((H, W, 3), 255, np.uint8)
    pen = _Pen(img, rng, hand)
    comps: list[Component] = []
    drawing_only: list[Component] = []
    texts: list[Box] = []
    nets: dict[str, Net] = {}

    def net(nid: str, point, bus: bool = False, label: str | None = None, kv: float | None = None) -> str:
        nets.setdefault(nid, Net(nid, point, label, bus, kv))
        return nid

    def comp(cid: str, cls: str, box: Box, terms: list[str | None], name: str, text: str = "", no: bool = False) -> None:
        comps.append(Component(cid, cls, box, name, text or name, {}, no, terms, 1.0, "gold", [cid]))

    # source and incomer
    cx = 800
    pen.circle((cx, 90), 34)
    xs = np.linspace(cx - 20, cx + 20, 20)
    pen.line((cx, 124), (cx, 175))
    cv2.polylines(img, [np.array([(int(x), int(90 - 10 * np.sin((x - cx + 20) / 40 * 2 * np.pi))) for x in xs], np.int32)],
                  False, (20, 20, 20), 2, cv2.LINE_AA)  # fmt: skip
    texts.append(pen.text("GRID 33/11 kV", (cx + 50, 98)))
    cv2.rectangle(img, (cx - 18, 175), (cx + 18, 211), (20, 20, 20), 3)
    texts.append(pen.text("CB-IN", (cx + 34, 200)))
    pen.line((cx, 211), (cx, 270))
    comp("SRC", "source", (cx - 36, 54, cx + 36, 126), [net("n_src", (cx, 150))], "GRID", "GRID 33/11 kV")
    comp("CBIN", "breaker", (cx - 18, 175, cx + 18, 211), ["n_src", "n_bus"], "CB-IN")
    # busbar
    pen.line((150, 270), (1450, 270), 8)
    texts.append(pen.text("11 kV BUS", (160, 245)))
    net("n_bus", (800, 270), True, "11 kV BUS", 11.0)
    busbar = (150, 266, 1450, 274)

    bay_x = [int(x) for x in np.linspace(260, 1340, n_bays)]
    for i, x in enumerate(bay_x):
        a, b = f"n_a{i}", f"n_b{i}"
        net(a, (x, 420))
        net(b, (x, 600))
        pen.line((x, 270), (x, 340))
        if i % 3 == 2:  # isolator
            pen.line((x, 380), (x - 24, 346))
            texts.append(pen.text(f"ISO-{i + 1}", (x + 30, 368)))
            comp(f"SW{i}", "disconnector", (x - 26, 340, x + 4, 382), ["n_bus", a], f"ISO-{i + 1}")
            pen.line((x, 380), (x, 460))
        else:
            cv2.rectangle(img, (x - 18, 340), (x + 18, 376), (20, 20, 20), 3)
            texts.append(pen.text(f"CB-{i + 1}", (x + 30, 368)))
            comp(f"SW{i}", "breaker", (x - 18, 340, x + 18, 376), ["n_bus", a], f"CB-{i + 1}")
            pen.line((x, 376), (x, 460))
        pen.circle((x, 485), 25)
        pen.circle((x, 520), 25)
        kva = rng.choice([100, 250, 400, 630])
        texts.append(pen.text(f"DT-{i + 1}", (x + 34, 490)))
        texts.append(pen.text(f"{kva} kVA", (x + 34, 520)))
        comp(f"DT{i}", "transformer", (x - 26, 459, x + 26, 546), [a, b], f"DT-{i + 1}", f"DT-{i + 1} {kva} kVA")
        pen.line((x, 545), (x, 640))
        tri = np.array([(x - 15, 640), (x + 15, 640), (x, 672)], np.int32)
        cv2.fillPoly(img, [tri], (20, 20, 20))
        texts.append(pen.text(f"L-{i + 1}", (x + 26, 668)))
        comp(f"LD{i}", "load", (x - 15, 640, x + 15, 672), [b], f"L-{i + 1}")

    if tie and n_bays >= 2:
        x0, x1 = bay_x[0], bay_x[1]
        y, mx = 600, (bay_x[0] + bay_x[1]) // 2
        cv2.circle(img, (x0, y), 7, (20, 20, 20), -1)
        cv2.circle(img, (x1, y), 7, (20, 20, 20), -1)
        pen.line((x0, y), (mx - 22, y))
        pen.line((mx - 22, y), (mx + 14, y - 22))  # open blade
        cv2.circle(img, (mx + 22, y), 5, (20, 20, 20), 2)
        pen.line((mx + 27, y), (x1, y))
        texts.append(pen.text("NOP", (mx - 20, y + 40)))
        comp("TIE", "load_break_switch", (mx - 24, y - 24, mx + 28, y + 6), ["n_b0", "n_b1"], "NOP", "NOP", True)

    if spur and n_bays >= 3:
        xa, xb = bay_x[-1], bay_x[-2]
        xc, y = xb - 110, 420
        cv2.circle(img, (xa, y), 7, (20, 20, 20), -1)
        pen.line((xa, y), (xc, y))  # crosses bay n-2 without a dot
        pen.line((xc, y), (xc, 470))
        pen.line((xc - 22, 470), (xc + 22, 470))
        pen.line((xc - 22, 478), (xc + 22, 478))
        texts.append(pen.text("300 kVAr", (xc - 40, 512)))
        comp("CAP", "capacitor", (xc - 23, 467, xc + 23, 481), [f"n_a{n_bays - 1}"], "CAP", "CAP 300 kVAr")

    if extras:
        from gridwright_vision import glyphs

        x = bay_x[0]  # a CT threaded on the first bay's line: both sides stay one node
        box, _ = glyphs.current_transformer(pen, x, 402, 1.0)
        texts.append(pen.text("CT", (x - 62, 426)))
        drawing_only.append(Component("CT", "current_transformer", box, "CT", "CT", {}, False, ["n_a0", "n_a0"], 1.0,
                                      "gold", ["CT"]))  # fmt: skip
        xl = cx - 120  # a surge arrester on a tap of the incomer
        pen.line((cx, 150), (xl, 150))
        pen.line((xl, 150), (xl, 166))
        box, _ = glyphs.surge_arrester(pen, xl, 166, 1.0)
        texts.append(pen.text("LA", (xl - 62, 190)))
        drawing_only.append(Component("LA", "surge_arrester", box, "LA", "LA", {}, False, ["n_src"], 1.0, "gold", ["LA"]))

    if hand:
        h, w = img.shape[:2]
        shade = np.tile(np.linspace(0.86, 1.0, w)[None, :, None], (h, 1, 1))
        img = np.clip(img.astype(np.float32) * shade + rng.uniform(-6, 6), 0, 255).astype(np.uint8)
        noise = np.random.default_rng(seed).normal(0, 5, img.shape)
        img = np.clip(img + noise, 0, 255).astype(np.uint8)
    d = Diagram(width=W, height=H, components=comps, nets=list(nets.values()), voltages_kv=[33.0, 11.0], mode="gold",
                extras=drawing_only)  # fmt: skip
    return img, Gold(d, texts, busbar)


def oracle(gold: Gold, *, scale: tuple[float, float] = (1.0, 1.0)):
    """A perfect vision model for ``gold``. ``scale`` maps gold pixels to the prepared image (if resized)."""
    sx, sy = scale

    def to_img(b: Box) -> Box:
        return (int(b[0] * sx), int(b[1] * sy), int(b[2] * sx), int(b[3] * sy))

    comps = [(c, to_img(c.box)) for c in [*gold.diagram.components, *gold.diagram.extras] if c.box]
    texts = [to_img(b) for b in gold.texts]
    busbar = to_img(gold.busbar) if gold.busbar else None

    def overlap(a: Box, b: Box) -> int:
        return max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))

    def respond(req: Request) -> dict[str, Any]:
        if req.name == "critic":
            return {"patches": []}
        marks: dict[str, tuple[str, Box]] = req.meta["marks"]
        out_marks, lines = [], []
        owner: dict[str, str] = {}
        for mid, (kind, box) in marks.items():
            if kind == "line":
                is_bus = busbar is not None and overlap(box, busbar) > 0 and (box[2] - box[0]) > 300
                lines.append({"id": mid, "is_busbar": is_bus, "label": gold.bus_label if is_bus else None,
                              "kv": 11.0 if is_bus else None})  # fmt: skip
                continue
            inside = []
            for c, cb in comps:
                cx, cy = box_center(cb)
                if box[0] - 6 <= cx <= box[2] + 6 and box[1] - 6 <= cy <= box[3] + 6:
                    inside.append((c, cb))
            if inside:
                vertical = (box[3] - box[1]) >= (box[2] - box[0])
                inside.sort(key=lambda t: box_center(t[1])[1 if vertical else 0])
                for c, _ in inside:
                    owner[c.id] = mid
                out_marks.append({"id": mid, "kind": "symbol", "symbols": [
                    {"class": c.cls, "name": c.name, "text": c.text, "normally_open": c.normally_open} for c, _ in inside]})  # fmt: skip
            elif any(overlap(box, t) > 0 for t in texts):
                out_marks.append({"id": mid, "kind": "text", "symbols": []})
            else:
                out_marks.append({"id": mid, "kind": "other", "symbols": []})
        bus_mark = next((ln["id"] for ln in lines if ln["is_busbar"]), None)
        conns = []
        by_net: dict[str, list[str]] = {}
        for c in gold.diagram.components:
            for t in c.terminals:
                if t and c.id in owner:
                    by_net.setdefault(t, []).append(owner[c.id])
        for nid, ms in by_net.items():
            ms = sorted(set(ms))
            if gold.diagram.net(nid) and gold.diagram.net(nid).is_busbar and bus_mark:
                conns += [{"a": m, "b": bus_mark} for m in ms]
            else:
                conns += [{"a": a, "b": b} for i, a in enumerate(ms) for b in ms[i + 1 :]]
        return {"title": "SYNTHETIC SLD", "voltages_kv": [33, 11], "marks": out_marks, "lines": lines,
                "connections": conns, "missed": []}  # fmt: skip

    return respond
