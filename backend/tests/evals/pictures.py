"""What the user shows to the camera in the camera sets (docs/voice-agent.md section 14), as a laptop's camera sees it: a plate or
a note on a desk, tilted, unevenly lit and a little soft. ``clip_*`` are the camera's last seconds the way the browser sends
them: six numbered frames of a pen that moves over a plan."""

from __future__ import annotations

import base64

import cv2
import numpy as np

W, H = 1280, 720
PRINTED, WRITTEN = cv2.FONT_HERSHEY_SIMPLEX, cv2.FONT_HERSHEY_SCRIPT_COMPLEX
_SHEETS: dict[str, tuple[int, list[str]]] = {  # what is on it, in which hand
    "plate_250": (
        PRINTED,
        ["TRANSFORMER  3 PH  50 Hz", "250 kVA", "HV 11000 V   LV 433 V", "SERIAL NO 48213"],
    ),
    "plate_100": (PRINTED, ["OIL FILLED TRANSFORMER", "RATING 100 kVA", "11 / 0.433 kV   Dyn11", "SR. 7160"]),
    "plate_breaker": (PRINTED, ["VACUUM CIRCUIT BREAKER", "12 kV   630 A", "25 kA  3 s", "MFD 2019"]),
    "note_load": (WRITTEN, ["new load", "40 kVA"]),
    "note_size": (WRITTEN, ["change it to", "100 kVA"]),
}
_BLURRED = {"blurred": "plate_250", "blurred_note": "note_load"}  # held too close, or moved
_PLACES = {"SCHOOL": (330, 170), "MARKET": (900, 170), "PUMP HOUSE": (330, 560), "HOSPITAL": (900, 560)}
_TRACED = {"clip_north": 235, "clip_south": 485}  # along which of the plan's two roads the pen goes


def picture(name: str) -> str:
    """The JPEG as a data URL."""
    if name in _TRACED:
        image = _clip(_TRACED[name])
    else:
        font, lines = _SHEETS[_BLURRED.get(name, name)]
        image = _on_desk(_sheet(font, lines))
        if name in _BLURRED:
            image = cv2.GaussianBlur(image, (0, 0), 24)
    ok, jpeg = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 85])
    assert ok
    return "data:image/jpeg;base64," + base64.b64encode(jpeg.tobytes()).decode("ascii")


def _sheet(font: int, lines: list[str]) -> np.ndarray:
    metal = font == PRINTED
    sheet = np.full((420, 800, 3), (176, 180, 182) if metal else (232, 240, 244), np.uint8)
    if metal:
        cv2.rectangle(sheet, (12, 12), (787, 407), (70, 70, 70), 3)
    for i, line in enumerate(lines):
        scale = (1.4 if metal else 2.4) * (1.3 if i == 1 else 1.0)
        width = cv2.getTextSize(line, font, scale, 3)[0][0]
        at = (40, 90 + i * 92 if metal else 150 + i * 150)
        cv2.putText(sheet, line, at, font, scale * min(1.0, 720 / width), (40, 36, 34), 3, cv2.LINE_AA)
    return sheet


def _on_desk(sheet: np.ndarray) -> np.ndarray:
    rng = np.random.default_rng(3)
    h, w = sheet.shape[:2]
    here = np.array([[0, 0], [w, 0], [w, h], [0, h]], np.float32)
    seen = np.array([[250, 170], [1010, 120], [1045, 560], [225, 590]], np.float32)
    tilt = cv2.getPerspectiveTransform(here, seen)
    paper = cv2.warpPerspective(sheet, tilt, (W, H))
    there = cv2.warpPerspective(np.full((h, w), 255, np.uint8), tilt, (W, H))
    image = np.where(there[..., None] > 0, paper, np.full((H, W, 3), (62, 84, 104), np.uint8))
    light = np.linspace(1.08, 0.72, W)[None, :, None]  # a window on the left
    lit = cv2.GaussianBlur(image, (0, 0), 1.1).astype(np.float64) * light + rng.normal(0, 5, image.shape)
    return np.asarray(lit.clip(0, 255), np.uint8)


def _clip(road: int) -> np.ndarray:
    plan = np.full((H, W, 3), (228, 236, 240), np.uint8)
    for y in _TRACED.values():
        cv2.line(plan, (80, y), (1200, y), (120, 120, 120), 10)
    for place, (x, y) in _PLACES.items():
        cv2.rectangle(plan, (x - 150, y - 45), (x + 150, y + 35), (60, 60, 60), 3)
        cv2.putText(plan, place, (x - 135, y + 10), PRINTED, 1.3, (40, 36, 34), 3, cv2.LINE_AA)
    frames = []
    for i in range(6):
        frame = plan.copy()
        tip = (130 + i * 200, road)
        cv2.line(frame, tip, (tip[0] + 70, tip[1] + 150), (150, 70, 30), 26)  # a blue pen
        cv2.circle(frame, tip, 13, (150, 70, 30), -1)
        small = cv2.resize(frame, (W // 2, H // 2), interpolation=cv2.INTER_AREA)
        cv2.rectangle(small, (0, 0), (46, 46), (0, 0, 0), -1)
        cv2.putText(small, str(i + 1), (11, 35), PRINTED, 1.1, (255, 255, 255), 2, cv2.LINE_AA)
        frames.append(small)
    return np.vstack([np.hstack(frames[:3]), np.hstack(frames[3:])])
