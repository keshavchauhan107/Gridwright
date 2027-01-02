"""One speech stream: audio frames in, ``speech_start`` / ``partial`` / ``speech_end`` / ``final`` events out.

Two layers, so the timing rules are testable without asyncio or a model: ``Segmenter`` (``segmenter.py``) decides when
an utterance starts, is due a partial and ends; ``StreamSession`` turns those decisions into wire events. It decodes
PCM, resamples, feeds the segmenter, asks the turn detector for it, and runs the engine through ``SttRunner``. Partials
are best effort (skipped while one is in flight); finals are never skipped and are emitted in utterance order.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

import numpy as np

from gridwright_voice.audio import TARGET_RATE, Pcm16Decoder, StreamResampler
from gridwright_voice.config import Settings
from gridwright_voice.errors import TranscriptionFailed, VoiceError
from gridwright_voice.events import (
    ErrorEvent,
    FinalEvent,
    PartialEvent,
    ReadyEvent,
    SpeechEndEvent,
    SpeechStartEvent,
    StartMessage,
)
from gridwright_voice.logging import get_logger
from gridwright_voice.segmenter import (
    PartialDue,
    Segmenter,
    SegmenterConfig,
    SegmentEvent,
    SpeechStarted,
    TurnDue,
    UtteranceEnded,
)
from gridwright_voice.stt import SpeechToText, SttRunner, options_for
from gridwright_voice.turn import TurnDetector
from gridwright_voice.vad import Vad

log = get_logger("gridwright_voice.session")

TURN_TIMEOUT_S = 1.0  # a slower answer comes too late to be of use: silence decides

Emit = Callable[[dict[str, Any]], Awaitable[None]]


class StreamSession:
    """Glue between a transport (the WebSocket in ``api.py``, or a test) and the segmenter and engine."""

    def __init__(
        self,
        *,
        start: StartMessage,
        settings: Settings,
        stt: SpeechToText,
        runner: SttRunner,
        vad: Vad,
        emit: Emit,
        turns: TurnDetector | None = None,
        session_id: str | None = None,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self.session_id = session_id or uuid.uuid4().hex[:12]
        self.sample_rate = start.sample_rate or settings.sample_rate
        self.language = start.language or settings.language
        self._stt = stt
        self._runner = runner
        self._emit = emit
        self._clock = clock
        self._decoder = Pcm16Decoder()
        self._resampler = StreamResampler(self.sample_rate, TARGET_RATE)
        self._turns = turns
        self._sure = settings.turn_threshold
        self._segmenter = Segmenter(vad, SegmenterConfig.from_settings(settings, turns=turns is not None))
        self._final_options = options_for(settings, start.language, start.prompt, start.hotwords)
        self._partial_options = replace(self._final_options, fast=True)
        # A partial is only worth starting when the engine answers within one partial interval; a slower engine
        # (small on a laptop CPU takes ~2 s) would still be busy when the speaker stops, and the final would wait.
        self._partial_budget_ms = float(settings.partial_interval_ms)
        self._partial_task: asyncio.Task[None] | None = None
        self._final_tail: asyncio.Task[None] | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._last_partial: dict[str, str] = {}
        self._log = log.bind(session_id=self.session_id)

    def ready_event(self) -> dict[str, Any]:
        return ReadyEvent(
            session_id=self.session_id,
            model=self._stt.model_name,
            device=self._stt.device,
            language=self.language,
            sample_rate=self.sample_rate,
        ).wire()

    @property
    def segmenter(self) -> Segmenter:
        return self._segmenter

    async def feed(self, data: bytes) -> None:
        """One binary frame of PCM16LE at the start message's sample rate."""
        await self.feed_audio(self._resampler.process(self._decoder.decode(data)))

    async def feed_audio(self, audio: np.ndarray) -> None:
        """16 kHz float32 directly (the CLI and tests use this to skip PCM encoding)."""
        events = self._segmenter.push(audio)
        while events:
            asked = events.pop() if isinstance(events[-1], TurnDue) else None
            for event in events:
                await self._handle(event)
            events = self._segmenter.answer(await self._finished(asked.audio)) if isinstance(asked, TurnDue) else []

    async def _finished(self, audio: np.ndarray) -> bool | None:
        """Whether the speaker is done, ``None`` when that is not clear. Asked on a worker thread, as it takes 50 to 300
        ms of a laptop's processor; the stream waits for it, so that what follows is judged with the answer."""
        if self._turns is None:
            return None
        started = self._clock()
        try:
            likely = await asyncio.wait_for(asyncio.to_thread(self._turns.finished, audio), TURN_TIMEOUT_S)
        except Exception as exc:  # silence decides, as without a detector
            self._log.warning("turn_failed", error=str(exc) or type(exc).__name__)
            return None
        self._log.info("turn", finished=round(likely, 2), ms=round((self._clock() - started) * 1000))
        return True if likely >= self._sure else False if likely <= 1 - self._sure else None

    async def reset(self) -> None:
        self._segmenter.reset()

    async def stop(self) -> None:
        """Flush: the open utterance becomes a final; wait until every final is out."""
        for event in self._segmenter.flush():
            await self._handle(event)
        await self.drain()

    async def drain(self) -> None:
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def close(self) -> None:
        """The transport went away: stop work nobody will read."""
        for task in list(self._tasks):
            task.cancel()
        with contextlib.suppress(Exception):
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    def _spawn(self, coro: Awaitable[None]) -> asyncio.Task[None]:
        task: asyncio.Task[None] = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _handle(self, event: SegmentEvent) -> None:
        if isinstance(event, TurnDue):
            return  # feed_audio answers it
        if isinstance(event, SpeechStarted):
            await self._emit(SpeechStartEvent(utterance_id=event.utterance_id, at_ms=event.at_ms).wire())
        elif isinstance(event, PartialDue):
            idle = self._partial_task is None or self._partial_task.done()
            if idle and self._runner.keeps_up(self._partial_budget_ms):
                self._partial_task = self._spawn(self._partial(event))
        else:
            ended = self._clock()
            # At once, before transcription: a client can act on the audio while the engine works on the final.
            await self._emit(
                SpeechEndEvent(utterance_id=event.utterance_id, start_ms=event.start_ms, end_ms=event.end_ms).wire()
            )
            self._final_tail = self._spawn(self._final(event, ended, self._final_tail))

    async def _partial(self, event: PartialDue) -> None:
        try:
            result = await self._runner.run(self._stt, event.audio, self._partial_options)
        except Exception as exc:  # best effort: a failed partial is only logged
            self._log.warning("partial_failed", utterance_id=event.utterance_id, error=str(exc))
            return
        text = result.text.strip()
        # Drop it if the utterance has ended (its final is coming) or nothing changed.
        if event.utterance_id != self._segmenter.current_utterance_id or not text:
            return
        if self._last_partial.get(event.utterance_id) == text:
            return
        self._last_partial[event.utterance_id] = text
        await self._emit(PartialEvent(utterance_id=event.utterance_id, text=text).wire())

    async def _final(self, event: UtteranceEnded, ended: float, previous: asyncio.Task[None] | None) -> None:
        if previous is not None:
            with contextlib.suppress(Exception):
                await previous  # finals go out in utterance order
        self._last_partial.pop(event.utterance_id, None)
        try:
            result = await self._runner.run(self._stt, event.audio, self._final_options)
        except Exception as exc:  # any engine failure is reported, never swallowed: the client waits for this one
            error = exc if isinstance(exc, VoiceError) else TranscriptionFailed(f"Transcription failed: {exc}")
            self._log.warning("final_failed", utterance_id=event.utterance_id, error=error.message)
            await self._emit(ErrorEvent(code=error.code, message=error.message).wire())
            return
        latency = round((self._clock() - ended) * 1000)
        audio_ms = round(len(event.audio) * 1000 / TARGET_RATE)
        self._log.info(
            "final",
            utterance_id=event.utterance_id,
            reason=event.reason,
            audio_ms=audio_ms,
            latency_ms=latency,
            chars=len(result.text),
        )
        await self._emit(
            FinalEvent(
                utterance_id=event.utterance_id,
                text=result.text.strip(),
                language=result.language or self.language,
                audio_ms=audio_ms,
                latency_ms=latency,
                avg_logprob=result.avg_logprob,
                no_speech_prob=result.no_speech_prob,
                start_ms=event.start_ms,
                end_ms=event.start_ms + audio_ms,
            ).wire()
        )
