"""Input loading and preprocessing: photo or scan -> flat, upright image plus a clean ink mask.

Steps (each logged in ``Prepared.steps``): EXIF orientation, PDF rasterising, resize to a working size, paper
perspective correction for photos, lighting flattening, binarising, speck removal, deskew.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

MAX_SIDE = 3200  # working resolution: larger sheets are scaled down
MIN_SIDE = 1400  # small images are scaled up so strokes survive thinning


@dataclass
class Prepared:
    color: np.ndarray  # BGR, upright and flattened geometry
    gray: np.ndarray  # lighting-flattened grey
    ink: np.ndarray  # bool, True where there is ink
    stroke: float  # typical stroke width in px
    steps: list[str] = field(default_factory=list)

    @property
    def size(self) -> tuple[int, int]:
        return self.ink.shape[1], self.ink.shape[0]


def load(path_or_bytes: str | Path | bytes, page: int = 0, dpi: int = 220) -> np.ndarray:
    """Read PNG/JPEG/WebP/TIFF/PDF into BGR."""
    data = path_or_bytes if isinstance(path_or_bytes, bytes) else Path(path_or_bytes).read_bytes()
    if data[:5] == b"%PDF-":
        try:
            import pypdfium2 as pdfium
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError("PDF input needs the 'pdf' extra: pip install gridwright_vision[pdf]") from exc
        pdf = pdfium.PdfDocument(data)
        pil = pdf[page].render(scale=dpi / 72).to_pil()
    else:
        Image.MAX_IMAGE_PIXELS = 900_000_000  # exported sheets are large; the file is the user's own drawing
    pil = ImageOps.exif_transpose(Image.open(io.BytesIO(data)))
    if pil.mode in ("RGBA", "LA", "PA") or (pil.mode == "P" and "transparency" in pil.info):
        rgba = pil.convert("RGBA")  # transparent drawings: put them on white paper, not black
        paper = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        pil = Image.alpha_composite(paper, rgba)
    pil = pil.convert("RGB")
    return cv2.cvtColor(np.asarray(pil), cv2.COLOR_RGB2BGR)


def _resize(img: np.ndarray, steps: list[str]) -> np.ndarray:
    h, w = img.shape[:2]
    side = max(h, w)
    if side > MAX_SIDE:
        f = MAX_SIDE / side
    elif side < MIN_SIDE:
        f = MIN_SIDE / side
    else:
        return img
    steps.append(f"resize x{f:.2f}")
    interp = cv2.INTER_AREA if f < 1 else cv2.INTER_CUBIC
    return cv2.resize(img, (round(w * f), round(h * f)), interpolation=interp)


def _order(pts: np.ndarray) -> np.ndarray:
    s, d = pts.sum(1), np.diff(pts, axis=1).ravel()
    return np.array([pts[s.argmin()], pts[d.argmin()], pts[s.argmax()], pts[d.argmax()]], dtype=np.float32)


def _paper(img: np.ndarray, steps: list[str]) -> np.ndarray:
    """Photo of a sheet: find the paper quadrilateral and warp it flat. Scans pass through unchanged."""
    h, w = img.shape[:2]
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    small = cv2.resize(gray, (w // 4, h // 4))
    edges = cv2.Canny(cv2.GaussianBlur(small, (5, 5), 0), 30, 90)
    edges = cv2.dilate(edges, np.ones((3, 3), np.uint8))
    contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    best = None
    for c in sorted(contours, key=cv2.contourArea, reverse=True)[:5]:
        approx = cv2.approxPolyDP(c, 0.02 * cv2.arcLength(c, True), True)
        area = cv2.contourArea(approx)
        if len(approx) == 4 and 0.35 * small.size < area < 0.97 * small.size:
            best = approx.reshape(4, 2).astype(np.float32) * 4
            break
    if best is None:
        return img
    quad = _order(best)
    wt = int(max(np.linalg.norm(quad[0] - quad[1]), np.linalg.norm(quad[3] - quad[2])))
    ht = int(max(np.linalg.norm(quad[0] - quad[3]), np.linalg.norm(quad[1] - quad[2])))
    dst = np.array([[0, 0], [wt - 1, 0], [wt - 1, ht - 1], [0, ht - 1]], dtype=np.float32)
    steps.append("paper perspective")
    return cv2.warpPerspective(img, cv2.getPerspectiveTransform(quad, dst), (wt, ht))


def _flatten(gray: np.ndarray) -> np.ndarray:
    """Divide by the estimated background so shadows and uneven light disappear."""
    k = max(31, (min(gray.shape) // 25) | 1)
    bg = cv2.morphologyEx(gray, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k)))
    bg = cv2.GaussianBlur(bg, (0, 0), k / 4)
    flat = cv2.divide(gray, np.maximum(bg, 1), scale=255)
    return np.clip(flat, 0, 255).astype(np.uint8)


def _binarise(flat: np.ndarray) -> np.ndarray:
    _, otsu = cv2.threshold(flat, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    block = max(25, (min(flat.shape) // 40) | 1)
    adaptive = cv2.adaptiveThreshold(flat, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, block, 12)
    ink = cv2.bitwise_and(otsu, adaptive)  # both must agree: removes paper texture and halo
    return ink > 0


def _despeckle(ink: np.ndarray, min_area: int) -> np.ndarray:
    n, labels, stats, _ = cv2.connectedComponentsWithStats(ink.astype(np.uint8), connectivity=8)
    keep = np.zeros(n, bool)
    keep[1:] = stats[1:, cv2.CC_STAT_AREA] >= min_area
    return keep[labels]


def stroke_width(ink: np.ndarray) -> float:
    dist = cv2.distanceTransform(ink.astype(np.uint8), cv2.DIST_L2, 3)
    ridge = dist[(dist > 0) & (dist >= cv2.dilate(dist, np.ones((3, 3), np.uint8)))]
    return float(max(1.0, 2 * np.median(ridge))) if ridge.size else 2.0


def _skew_angle(ink: np.ndarray) -> float:
    h, w = ink.shape
    lines = cv2.HoughLinesP(
        ink.astype(np.uint8) * 255, 1, np.pi / 720, threshold=80, minLineLength=max(h, w) // 12, maxLineGap=4
    )
    if lines is None:
        return 0.0
    angles = []
    for x0, y0, x1, y1 in lines.reshape(-1, 4):
        a = np.degrees(np.arctan2(y1 - y0, x1 - x0))
        a = (a + 45) % 90 - 45  # fold to the nearest axis
        if abs(a) < 15:
            angles.append(a)
    return float(np.median(angles)) if len(angles) >= 3 else 0.0


def prepare(img: np.ndarray, *, perspective: bool = True) -> Prepared:
    steps: list[str] = []
    img = _resize(img, steps)
    if perspective:
        img = _paper(img, steps)
    gray = _flatten(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY))
    ink = _binarise(gray)
    angle = _skew_angle(ink)
    if 0.3 < abs(angle) < 15:
        h, w = ink.shape
        m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
        img = cv2.warpAffine(img, m, (w, h), flags=cv2.INTER_CUBIC, borderValue=(255, 255, 255))
        gray = cv2.warpAffine(gray, m, (w, h), flags=cv2.INTER_CUBIC, borderValue=255)
        ink = _binarise(gray)
        steps.append(f"deskew {angle:.2f} deg")
    stroke = stroke_width(ink)
    ink = _despeckle(ink, max(6, int(stroke * stroke * 1.5)))
    steps.append(f"stroke {stroke:.1f}px")
    return Prepared(color=img, gray=gray, ink=ink, stroke=stroke, steps=steps)
