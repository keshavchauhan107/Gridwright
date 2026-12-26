"""StreamSession: PCM in, contract events out, with FakeStt and the energy VAD."""

from __future__ import annotations

import time
from typing import Any

import numpy as np

from gridwright_voice.audio import float32_to_pcm16le
from gridwright_voice.config import Settings
from gridwright_voice.events import StartMessage
from gridwright_voice.session import StreamSession
from gridwright_voice.stt import FakeStt, SttRunner
from gridwright_voice.vad import EnergyVad
from synth import SR, EventLog, clip, make_settings, silence, tone


def by_length(audio: np.ndarray) -> str:
    return f"heard {len(audio) * 1000 // SR} ms"


def session(
    emit: EventLog,
    stt: FakeStt,
    settings: Settings | None = None,
    runner: SttRunner | None = None,
    **start: Any,
) -> StreamSession:
    return StreamSession(
        start=StartMessage(type="start", **start),
        settings=settings or make_settings(),
        stt=stt,
        runner=runner or SttRunner(workers=0),
        vad=EnergyVad(),
        emit=emit,
        session_id="s1",
    )


async def feed(s: StreamSession, audio: np.ndarray, rate: int = SR, drain: bool = True) -> None:
    """Send 40 ms PCM frames; with ``drain`` wait for engine work after each, so timing is deterministic."""
    step = int(rate * 0.04)
    for i in range(0, len(audio), step):
        await s.feed(float32_to_pcm16le(audio[i : i + step]))
        if drain:
            await s.drain()


async def test_ready_event_reports_the_engine(event_log: EventLog) -> None:
    s = session(event_log, FakeStt(), language="hi", sample_rate=48000)
    assert s.ready_event() == {
        "type": "ready",
        "session_id": "s1",
        "model": "fake",
        "device": "cpu",
        "language": "hi",
        "sample_rate": 48000,
    }


async def test_speech_start_partials_and_final(event_log: EventLog) -> None:
    s = session(event_log, FakeStt(text=by_length))
    await feed(s, clip(silence(320), tone(2048), silence(800)))
    assert event_log.types() == ["speech_start", "partial", "partial", "partial", "speech_end", "final"]
    start, final = event_log.of("speech_start")[0], event_log.of("final")[0]
    assert start == {"type": "speech_start", "utterance_id": "u1", "at_ms": 320}
    assert [p["text"] for p in event_log.of("partial")] == ["heard 896 ms", "heard 1504 ms", "heard 2112 ms"]
    assert final["utterance_id"] == "u1"
    assert final["text"] == "heard 2560 ms"
    assert final["audio_ms"] == 2560
    assert final["language"] == "en"
    assert final["latency_ms"] >= 0
    assert final["avg_logprob"] == -0.2
    assert final["no_speech_prob"] == 0.01
    # speech_end, before transcription: where the transcribed audio lies on the audio clock (the onset at 320 ms
    # minus the 300 ms pre-roll, to a frame), the same span as the final's
    end = event_log.of("speech_end")[0]
    assert end == {"type": "speech_end", "utterance_id": "u1", "start_ms": 32, "end_ms": 32 + 2560}
    assert (final["start_ms"], final["end_ms"]) == (end["start_ms"], end["end_ms"])


async def test_unchanged_partials_are_not_repeated(event_log: EventLog) -> None:
    s = session(event_log, FakeStt(text="switch to schematic"))
    await feed(s, clip(tone(2048), silence(800)))
    assert event_log.types() == ["speech_start", "partial", "speech_end", "final"]


async def test_vocabulary_and_language_reach_the_engine(event_log: EventLog) -> None:
    stt = FakeStt()
    s = session(event_log, stt, language="hi", prompt="Voice commands for a grid app.", hotwords=["busbar", "RMU"])
    await feed(s, clip(tone(1500), silence(800)))
    kinds = [c.options.fast for c in stt.calls]
    assert kinds[-1] is False  # the final
    assert any(kinds)  # at least one partial, decoded the fast way
    for call in stt.calls:
        assert call.options.language == "hi"
        assert call.options.prompt == "Voice commands for a grid app."
        assert call.options.hotwords == ("busbar", "RMU")


async def test_auto_language_lets_the_engine_detect(event_log: EventLog) -> None:
    stt = FakeStt(language="hi")
    s = session(event_log, stt, language="auto")
    await feed(s, clip(tone(600), silence(800)))
    assert stt.calls[-1].options.language is None
    assert event_log.of("final")[0]["language"] == "hi"


