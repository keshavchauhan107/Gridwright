"""Synthetic training data for the symbol detector, written in YOLO format.

Public SLD datasets are rare, so (following the literature) training sheets are generated: a busbar with
feeders hanging from it, each a chain of symbols with written designations and ratings. Classes are drawn
**balanced** (the least-used class is preferred), so rare symbols such as arresters, CTs and reclosers are as
frequent as breakers. Half the sheets are hand-drawn style with uneven lighting and noise; some are turned 90
degrees so the detector also learns horizontal feeders. The full feeder drawings of ``synth.make_sld`` are mixed in.

    gridwright-vision dataset -o data/symbols -n 600      # -> data/symbols/data.yaml, images/, labels/
    gridwright-vision train data/symbols/data.yaml        # needs the 'detect' extra (ultralytics)
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from gridwright_vision import catalogue, glyphs
from gridwright_vision.diagram import Box
from gridwright_vision.synth import _Pen, make_sld


@dataclass
class Sheet:
    image: np.ndarray
    boxes: list[tuple[str, Box]]  # (catalogue class, box)
    texts: list[tuple[str, Box]]  # (written text, box): ground truth for OCR checks


def _label(cls: str, rng: random.Random) -> list[str]:
    syn = [w for w in catalogue.SYMBOLS[cls].synonyms if len(w) <= 6 and " " not in w] or [cls[:3].upper()]
    name = f"{rng.choice(syn)}{rng.choice(['-', '', ' '])}{rng.randint(1, 24)}"
    extra = {
        "transformer": [f"{rng.choice([63, 100, 160, 250, 400, 630, 1000])} kVA", "11/0.433 kV"],
        "breaker": [f"{rng.choice([400, 630, 800, 1250])}A"],
        "capacitor": [f"{rng.choice([150, 300, 600])} kVAr"],
        "load": [f"{rng.choice([50, 100, 200])} kVA"],
        "generator": [f"{rng.choice([100, 500])} kW"],
        "current_transformer": [f"{rng.choice([200, 300, 400])}/5A"],
        "load_break_switch": ["N/O"] if rng.random() < 0.3 else [],
    }.get(cls, [])
    return [name, *rng.sample(extra, k=min(len(extra), rng.randint(0, len(extra))))]


def _pick(pool: dict[str, glyphs.Drawer], counts: dict[str, int], rng: random.Random) -> str:
    low = min(counts[c] for c in pool)  # balanced: only the least-used classes (+1) are candidates
    choice = rng.choice([c for c in pool if counts[c] <= low + 1])
    counts[choice] += 1
    return choice


def _photo(img: np.ndarray, rng: random.Random, seed: int) -> np.ndarray:
    h, w = img.shape[:2]
    a, b = rng.uniform(0.8, 0.92), 1.0
    shade = np.tile(np.linspace(a, b, w)[None, :, None], (h, 1, 1))
    if rng.random() < 0.5:
        shade = shade[:, ::-1]
    img = np.clip(img.astype(np.float32) * shade + rng.uniform(-8, 8), 0, 255)
    img = img + np.random.default_rng(seed).normal(0, rng.uniform(2, 7), img.shape)
    out = np.clip(img, 0, 255).astype(np.uint8)
    if rng.random() < 0.4:
        out = cv2.GaussianBlur(out, (3, 3), 0)
    return out


def make_sheet(seed: int, counts: dict[str, int] | None = None, *, hand: bool | None = None) -> Sheet:
    rng = random.Random(seed)
    counts = counts if counts is not None else dict.fromkeys(glyphs.DETECT_CLASSES, 0)
    hand = rng.random() < 0.5 if hand is None else hand
    W, H = rng.randint(1400, 2000), rng.randint(1000, 1400)
    img = np.full((H, W, 3), 255, np.uint8)
    pen = _Pen(img, rng, hand)
    pen.t = rng.choice([2, 3, 3, 4])
    boxes: list[tuple[str, Box]] = []
    texts: list[tuple[str, Box]] = []
    series = {k: v for k, v in glyphs.SERIES.items() if k != "source"}

    def labels(cls: str, box: Box) -> None:
        y = box[1] + 18
        for t in _label(cls, rng):
            texts.append((t, pen.text(t, (box[2] + rng.randint(8, 18), y))))
            y += 28

    bus_y = rng.randint(150, 230)
    x_left, x_right = rng.randint(60, 160), W - rng.randint(60, 160)
    if rng.random() < 0.6:  # source above the bus
        sx = rng.randint(x_left + 200, x_right - 200)
        s = rng.uniform(0.8, 1.2)
        box, bottom = glyphs.source(pen, sx, max(20, bus_y - 110), s)
        counts["source"] += 1
        boxes.append(("source", box))
        texts.append(("GRID 33/11 kV", pen.text("GRID 33/11 kV", (box[2] + 10, box[1] + 30))))
        pen.line((sx, bottom), (sx, bus_y))
    pen.line((x_left, bus_y), (x_right, bus_y), rng.choice([pen.t, 6, 8, 10]))
    texts.append(("11 kV BUS", pen.text("11 kV BUS", (x_left + 10, bus_y - 14))))
    n = rng.randint(4, 8)
    xs = np.linspace(x_left + 90, x_right - 160, n)
    drawers = {**series, **glyphs.ENDS}
    for x in (int(v + rng.uniform(-15, 15)) for v in xs):
        y = bus_y
        for slot in range(4):
            # each slot takes the globally least-used class; an end symbol (load, earth, ...) closes the feeder
            seg = rng.randint(30, 70)
            room = y + seg + 220 < H - 40
            pool = drawers if room and slot < 3 else glyphs.ENDS
            if y + seg + 120 > H - 20:
                break
            cls = _pick(pool, counts, rng)
            pen.line((x, y), (x, y + seg))
            box, bottom = drawers[cls](pen, x, y + seg, rng.uniform(0.75, 1.35))
            boxes.append((cls, box))
            labels(cls, box)
            if bottom is None:
                break
            y = bottom
    if hand:
        img = _photo(img, rng, seed)
    if rng.random() < 0.3:  # horizontal feeders
        img = cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
        rot = lambda b: (H - b[3], b[0], H - b[1], b[2])  # noqa: E731
        boxes = [(c, rot(b)) for c, b in boxes]
        texts = [(t, rot(b)) for t, b in texts]
    return Sheet(img, boxes, texts)


def feeder_sheet(seed: int) -> Sheet:
    """A full ``synth.make_sld`` drawing as a training sheet (realistic context: ties, spurs, crossings)."""
    rng = random.Random(seed)
    img, gold = make_sld(seed, 3 + seed % 5, hand=rng.random() < 0.5)
    boxes = [(c.cls, c.box) for c in gold.diagram.components if c.box and c.cls in glyphs.DETECT_CLASSES]
    return Sheet(img, boxes, [])


def yolo_lines(sheet: Sheet) -> list[str]:
    h, w = sheet.image.shape[:2]
    out = []
    for cls, (x0, y0, x1, y1) in sheet.boxes:
        x0, y0, x1, y1 = max(0, x0), max(0, y0), min(w, x1), min(h, y1)
        if x1 <= x0 or y1 <= y0:
            continue
        k = glyphs.DETECT_CLASSES.index(cls)
        out.append(f"{k} {(x0 + x1) / 2 / w:.6f} {(y0 + y1) / 2 / h:.6f} {(x1 - x0) / w:.6f} {(y1 - y0) / h:.6f}")
    return out


def write_yolo(out: str | Path, n: int = 600, *, seed: int = 0, val_frac: float = 0.15,
               feeder_frac: float = 0.2) -> dict[str, int]:  # fmt: skip
    """Write ``n`` sheets as a YOLO dataset (``data.yaml``, ``images/{train,val}``, ``labels/{train,val}``).
    Returns the number of boxes per class."""
    out = Path(out)
    counts = dict.fromkeys(glyphs.DETECT_CLASSES, 0)
    for split in ("train", "val"):
        (out / "images" / split).mkdir(parents=True, exist_ok=True)
        (out / "labels" / split).mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    n_val = max(1, round(n * val_frac)) if n > 1 else 0
    for i in range(n):
        if rng.random() < feeder_frac:
            sheet = feeder_sheet(seed + i)
            for c, _ in sheet.boxes:
                counts[c] += 1
        else:
            sheet = make_sheet(seed + i, counts)
        split = "val" if i < n_val else "train"
        stem = f"sheet_{seed + i:05d}"
        cv2.imwrite(str(out / "images" / split / f"{stem}.jpg"), sheet.image, [cv2.IMWRITE_JPEG_QUALITY, 92])
        (out / "labels" / split / f"{stem}.txt").write_text("\n".join(yolo_lines(sheet)) + "\n", encoding="utf-8")
    names = "\n".join(f"  {k}: {c}" for k, c in enumerate(glyphs.DETECT_CLASSES))
    (out / "data.yaml").write_text(
        f"# gridwright-vision synthetic symbols ({n} sheets, seed {seed})\npath: {out.resolve().as_posix()}\n"
        f"train: images/train\nval: images/val\nnames:\n{names}\n", encoding="utf-8")  # fmt: skip
    return counts
