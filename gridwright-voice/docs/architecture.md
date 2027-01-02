# Architecture

Gridwright Voice turns speech into text for voice control of Gridwright. It knows nothing about grids: the
main app (`gridwright.voice`) sends the vocabulary bias with each stream and decides what each final text means.
Decisions: [ADR 0001](adr/0001-standalone-speech-service.md) here, ADR 0014 in the main repo. Binding design:
`../../docs/voice-control.md`.

## 1. The system in one picture

```mermaid
flowchart LR
    subgraph Browser["Browser (Angular)"]
        Mic["mic → AudioWorklet → 16 kHz PCM16"]
        Ctx["ScreenContext (signals)"]
        Apply["apply decision: ui · chat · control · dictate"]
    end
    subgraph Main["Main backend :8010 (gridwright.voice)"]
        Proxy["WS /api/v1/voice/stream (proxy)"]
        Router["VoiceRouter: catalogue (Tier 1) → small LLM (Tier 2, V2) → chat (Tier 3)"]
        Cat["catalogue.yaml → prompt + hotwords"]
    end
    subgraph GV["Gridwright Voice :8096 (gridwright_voice)"]
        WS["WS /v1/stream"]
        HTTP["POST /v1/audio/transcriptions · GET /health · GET /v1/models"]
        Dec["Pcm16Decoder → StreamResampler"]
        VAD["Vad: Silero ONNX (energy fallback)"]
        Seg["Segmenter (audio clock)"]
        Sess["StreamSession"]
        Run["SttRunner (bounded thread pool)"]
        STT["SpeechToText: faster-whisper / CTranslate2"]
    end
    Mic -- "binary frames" --> Proxy
    Ctx -- "context" --> Proxy
    Cat -. "start: prompt, hotwords" .-> WS
    Proxy -- "start, PCM, stop" --> WS --> Sess
    Sess --> Dec --> Seg
    Seg -- "frame" --> VAD -- "p(speech)" --> Seg
    Seg -- "speech_start · partial due · utterance ended" --> Sess
    Sess -- "audio" --> Run --> STT
    Sess -- "ready · speech_start · partial · speech_end · final · error" --> Proxy
    Proxy --> Router --> Apply
    HTTP --> Run
```

## 2. Components