async def test_other_sample_rates_are_resampled(event_log: EventLog) -> None:
    rate = 48000
    speech = (0.3 * np.sin(2 * np.pi * 440 * np.arange(rate * 1024 // 1000) / rate)).astype(np.float32)
    audio48 = clip(
        np.zeros(rate * 320 // 1000, dtype=np.float32), speech, np.zeros(rate * 800 // 1000, dtype=np.float32)
    )
    s = session(event_log, FakeStt(text=by_length), sample_rate=rate)
    await feed(s, audio48, rate=rate)
    # the same utterance as at 16 kHz (see test_segmenter), within a frame
    assert abs(event_log.of("speech_start")[0]["at_ms"] - 320) <= 32
    assert abs(event_log.of("final")[0]["audio_ms"] - 1536) <= 64


async def test_sample_rate_defaults_to_the_setting(event_log: EventLog) -> None:
    s = session(event_log, FakeStt(), settings=make_settings(sample_rate=8000))
    assert s.ready_event()["sample_rate"] == 8000
    explicit = session(event_log, FakeStt(), settings=make_settings(sample_rate=8000), sample_rate=16000)
    assert explicit.ready_event()["sample_rate"] == 16000


async def test_reset_drops_the_open_utterance(event_log: EventLog) -> None:
    s = session(event_log, FakeStt(), settings=make_settings(partial_interval_ms=0))
    await feed(s, tone(600))
    await s.reset()
    await feed(s, silence(800))
    assert event_log.types() == ["speech_start"]
    await feed(s, clip(tone(500), silence(800)))
    assert event_log.types() == ["speech_start", "speech_start", "speech_end", "final"]
    assert event_log.of("final")[0]["utterance_id"] == "u2"
    assert event_log.of("speech_end")[0]["utterance_id"] == "u2"  # none for the dropped utterance


async def test_stop_flushes_the_open_utterance(event_log: EventLog) -> None:
    s = session(event_log, FakeStt(text=by_length), settings=make_settings(partial_interval_ms=0))
    await feed(s, tone(800))
    assert event_log.types() == ["speech_start"]
    await s.stop()
    assert event_log.types() == ["speech_start", "speech_end", "final"]
    # everything sent, including the pre-roll and the part-frame at the end
    assert event_log.of("final")[0]["audio_ms"] == 800
    assert event_log.of("speech_end")[0] == {"type": "speech_end", "utterance_id": "u1", "start_ms": 0, "end_ms": 800}


async def test_stop_without_speech_emits_nothing(event_log: EventLog) -> None:
    s = session(event_log, FakeStt())
    await feed(s, silence(500))
    await s.stop()
    assert event_log.events == []


async def test_engine_failure_is_an_error_event_and_the_stream_goes_on(event_log: EventLog) -> None:
    stt = FakeStt(fail=True)
    s = session(event_log, stt, settings=make_settings(partial_interval_ms=0))
    await feed(s, clip(tone(500), silence(800)))
    assert event_log.events[-1] == {"type": "error", "code": "transcription_failed", "message": "fake failure"}
    stt.fail = False
    await feed(s, clip(tone(500), silence(800)))
    assert event_log.events[-1]["type"] == "final"
    assert event_log.events[-1]["utterance_id"] == "u2"


async def test_an_unexpected_engine_exception_still_reaches_the_client(event_log: EventLog) -> None:
    def broken(audio: np.ndarray) -> str:
        raise RuntimeError("CUDA out of memory")

    s = session(event_log, FakeStt(text=broken))
    await feed(s, clip(tone(1500), silence(800)))  # the partials fail quietly, the final as an error event
    assert event_log.types() == ["speech_start", "speech_end", "error"]
    assert event_log.events[-1]["code"] == "transcription_failed"
    assert "CUDA out of memory" in event_log.events[-1]["message"]


async def test_finals_keep_utterance_order_when_the_engine_is_slow_on_the_first(event_log: EventLog) -> None:
    def slow_first(audio: np.ndarray) -> str:
        long = len(audio) > SR  # the first utterance is the long one
        time.sleep(0.3 if long else 0.0)
        return "first" if long else "second"

    s = session(
        event_log, FakeStt(text=slow_first), settings=make_settings(partial_interval_ms=0), runner=SttRunner(workers=2)
    )
    await feed(s, clip(tone(1500), silence(600), tone(300), silence(800)), drain=False)
    await s.stop()
    assert [f["text"] for f in event_log.of("final")] == ["first", "second"]


async def test_partials_are_skipped_while_one_is_running_and_dropped_after_the_final(event_log: EventLog) -> None:
    stt = FakeStt(text=by_length, delay_s=0.4)
    runner = SttRunner(workers=1)
    s = session(event_log, stt, runner=runner)
    await feed(s, clip(tone(2500), silence(800)), drain=False)  # all audio arrives while the first partial runs
    await s.stop()
    partial_calls = [c for c in stt.calls if c.options.fast]
    assert len(partial_calls) == 1
    # the partial finished after the utterance had ended, so only the final went out
    assert event_log.types() == ["speech_start", "speech_end", "final"]
    runner.shutdown()


async def test_partials_wait_until_the_engine_keeps_up(event_log: EventLog) -> None:
    runner = SttRunner(workers=0)
    runner.recent_ms = 2300.0  # small on a laptop CPU: slower than the 600 ms interval
    stt = FakeStt(text=by_length)
    s = session(event_log, stt, runner=runner)
    await feed(s, clip(tone(2048), silence(800)))
    assert event_log.types() == ["speech_start", "speech_end", "final"]
    assert all(not c.options.fast for c in stt.calls)


async def test_runner_measures_calls() -> None:
    runner = SttRunner(workers=1)
    stt = FakeStt(delay_s=0.05)
    assert runner.keeps_up(10)
    ms = await runner.warm_up(stt)
    assert ms >= 45
    assert not runner.keeps_up(10)
    assert runner.keeps_up(1000)
    runner.shutdown()


async def test_frames_split_anywhere_give_the_same_events(server_event_validator: Any) -> None:
    audio = clip(silence(200), tone(1200), silence(800))
    pcm = float32_to_pcm16le(audio)
    results = []
    for size in (1, 333, 1280, 9999):
        log = EventLog(server_event_validator)
        s = session(log, FakeStt(text=by_length))
        for i in range(0, len(pcm), size):
            await s.feed(pcm[i : i + size])
            await s.drain()
        results.append([(e["type"], e.get("text"), e.get("at_ms"), e.get("audio_ms")) for e in log.events])
    assert results[0][0][0] == "speech_start"
    assert all(r == results[0] for r in results)
