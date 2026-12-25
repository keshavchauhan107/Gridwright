"""Live progress of a drawing being read, for the review panel and the chat (shown while it happens).

Kept in memory by the ``SketchService`` of the process that reads the drawing (not persisted): the stages with
a plain-language detail each, the symbols as the vision model names them and the wires once traced.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from typing import Literal

from pydantic import BaseModel, Field

from gridwright.sketch.ir import BBox, Point

StageStatus = Literal["pending", "running", "done", "skipped", "error"]

STAGES: tuple[tuple[str, str], ...] = (
    ("preprocess", "Cleaning up the image"),
    ("detect", "Reading symbols and handwriting"),
    ("wires", "Tracing the wires"),
    ("connect", "Joining symbols to the wires"),
    ("ratings", "Matching ratings to library equipment"),
    ("check", "Second look by the vision model"),
    ("build", "Building the digital SLD"),
    ("validate", "Checking the network against the rules"),
)


class LiveStage(BaseModel):
    key: str
    label: str
    status: StageStatus = "pending"
    detail: str | None = None
    seconds: float | None = None


class LiveSymbol(BaseModel):
    id: str
    symbol: str
    label: str | None = None
    bbox: BBox
    confidence: float = 0.5


class SketchLive(BaseModel):
    stages: list[LiveStage] = Field(
        default_factory=lambda: [LiveStage(key=k, label=label) for k, label in STAGES]
    )
    width: int | None = Field(default=None, description="Size of the cleaned image (symbol coordinates)")
    height: int | None = None
    symbols: list[LiveSymbol] = Field(default_factory=list)
    wires: list[list[Point]] = Field(default_factory=list)
    started_at: float = Field(default_factory=time.time)

    def stage(self, key: str) -> LiveStage:
        return next(s for s in self.stages if s.key == key)


ProgressSink = Callable[[LiveStage], Awaitable[None]]  # a stage started, changed its detail or finished


class Progress:
    """Updates a ``SketchLive`` and tells an optional listener (the chat) about every stage change."""

    def __init__(self, live: SketchLive, sink: ProgressSink | None = None) -> None:
        self.live = live
        self.sink = sink
        self._started: dict[str, float] = {}

    async def _tell(self, stage: LiveStage) -> None:
        if self.sink is not None:
            await self.sink(stage.model_copy())

    async def start(self, key: str, detail: str | None = None) -> None:
        stage = self.live.stage(key)
        stage.status, stage.detail = "running", detail
        self._started[key] = time.monotonic()
        await self._tell(stage)

    async def note(self, key: str, detail: str, *, tell: bool = True) -> None:
        stage = self.live.stage(key)
        stage.detail = detail
        if tell:
            await self._tell(stage)

    async def finish(self, key: str, detail: str | None = None, status: StageStatus = "done") -> None:
        stage = self.live.stage(key)
        stage.status = status
        if detail is not None:
            stage.detail = detail
        if key in self._started:
            stage.seconds = round(time.monotonic() - self._started[key], 1)
        await self._tell(stage)

    async def fail(self, detail: str) -> None:
        running = next((s for s in self.live.stages if s.status == "running"), None)
        if running is not None:
            await self.finish(running.key, detail, "error")
