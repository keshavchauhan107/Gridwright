"""Whether the speaker is done: the segmenter's question early in a pause, and what a yes, a no and silence do to it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest

from gridwright_voice.config import Settings
from gridwright_voice.events import StartMessage
from gridwright_voice.segmenter import (
    PartialDue,
    Segmenter,
    SegmenterConfig,
    SegmentEvent,
    SpeechStarted,
    TurnDue,
    UtteranceEnded,
)
from gridwright_voice.session import StreamSession
from gridwright_voice.stt import FakeStt, SttRunner
from gridwright_voice.turn import FakeTurn, SmartTurn
from gridwright_voice.vad import EnergyVad
from synth import FRAME_MS, SR, EventLog, chunks, clip, make_settings, silence, tone

ASK_AFTER = 8 * FRAME_MS  # 250 ms of silence on the frame grid


def run(audio: np.ndarray, *answers: bool | None, chunk_ms: int = 40, **config: Any) -> list[SegmentEvent]:
    """The events of the audio; each question gets the next answer."""
    seg = Segmenter(EnergyVad(), SegmenterConfig(partial_interval_ms=0, turn_ms=250, **config))
    left = list(answers)
    events: list[SegmentEvent] = []
    for part in chunks(audio, chunk_ms):
        got = seg.push(part)
        while got:
            events += got
            got = seg.answer(left.pop(0)) if isinstance(got[-1], TurnDue) else []
    assert not left, "fewer questions than answers"
    return events


def ends(events: list[SegmentEvent]) -> list[UtteranceEnded]:
    return [e for e in events if isinstance(e, UtteranceEnded)]


def test_a_yes_ends_the_utterance_at_once() -> None:
    events = run(clip(tone(1024), silence(900)), True)
    assert [type(e) for e in events] == [SpeechStarted, TurnDue, UtteranceEnded]
    asked, end = events[1], ends(events)[0]
    assert isinstance(asked, TurnDue)
    assert len(asked.audio) * 1000 / SR == 1024 + ASK_AFTER  # the turn so far, with the pause
    assert (end.reason, end.ended_at_ms) == ("silence", 1024 + ASK_AFTER)


def test_a_no_gives_time_to_go_on() -> None:
    # "add a transformer ... with 250 kVA": the pause of 0.9 s would have cut it in two
    events = run(clip(tone(640), silence(896), tone(640), silence(900)), False, True)
    assert [type(e) for e in events] == [SpeechStarted, TurnDue, TurnDue, UtteranceEnded]
    assert len(ends(events)[0].audio) * 1000 / SR >= 640 + 896 + 640


def test_a_no_ends_after_the_long_pause() -> None:
    end = ends(run(clip(tone(1024), silence(2000)), False, pause_ms=1504))[0]
    assert end.ended_at_ms == 1024 + 1504
    assert len(end.audio) * 1000 / SR == 1024 + 7 * FRAME_MS  # the long pause is not transcribed


def test_without_an_answer_silence_decides() -> None:
    assert ends(run(clip(tone(1024), silence(900)), None))[0].ended_at_ms == 1024 + 16 * FRAME_MS


def test_each_pause_is_judged_anew() -> None:
    # a no in the first pause does not hold for the second, which has no answer
    events = run(clip(tone(640), silence(640), tone(640), silence(900)), False, None)
    assert ends(events)[0].ended_at_ms == 640 + 640 + 640 + 16 * FRAME_MS


def test_audio_waits_while_the_question_is_open() -> None:
    seg = Segmenter(EnergyVad(), SegmenterConfig(partial_interval_ms=0, turn_ms=250))
    first = seg.push(clip(tone(1024), silence(320)))
    assert isinstance(first[-1], TurnDue)
    assert seg.push(clip(tone(640), silence(320))) == []
    after = seg.answer(False)  # the words that came in meanwhile belong to the same utterance
    assert [type(e) for e in after] == [TurnDue]
    assert len(after[0].audio) > len(first[-1].audio)  # type: ignore[union-attr]
    assert [type(e) for e in seg.answer(True)] == [UtteranceEnded]


@pytest.mark.parametrize("what", ["flush", "reset"])
def test_stop_and_reset_withdraw_the_question(what: str) -> None:
    seg = Segmenter(EnergyVad(), SegmenterConfig(partial_interval_ms=0, turn_ms=250))
    assert isinstance(seg.push(clip(tone(1024), silence(256)))[-1], TurnDue)
    if what == "flush":
        assert [type(e) for e in seg.flush()] == [UtteranceEnded]
    else:
        seg.reset()
    assert seg.answer(True) == []  # nothing is open any more
    assert [type(e) for e in seg.push(tone(640))] == [SpeechStarted]


def test_no_partial_while_the_speaker_thinks() -> None:
    seg = Segmenter(EnergyVad(), SegmenterConfig(partial_interval_ms=300, turn_ms=250))
    assert isinstance(seg.push(clip(tone(1024), silence(256)))[-1], TurnDue)
    assert not [e for e in (*seg.answer(False), *seg.push(silence(900))) if isinstance(e, PartialDue)]


# ---------------------------------------------------------------------- in a stream
def session(emit: EventLog, turns: FakeTurn, **settings: Any) -> StreamSession:
    return StreamSession(
        start=StartMessage(type="start"),
        settings=make_settings(partial_interval_ms=0, **settings),
        stt=FakeStt(text=lambda a: f"heard {len(a) * 1000 // SR} ms"),
        runner=SttRunner(workers=0),
        vad=EnergyVad(),
        emit=emit,
        turns=turns,
    )


async def feed(s: StreamSession, audio: np.ndarray) -> None:
    for part in chunks(audio):
        await s.feed_audio(part)
    await s.drain()


async def test_the_stream_asks_and_sends_no_event_for_it(event_log: EventLog) -> None:
    turns = FakeTurn(answers=(0.1, 0.9))
    await feed(session(event_log, turns), clip(tone(640), silence(896), tone(640), silence(400)))
    assert event_log.types() == ["speech_start", "speech_end", "final"]
    assert len(turns.asked) == 2


@pytest.mark.parametrize(
    ("likely", "sure", "ends_after"),
    [
        (0.7, 0.7, 256),  # done
        (0.6, 0.7, 512),  # may be: the ordinary silence
        (0.31, 0.7, 512),
        (0.3, 0.7, 1504),  # not done
        (0.6, 0.5, 256),
        (0.4, 0.5, 1504),
    ],
)
async def test_how_long_a_pause_may_be(event_log: EventLog, likely: float, sure: float, ends_after: int) -> None:
    s = session(event_log, FakeTurn(answers=(likely,)), turn_threshold=sure)
    await feed(s, clip(tone(640), silence(ends_after - 32)))
    assert event_log.types() == ["speech_start"]
    await feed(s, silence(32))
    assert event_log.types() == ["speech_start", "speech_end", "final"]


async def test_a_detector_that_fails_leaves_it_to_silence(event_log: EventLog) -> None:
    turns = FakeTurn(fail=True)
    await feed(session(event_log, turns), clip(tone(640), silence(480)))
    assert event_log.types() == ["speech_start"]
    await feed(session(event_log, turns), clip(tone(640), silence(520)))
    assert event_log.types()[-2:] == ["speech_end", "final"]


def test_the_waits_come_from_the_settings() -> None:
    settings = make_settings(turn_ms=200, pause_ms=1200, silence_ms=600)
    with_turns = SegmenterConfig.from_settings(settings, turns=True)
    assert (with_turns.turn_ms, with_turns.pause_ms, with_turns.silence_ms) == (200, 1200, 600)
    assert SegmenterConfig.from_settings(settings).turn_ms == 0  # no detector: nobody is asked


# ---------------------------------------------------------------------- the real one
def test_smart_turn_tells_what_is_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from gridwright_voice import turn
    from gridwright_voice.errors import EngineUnavailable

    def offline(*_: Any, **__: Any) -> Path:
        raise OSError("no network")

    monkeypatch.setattr(turn, "find_or_download", offline)
    with pytest.raises(EngineUnavailable, match="no network"):
        SmartTurn(tmp_path).finished(np.zeros(SR, dtype=np.float32))


def test_smart_turn_hears_the_last_eight_seconds() -> None:
    """The features the model gets, without the model: a stub takes its place."""
    seen: list[np.ndarray] = []

    class Session:
        def run(self, _: None, inputs: dict[str, np.ndarray]) -> list[np.ndarray]:
            seen.append(inputs["input_features"])
            return [np.array([[0.25]], dtype=np.float32)]

    pytest.importorskip("faster_whisper")
    from faster_whisper.feature_extractor import FeatureExtractor

    detector = SmartTurn(Settings(_env_file=None).models_dir)  # type: ignore[call-arg]
    detector._session = Session()
    detector._features = FeatureExtractor(feature_size=80, sampling_rate=SR, hop_length=160, chunk_length=8, n_fft=400)
    words = tone(500)
    assert detector.finished(words) == pytest.approx(0.25)
    detector.finished(clip(tone(9000, freq=300), silence(100)))
    short, long = seen
    assert short.shape == long.shape == (1, 80, 800)
    assert short.dtype == np.float32
    assert short[0, :, :700].max() < short[0, :, 760:].max()  # silence comes in front of a short turn, not after it