| Component | Module | Responsibility |
|---|---|---|
| **API** | `gridwright_voice.api` | `create_app(settings, stt=None, vad_factory=None)`: lifespan loads and warms up the engine once (`GRIDWRIGHT_VOICE_PRELOAD`), auth (`X-API-Key` or `api_key`; `/health` is never rejected and reports `auth`), the session limit, the stream protocol (start first, then frames and control messages; a refused stream is logged at warning), and the OpenAI-compatible upload endpoint. |
| **Wire messages** | `gridwright_voice.events` | Pydantic models of `stream-events.schema.json`; parses client messages into typed ones with stable error codes. |
| **Stream session** | `gridwright_voice.session.StreamSession` | One per socket: PCM → decoder → resampler → segmenter; turns segment events into wire events; runs partials (best effort, one at a time, only when the engine keeps up) and finals (always, chained so they leave in utterance order). |
| **Segmenter** | `gridwright_voice.segmenter.Segmenter` | Pure and synchronous. Runs the VAD on 32 ms frames and decides on the audio clock when an utterance starts (`min_speech_ms`, with 300 ms of pre-roll kept), when a partial is due (`partial_interval_ms`), and when it ends (`silence_ms`, `max_utterance_s`, or `stop`). Trailing silence is trimmed to 200 ms. |
| **VAD** | `gridwright_voice.vad` | `Vad` protocol: speech probability per 512-sample frame. `SileroVad` runs Silero v6 frame by frame, carrying the LSTM state and 64 samples of context; one ONNX session is shared by all streams. `EnergyVad` (level in dBFS) is the fallback and the test double. |
| **End of a turn** | `gridwright_voice.turn` | `TurnDetector` protocol; `SmartTurn` says from the audio whether the speaker is done. The segmenter asks after `turn_ms` of silence (`TurnDue`) and holds the audio back until the session answers, from a worker thread, within a second; without an answer silence decides. |
| **Voice** | `gridwright_voice.tts` | `TextToSpeech` protocol; `SupertonicTts` makes one phrase at a time. `TtsRunner` loads it when first asked, runs it on one thread of its own, sends each phrase while the next is made, and keeps short ones. |
| **Small models** | `gridwright_voice.hub` | Finds these two on disk, without asking the hub, or downloads them. |
| **Audio** | `gridwright_voice.audio` | PCM16LE ↔ float32, a decoder that keeps a split sample between frames, a continuous linear resampler with an anti-alias FIR, and file decoding through PyAV. |
| **STT engine** | `gridwright_voice.stt.FasterWhisperStt` | Resolves `auto` (CUDA → `large-v3-turbo` float16; CPU → `small` int8), finds the model files locally first (`resolve_model_files`: the cache without a hub request, a download only when they are missing), loads once, transcribes with the client's `prompt` and `hotwords` at temperature 0 (greedy; a final it is unsure of once more with a beam of 5, a single word without the hints), no Whisper-side VAD, no conditioning on previous text. |
| **STT runner** | `gridwright_voice.stt.SttRunner` | A bounded thread pool (`GRIDWRIGHT_VOICE_STT_WORKERS`) for the blocking CTranslate2 calls, and a moving average of call time (`recent_ms`) that gates partials. |
| **Test engine** | `gridwright_voice.stt.FakeStt` | Scripted text, optional delay and failure; records each call's options. |
| **Stream client** | `gridwright_voice.client` | Plays a clip like a microphone and records events with arrival times (latency measurement, CLI `stream`, a reference for the proxy). |
| **CLI** | `gridwright_voice.cli` | `serve`, `transcribe`, `models list\|pull`, `check`, `bench`, `stream`. |

## 3. One utterance, end to end

```mermaid
sequenceDiagram
    autonumber
    participant B as Browser
    participant M as Main app (proxy + router)
    participant S as StreamSession
    participant G as Segmenter + VAD
    participant R as SttRunner (thread)
    participant W as faster-whisper
    B->>M: WS start {language, context}
    M->>S: WS /v1/stream start {sample_rate, language, prompt, hotwords}
    S-->>M: ready {session_id, model, device, language, sample_rate}
    loop every 20-100 ms
        B->>M: PCM frame
        M->>S: PCM frame
        S->>G: decode, resample, 32 ms frames
    end
    G-->>S: SpeechStarted (speech lasted min_speech_ms)
    S-->>M: speech_start {utterance_id: u1, at_ms}
    G-->>S: PartialDue (every partial_interval_ms of speech)
    alt engine idle and recent_ms <= partial_interval_ms
        S->>R: transcribe (greedy)
        R->>W: CTranslate2 call
        W-->>R: text
        R-->>S: text
        S-->>M: partial {u1, text} (unless u1 has ended)
    else engine busy or too slow
        S-->>S: skip
    end
    G-->>S: UtteranceEnded (silence_ms of silence)
    S-->>M: speech_end {u1, start_ms, end_ms} (at once: the main app's voice agent starts on the audio)
    S->>R: transcribe final (after any earlier final)
    R->>W: CTranslate2 call
    W-->>R: text, logprob, no_speech_prob
    S-->>M: final {u1, text, language, audio_ms, latency_ms, avg_logprob, no_speech_prob, start_ms, end_ms}
    M->>M: VoiceRouter(text, screen context)
    M-->>B: final + decision
    B->>M: stop
    M->>S: stop
    S-->>M: (finals of any open utterance)
    S-->>M: close 1000
```

## 4. Threading model

