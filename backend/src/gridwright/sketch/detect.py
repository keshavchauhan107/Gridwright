"""Symbol and text recognition for hand-drawn SLDs (docs/sld-sketch-import.md, step 3).

``SymbolDetector`` is the seam between recognition and the rest of the pipeline. Today's implementation is
``VlmDetector``: a vision-language model (OpenRouter, ``vision`` role) returns the symbols with boxes, the text it
reads and the connections it believes in, as strict JSON. A trained detector (YOLOX / RT-DETR on the reviewed
sketches) can implement the same protocol later; the fusion step treats every detector's output as evidence,
never as verified topology.

Coordinates: the model reports boxes on a 0..1000 grid of the image it was shown; they are converted to pixels
of the preprocessed image (the coordinate system of the IR). Boxes are then tightened against the ink.
"""

from __future__ import annotations

import asyncio
import base64
import json
import math
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

import cv2
import numpy as np
from pydantic import BaseModel, Field, ValidationError

from gridwright.core.errors import DependencyUnavailableError
from gridwright.core.logging import get_logger
from gridwright.llm.gateway import LLMClient, parse_arguments
from gridwright.llm.partial_json import ArrayItems, salvage
from gridwright.sketch.catalogue import UNKNOWN, Catalogue
from gridwright.sketch.ir import BBox
from gridwright.sketch.preprocess import encode_jpeg

log = get_logger(__name__)
Array = np.ndarray[Any, Any]
PROMPT_VERSION = "sld-vlm-2026.10.2"
GRID = 1000.0


class DetectedSymbol(BaseModel):
    id: str
    symbol: str
    bbox: BBox
    confidence: float = Field(default=0.5, ge=0, le=1)
    label: str | None = None
    text: str | None = None


class DetectedText(BaseModel):
    text: str
    bbox: BBox | None = None
    confidence: float = Field(default=0.5, ge=0, le=1)


class DetectedLink(BaseModel):
    """The model's belief that two symbols are wired together (evidence, not topology)."""

    a: str
    b: str
    confidence: float = Field(default=0.5, ge=0, le=1)


class DetectionResult(BaseModel):
    symbols: list[DetectedSymbol] = Field(default_factory=list)
    texts: list[DetectedText] = Field(default_factory=list)
    links: list[DetectedLink] = Field(default_factory=list)
    feeder_name: str | None = None
    voltage_kv: float | None = None
    notes: list[str] = Field(default_factory=list)
    detector: str = "static"
    model: str | None = None
    prompt_version: str | None = None
    usage: dict[str, int] = Field(default_factory=dict)


class ReviewRemark(BaseModel):
    message: str
    element_ids: list[str] = Field(default_factory=list)
    severity: str = "warning"


SymbolSink = Callable[[DetectedSymbol], Awaitable[None]]  # each symbol as soon as it is read (live view)


class SymbolDetector(Protocol):
    name: str

    async def detect(
        self, image: Array, catalogue: Catalogue, on_symbol: SymbolSink | None = None
    ) -> DetectionResult: ...


class StaticDetector:
    """Returns a fixed result (tests, evaluations, re-running fusion on stored detections)."""

    name = "static"

    def __init__(self, result: DetectionResult) -> None:
        self.result = result

    async def detect(
        self, image: Array, catalogue: Catalogue, on_symbol: SymbolSink | None = None
    ) -> DetectionResult:
        result = self.result.model_copy(deep=True)
        if on_symbol is not None:
            for s in result.symbols:
                await on_symbol(s)
        return result


# =============================================================================================== VLM
def _schema(catalogue: Catalogue) -> dict[str, Any]:
    box = {"type": "array", "items": {"type": "number"}, "description": "[x0, y0, x1, y1] on a 0-1000 grid"}
    nullable_str = {"type": ["string", "null"]}
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["symbols", "links", "texts", "feeder_name", "voltage_kv", "notes"],
        "properties": {
            "symbols": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["id", "symbol", "box", "confidence", "label", "text"],
                    "properties": {
                        "id": {"type": "string"},
                        "symbol": {"type": "string", "enum": [*catalogue.keys(), UNKNOWN]},
                        "box": box,
                        "confidence": {"type": "number"},
                        "label": nullable_str,
                        "text": nullable_str,
                    },
                },
            },
            "links": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["a", "b", "confidence"],
                    "properties": {
                        "a": {"type": "string"},
                        "b": {"type": "string"},
                        "confidence": {"type": "number"},
                    },
                },
            },
            "texts": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["text", "box", "confidence"],
                    "properties": {
                        "text": {"type": "string"},
                        "box": {"anyOf": [box, {"type": "null"}]},
                        "confidence": {"type": "number"},
                    },
                },
            },
            "feeder_name": nullable_str,
            "voltage_kv": {"type": ["number", "null"]},
            "notes": {"type": "array", "items": {"type": "string"}},
        },
    }


