"""A ``WS /v1/stream`` client that plays an audio clip like a microphone would.

It exists to measure what the user feels (the time from the end of their speech to the ``final`` event) and to give
the main app's developers a reference client. Frames are sent at the end of the time they cover, as a capture
worklet would; silence is appended so the VAD can end the utterance, then ``stop`` flushes the stream.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from gridwright_voice.audio import TARGET_RATE, float32_to_pcm16le


@dataclass
class Received:
    at_s: float  # seconds since the connection opened
    event: dict[str, Any]


@dataclass
class StreamReport:
    events: list[Received] = field(default_factory=list)
    audio_start_s: float = 0.0  # when the first frame's audio began (in real-time mode)
    audio_end_s: float = 0.0  # when the last frame of the clip was sent
    speech_end_s: float = 0.0  # when the frame holding the end of speech was sent
    close_code: int | None = None

    def of_type(self, kind: str) -> list[Received]:
        return [r for r in self.events if r.event.get("type") == kind]

    def finals(self) -> list[Received]:
        return self.of_type("final")

    def latency_from_speech_end_ms(self) -> list[int]:
        return [round((r.at_s - self.speech_end_s) * 1000) for r in self.finals()]


def speech_end_seconds(audio: np.ndarray, threshold_db: float = -40.0, window: int = 160) -> float:
    """Where speech stops in a clip: the end of the last 10 ms window above ``threshold_db``."""
    usable = len(audio) - len(audio) % window
    if usable == 0:
        return 0.0
    rms = np.sqrt(np.mean(np.square(audio[:usable].reshape(-1, window), dtype=np.float64), axis=1))
    loud = np.nonzero(20 * np.log10(np.maximum(rms, 1e-10)) > threshold_db)[0]
    return 0.0 if len(loud) == 0 else float((loud[-1] + 1) * window / TARGET_RATE)


async def stream_audio(
    url: str,
    audio: np.ndarray,
    *,
    frame_ms: int = 40,
    realtime: bool = True,
    tail_ms: int = 1200,
    language: str | None = None,
    prompt: str | None = None,
    hotwords: Sequence[str] = (),
    api_key: str | None = None,
    timeout_s: float = 120.0,
) -> StreamReport:
    """Stream 16 kHz float32 ``audio`` and collect every event with its arrival time."""
    from websockets.asyncio.client import connect
    from websockets.exceptions import ConnectionClosed

    report = StreamReport()
    frame = int(TARGET_RATE * frame_ms / 1000)
    clip_frames = [audio[i : i + frame] for i in range(0, len(audio), frame)]
    tail = [np.zeros(frame, dtype=np.float32)] * max(0, round(tail_ms / frame_ms))
    speech_end = speech_end_seconds(audio)
    headers = {"X-API-Key": api_key} if api_key else None
    start: dict[str, Any] = {"type": "start", "sample_rate": TARGET_RATE, "hotwords": list(hotwords)}
    if language:
        start["language"] = language
    if prompt:
        start["prompt"] = prompt

    async with connect(url, additional_headers=headers, max_size=None) as ws:
        t0 = time.perf_counter()

        def now() -> float:
            return time.perf_counter() - t0

        # A refused stream (bad key, busy) gets its error event and a close at once, possibly before our start is
        # sent: keep going and read the event, which is still queued.
        with contextlib.suppress(ConnectionClosed):
            await ws.send(json.dumps(start))
        try:
            first = json.loads(await asyncio.wait_for(ws.recv(), timeout=timeout_s))
        except ConnectionClosed:
            report.close_code = ws.close_code
            return report
        report.events.append(Received(now(), first))
        if first.get("type") != "ready":
            with contextlib.suppress(ConnectionClosed, TimeoutError):
                await asyncio.wait_for(ws.wait_closed(), timeout=2.0)
            report.close_code = ws.close_code
            return report

        async def receive() -> None:
            try:
                async for raw in ws:
                    report.events.append(Received(now(), json.loads(raw)))
            except ConnectionClosed:
                pass
            report.close_code = ws.close_code

        receiver = asyncio.create_task(receive())
        report.audio_start_s = now()
        frame_s = frame_ms / 1000
        for i, chunk in enumerate(clip_frames + tail):
            if realtime:
                await asyncio.sleep(max(0.0, report.audio_start_s + (i + 1) * frame_s - now()))
            await ws.send(float32_to_pcm16le(chunk))
            if i == len(clip_frames) - 1:
                report.audio_end_s = now()
        report.speech_end_s = (
            report.audio_start_s + speech_end if realtime else report.audio_end_s
        )  # without real-time pacing only the end of sending is known
        await ws.send(json.dumps({"type": "stop"}))
        await asyncio.wait_for(receiver, timeout=timeout_s)
    return report
