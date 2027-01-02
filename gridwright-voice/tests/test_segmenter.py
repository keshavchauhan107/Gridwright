"""Segmentation and timing on the audio clock, with the energy VAD and tone bursts (32 ms frames)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import numpy as np
import pytest

from gridwright_voice.segmenter import (
    PartialDue,
    Segmenter,
    SegmenterConfig,
    SegmentEvent,
    SpeechStarted,
    UtteranceEnded,
)
from gridwright_voice.vad import FRAME_SAMPLES, EnergyVad
from synth import FRAME_MS, SR, chunks, clip, silence, tone


def run(audio: np.ndarray, chunk_ms: int = 40, **config: Any) -> list[SegmentEvent]:
    seg = Segmenter(EnergyVad(), SegmenterConfig(**config))
    events: list[SegmentEvent] = []
    for part in chunks(audio, chunk_ms):
        events.extend(seg.push(part))
    return events


def ms(audio: np.ndarray) -> float:
    return len(audio) * 1000 / SR


def of(events: Sequence[SegmentEvent], kind: type) -> list[Any]:
    return [e for e in events if isinstance(e, kind)]


def test_one_utterance_with_onset_pre_roll_and_trimmed_tail() -> None:
    # 10 frames of silence, 32 frames of "speech", then silence
    events = run(clip(silence(320), tone(1024), silence(800)), partial_interval_ms=0)
    assert [type(e) for e in events] == [SpeechStarted, UtteranceEnded]
    start, end = of(events, SpeechStarted)[0], of(events, UtteranceEnded)[0]
    assert start.utterance_id == "u1"
    assert start.at_ms == 320
    assert end.reason == "silence"
    # 500 ms of silence ends it: 16 frames after the tone
    assert end.ended_at_ms == 320 + 1024 + 16 * FRAME_MS
    # 288 ms of pre-roll (9 frames) + the tone + 224 ms of the silent tail (200 ms kept, rounded to frames)
    assert ms(end.audio) == 9 * FRAME_MS + 1024 + 7 * FRAME_MS


def test_two_utterances_get_increasing_ids() -> None:
    events = run(clip(tone(400), silence(700), tone(400), silence(700)), partial_interval_ms=0)
    ends = of(events, UtteranceEnded)
    assert [e.utterance_id for e in ends] == ["u1", "u2"]
    assert [e.utterance_id for e in of(events, SpeechStarted)] == ["u1", "u2"]


def test_a_blip_shorter_than_min_speech_is_ignored() -> None:
    assert run(clip(silence(200), tone(64), silence(800))) == []  # in three frames: 96 ms


def test_a_quick_no_is_an_utterance() -> None:
    """What a browser's noise suppression leaves of it: 190 ms of speech."""
    events = run(clip(silence(200), tone(190), silence(800)), partial_interval_ms=0)
    assert [type(e) for e in events] == [SpeechStarted, UtteranceEnded]


def test_a_pause_shorter_than_silence_ms_does_not_split() -> None:
    events = run(clip(tone(500), silence(300), tone(500), silence(700)), partial_interval_ms=0)
    assert len(of(events, UtteranceEnded)) == 1


def test_partials_follow_the_interval_and_stop_near_the_end() -> None:
    events = run(clip(silence(320), tone(2048), silence(800)), partial_interval_ms=600)
    partials = of(events, PartialDue)
    lengths = [ms(p.audio) for p in partials]
    # first partial once 600 ms of speech is in (608 on the 32 ms grid), then every 608 ms of audio
    assert len(partials) == 3
    assert np.allclose(np.diff(lengths), 19 * FRAME_MS)
    assert all(p.utterance_id == "u1" for p in partials)
    # none once the speaker has paused for half of silence_ms
    end = of(events, UtteranceEnded)[0]
    assert ms(end.audio) - lengths[-1] > 250


def test_partials_can_be_switched_off() -> None:
    events = run(clip(tone(3000), silence(800)), partial_interval_ms=0)
    assert of(events, PartialDue) == []