def _system_prompt(catalogue: Catalogue) -> str:
    symbols = "\n".join(
        f"- {key}: {s.label}. {s.description} Written as: {', '.join(s.synonyms[:6]) or '-'}."
        for key, s in catalogue.symbols.items()
    )
    return f"""You read single-line diagrams (SLDs) of electrical networks: hand-drawn sketches, printed sheets and
photographs of substation boards, from 11 kV feeders to 132/33 kV substations. The image may be one part (tile)
of a larger sheet; symbols cut by its edge are listed with the part that is visible.
List every electrical symbol you can see, with a tight box around the symbol only (not its wires or text),
on a 0-1000 grid of the image (x to the right, y down). Symbol types:
{symbols}
- unknown: a symbol you cannot classify.

Rules:
- List every instance, even when the same bay is drawn many times (each isolator, breaker, CT, arrester and
  earth switch of every bay is its own symbol). A busbar box is a thin strip along the bar only.
- Give each symbol a short id (S1, S2, ...). `label` is its name or number as written (e.g. DT-3, RMU-2, CB1),
  `text` is everything written next to it (ratings such as 25 kVA, 11/0.433 kV, 300 sq mm, 630 A, 450 m, NOP).
- A labelled line segment (cable or overhead line with a size or length written on it) is a symbol of type
  cable or overhead_line; box the label and the part of the line it describes.
- `links` lists pairs of symbols joined by a wire. Two lines that cross without a dot are NOT joined.
  Only list links you can follow on the drawing; never assume one.
- `confidence` is 0..1: how sure you are about the type (symbols) or the wire (links).
- `texts` lists other text on the sheet (title, feeder name, notes) with its box.
- `feeder_name` and `voltage_kv` only when written on the drawing; otherwise null.
- `notes`: anything unclear (illegible text, a smudge, a line that may or may not touch).
Do not invent symbols, values or wires. Answer with the JSON object only."""


def _box(raw: Any, width: int, height: int) -> BBox | None:
    if not isinstance(raw, list | tuple) or len(raw) != 4:
        return None
    try:
        x0, y0, x1, y1 = (float(v) for v in raw)
    except (TypeError, ValueError):
        return None
    if any(math.isnan(v) for v in (x0, y0, x1, y1)):
        return None
    x0, x1 = sorted((x0, x1))
    y0, y1 = sorted((y0, y1))
    sx, sy = width / GRID, height / GRID
    box = BBox(
        x0=max(0.0, x0 * sx),
        y0=max(0.0, y0 * sy),
        x1=min(float(width), x1 * sx),
        y1=min(float(height), y1 * sy),
    )
    return box if box.width >= 2 and box.height >= 2 else None


def _clamp(value: Any, default: float = 0.5) -> float:
    try:
        return min(1.0, max(0.0, float(value)))
    except (TypeError, ValueError):
        return default


