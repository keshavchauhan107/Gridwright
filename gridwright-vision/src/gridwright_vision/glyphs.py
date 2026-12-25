"""Symbol drawers: one per detectable catalogue class, for synthetic training sheets.

There is no public dataset of single-line diagrams, so the detector is trained on drawings generated here (the
"synthetic symbol library" approach of the literature): every symbol is drawn in a vertical feeder, top terminal
at ``y`` and centred on ``x``, at scale ``s``, with the same pen as ``synth.py`` (clean CAD strokes or wobbly
hand strokes). Each drawer returns the symbol's exact box and the y where the wire continues below it (``None``
for one-terminal symbols, which end the feeder). The box is the ground truth the detector learns.
"""

from __future__ import annotations

from collections.abc import Callable

import cv2
import numpy as np

from gridwright_vision.diagram import Box

INK = (20, 20, 20)
Drawer = Callable[["object", int, int, float], tuple[Box, int | None]]


def _r(v: float) -> int:
    return int(round(v))


def _letter(pen, s: str, c: tuple[int, int], size: float) -> None:
    font = cv2.FONT_HERSHEY_SCRIPT_SIMPLEX if pen.hand else cv2.FONT_HERSHEY_SIMPLEX
    scale = size / 22
    (w, h), _ = cv2.getTextSize(s, font, scale, 2)
    cv2.putText(pen.img, s, (c[0] - w // 2, c[1] + h // 2), font, scale, INK, 2, cv2.LINE_AA)


def source(pen, x: int, y: int, s: float) -> tuple[Box, int | None]:
    r = _r(32 * s)
    cy = y + r
    pen.circle((x, cy), r)
    xs = np.linspace(x - r * 0.6, x + r * 0.6, 24)
    pts = [(int(v), int(cy - r * 0.3 * np.sin((v - x + r * 0.6) / (1.2 * r) * 2 * np.pi))) for v in xs]
    cv2.polylines(pen.img, [np.array(pts, np.int32)], False, INK, 2, cv2.LINE_AA)
    return (x - r - 2, y - 2, x + r + 2, y + 2 * r + 2), y + 2 * r


def breaker(pen, x: int, y: int, s: float, letter: str | None = None) -> tuple[Box, int | None]:
    h = _r(36 * s)
    for p, q in (((x - h // 2, y), (x + h // 2, y)), ((x + h // 2, y), (x + h // 2, y + h)),
                 ((x + h // 2, y + h), (x - h // 2, y + h)), ((x - h // 2, y + h), (x - h // 2, y))):  # fmt: skip
        pen.line(p, q)
    if letter:
        _letter(pen, letter, (x, y + h // 2), h * 0.55)
    return (x - h // 2 - 2, y - 2, x + h // 2 + 2, y + h + 2), y + h


def recloser(pen, x, y, s):
    return breaker(pen, x, y, s, "R")


def disconnector(pen, x: int, y: int, s: float, tip: str | None = None) -> tuple[Box, int | None]:
    h = _r(42 * s)
    pen.line((x - _r(7 * s), y), (x + _r(7 * s), y))  # fixed contact
    pen.line((x, y + h), (x - _r(24 * s), y + _r(6 * s)))  # blade hinged at the bottom
    if tip == "circle":
        cv2.circle(pen.img, (x, y + _r(5 * s)), max(3, _r(5 * s)), INK, 2, cv2.LINE_AA)
    elif tip == "S":
        _letter(pen, "S", (x + _r(14 * s), y + h // 2), 14 * s)
    return (x - _r(26 * s), y - 3, x + _r(22 * s) if tip == "S" else x + _r(9 * s), y + h + 2), y + h


def load_break_switch(pen, x, y, s):
    return disconnector(pen, x, y, s, "circle")


def sectionaliser(pen, x, y, s):
    return disconnector(pen, x, y, s, "S")


def fuse(pen, x: int, y: int, s: float) -> tuple[Box, int | None]:
    w, h = _r(8 * s), _r(40 * s)
    for p, q in (((x - w, y), (x + w, y)), ((x + w, y), (x + w, y + h)), ((x + w, y + h), (x - w, y + h)),
                 ((x - w, y + h), (x - w, y)), ((x, y), (x, y + h))):  # fmt: skip
        pen.line(p, q)
    return (x - w - 2, y - 2, x + w + 2, y + h + 2), y + h


def transformer(pen, x: int, y: int, s: float) -> tuple[Box, int | None]:
    r = _r(24 * s)
    pen.circle((x, y + r), r)
    pen.circle((x, y + _r(2.4 * r)), r)
    return (x - r - 2, y - 2, x + r + 2, y + _r(3.4 * r) + 2), y + _r(3.4 * r)


def current_transformer(pen, x: int, y: int, s: float) -> tuple[Box, int | None]:
    r = _r(11 * s)
    pen.line((x, y), (x, y + 2 * r + _r(10 * s)))  # the line runs through the coil
    pen.circle((x, y + r + _r(5 * s)), r)
    return (x - r - 2, y + _r(5 * s) - 2, x + r + 2, y + 2 * r + _r(5 * s) + 2), y + 2 * r + _r(10 * s)


def load(pen, x: int, y: int, s: float) -> tuple[Box, int | None]:
    w, h = _r(15 * s), _r(30 * s)
    cv2.fillPoly(pen.img, [np.array([(x - w, y), (x + w, y), (x, y + h)], np.int32)], INK)
    return (x - w - 1, y - 1, x + w + 1, y + h + 1), None


def capacitor(pen, x: int, y: int, s: float) -> tuple[Box, int | None]:
    w, g = _r(22 * s), max(6, _r(8 * s))
    pen.line((x - w, y), (x + w, y))
    pen.line((x - w, y + g), (x + w, y + g))
    return (x - w - 2, y - 3, x + w + 2, y + g + 3), None


def earth(pen, x: int, y: int, s: float) -> tuple[Box, int | None]:
    g = max(6, _r(7 * s))
    for k, w in enumerate((22, 14, 6)):
        pen.line((x - _r(w * s), y + k * g), (x + _r(w * s), y + k * g))
    return (x - _r(22 * s) - 2, y - 3, x + _r(22 * s) + 2, y + 2 * g + 3), None


def _lettered_circle(pen, x: int, y: int, s: float, letter: str, r0: float = 26) -> tuple[Box, int | None]:
    r = _r(r0 * s)
    pen.circle((x, y + r), r)
    _letter(pen, letter, (x, y + r), r * 0.9)
    return (x - r - 2, y - 2, x + r + 2, y + 2 * r + 2), None


def generator(pen, x, y, s):
    return _lettered_circle(pen, x, y, s, "G")


def motor(pen, x, y, s):
    return _lettered_circle(pen, x, y, s, "M")


def relay(pen, x, y, s):
    return _lettered_circle(pen, x, y, s, pen.rng.choice(["50", "51", "87", "21"]), 20)


def voltage_transformer(pen, x: int, y: int, s: float) -> tuple[Box, int | None]:
    r = _r(12 * s)
    pen.circle((x, y + r), r)
    pen.circle((x, y + _r(2.5 * r)), r)
    return (x - r - 2, y - 2, x + r + 2, y + _r(3.5 * r) + 2), None


def surge_arrester(pen, x: int, y: int, s: float) -> tuple[Box, int | None]:
    w, h = _r(9 * s), _r(26 * s)
    for p, q in (((x - w, y), (x + w, y)), ((x + w, y), (x + w, y + h)), ((x + w, y + h), (x - w, y + h)),
                 ((x - w, y + h), (x - w, y))):  # fmt: skip
        pen.line(p, q)
    pen.line((x, y + _r(4 * s)), (x, y + h - _r(8 * s)))  # arrow inside
    cv2.fillPoly(pen.img, [np.array([(x - _r(4 * s), y + h - _r(10 * s)), (x + _r(4 * s), y + h - _r(10 * s)),
                                     (x, y + h - _r(3 * s))], np.int32)], INK)  # fmt: skip
    pen.line((x, y + h), (x, y + h + _r(8 * s)))
    g = max(5, _r(5 * s))
    for k, ww in enumerate((14, 8)):
        pen.line((x - _r(ww * s), y + h + _r(8 * s) + k * g), (x + _r(ww * s), y + h + _r(8 * s) + k * g))
    return (x - _r(14 * s) - 2, y - 2, x + _r(14 * s) + 2, y + h + _r(8 * s) + g + 3), None


def meter(pen, x: int, y: int, s: float) -> tuple[Box, int | None]:
    w, h = _r(26 * s), _r(22 * s)
    for p, q in (((x - w, y), (x + w, y)), ((x + w, y), (x + w, y + h)), ((x + w, y + h), (x - w, y + h)),
                 ((x - w, y + h), (x - w, y))):  # fmt: skip
        pen.line(p, q)
    _letter(pen, "kWh", (x, y + h // 2), h * 0.6)
    return (x - w - 2, y - 2, x + w + 2, y + h + 2), None


def rmu(pen, x: int, y: int, s: float) -> tuple[Box, int | None]:
    w, h = _r(60 * s), _r(44 * s)
    for p, q in (((x - w, y), (x + w, y)), ((x + w, y), (x + w, y + h)), ((x + w, y + h), (x - w, y + h)),
                 ((x - w, y + h), (x - w, y))):  # fmt: skip
        pen.line(p, q)
    _letter(pen, "RMU", (x, y + h // 2), h * 0.45)
    for dx in (-w // 2, w // 2):  # extra ways leaving the bottom
        pen.line((x + dx, y + h), (x + dx, y + h + _r(16 * s)))
    return (x - w - 2, y - 2, x + w + 2, y + h + 2), y + h


# two-terminal (in the line) and one-terminal (end of a feeder) drawers, by catalogue class
SERIES: dict[str, Drawer] = {
    "source": source, "breaker": breaker, "recloser": recloser, "disconnector": disconnector,
    "load_break_switch": load_break_switch, "sectionaliser": sectionaliser, "fuse": fuse,
    "transformer": transformer, "current_transformer": current_transformer, "rmu": rmu,
}  # fmt: skip
ENDS: dict[str, Drawer] = {
    "load": load, "capacitor": capacitor, "earth": earth, "generator": generator, "motor": motor,
    "relay": relay, "voltage_transformer": voltage_transformer, "surge_arrester": surge_arrester, "meter": meter,
}  # fmt: skip
# the detector's class list, in a fixed order (YOLO class ids)
DETECT_CLASSES: tuple[str, ...] = (*SERIES, *ENDS)