def test_max_length_cuts_and_the_next_utterance_continues() -> None:
    events = run(clip(tone(2500), silence(800)), max_utterance_s=1.0, partial_interval_ms=0)
    ends = of(events, UtteranceEnded)
    assert [e.reason for e in ends] == ["max_length", "max_length", "silence"]
    assert all(ms(e.audio) <= 1000 + 2 * FRAME_MS for e in ends[:2])
    assert [e.utterance_id for e in ends] == ["u1", "u2", "u3"]
    # nothing of the speech is lost between the pieces
    assert sum(ms(e.audio) for e in ends) >= 2500


def test_flush_turns_the_open_utterance_into_a_final() -> None:
    seg = Segmenter(EnergyVad(), SegmenterConfig(partial_interval_ms=0))
    audio = tone(700)
    events = seg.push(audio)
    assert [type(e) for e in events] == [SpeechStarted]
    flushed = seg.flush()
    assert len(flushed) == 1
    final = flushed[0]
    assert isinstance(final, UtteranceEnded)
    assert final.reason == "stop"
    # the samples that did not fill a whole VAD frame are kept too
    assert len(final.audio) == len(audio)
    assert seg.current_utterance_id is None


def test_flush_with_nothing_open_is_empty() -> None:
    seg = Segmenter(EnergyVad())
    seg.push(clip(silence(300), tone(96)))
    assert seg.flush() == []


def test_reset_drops_the_utterance_and_keeps_ids_unique() -> None:
    seg = Segmenter(EnergyVad(), SegmenterConfig(partial_interval_ms=0))
    assert [type(e) for e in seg.push(tone(600))] == [SpeechStarted]
    seg.reset()
    assert seg.current_utterance_id is None
    assert seg.push(silence(800)) == []
    events = seg.push(clip(tone(400), silence(700)))
    assert [e.utterance_id for e in events] == ["u2", "u2"]


@pytest.mark.parametrize("chunk_ms", [1, 7, 40, 100, 1000])
def test_frame_size_does_not_change_the_result(chunk_ms: int) -> None:
    audio = clip(silence(150), tone(900), silence(600), tone(1300), silence(900))

    def signature(events: list[SegmentEvent]) -> list[tuple[Any, ...]]:
        out: list[tuple[Any, ...]] = []
        for e in events:
            if isinstance(e, SpeechStarted):
                out.append(("start", e.utterance_id, e.at_ms))
            elif isinstance(e, PartialDue):
                out.append(("partial", e.utterance_id, len(e.audio)))
            elif isinstance(e, UtteranceEnded):
                out.append(("end", e.utterance_id, e.reason, len(e.audio), e.ended_at_ms))
        return out

    assert signature(run(audio, chunk_ms)) == signature(run(audio, 40))


class ScriptedVad:
    """Returns the given probabilities frame by frame (then 0)."""

    name = "scripted"
    frame_samples = FRAME_SAMPLES

    def __init__(self, probs: Sequence[float]) -> None:
        self.probs = list(probs)
        self.i = 0

    def __call__(self, frame: np.ndarray) -> float:
        p = self.probs[self.i] if self.i < len(self.probs) else 0.0
        self.i += 1
        return p

    def reset(self) -> None:
        return None


def test_hysteresis_keeps_uncertain_frames_inside_speech() -> None:
    # 10 sure frames start it; 30 frames at 0.4 (between threshold-0.15 and threshold) neither end nor reset it
    probs = [0.9] * 10 + [0.4] * 30 + [0.0] * 20
    seg = Segmenter(ScriptedVad(probs), SegmenterConfig(partial_interval_ms=0))
    events = seg.push(np.zeros(FRAME_SAMPLES * len(probs), dtype=np.float32))
    ends = of(events, UtteranceEnded)
    assert len(ends) == 1
    # it ended 16 frames into the real silence, not inside the uncertain stretch
    assert ends[0].ended_at_ms == (40 + 16) * FRAME_MS