def parse_vlm_result(
    data: dict[str, Any], catalogue: Catalogue, width: int, height: int, *, offset: tuple[int, int] = (0, 0)
) -> DetectionResult:
    """Convert the model's JSON (0..1000 grid) into pixel boxes; drop malformed items instead of failing."""
    ox, oy = offset
    result = DetectionResult()

    def shift(b: BBox | None) -> BBox | None:
        return None if b is None else BBox(x0=b.x0 + ox, y0=b.y0 + oy, x1=b.x1 + ox, y1=b.y1 + oy)

    seen: set[str] = set()
    for i, raw in enumerate(data.get("symbols") or []):
        if not isinstance(raw, dict):
            continue
        bbox = shift(_box(raw.get("box"), width, height))
        if bbox is None:
            continue
        sid = str(raw.get("id") or f"S{i + 1}")
        while sid in seen:
            sid += "'"
        seen.add(sid)
        symbol = str(raw.get("symbol") or UNKNOWN)
        result.symbols.append(
            DetectedSymbol(
                id=sid,
                symbol=symbol if catalogue.get(symbol) else UNKNOWN,
                bbox=bbox,
                confidence=_clamp(raw.get("confidence")),
                label=(str(raw["label"]).strip() or None) if raw.get("label") else None,
                text=(str(raw["text"]).strip() or None) if raw.get("text") else None,
            )
        )
    for raw in data.get("texts") or []:
        if isinstance(raw, dict) and str(raw.get("text") or "").strip():
            result.texts.append(
                DetectedText(
                    text=str(raw["text"]).strip(),
                    bbox=shift(_box(raw.get("box"), width, height)),
                    confidence=_clamp(raw.get("confidence")),
                )
            )
    for raw in data.get("links") or []:
        if isinstance(raw, dict) and raw.get("a") in seen and raw.get("b") in seen and raw["a"] != raw["b"]:
            result.links.append(
                DetectedLink(a=str(raw["a"]), b=str(raw["b"]), confidence=_clamp(raw.get("confidence")))
            )
    name = data.get("feeder_name")
    result.feeder_name = str(name).strip() or None if name else None
    kv = data.get("voltage_kv")
    result.voltage_kv = float(kv) if isinstance(kv, int | float) and 0 < kv < 1000 else None
    result.notes = [str(n) for n in data.get("notes") or [] if str(n).strip()]
    return result


