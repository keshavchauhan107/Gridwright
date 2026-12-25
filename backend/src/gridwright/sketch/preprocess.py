"""Input validation and image preprocessing for hand-drawn SLDs (docs/sld-sketch-import.md, step 2).

* Accepts PNG, JPEG, WebP and PDF (pages rasterised with pypdfium2). The declared type must match the bytes.
* Photos of paper: the sheet is found and its perspective corrected; uneven lighting (shadows) is removed
  by dividing by an estimate of the background; small rotations are measured from the dominant line
  directions and corrected.
* The result keeps a clean grey image for the vision model and display, and a binary *ink* mask (ink = 255)
  for the wire geometry. Every step that changed the image is listed, so the transformation is traceable.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

from gridwright.core.errors import ValidationFailedError
from gridwright.sketch.geometry import stroke_width

MAX_FILE_BYTES = 15 * 1024 * 1024
MAX_PDF_PAGES = 5
MIN_SIDE, MAX_SIDE = 1000, 2400
_SIGNATURES: dict[str, tuple[bytes, ...]] = {
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/webp": (b"RIFF",),
    "application/pdf": (b"%PDF-",),
}
ACCEPTED_TYPES = tuple(_SIGNATURES)
Array = np.ndarray[Any, Any]


def sniff_type(data: bytes) -> str | None:
    for media_type, signatures in _SIGNATURES.items():
        if data.startswith(signatures) and (media_type != "image/webp" or data[8:12] == b"WEBP"):
            return media_type
    return None


def validate_upload(media_type: str, data: bytes, max_bytes: int = MAX_FILE_BYTES) -> str:
    """Check the file and return its media type (taken from the content when the declared one is generic)."""
    if not data:
        raise ValidationFailedError("The file is empty")
    if len(data) > max_bytes:
        raise ValidationFailedError(f"Files may be at most {max_bytes // (1024 * 1024)} MB")
    actual = sniff_type(data)
    if actual is None:
        raise ValidationFailedError("Unsupported file; use a PNG, JPEG or WebP image or a PDF")
    declared = (media_type or "").split(";")[0].strip().lower()
    if declared in ("image/jpg", "image/pjpeg"):
        declared = "image/jpeg"
    if (
        declared
        and declared not in ("application/octet-stream", "binary/octet-stream")
        and declared != actual
    ):
        raise ValidationFailedError(f"The file is not a valid {declared} file")
    return actual


def decode_pages(data: bytes, media_type: str, max_pages: int = MAX_PDF_PAGES) -> list[Array]:
    """BGR images of the input: one for an image, one per page (at most ``max_pages``) for a PDF."""
    if media_type == "application/pdf":
        return _pdf_pages(data, max_pages)
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)  # applies EXIF orientation
    if image is None:
        raise ValidationFailedError("The image could not be decoded")
    return [image]


def _pdf_pages(data: bytes, max_pages: int) -> list[Array]:
    import pypdfium2 as pdfium

    try:
        pdf = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:
        raise ValidationFailedError(f"The PDF could not be read: {exc}") from exc
    try:
        if len(pdf) == 0:
            raise ValidationFailedError("The PDF has no pages")
        pages = []
        for index in range(min(len(pdf), max_pages)):
            page = pdf[index]
            width, height = page.get_size()
            scale = min(200 / 72, 3000 / max(width, height, 1))
            bitmap = page.render(scale=scale)
            array = bitmap.to_numpy()
            pages.append(
                np.ascontiguousarray(array[:, :, :3])
                if array.ndim == 3
                else cv2.cvtColor(array, cv2.COLOR_GRAY2BGR)
            )
            page.close()
        return pages
    finally:
        pdf.close()


def page_count(data: bytes, media_type: str) -> int:
    if media_type != "application/pdf":
        return 1
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(data)
    try:
        return len(pdf)
    finally:
        pdf.close()


@dataclass
class Prepared:
    """A preprocessed drawing. ``gray`` is for the vision model and display; ``ink`` (ink = 255) for geometry."""

    gray: Array
    ink: Array
    steps: list[str] = field(default_factory=list)
    rotation_deg: float = 0.0
    scale: float = 1.0
    stroke_px: float = 3.0

    @property
    def size(self) -> tuple[int, int]:
        return int(self.gray.shape[1]), int(self.gray.shape[0])


def preprocess(image: Array) -> Prepared:
    steps: list[str] = []
    gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    warped = _paper_perspective(gray)
    if warped is not None:
        gray = warped
        steps.append("perspective corrected to the paper sheet")
    gray, scale = _resize(gray)
    if scale != 1.0:
        steps.append(f"resized x{scale:.2f}")
    gray = _flatten_lighting(gray)
    steps.append("lighting flattened")
    ink = _binarise(gray)
    steps.append("binarised (adaptive threshold, specks removed)")
    angle = _skew_angle(ink)
    if abs(angle) >= 0.3:
        gray = _rotate(gray, angle, 255)
        ink = _rotate(ink, angle, 0)
        steps.append(f"deskewed by {angle:.1f} degrees")
    else:
        angle = 0.0
    return Prepared(
        gray=gray, ink=ink, steps=steps, rotation_deg=angle, scale=scale, stroke_px=stroke_width(ink)
    )


def _resize(gray: Array) -> tuple[Array, float]:
    longest = max(gray.shape[:2])
    scale = 1.0
    if longest > MAX_SIDE:
        scale = MAX_SIDE / longest
    elif longest < MIN_SIDE:
        scale = MIN_SIDE / longest
    if scale == 1.0:
        return gray, 1.0
    interpolation = cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC
    return cv2.resize(gray, None, fx=scale, fy=scale, interpolation=interpolation), scale


def _paper_perspective(gray: Array) -> Array | None:
    """When the photo shows a sheet of paper on a darker background, warp the sheet to a rectangle."""
    h, w = gray.shape[:2]
    small_scale = 800 / max(h, w) if max(h, w) > 800 else 1.0
    small = cv2.resize(gray, None, fx=small_scale, fy=small_scale) if small_scale != 1.0 else gray
    blur = cv2.GaussianBlur(small, (5, 5), 0)
    _, mask = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    contour = max(contours, key=cv2.contourArea)
    area = cv2.contourArea(contour)
    total = small.shape[0] * small.shape[1]
    if not 0.3 * total < area < 0.95 * total:
        return None
    quad = cv2.approxPolyDP(contour, 0.02 * cv2.arcLength(contour, True), True)
    if len(quad) != 4 or not cv2.isContourConvex(quad):
        return None
    pts = quad.reshape(4, 2).astype(np.float32) / small_scale
    s, d = pts.sum(axis=1), np.diff(pts, axis=1).ravel()
    ordered = np.array([pts[s.argmin()], pts[d.argmin()], pts[s.argmax()], pts[d.argmax()]], np.float32)
    width = int(max(np.linalg.norm(ordered[0] - ordered[1]), np.linalg.norm(ordered[3] - ordered[2])))
    height = int(max(np.linalg.norm(ordered[0] - ordered[3]), np.linalg.norm(ordered[1] - ordered[2])))
    if width < 200 or height < 200:
        return None
    target = np.array([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]], np.float32)
    matrix = cv2.getPerspectiveTransform(ordered, target)
    return cv2.warpPerspective(gray, matrix, (width, height), borderValue=255)


def _flatten_lighting(gray: Array) -> Array:
    """Divide by the background (ink removed by dilation, then smoothed): removes shadows and gradients."""
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15))
    background = cv2.medianBlur(cv2.dilate(gray, kernel), 21)
    flat = cv2.divide(gray, background, scale=255)
    return cv2.normalize(flat, flat, 0, 255, cv2.NORM_MINMAX)


def _binarise(gray: Array) -> Array:
    block = max(15, (min(gray.shape[:2]) // 40) | 1)
    ink = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, block, 12)
    # Remove specks (paper grain, JPEG noise) smaller than a few pen dots.
    count, labels, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    min_area = max(12, int(gray.shape[0] * gray.shape[1] * 4e-6))
    keep = np.zeros(count, np.uint8)
    keep[1:] = (stats[1:, cv2.CC_STAT_AREA] >= min_area).astype(np.uint8) * 255
    ink = keep[labels]
    # Bridge pinholes in pen strokes.
    return cv2.morphologyEx(ink, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)))


def _skew_angle(ink: Array) -> float:
    """Dominant deviation of long lines from horizontal/vertical, in degrees (positive = counter-clockwise)."""
    min_len = max(ink.shape[:2]) // 12
    lines = cv2.HoughLinesP(ink, 1, np.pi / 360, threshold=80, minLineLength=min_len, maxLineGap=6)
    if lines is None:
        return 0.0
    angles, weights = [], []
    for x0, y0, x1, y1 in lines.reshape(-1, 4):  # (N, 1, 4) in OpenCV 4, (N, 4) in OpenCV 5
        a = math.degrees(math.atan2(y1 - y0, x1 - x0))
        a = (a + 45) % 90 - 45  # fold onto [-45, 45): horizontal and vertical lines agree
        if abs(a) <= 15:
            angles.append(a)
            weights.append(math.hypot(x1 - x0, y1 - y0))
    if len(angles) < 3:
        return 0.0
    order = np.argsort(angles)
    cumulative = np.cumsum(np.array(weights)[order])
    median = float(np.array(angles)[order][np.searchsorted(cumulative, cumulative[-1] / 2)])
    return median


def _rotate(image: Array, angle: float, border: int) -> Array:
    h, w = image.shape[:2]
    matrix = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    interpolation = cv2.INTER_NEAREST if border == 0 else cv2.INTER_LINEAR
    return cv2.warpAffine(image, matrix, (w, h), flags=interpolation, borderValue=border)


def encode_png(image: Array) -> bytes:
    ok, buffer = cv2.imencode(".png", image)
    if not ok:
        raise ValidationFailedError("Image could not be encoded")
    return bytes(buffer)


def encode_jpeg(image: Array, quality: int = 85) -> bytes:
    ok, buffer = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise ValidationFailedError("Image could not be encoded")
    return bytes(buffer)
