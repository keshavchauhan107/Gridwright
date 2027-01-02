"""When an utterance starts, is due a partial, and ends: pure and synchronous, on the **audio clock**.

``Segmenter`` runs the VAD on 32 ms frames and counts samples, not wall time, so the same audio always gives the same
events, and the timing rules are tested without asyncio or a model.

An utterance ends with silence. With a turn detector (``turn.py``) there are two waits: early in a pause the segmenter
asks whether the speaker is done (``TurnDue``); a yes ends the utterance at once, a no gives the speaker time to go on.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from typing import Literal

import numpy as np

from gridwright_voice.audio import TARGET_RATE
from gridwright_voice.config import Settings
from gridwright_voice.vad import Vad

CANDIDATE_GAP_MS = 100  # a dip longer than this restarts the count towards min_speech_ms
TRAIL_KEEP_MS = 200  # trailing silence kept on a final: Whisper ends words better with a little padding
HYSTERESIS = 0.15  # inside speech, a frame is silence only below threshold - 0.15 (as faster-whisper does)


@dataclass(frozen=True)
class SegmenterConfig:
    partial_interval_ms: int = 600
    silence_ms: int = 500
    turn_ms: int = 0  # silence after which a turn detector is asked; 0 = there is none
    pause_ms: int = 1500  # silence that ends what the detector took for unfinished
    min_speech_ms: int = 120
    max_utterance_s: float = 15.0
    threshold: float = 0.5
    pre_roll_ms: int = 300  # audio kept from before the onset so the first consonant is not cut
    sample_rate: int = TARGET_RATE

    @classmethod
    def from_settings(cls, settings: Settings, *, turns: bool = False) -> SegmenterConfig:
        return cls(
            partial_interval_ms=settings.partial_interval_ms,
            silence_ms=settings.silence_ms,
            turn_ms=settings.turn_ms if turns else 0,
            pause_ms=max(settings.pause_ms, settings.silence_ms),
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


@dataclass(frozen=True)
class TurnDue:
    """The speaker has paused: are they done? The segmenter holds further audio back until ``answer``."""

    utterance_id: str
    audio: np.ndarray


SegmentEvent = SpeechStarted | PartialDue | TurnDue | UtteranceEnded


@dataclass
class _Open:
    """The utterance being spoken."""

    utterance_id: str
    frames: list[np.ndarray]
    silence_ms: float = 0.0  # current run of silence at the end
    wait_ms: float = 0.0  # the run that ends the utterance
    asked: bool = False  # the turn detector knows of this pause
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
        self._asking = False  # a ``TurnDue`` is out, and no answer in
        self._reset_candidate()

    @property
    def current_utterance_id(self) -> str | None:
        return self._open.utterance_id if self._open else None

    @property
    def audio_ms(self) -> int:
        """Audio clock: milliseconds of audio processed so far."""
        return round(self._frames_seen * self._mpf)

    def push(self, audio: np.ndarray) -> list[SegmentEvent]:
        """Consume audio (16 kHz float32, any length) and return what happened, in order. After a ``TurnDue``, always
        the last event, the rest of the audio waits for ``answer``."""
        self._pending = np.concatenate([self._pending, audio.astype(np.float32, copy=False)])
        return [] if self._asking else self._go_on()

    def answer(self, finished: bool | None) -> list[SegmentEvent]:
        """Whether the speaker is done, for the ``TurnDue`` that is out, and what happened in the audio held back since.
        ``None``: the detector could not say, and ``silence_ms`` decides as without one."""
        events: list[SegmentEvent] = []
        self._asking = False
        if self._open is not None and finished:
            events.append(self._end(self._open, "silence", trim=True))
        elif self._open is not None and finished is not None:
            self._open.wait_ms = self.config.pause_ms
        return events + self._go_on()

    def _go_on(self) -> list[SegmentEvent]:
        events: list[SegmentEvent] = []
        buf, at = self._pending, 0
        while len(buf) - at >= self._frame and not self._asking:
            events.extend(self._frame_step(buf[at : at + self._frame]))
            at += self._frame
        self._pending = buf[at:].copy()
        return events

    def flush(self) -> list[SegmentEvent]:
        """End the open utterance now (``stop``). A candidate shorter than ``min_speech_ms`` is dropped."""
        events: list[SegmentEvent] = []
        if self._open is not None:
            if len(self._pending):
                self._open.frames.append(self._pending)
            events.append(self._end(self._open, "stop", trim=False))
        self._pending = np.zeros(0, dtype=np.float32)
        self._asking = False
        self._reset_candidate()
        self._ring.clear()
        return events

    def reset(self) -> None:
        """Drop the open utterance without a final (``reset`` message). Ids keep counting so they stay unique."""
        self._open = None
        self._asking = False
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
            wait_ms=self.config.silence_ms,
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
            open_.silence_ms, open_.wait_ms, open_.asked = 0.0, cfg.silence_ms, False
        open_.since_partial_ms += self._mpf
        if open_.silence_ms >= open_.wait_ms:
            return [self._end(open_, "silence", trim=True)]
        if len(open_.frames) * self._mpf >= cfg.max_utterance_s * 1000:
            return [self._end(open_, "max_length", trim=False)]
        if cfg.turn_ms and not open_.asked and open_.silence_ms >= cfg.turn_ms:
            open_.asked = self._asking = True
            return [TurnDue(utterance_id=open_.utterance_id, audio=np.concatenate(open_.frames))]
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