class VlmDetector:
    """Recognises symbols and text with a vision-language model through the LLM gateway."""

    name = "vlm"

    def __init__(self, llm: LLMClient, *, tile_px: int = 0, max_tokens: int = 16000) -> None:
        self.llm = llm
        self.tile_px = tile_px
        self.max_tokens = max_tokens  # a busy sheet lists 100+ symbols: ~120 output tokens each

    async def detect(
        self, image: Array, catalogue: Catalogue, on_symbol: SymbolSink | None = None
    ) -> DetectionResult:
        h, w = image.shape[:2]
        tiles = _tiles(w, h, self.tile_px)
        merged = DetectionResult(detector=self.name, prompt_version=PROMPT_VERSION)
        prefixes = [f"t{index + 1}." if len(tiles) > 1 else "" for index in range(len(tiles))]
        # Tiles are read in parallel: each call sees its part at full resolution and has its own output limit.
        parts = await asyncio.gather(
            *(
                self._detect_one(
                    image[y : y + th, x : x + tw], catalogue, (x, y), on_symbol=on_symbol, prefix=prefix
                )
                for (x, y, tw, th), prefix in zip(tiles, prefixes, strict=True)
            )
        )
        for prefix, part in zip(prefixes, parts, strict=True):
            renamed = {s.id: f"{prefix}{s.id}" for s in part.symbols}
            for s in part.symbols:
                merged.symbols.append(s.model_copy(update={"id": renamed[s.id]}))
            merged.links += [
                link.model_copy(update={"a": renamed[link.a], "b": renamed[link.b]}) for link in part.links
            ]
            merged.texts += part.texts
            merged.notes += part.notes
            merged.feeder_name = merged.feeder_name or part.feeder_name
            merged.voltage_kv = merged.voltage_kv or part.voltage_kv
            merged.model = part.model or merged.model
            for k, v in part.usage.items():
                merged.usage[k] = merged.usage.get(k, 0) + int(v)
        if len(tiles) > 1:
            merged = _suppress_duplicates(merged)
        return merged

    async def _detect_one(
        self,
        image: Array,
        catalogue: Catalogue,
        offset: tuple[int, int],
        *,
        on_symbol: SymbolSink | None = None,
        prefix: str = "",
    ) -> DetectionResult:
        h, w = image.shape[:2]
        streamed = ArrayItems("symbols")

        async def on_text(text: str) -> None:
            for raw in streamed.feed(text):
                if on_symbol is None:
                    continue
                part = parse_vlm_result({"symbols": [raw]}, catalogue, w, h, offset=offset)
                for s in part.symbols:
                    await on_symbol(s.model_copy(update={"id": f"{prefix}{s.id}"}))

        url = "data:image/jpeg;base64," + base64.b64encode(encode_jpeg(image)).decode("ascii")
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": _system_prompt(catalogue)},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": f"The image is {w} x {h} pixels. List the symbols as JSON."},
                    {"type": "image_url", "image_url": {"url": url}},
                ],
            },
        ]
        response = await self.llm.chat(
            messages,
            role="vision",
            temperature=0.0,
            json_schema=_schema(catalogue),
            max_tokens=self.max_tokens,
            on_text=on_text,
        )
        data = parse_arguments(response.content)
        if "_raw" in data or not isinstance(data.get("symbols"), list):
            # Cut off (output limit) or malformed: keep every symbol and link that arrived complete.
            data = salvage(response.content, ("symbols", "links", "texts"))
            if not data["symbols"]:
                raise DependencyUnavailableError("The vision model did not return the expected JSON")
            why = (
                "reached its output limit (with low OpenRouter credit the limit is lowered to what the key "
                "can afford)"
                if response.finish_reason == "length"
                else "was cut off"
            )
            data["notes"] = [
                f"The model's answer {why} after {len(data['symbols'])} symbols; "
                "symbols further down the sheet may be missing"
            ]
            log.warning("vision reply truncated; salvaged", symbols=len(data["symbols"]))
        try:
            result = parse_vlm_result(data, catalogue, w, h, offset=offset)
        except ValidationError as exc:  # pragma: no cover - parse_vlm_result filters bad items
            raise DependencyUnavailableError(f"Unusable vision model result: {exc}") from exc
        result.model = response.model or None
        result.usage = {k: int(v) for k, v in response.usage.items() if isinstance(v, int | float)}
        return result

    async def review(self, image: Array, summary: dict[str, Any]) -> list[ReviewRemark]:
        """Second opinion: compare the proposed network with the drawing and list missed or doubtful items."""
        url = "data:image/jpeg;base64," + base64.b64encode(encode_jpeg(image)).decode("ascii")
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": "You check a machine reading of a hand-drawn single-line diagram. Compare the "
                "proposed equipment and connections with the drawing. List only concrete problems: missed "
                "symbols, wrong types, wrong values, connections that are not drawn, drawn connections that "
                'are missing. Answer JSON: {"remarks": [{"message": str, "element_ids": [str], '
                '"severity": "error"|"warning"}]}. An empty list is a good answer.',
            },
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": json.dumps(summary, ensure_ascii=False)[:12000]},
                    {"type": "image_url", "image_url": {"url": url}},
                ],
            },
        ]
        response = await self.llm.chat(messages, role="vision", temperature=0.0)
        data = parse_arguments(response.content)
        remarks = []
        for raw in data.get("remarks") or []:
            if isinstance(raw, dict) and raw.get("message"):
                remarks.append(
                    ReviewRemark(
                        message=str(raw["message"])[:500],
                        element_ids=[str(e) for e in raw.get("element_ids") or []][:10],
                        severity="error" if raw.get("severity") == "error" else "warning",
                    )
                )
        return remarks


def _tiles(width: int, height: int, tile: int) -> list[tuple[int, int, int, int]]:
    if tile <= 0 or (width <= tile and height <= tile):
        return [(0, 0, width, height)]
    overlap = tile // 6
    step = tile - overlap
    out = []
    for y in range(0, max(1, height - overlap), step):
        for x in range(0, max(1, width - overlap), step):
            out.append((x, y, min(tile, width - x), min(tile, height - y)))
    return out


def _same_symbol(a: DetectedSymbol, b: DetectedSymbol) -> bool:
    """One symbol seen in two tiles: much overlap, or one box (cut by a tile edge) mostly inside the other."""
    if a.symbol != b.symbol:
        return False
    smaller = min(a.bbox.area, b.bbox.area)
    return a.bbox.iou(b.bbox) > 0.4 or (smaller > 0 and a.bbox.intersection(b.bbox) / smaller > 0.6)


