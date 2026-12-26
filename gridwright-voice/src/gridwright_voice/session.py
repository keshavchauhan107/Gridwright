"""One speech stream: audio frames in, ``speech_start`` / ``partial`` / ``speech_end`` / ``final`` events out.

Two layers, so the timing rules are testable without asyncio or a model:

* ``Segmenter`` is pure and synchronous. It runs the VAD on 32 ms frames and decides, on the **audio clock** (samples
  received, not wall time), when an utterance starts, when a partial is due and when the utterance ends (silence,
  maximum length, or stop). Same audio in, same events out.
* ``StreamSession`` turns those decisions into wire events: it decodes PCM, resamples, feeds the segmenter, and runs
  the engine through ``SttRunner``. Partials are best effort (skipped while one is in flight); finals are never
  skipped and are emitted in utterance order.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any, Literal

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
from gridwright_voice.stt import SpeechToText, SttRunner, options_for
from gridwright_voice.vad import Vad

log = get_logger("gridwright_voice.session")

CANDIDATE_GAP_MS = 100  # a dip longer than this restarts the count towards min_speech_ms
TRAIL_KEEP_MS = 200  # trailing silence kept on a final: Whisper ends words better with a little padding
HYSTERESIS = 0.15  # inside speech, a frame is silence only below threshold - 0.15 (as faster-whisper does)


@dataclass(frozen=True)
class SegmenterConfig:
    partial_interval_ms: int = 600
    silence_ms: int = 500
    min_speech_ms: int = 200
    max_utterance_s: float = 15.0
    threshold: float = 0.5
    pre_roll_ms: int = 300  # audio kept from before the onset so the first consonant is not cut
    sample_rate: int = TARGET_RATE

    @classmethod
    def from_settings(cls, settings: Settings) -> SegmenterConfig:
        return cls(
            partial_interval_ms=settings.partial_interval_ms,
            silence_ms=settings.silence_ms,
            min_speech_ms=settings.min_speech_ms,
            max_utterance_s=settings.max_utterance_s,
            threshold=settings.vad_threshold,
        )


@dataclass(frozen=True)
class SpeechStarted:
    utterance_id: str
    at_ms: int


@dataclass(frozen=True)
class PartialDue:
    utterance_id: str
    audio: np.ndarray


@dataclass(frozen=True)
class UtteranceEnded:
    utterance_id: str
    audio: np.ndarray
    reason: Literal["silence", "max_length", "stop"]
    ended_at_ms: int
    # Where ``audio`` lies on the audio clock: end_ms - start_ms is its length in ms (speech_end, final).
    start_ms: int = 0
    end_ms: int = 0


SegmentEvent = SpeechStarted | PartialDue | UtteranceEnded


@dataclass
class _Open:
    """The utterance being spoken."""

    utterance_id: str
    frames: list[np.ndarray]
    silence_ms: float = 0.0  # current run of silence at the end
    since_partial_ms: float = 0.0
    start_ms: float = 0.0  # audio-clock time of the first kept frame (the onset minus the pre-roll)


class Segmenter:
    """VAD-driven utterance segmentation on the audio clock."""

    def __init__(self, vad: Vad, config: SegmenterConfig | None = None) -> None:
        self.vad = vad
        self.config = config or SegmenterConfig()
        self._frame = vad.frame_samples
        self._mpf = self._frame * 1000.0 / self.config.sample_rate  # ms per frame
        ring_ms = self.config.pre_roll_ms + self.config.min_speech_ms + 2 * CANDIDATE_GAP_MS + self._mpf
        self._ring: deque[np.ndarray] = deque(maxlen=max(1, math.ceil(ring_ms / self._mpf)))
        self._pending = np.zeros(0, dtype=np.float32)
        self._frames_seen = 0
        self._count = 0
        self._open: _Open | None = None
        self._reset_candidate()

    @property
    def current_utterance_id(self) -> str | None:
        return self._open.utterance_id if self._open else None

    @property
    def audio_ms(self) -> int:
        """Audio clock: milliseconds of audio processed so far."""
        return round(self._frames_seen * self._mpf)

    def push(self, audio: np.ndarray) -> list[SegmentEvent]:
        """Consume audio (16 kHz float32, any length) and return what happened, in order."""
        events: list[SegmentEvent] = []
        buf = np.concatenate([self._pending, audio.astype(np.float32, copy=False)]) if len(self._pending) else audio
        whole = len(buf) - len(buf) % self._frame
        for i in range(0, whole, self._frame):
            events.extend(self._frame_step(np.asarray(buf[i : i + self._frame], dtype=np.float32)))
        self._pending = np.array(buf[whole:], dtype=np.float32)
        return events

    def flush(self) -> list[SegmentEvent]:
        """End the open utterance now (``stop``). A candidate shorter than ``min_speech_ms`` is dropped."""
        events: list[SegmentEvent] = []
        if self._open is not None:
            if len(self._pending):
                self._open.frames.append(self._pending)
            events.append(self._end(self._open, "stop", trim=False))
        self._pending = np.zeros(0, dtype=np.float32)
        self._reset_candidate()
        self._ring.clear()
        return events

    def reset(self) -> None:
        """Drop the open utterance without a final (``reset`` message). Ids keep counting so they stay unique."""
        self._open = None
        self._pending = np.zeros(0, dtype=np.float32)
        self._ring.clear()
        self._reset_candidate()
        self.vad.reset()

    def _reset_candidate(self) -> None:
        self._cand_start: float | None = None  # audio-clock ms of the first speech frame of a possible utterance
        self._cand_speech = 0.0
        self._cand_gap = 0.0

    def _frame_step(self, frame: np.ndarray) -> list[SegmentEvent]:
        prob = self.vad(frame)
        now = self._frames_seen * self._mpf
        self._frames_seen += 1
        if self._open is None:
            return self._idle_step(frame, prob, now)
        return self._speech_step(self._open, frame, prob)

    def _idle_step(self, frame: np.ndarray, prob: float, now: float) -> list[SegmentEvent]:
        cfg = self.config
        self._ring.append(frame)
        if prob >= cfg.threshold:
            onset = now if self._cand_start is None else self._cand_start
            self._cand_start = onset
            self._cand_speech += self._mpf
            self._cand_gap = 0.0
            if self._cand_speech >= max(cfg.min_speech_ms, self._mpf):
                return [self._start(onset, now)]
        elif self._cand_start is not None:
            self._cand_gap += self._mpf
            if self._cand_gap > CANDIDATE_GAP_MS:
                self._reset_candidate()
        return []

    def _start(self, onset: float, now: float) -> SpeechStarted:
        frames_since_onset = round((now - onset) / self._mpf) + 1
        keep = min(len(self._ring), frames_since_onset + round(self.config.pre_roll_ms / self._mpf))
        self._count += 1
        self._open = _Open(
            utterance_id=f"u{self._count}",
            frames=list(self._ring)[len(self._ring) - keep :],
            since_partial_ms=now - onset + self._mpf,
            # the ring's last frame is the current one, which starts at ``now``
            start_ms=max(0.0, now - (keep - 1) * self._mpf),
        )
        self._ring.clear()
        self._reset_candidate()
        return SpeechStarted(utterance_id=self._open.utterance_id, at_ms=round(onset))

    def _speech_step(self, open_: _Open, frame: np.ndarray, prob: float) -> list[SegmentEvent]:
        cfg = self.config
        open_.frames.append(frame)
        if prob < cfg.threshold - HYSTERESIS:
            open_.silence_ms += self._mpf
        elif prob >= cfg.threshold:
            open_.silence_ms = 0.0
        open_.since_partial_ms += self._mpf
        if open_.silence_ms >= cfg.silence_ms:
            return [self._end(open_, "silence", trim=True)]
        if len(open_.frames) * self._mpf >= cfg.max_utterance_s * 1000:
            return [self._end(open_, "max_length", trim=False)]
        interval = cfg.partial_interval_ms
        # No partial once the speaker has paused: the final is near and must not queue behind a partial.
        if interval > 0 and open_.since_partial_ms >= interval and open_.silence_ms < cfg.silence_ms / 2:
            open_.since_partial_ms = 0.0
            return [PartialDue(utterance_id=open_.utterance_id, audio=np.concatenate(open_.frames))]
        return []

    def _end(self, open_: _Open, reason: Literal["silence", "max_length", "stop"], trim: bool) -> UtteranceEnded:
        frames = open_.frames
        if trim:
            drop = int(max(0.0, open_.silence_ms - TRAIL_KEEP_MS) // self._mpf)
            frames = frames[: len(frames) - drop] if drop else frames
        audio = np.concatenate(frames) if frames else np.zeros(0, dtype=np.float32)
        start_ms = round(open_.start_ms)
        event = UtteranceEnded(
            utterance_id=open_.utterance_id,
            audio=audio,
            reason=reason,
            ended_at_ms=self.audio_ms,
            start_ms=start_ms,
            end_ms=start_ms + round(len(audio) * 1000 / self.config.sample_rate),
        )
        self._open = None
        self._ring.clear()
        self._reset_candidate()
        return event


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
        self._segmenter = Segmenter(vad, SegmenterConfig.from_settings(settings))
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
        audio = self._resampler.process(self._decoder.decode(data))
        for event in self._segmenter.push(audio):
            await self._handle(event)

    async def feed_audio(self, audio: np.ndarray) -> None:
        """16 kHz float32 directly (the CLI and tests use this to skip PCM encoding)."""
        for event in self._segmenter.push(audio):
            await self._handle(event)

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