| Thread | Runs | Must not |
|---|---|---|
| Event loop (one, uvicorn) | Socket I/O, JSON, PCM decoding, resampling, the VAD (Silero ~0.1 ms per 32 ms frame), segmentation, event emission (one send lock per socket) | Call CTranslate2 or decode files (both block for 0.3–3 s) |
| `gridwright_voice-stt` pool (`GRIDWRIGHT_VOICE_STT_WORKERS`, default 1) | Model load, warm-up, every `transcribe` call (CTranslate2 releases the GIL and uses `GRIDWRIGHT_VOICE_CPU_THREADS` internal threads) | — |
| Default asyncio thread pool | Decoding uploaded files (PyAV), the model-cache check in `/v1/models` | — |

One pool worker means engine calls are serialised across all streams: a second user's final waits for the first
one's. That is the right default on a laptop CPU, where parallel calls would only share the same cores; on a GPU,
raise `GRIDWRIGHT_VOICE_STT_WORKERS` (it also sets CTranslate2's `num_workers`).

Ordering and dropping rules (tested in `tests/test_session.py` and `tests/test_contract.py`):

- At most one partial per stream is in flight; a due partial is skipped while one runs, and skipped altogether
  while the runner's `recent_ms` exceeds `GRIDWRIGHT_VOICE_PARTIAL_INTERVAL_MS`, because it would still be running when
  the speaker stops and the final would queue behind it.
- No partial is started once the speaker has paused for half of `silence_ms`.
- A partial whose utterance has ended (or was reset) is dropped when it returns.
- Each final awaits the previous one: finals leave in utterance order even with several workers.

## 5. Latency budget

From the moment the user stops speaking to the moment the main app has the final text (measured numbers in
[models.md](models.md)):

| Step | Budget | Notes |
|---|---|---|
| Capture and transport | 20–100 ms | Frame size in the browser's AudioWorklet (40 ms in the tests); localhost hops are < 1 ms |
| End-of-utterance detection | `GRIDWRIGHT_VOICE_SILENCE_MS` = 500 ms | The cost of not cutting people off mid-sentence; 300–400 ms is possible for short commands |
| Queue | 0 ms when idle | A partial in flight is avoided by the gating rules above; another user's final can add one call |
| Inference (one Whisper call, the 30 s window is always encoded) | CPU, this laptop (i5-1235U, int8, 8 threads): `tiny` ~0.4 s, `base` ~0.7 s, `small` ~2.3 s. CUDA `large-v3-turbo`: ~0.2–0.4 s (not measured here) | Independent of utterance length for commands |
| Routing in the main app (Tier 1) | < 1 ms | Catalogue match |
| **Total, `small` on this CPU (the `auto` default)** | **2.96 s measured** (median; 2.85–3.05) | No partials: the engine is slower than the partial interval |
| **Total, `base` on this CPU** | **1.33 s measured** (1.26–1.43) | |
| **Total, `tiny` on this CPU** | **1.00 s measured** (0.93–1.17) | Partials on (one call ~0.35 s) |

## 6. Deployment

- Local: `gridwright-voice serve` beside the main app (the repo's `start.ps1` may start it when the venv exists).
- The service binds to 127.0.0.1 by default. To expose it, set `GRIDWRIGHT_VOICE_API_KEY` and put it behind the main app;
  the browser should only ever talk to the main app (design rule 5).
- A GPU host runs the same code; set `GRIDWRIGHT_VOICE_URL` on the main app to it.

## Change history

| Date | Change |
|---|---|
| 2026-12-20 | First version, as built in V1 |
| 2026-12-20 | Review fixes (F2, F10): `/health` reports `auth`, refused streams are logged at warning, model files are resolved from the local cache before the hub |
| 2026-12-25 | `speech_end` is sent when the segmenter ends an utterance, before the final is transcribed; the segmenter records where each utterance's audio starts (`start_ms`), so `speech_end` and the final carry the clip's span on the audio clock (V4, `../../docs/voice-agent.md` §12) |
| 2026-12-27 | A final the quick pass is unsure of is decoded a second time with a beam of 5, a single word without the client's hints; one thread per core; `serve` raises its priority on Windows; speech counts from 120 ms ([models.md](models.md), sections 5 and 6) |
| 2026-12-28 | The end of a turn is heard (`turn.py`), text is read aloud (`tts.py`, `POST /v1/audio/speech`); the segmenter has a module of its own |