def _same_bar(a: DetectedSymbol, b: DetectedSymbol) -> bool:
    """Two pieces of one busbar cut by a tile edge: in line, overlapping or touching along the bar.

    Only pieces from different tiles: two bars in line within one tile are bus sections (a coupler between).
    """
    if a.symbol != "busbar" or b.symbol != "busbar" or a.id.split(".")[0] == b.id.split(".")[0]:
        return False
    horizontal = a.bbox.width >= a.bbox.height and b.bbox.width >= b.bbox.height
    vertical = a.bbox.height > a.bbox.width and b.bbox.height > b.bbox.width
    thick = max(a.bbox.height, b.bbox.height) if horizontal else max(a.bbox.width, b.bbox.width)
    if horizontal:
        in_line = abs(a.bbox.center[1] - b.bbox.center[1]) <= max(thick / 2, 8)
        gap = max(a.bbox.x0, b.bbox.x0) - min(a.bbox.x1, b.bbox.x1)
    elif vertical:
        in_line = abs(a.bbox.center[0] - b.bbox.center[0]) <= max(thick / 2, 8)
        gap = max(a.bbox.y0, b.bbox.y0) - min(a.bbox.y1, b.bbox.y1)
    else:
        return False
    return in_line and gap <= max(2 * thick, 16)


def _suppress_duplicates(result: DetectionResult) -> DetectionResult:
    """Symbols seen in two overlapping tiles: keep the more confident one, re-point its links.

    Busbar pieces from neighbouring tiles are merged into one bar.
    """
    kept: list[DetectedSymbol] = []
    alias: dict[str, str] = {}
    for s in sorted(result.symbols, key=lambda s: -s.confidence):
        bar = next((k for k in kept if _same_bar(k, s)), None)
        if bar is not None:
            bar.bbox = bar.bbox.union(s.bbox)
            bar.label = bar.label or s.label
            bar.text = bar.text or s.text
            alias[s.id] = bar.id
            continue
        twin = next((k for k in kept if _same_symbol(k, s)), None)
        if twin is None:
            kept.append(s)
        else:
            alias[s.id] = twin.id
    links = []
    for link in result.links:
        a, b = alias.get(link.a, link.a), alias.get(link.b, link.b)
        if a != b:
            links.append(link.model_copy(update={"a": a, "b": b}))
    return result.model_copy(update={"symbols": kept, "links": links})


# =============================================================================================== boxes
def refine_bbox(ink: Array, box: BBox, stroke: float) -> BBox:
    """Tighten a model's box around the symbol's own ink (the model's boxes are approximate).

    Long straight strokes (the wires leaving the symbol) are removed first; the box is accepted only when it
    stays close to the original, otherwise the original is kept.
    """
    h, w = ink.shape[:2]
    pad = max(box.width, box.height) * 0.25 + stroke
    region = box.expand(pad)
    x0, y0 = max(0, int(region.x0)), max(0, int(region.y0))
    x1, y1 = min(w, math.ceil(region.x1)), min(h, math.ceil(region.y1))
    if x1 - x0 < 4 or y1 - y0 < 4:
        return box
    crop = ink[y0:y1, x0:x1]
    if not crop.any():
        return box
    span = int(max(box.width, box.height) * 0.9)
    lines = np.zeros_like(crop)
    for kernel in ((max(3, span), 1), (1, max(3, span))):
        lines |= cv2.morphologyEx(crop, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, kernel))
    body = cv2.subtract(crop, lines)
    count, _labels, stats, _ = cv2.connectedComponentsWithStats(body, connectivity=8)
    cx, cy = box.center[0] - x0, box.center[1] - y0
    inner = BBox(x0=box.x0 - x0, y0=box.y0 - y0, x1=box.x1 - x0, y1=box.y1 - y0)
    xs0, ys0, xs1, ys1 = [], [], [], []
    for i in range(1, count):
        bx, by, bw, bh, area = stats[i]
        comp = BBox(x0=float(bx), y0=float(by), x1=float(bx + bw), y1=float(by + bh))
        if area < stroke * stroke or not comp.intersects(inner):
            continue
        xs0.append(comp.x0)
        ys0.append(comp.y0)
        xs1.append(comp.x1)
        ys1.append(comp.y1)
    if not xs0:
        return box
    refined = BBox(x0=min(xs0) + x0, y0=min(ys0) + y0, x1=max(xs1) + x0, y1=max(ys1) + y0)
    ratio = refined.area / box.area if box.area else 0
    moved = math.hypot(refined.center[0] - box.center[0], refined.center[1] - box.center[1])
    if (
        0.25 <= ratio <= 2.5
        and moved <= max(box.width, box.height) / 2
        and refined.contains((cx + x0, cy + y0))
    ):
        return refined
    return box
