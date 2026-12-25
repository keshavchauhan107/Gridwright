"""OCR backends for the writing on a drawing (designations, ratings, bus labels).

The ink stage already finds every line of writing (``InkLayers.text_boxes``), so the OCR only has to *recognise*
each crop, not find text. Small writing is upscaled first (a light super-resolution step: bicubic to ~48 px glyph
height plus unsharp masking), and tall crops are tried in both 90-degree turns because labels of horizontal
feeders are often written vertically. Backends, all optional:

* ``rapidocr``  (rapidocr_onnxruntime, PP-OCR models on ONNX Runtime; pip-only, no system install) - default
* ``easyocr``   (CRAFT + CRNN, needs torch)
* ``paddleocr`` (PP-OCR on PaddlePaddle)
* ``tesseract`` (pytesseract + the Tesseract binary on PATH)
* ``none``      (no OCR: symbols are recognised but carry no names or ratings)
"""

from __future__ import annotations

import logging
from functools import cache
from typing import Protocol

import cv2
import numpy as np

log = logging.getLogger(__name__)
ORDER = ("rapidocr", "easyocr", "paddleocr", "tesseract")


class OCR(Protocol):
    name: str

    def read(self, crop: np.ndarray) -> tuple[str, float]: ...


def enhance(crop: np.ndarray, target_h: int = 48, pad: int = 8) -> np.ndarray:
    """Pad, upscale small writing to about ``target_h`` px and sharpen. Returns BGR."""
    if crop.ndim == 2:
        crop = cv2.cvtColor(crop, cv2.COLOR_GRAY2BGR)
    h = crop.shape[0]
    f = min(4.0, target_h / max(1, h)) if h < target_h * 0.8 else 1.0
    if f > 1.05:
        crop = cv2.resize(crop, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC)
        blur = cv2.GaussianBlur(crop, (0, 0), 1.2)
        crop = cv2.addWeighted(crop, 1.6, blur, -0.6, 0)
    return cv2.copyMakeBorder(crop, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=(255, 255, 255))


class _Base:
    name = "base"

    def _rec(self, img: np.ndarray) -> tuple[str, float]:  # pragma: no cover - backend specific
        raise NotImplementedError

    def read(self, crop: np.ndarray) -> tuple[str, float]:
        if crop.size == 0:
            return "", 0.0
        h, w = crop.shape[:2]
        tries = [crop]
        if h > w * 1.4:  # vertical writing
            tries = [cv2.rotate(crop, cv2.ROTATE_90_COUNTERCLOCKWISE), cv2.rotate(crop, cv2.ROTATE_90_CLOCKWISE)]
        best = ("", 0.0)
        for img in tries:
            try:
                got = self._rec(enhance(img))
            except Exception as exc:  # a backend failure must not stop the drawing
                log.warning("%s failed on a crop: %s", self.name, exc)
                continue
            if got[1] > best[1]:
                best = got
        return " ".join(best[0].split()), round(float(best[1]), 3)


class RapidOCR(_Base):
    name = "rapidocr"

    def __init__(self) -> None:
        from rapidocr_onnxruntime import RapidOCR as Engine

        self.engine = Engine()

    def _rec(self, img: np.ndarray) -> tuple[str, float]:
        res, _ = self.engine(img, use_det=False, use_cls=False, use_rec=True)
        if not res:
            return "", 0.0
        text, score = res[0][0], res[0][1]
        if score < 0.5:  # recognition alone failed: let the detector split a multi-word crop
            full, _ = self.engine(img)
            if full:
                full = sorted(full, key=lambda r: (r[0][0][1] // 20, r[0][0][0]))
                return " ".join(r[1] for r in full), float(np.mean([r[2] for r in full]))
        return text, float(score)


class EasyOCR(_Base):
    name = "easyocr"

    def __init__(self) -> None:
        import easyocr

        self.reader = easyocr.Reader(["en"], gpu=False, verbose=False)

    def _rec(self, img: np.ndarray) -> tuple[str, float]:
        res = self.reader.readtext(img, detail=1, paragraph=False)
        if not res:
            return "", 0.0
        res.sort(key=lambda r: (r[0][0][1] // 20, r[0][0][0]))
        return " ".join(r[1] for r in res), float(np.mean([r[2] for r in res]))


class PaddleOCR(_Base):
    name = "paddleocr"

    def __init__(self) -> None:
        from paddleocr import PaddleOCR as Engine

        self.engine = Engine(lang="en")

    def _rec(self, img: np.ndarray) -> tuple[str, float]:
        res = self.engine.ocr(img)
        lines = []
        for page in res or []:
            if isinstance(page, dict):  # PaddleOCR 3.x
                lines += list(zip(page.get("rec_texts", []), page.get("rec_scores", []), strict=False))
            else:  # 2.x: [[box, (text, score)], ...]
                lines += [(r[1][0], r[1][1]) for r in page or []]
        if not lines:
            return "", 0.0
        return " ".join(t for t, _ in lines), float(np.mean([s for _, s in lines]))


class Tesseract(_Base):
    name = "tesseract"

    def __init__(self) -> None:
        import pytesseract

        pytesseract.get_tesseract_version()  # raises when the binary is missing
        self.tess = pytesseract

    def _rec(self, img: np.ndarray) -> tuple[str, float]:
        d = self.tess.image_to_data(img, config="--psm 7", output_type=self.tess.Output.DICT)
        words = [(t, float(c)) for t, c in zip(d["text"], d["conf"], strict=False) if t.strip() and float(c) >= 0]
        if not words:
            return "", 0.0
        return " ".join(t for t, _ in words), float(np.mean([c for _, c in words])) / 100


class NoOCR:
    name = "none"

    def read(self, crop: np.ndarray) -> tuple[str, float]:
        return "", 0.0


_BACKENDS = {"rapidocr": RapidOCR, "easyocr": EasyOCR, "paddleocr": PaddleOCR, "tesseract": Tesseract}


@cache
def make_ocr(name: str = "auto") -> OCR:
    """``auto`` takes the first backend that loads, in ``ORDER``; an unknown or missing backend raises."""
    name = (name or "auto").lower()
    if name == "none":
        return NoOCR()
    if name != "auto":
        if name not in _BACKENDS:
            raise ValueError(f"unknown OCR backend {name!r}; choose from auto, none, {', '.join(ORDER)}")
        return _BACKENDS[name]()
    for n in ORDER:
        try:
            return _BACKENDS[n]()
        except Exception as exc:  # not installed
            log.debug("OCR backend %s unavailable: %s", n, exc)
    log.warning("no OCR backend installed (pip install 'gridwright_vision[ocr]'); writing will not be read")
    return NoOCR()
