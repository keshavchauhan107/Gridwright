# Voice control (Gridwright Voice)

> Part of the [flow docs](README.md). Last verified against the code: 2026-12-20 (backend, browser and `gridwright-voice/`;
> live end-to-end test the same day, section 9; the review fixes F1–F10 are described as built).

## 1. What it does

The user drives the app by speaking: "switch to schematic", "open feeder Riverbend", "open the layers", "run a
load flow", "what if the load grows twenty percent", "yes go ahead", "stop listening". Speech becomes text in the
**Gridwright Voice** service (`gridwright-voice/`, port 8096: Silero VAD + faster-whisper, no language model) or, when that
service is not configured or down, in the browser's Web Speech API. Either way the main app decides what the sentence
means: the **voice router** (`gridwright.voice`) matches it against a command catalogue with the **screen context**
(what the user is looking at) and returns a `VoiceDecision`. The browser then applies UI actions at once (views,
panels, zoom, overlays), sends drawing, editing and study requests to the normal chat turn (steps, approvals, undo),
or performs a control (stop, cancel, confirm, reject, dictation on/off, new chat, help). A final the recogniser is
not sure about may still navigate or be typed, but never confirms, cancels or starts a chat turn: the user sees
"Did you say ...?" instead.

The screen context also travels with every typed chat message, so the agent sees a compact `Screen: {...}` line
and understands "this feeder", "it" and "the selected breaker". Design and contracts:
[docs/voice-control.md](../voice-control.md); decision: [ADR 0014](../adr/0014-voice-control-gridwright-voice.md); service
code map: [`gridwright-voice/.claude/CLAUDE.md`](../../gridwright-voice/.claude/CLAUDE.md).

## 2. Entry points

| Trigger | Where | Calls |
|---|---|---|
| Mic button in the composer | [composer.component.ts](../../frontend/src/app/features/chat/composer/composer.component.ts) `voice.toggle()` | `VoiceService.toggle()` → `start()` → lazy `import('./voice-controller')` → `VoiceController.start()` ([voice.service.ts](../../frontend/src/app/features/voice/voice.service.ts)) |
| Command / Dictate toggle, "?" button, voice line | composer | `VoiceService.setMode()`, `openHelp()`; `VoiceHelpComponent` (`@defer`) |
| Engine choice (page load, and again before a start when Gridwright Voice was down) | `VoiceService.loadStatus()` | `GET /api/v1/voice/status` → [voice.py](../../backend/src/gridwright/api/v1/voice.py) `status` → `VoiceRuntime.status()` |
| Mic, Gridwright Voice available | `VoiceController.startGridVoice()` → `GridVoiceSession.open()` | `WS /api/v1/voice/stream` → `voice.py` `stream` → `VoiceStreamProxy` → Gridwright Voice `WS /v1/stream` |
| Mic, no Gridwright Voice | `VoiceController.startBrowser()` → `VoiceInput` (Web Speech, `composer/voice-input.ts`) | each settled phrase → `VoiceController.route()` → `POST /api/v1/voice/route` → `VoiceRuntime.route` |
| Camera button in the composer, "turn on the camera", or a yes to "Turn it on?" (V4.5) | [camera.component.ts](../../frontend/src/app/features/camera/camera.component.ts) (`@defer`), there while `store.camera()` is `starting` or `on` | stills and clips for `POST /api/v1/voice/look`; a photo of a drawing for `POST /api/v1/sketches` |
| "What can I say?" (button, the spoken control `help`, or `open_panel` / `close_panel` `help`) | [voice-help.component.ts](../../frontend/src/app/features/voice/voice-help.component.ts) | `GET /api/v1/voice/commands` |
| Any chat message (typed or spoken) | `chat.service.ts` → `POST /api/v1/chat/threads/{id}/messages` with `context` | `ChatService._run_turn` → `ScreenContext.summary()` |
| Director mode (`?uiHook=1`) | `window.gridplanUi.state().screen`, `gridplanUi.apply(actions)` ([app.ts](../../frontend/src/app/app.ts)) | the screen context as the browser builds it; the same UI actions |
| `.\start.ps1` | [start.ps1](../../start.ps1) Gridwright Voice block | `python -m gridwright_voice.cli serve --port 8096` from `~/.venvs/gridwright-voice`, waits up to 180 s for `/health`, passes `GRIDWRIGHT_VOICE_URL` to the app; `-NoVoice` / `-VoicePort`; `stop.ps1 -Ports` covers 8096 |
| `gridwright-voice serve \| transcribe \| models` | [gridwright-voice/src/gridwright_voice/cli.py](../../gridwright-voice/src/gridwright_voice/cli.py) | the speech service itself (see `gridwright-voice/README.md`) |

## 3. Flow at a glance

Streaming path (Gridwright Voice configured, reachable and loaded):

```mermaid
sequenceDiagram
    participant C as Composer + VoiceService
    participant VC as VoiceController / GridVoiceSession (lazy)
    participant P as VoiceStreamProxy (main app :8010)
    participant R as VoiceRouter + FeederIndex
    participant V as Gridwright Voice :8096
    C->>P: GET /voice/status (once per page; again before a start when Gridwright Voice was down)
    P->>V: GET /health (X-API-Key, shared client, 1.5 s; cached 10 s)
    V-->>P: {status ok, loaded, auth, model ...}
    P-->>C: {engine gridwright-voice, reachable, model, language, error null}
    C->>VC: import('./voice-controller'), start()
    VC->>P: WS /api/v1/voice/stream + {"type":"start","language","context":{ScreenContext},"thread_id"}
    P->>R: warm() - feeder names load in the background
    P->>V: WS /v1/stream + {"type":"start","sample_rate":16000,"language","prompt"}
    V-->>P: {"type":"ready",...}
    P-->>VC: ready (relayed unchanged; the browser waited at most 20 s)
    VC->>VC: getUserMedia -> AudioWorklet (2048 samples) -> Pcm16Downsampler 16 kHz
    loop while the user speaks
        VC->>P: binary PCM16LE mono 16 kHz frames
        P->>V: same frames
        VC->>P: {"type":"context",...} when the screen changes (400 ms debounce)
        V-->>P: speech_start / partial
        P-->>VC: relayed unchanged (partial -> composer voice line)
        V-->>P: {"type":"final","text","avg_logprob","no_speech_prob",...}
        P->>R: route(text, latest context, avg_logprob, no_speech_prob)
        R-->>P: VoiceDecision (Tier 1 catalogue, else Tier 3 chat; gate may downgrade to none)
        P-->>VC: final + "decision"
        VC->>VC: applyDecision: ui -> toast + store.applyActions · chat -> chat.send(chat_text, {model}) · control · dictate · none + say -> toast
    end
    VC->>P: {"type":"stop"}
    P->>V: {"type":"stop"} - flush, last final
    V-->>P: final (if an utterance was open), then close 1000
    P-->>VC: final + decision (still carried out), then close 1000 (the proxy relays until Gridwright Voice closes, cap 30 s; the browser waits, cap 30 s)
```

Fallback path (no `GRIDWRIGHT_VOICE_URL`, the service is down, degraded, still loading, or rejects the key):

```mermaid
sequenceDiagram
    participant VC as VoiceController (browser)
    participant W as Web Speech API (VoiceInput)
    participant A as /api/v1/voice (main app)
    participant R as VoiceRouter
    VC->>A: GET /voice/status
    A-->>VC: {"engine":"browser","configured":...,"error":null | "unauthorised" | "degraded" | "loading" | "busy"}
    Note over VC,A: or WS /voice/stream answers {"type":"error","code":"engine_unavailable"} and closes 1013
    VC->>VC: info toast with the reason ("Gridwright Voice is loading the speech model; using browser speech for now", "... rejected the app's API key; ...", "... is busy with other sessions; ...", "... is not available; using browser speech")
    VC->>W: start recognition (continuous)
    W-->>VC: settled phrase (final transcript)
    VC->>A: POST /voice/route {"text","context","thread_id"}  (no confidence fields: no gate)
    A->>R: route(text, context)
    R-->>A: VoiceDecision
    A-->>VC: VoiceDecision (same shape as on the stream)
    VC->>VC: apply it exactly as on the streaming path (dictate mode: only dictate_off / stop act, the rest is typed)
```

Inside Gridwright Voice, one utterance:

```mermaid
sequenceDiagram
    participant WS as api.py stream / _pump
    participant S as StreamSession
    participant G as Segmenter + Silero VAD
    participant E as SttRunner -> faster-whisper
    WS->>S: feed(PCM16 frame) - decode, resample to 16 kHz
    S->>G: push(audio): speech probability per 32 ms frame
    G-->>S: SpeechStarted (>= 120 ms of speech)
    S-->>WS: emit speech_start {utterance_id, at_ms}
    G-->>S: PartialDue every 600 ms of speech (only if the engine keeps up with the interval)
    S->>E: run(audio so far, fast options) - one partial at a time
    E-->>S: text -> emit partial
    G-->>S: UtteranceEnded (500 ms silence, 15 s max, or stop)
    S->>E: run(utterance audio, prompt, at most 24 + 25 tokens per second) - finals chained in utterance order
    E-->>S: Transcription (text, avg_logprob, no_speech_prob)
    S-->>WS: emit final {utterance_id, text, language, audio_ms, latency_ms, avg_logprob, no_speech_prob}
```

## 4. Step-by-step walkthrough

### 4.1 The browser: mic, engine choice, start

1. **`VoiceService`** ([voice.service.ts](../../frontend/src/app/features/voice/voice.service.ts), root, in the initial
   bundle, ~2.3 kB) holds what the composer binds to: `mode` (`command` by default, `dictate`; remembered in
   `localStorage['gridplan.voiceMode']`), `status`, `engine`, `engineLabel`, `supported`, `connecting`, `listening`,
   `partial`, `recognised`, `helpOpen`. Its constructor calls `loadStatus()` (`GET /voice/status`) once per page.
   `engine` is `gridwright-voice` when the answer says `engine: "gridwright-voice"`, `reachable` is not `false` and the browser
   can capture (`getUserMedia` + WebSocket, a secure context), else `browser`; a failed request (older server, 404)
   also means `browser`. When the status carries `error`, the toast on the next start says why (F2).
2. **The mic button** calls `VoiceService.toggle()`: listening or connecting → `stop()`, else `start()`. `start()` sets
   `connecting`, loads the controller with a dynamic `import('./voice-controller')` the first time (the chunk is
   retried if the load failed), then calls `VoiceController.start()`; a stop that arrives while the chunk loads is
   honoured (`wanted`). `voice-controller` (11.4 kB, incl. `LiveDraft`), `gridwright-voice-session` (WebSocket,
   AudioWorklet, PCM; 6.2 kB) and `voice-help` (5.0 kB) are lazy chunks; the initial bundle is 1,232 kB, of which
   voice is `VoiceService` (~2.3 kB) and `screen-context` (~1.6 kB).
3. **`VoiceController.start()`** ([voice-controller.ts](../../frontend/src/app/features/voice/voice-controller.ts)):
   awaits `statusReady`; when the engine is `browser` although Gridwright Voice is configured (it was down, loading or
   failed), it asks `/voice/status` again, so a service that came back is used. A `startTicket` makes a `stop()`
   pressed while connecting drop the start. Engine `gridwright-voice` → `startGridVoice()`; anything else, or a Gridwright Voice
   failure before `ready` → `startBrowser()` (4.7).
4. **`GridVoiceSession.open()`** ([gridwright-voice-session.ts](../../frontend/src/app/features/voice/gridwright-voice-session.ts),
   lazy): opens `ws(s)://<same host>/api/v1/voice/stream` and sends `{"type":"start", context, thread_id, language}`
   (`language` from `/voice/status`), then waits for `ready` (cap 20 s; the first stream may load the model). An
   `error` event or a close before `ready` rejects with `EngineUnavailable`: the controller sets the engine to
   `browser`, toasts why and starts Web Speech. The toast (F2) maps the reason, whether it came from `/voice/status`
   `error` (checked on every mic press when `configured` is true and the engine is `browser`) or from the server's
   `error` event before `ready`: `loading` → "Gridwright Voice is loading the speech model; using browser speech for now";
   `unauthorised` → "Gridwright Voice rejected the app's API key; using browser speech"; `busy` → "Gridwright Voice is busy with
   other sessions; using browser speech"; another code → "Gridwright Voice is not available (<code>); using browser
   speech"; a message → "<message>; using browser speech". Failures without a server event (the 20 s `ready` timeout,
   connection refused) keep the generic "Gridwright Voice is not available; using browser speech".
5. After `ready`, **`startCapture()`** ([audio-capture.ts](../../frontend/src/app/features/voice/audio-capture.ts)):
   `getUserMedia` (mono, echo cancellation and noise suppression on), an `AudioWorklet` loaded from a Blob URL
   (ScriptProcessor only when AudioWorklet is missing) that mixes to mono and posts frames of `FRAME = 2048` captured
   samples (~43 ms at 48 kHz); the main thread resamples them with `Pcm16Downsampler` ([pcm.ts](../../frontend/src/app/features/voice/pcm.ts),
   box filter, chunk-invariant) to 16 kHz PCM16LE and sends binary frames; above `MAX_BUFFERED` (1 MiB) of unsent audio
   frames are dropped. A microphone problem is a `MicError` (error toast, no fallback: the other engine needs the
   microphone too).
6. **Screen context while streaming**: an `effect` in the controller reads `buildScreenContext(store)` whenever a
   store signal it depends on changes and sends `{"type":"context", context}` after a 400 ms debounce, only when the
   JSON differs from the last one sent. **Live words**: in command mode the composer's voice line shows the `partial`
   text ("Listening — say a command or ask a question" meanwhile), the engine name and a "?" for the help; in dictate
   mode the words being recognised appear in the draft as they are spoken (the user's 2026-11-13 live-writing rule)
   through `LiveDraft` ([live-draft.ts](../../frontend/src/app/features/voice/live-draft.ts)): the draft is what was
   typed + the settled phrases still awaiting their `/voice/route` decision + the words in progress, and the user's
   own edits win. Gridwright Voice `partial` events are written per utterance id and the `final` replaces them (typed) or
   removes them (a control, or a low-confidence `none`); the browser engine's interim words appear after the typed
   text and are replaced on each update (4.7).

### 4.2 Status and help (backend)

7. **`GET /voice/status`** ([voice.py](../../backend/src/gridwright/api/v1/voice.py) `status`) calls
   `voice_runtime(services)` ([runtime.py](../../backend/src/gridwright/voice/runtime.py)), which keeps one
   `VoiceRuntime` per app in `services.extras["voice"]`, and `warm()`s the feeder index in the background so the first
   utterance does not wait. `status()` returns `{engine, configured, reachable, model, language, error}`:
   - no `GRIDWRIGHT_VOICE_URL` → `engine: "browser"`, `configured: false`, `error: null`;
   - otherwise `GridVoiceClient.health()` ([gridwright_voice_client.py](../../backend/src/gridwright/services/gridwright_voice_client.py))
     calls `GET {url}/health` with the configured `X-API-Key` on the shared client `VoiceRuntime.http_client()`
     (made by `health_http_client()`: `trust_env=False`, `HEALTH_TIMEOUT_S` 1.5 s, no TLS context for a plain
     `http://` URL; F3). The checks run in this order: `auth: "invalid"` → `browser` with `error: "unauthorised"`;
     else a `status` other than `ok` → `browser` with that status as `error` (`"degraded"`); else `loaded: false` →
     `browser` with `error: "loading"` (cached `LOADING_TTL_S` 2 s); else `engine: "gridwright-voice"` and the service's
     `model`. Unreachable → `reachable: false`, `error: null`.
   - `camera` (V4.5) says whether the browser may offer its camera (`GRIDWRIGHT_VOICE_AGENT_CAMERA`); it does when
     `enumerateDevices()` lists one, and again when one is plugged in or out (`VoiceService.offerCamera`).
   - The answer is cached for 10 s (`STATUS_TTL_S`). A stream that fails to open clears the cache (`forget_status`),
     except after an upstream `unauthorised` or `busy` (`STICKY_STREAM_ERRORS`), where `{engine: "browser",
     reachable: true, error: <code>}` is cached for the TTL instead (F2), so the browser stops paying a failed stream
     per mic press.
   - Measured after F3: 7.6–7.9 ms with the service up (server side, uncached; the first call, 65 ms, creates the
     shared client), 0.9 ms cached, 1.50–1.55 s with the service down.
8. **`GET /voice/commands`** returns `{version, commands: [{id, kind, examples, say}]}` from the catalogue
   ([catalogue.py](../../backend/src/gridwright/voice/catalogue.py) `Command.help`). With the voice agent on, examples of how
   to draw (`draw.agent`), what to ask (`ask.agent`, V4.4) and what to show (`camera.agent`, V4.5) come first. The browser's
   `VoiceHelpComponent` groups them by id prefix, fetched once per page: at most eight examples per group, one of
   every command before a second of any (`groupCommands`).

### 4.3 The streaming path (proxy)

9. **`stream`** ([voice.py](../../backend/src/gridwright/api/v1/voice.py)): the HTTP middleware does not see WebSockets,
   so the handler checks `GRIDWRIGHT_API_KEYS` itself (`X-API-Key` header or `api_key` query parameter; wrong or missing
   → close 1008 before accepting). It accepts and hands the socket to `VoiceStreamProxy`
   ([stream.py](../../backend/src/gridwright/voice/stream.py)).
10. **`VoiceStreamProxy.run`** waits up to 10 s for the first message, which must be `{"type":"start"}` (else an
    `error` with code `bad_request` and close 1008). It parses `context` with `parse_context` (invalid → an empty
    context, never an error) and keeps `thread_id` for the logs.
11. It starts `runtime.warm()` (feeder index) and opens the upstream with `GridVoiceClient.open_stream(start)`:
    `websockets` connects to `ws://<host>/v1/stream` (from `GRIDWRIGHT_VOICE_URL`, `https` → `wss`) with `X-API-Key`
    when `GRIDWRIGHT_VOICE_API_KEY` is set, no proxy, no compression, an open timeout of
    `GRIDWRIGHT_VOICE_TIMEOUT_SECONDS`, and sends `{"type":"start","sample_rate":16000,"language","prompt"}`:
    - `language`: the browser's choice when it is `en`, `hi` or `auto`, else `GRIDWRIGHT_VOICE_LANGUAGE`;
    - `prompt`: `Catalogue.prompt([active feeder name, active feeder code])`: "Grid planning terms: ..." (the names and the
      catalogue's `vocabulary`), then the sentences of `spoken` ("Validate the feeder. ..."), at most 900 characters.
    Not configured or not reachable → `{"type":"error","code":"engine_unavailable","message"}` and close **1013**; the
    browser switches to Web Speech. Any upstream `error` event before `ready` (`unauthorised`, `busy`, ...) is logged
    at warning with its code and message, and the upstream close code is kept in the message (F2). When Gridwright Voice
    closes before `start` can be sent, `open_stream` waits up to `REFUSAL_WAIT_S` (1 s) for its `error` event and
    raises `GridVoiceStreamError` (`upstream_code`, `close_code`); the proxy then sends the browser
    `{"type":"error","code":<upstream code>,"message":…}` and then `engine_unavailable`, the same sequence as on the
    relay path, e.g. "Gridwright Voice refused the stream: unauthorised (Missing or wrong X-API-Key); close code 1008".
12. **`_relay`** runs two tasks until one ends:
    - `_browser_to_upstream`: binary frames go up unchanged (`send_audio`) and into the proxy's `PcmRing` (the last
      30 s, V4: [voice/media.py](../../backend/src/gridwright/voice/media.py)); `{"type":"context"}` replaces the context
      used for routing (and its optional `mode`, `command` or `dictate`, as in `start`); `reset` is forwarded; `stop`
      is forwarded and then the task keeps the stream open for the flush (F4); anything else gets an `error`
      `bad_message`; a disconnect ends the task.
    - `_upstream_to_browser`: every event is relayed unchanged, except `final`, to which it adds
      `decision = runtime.decide(text, latest context, avg_logprob, no_speech_prob, ...)`. V4.2
      ([voice-agent.md](../voice-agent.md)): on `speech_end` (relayed too) the proxy cuts the utterance's clip from the
      ring (`start_ms`..`end_ms` ± 100 ms, as WAV) and, in command mode with `GRIDWRIGHT_VOICE_AGENT_EARLY`,
      asks the model that hears at once (`runtime.start_agent`); a view change it answers goes to the browser as an
      `agent` event without waiting for Whisper (`_apply_early`). Each `final` is decided in its own task, so partials
      keep flowing, and the finals are still sent in utterance order; a view change already applied is confirmed
      (`applied`) or taken back, and the answer on the audio goes along as a second reading of the words (`early`, step 18).
      In dictate mode only the catalogue routes (nothing goes to the agent).
13. **Stop (F4)**: after the browser's `stop`, the proxy relays until Gridwright Voice has flushed and closed (cap 30 s), then
    closes the browser socket with 1000. When Gridwright Voice breaks off (`DependencyUnavailableError` from `events()` or a
    send), the browser gets `engine_unavailable` and close 1013. When the browser goes away, the upstream is closed.
    Both sockets are closed on every path (`finally`). Measured: `stop` → close in 6–24 ms with nothing to flush; a
    `stop` sent right after the audio still delivered the final 0.42–0.47 s later, then close 1000.

### 4.4 Gridwright Voice: one stream

14. **`stream`** ([gridwright-voice/src/gridwright_voice/api.py](../../gridwright-voice/src/gridwright_voice/api.py)): accepts, checks the key
    (`X-API-Key` or `?api_key=`; wrong → `error` `unauthorised`, close 1008) and the session count
    (`GRIDWRIGHT_VOICE_MAX_SESSIONS` 4 → `busy`); every refused or failed stream is logged at warning as `stream_failed
    code= message= close_code=` (F2). It waits up to 10 s for `start` (`protocol_error` otherwise), loads the engine
    on first use when `GRIDWRIGHT_VOICE_PRELOAD` is off (`engine_for`), builds a `StreamSession` and emits `ready`
    (`session_id`, `model`, `device`, `language`, `sample_rate`). `_pump` then feeds binary frames to the session,
    answers unknown text messages with `protocol_error` (the stream goes on), handles `reset`, and on `stop` awaits
    `session.stop()` (flush: the open utterance becomes a final; every final is awaited) before closing with 1000.
15. **`StreamSession`** ([session.py](../../gridwright-voice/src/gridwright_voice/session.py)): `Pcm16Decoder` → `StreamResampler`
    (any rate → 16 kHz) → `Segmenter`, which runs the VAD (`SileroVad`, the ONNX model bundled with faster-whisper, or
    `EnergyVad`; [vad.py](../../gridwright-voice/src/gridwright_voice/vad.py)) on 32 ms frames with hysteresis. Speech of at least
    `GRIDWRIGHT_VOICE_MIN_SPEECH_MS` (120) opens an utterance (`speech_start`); `GRIDWRIGHT_VOICE_SILENCE_MS` (500) of silence,
    `GRIDWRIGHT_VOICE_MAX_UTTERANCE_S` (15) or `stop` ends it, keeping 200 ms of trailing silence. V4: the end is announced
    at once as `speech_end {utterance_id, start_ms, end_ms}`, before transcription, with where the utterance's audio lies
    on the stream's audio clock; the `final` repeats `start_ms` / `end_ms`.
16. **`SttRunner`** ([stt.py](../../gridwright-voice/src/gridwright_voice/stt.py)): a bounded thread pool (`GRIDWRIGHT_VOICE_STT_WORKERS`
    1) for the blocking CTranslate2 calls. Partials run every `GRIDWRIGHT_VOICE_PARTIAL_INTERVAL_MS` (600) of speech, one at a
    time, only while the engine's recent calls keep up with the interval and never once the speaker pauses; a partial
    whose utterance has ended is dropped. Finals are chained in utterance order; `FasterWhisperStt.transcribe` runs
    at temperature 0 with the main app's `prompt` as `initial_prompt`, no more tokens than can be said in the utterance
    (`max_new_tokens`; a repeated phrase is cut to one, `without_loop`); a final the quick pass is unsure of (`avg_logprob`
    under −0.35) is decoded once more with a beam of 5, a single word without the prompt, which would make one of its own
    sentences of it;
    `vad_filter=False` (Silero already cut the utterance), and faster-whisper's default `no_speech_threshold` /
    `log_prob_threshold` as the first line against hallucinations. The `final` carries `text`, `language`,
    `audio_ms`, `latency_ms`, `avg_logprob` and `no_speech_prob` (both `null` when nothing was recognised).
17. **Models** load from the local cache first (`local_files_only=True`); only a missing model goes to the Hugging
    Face hub (F10; the log line `model_loaded source=cache|download|path` says which). `auto` is `small` int8 on CPU
    and `large-v3-turbo` float16 on CUDA; `GRIDWRIGHT_VOICE_MODEL=base` is the
    recommended setting for a CPU-only laptop ([voice-control.md §8](../voice-control.md)). `/health` reports
    `status`, `loaded`, `auth`, `model`, `device`, `compute_type`, `vad`, `inference_ms`, `partials`, `sessions`.

### 4.5 Routing one transcript (with the confidence gate)

18. **`VoiceRuntime.route`** awaits `ready()` (instant once loaded; a stale index, older than 30 s, is refreshed in a
    background task while the old one keeps answering) and calls `VoiceRouter.route(text, context, no_speech_prob,
    avg_logprob)` ([router.py](../../backend/src/gridwright/voice/router.py)), which is synchronous and never touches the
    database. `POST /voice/route` passes the two optional confidence fields of `RouteRequest` (absent from the browser
    engine: no gate). V4.2: both paths go through **`VoiceRuntime.decide`** ([runtime.py](../../backend/src/gridwright/voice/runtime.py)):
    the catalogue keeps noise and the control and dictation words (also when gated), `cost_saver` lets any exact match
    skip the model, and everything else goes to the voice agent ([agent.py](../../backend/src/gridwright/voice/agent.py),
    [tools.py](../../backend/src/gridwright/voice/tools.py), [selectors.py](../../backend/src/gridwright/voice/selectors.py)):
    one call to the `voice` role, whose checked tool calls become a tier-4 decision of the usual kinds (`ui`, `chat` with
    the UI actions first, `none` with an answer or a question); the gate applies to it; without an agent, or when it
    fails (timeout, free allowance used up, nothing usable), the catalogue's decision stands, and Tier 2 runs only with
    `GRIDWRIGHT_VOICE_AGENT=off`. V4.3: the recent turns, and what was drawn and asked, are kept per browser tab
    (`session_id` in `start` and `POST /voice/route`; the thread without one). The answer to an open question and "undo" are
    read by code first. A number or a name that only the model on the audio caught, or a step that got lost, has the reading
    model asked once more ([early.py](../../backend/src/gridwright/voice/early.py),
    [wording.py](../../backend/src/gridwright/voice/drawing/wording.py)); the edits of a reply are checked against the words that were said
    ([wording.py](../../backend/src/gridwright/voice/drawing/wording.py)), tried on a copy
    ([toolbox.py](../../backend/src/gridwright/voice/toolbox.py),
    [draft.py](../../backend/src/gridwright/voice/drawing/draft.py)) and applied as one batch before the decision goes out
    ([edits.py](../../backend/src/gridwright/voice/drawing/edits.py)), which then carries `network_changed`.
    V4.4: a reply that calls `find` is followed by another one, with the facts of the feeder
    ([facts.py](../../backend/src/gridwright/voice/facts.py), read by code), at most three replies in all
    (`VoiceAgent.carry_out`); an answer with a figure that is in neither the request nor the facts is not said. What the
    model is given is put together in [prompt.py](../../backend/src/gridwright/voice/prompt.py). A reply that calls `look`
    ends there: the decision goes out with a `look` id, and `VoiceRuntime.look` (`POST /voice/look`, step 26a) goes on with
    the picture. V4.5: with a camera in the browser (`ScreenContext.camera`) the model also has `read_sketch` and may `look` at what
    the user shows. When the camera is off, `ToolBox._camera` turns it on for words that name it (`CAMERA_NAMED`) and has the user
    asked for any others; `Pending.looking` and `Pending.decision` keep what comes after the yes. What a picture of the camera
    leads to is drawn on a draft that reads all of it back (`Desk.on_sight`).
19. **Normalise** ([normalise.py](../../backend/src/gridwright/voice/normalise.py)): lower case; `%` → ` percent`; `-`,
    `_` and `/` → spaces; punctuation dropped (a `.` only between digits is kept); catalogue `corrections` ("bus bar"
    → busbar, "load flaw" → load flow, "s l d" → sld); `noise` words (uh, um) removed anywhere; `fillers` (please,
    now, okay, can you, let's ...) removed at both ends, repeatedly. Nothing left (or no letters/digits) →
    `kind: "none"`.
20. **Match**: commands in catalogue order; each pattern is a regex anchored at both ends with `{slot}` turned into
    a named group. A heard text that ends with "?" skips the `confirm` and `reject` controls (C1: "Yes?", "Can you
    do it?" are questions, not approvals; they end as tier-3 chat). For the first match whose slots all resolve,
    `_decide` builds the decision:
    - `ui`: `actions` filled from the templates (a value that is exactly `"{slot}"` keeps the slot's type, so
      `zoom: 14` stays a number);
    - `chat`: `chat_text` from the template and `model` (`builtin::planner` for commands the rule planner handles
      deterministically, else `null` = the user's model choice; `study.run` takes it per study type from the
      `{study_model}` slot);
    - `control`: the control word;
    - `say`: the short confirmation with display names (the feeder's name through the `feeder_name` slot, panel,
      overlay and study display names; F6); `slots`: the resolved values and their derived values (`slot_extras`:
      `<slot>_name` for feeders, `<slot>_name` / `_text` / `_model` for study types).
21. **Slots** ([slots.py](../../backend/src/gridwright/voice/slots.py)):
    - `feeder`: the active feeder when its code or name was said, else `FeederIndex.match` (spoken digits and number
      words read as digits: "eight two six one", "eighty two sixty one"). A code, name or alias said exactly (words
      joined, articles kept, so "A-BLOCK BIRCHWOOD" keeps its "a") that only one feeder has resolves at once.
      Otherwise the **strict** rule applies (F5): best score ≥ 0.8 (`FEEDER_SCORE_MIN`), a margin ≥ 0.15 over the
      runner-up (`FEEDER_MARGIN_MIN`), and every spoken token matching a token of the code or name at ≥ 0.8
      (`FEEDER_TOKEN_MIN`, `SequenceMatcher` ratio). The score is the token-length-weighted mean similarity. Numbers
      must be equal, not just similar, and a word or number prefix no longer matches. Besides "feeder", "the" and
      "a", the words number, no, code, named, called and the spoken separators (underscore, dash, hyphen, slash, dot)
      are dropped. Two feeders that fit equally well stay unresolved (in the 63-feeder workspace, the two feeders
      named "STONEBRIDGE"). "Open feeder RIVERBEND WTP I" and "Open feeder 2LK1 11KV 081899" →
      `2LK1-11KV-081899`; "Open feeder ASHB 1" (no feeder has both a "ashb" and a "1") and "open feeder ashbrook"
      (no such feeder) → unresolved. The index is built from the hierarchy once and kept in memory (inverted indexes
      by joined name, by token and by letter pairs), so matching costs well under a millisecond (63 feeders indexed
      in 10 ms). Exact forms also include each name with its Roman numerals as digits (C8: "ashbourne fdr two" →
      ASHBOURNE FDR-II, "riverbend wtp one" → RIVERBEND WTP-I) and the raw code with its zeros, and the exact
      check also runs on the digit-joined words ("b h a g eleven k v zero zero eight two six one"); these add no
      tokens to the strict scoring, so "ASHB 1" stays unresolved.
    - `feeder_or_active`: nothing, "this", "it", "here", "this feeder" ... → `context.active_feeder`; else `feeder`.
    - `overlay`: the overlay on screen ("it"), else a fixed map to the Gridwright Study overlay names (voltage, loading,
      losses, hosting capacity → `hosting_kw`, fault level → `fault_current`, harmonics → `thd` ...).
    - `study`: the overlay's study, else `last_study_id` (needs no words).
    - `study_type` (C6): a spoken study name → its Gridwright Study id (`STUDY_WORDS`: "n minus one" → `contingency_n1`,
      "short circuit" → `protection_adequacy`, "losses" → `losses_energy` ...); unknown names unresolved. `STUDY_TYPES`
      gives the display name, the fixed chat phrase the rule planner acts on, and whether it does (else the user's
      model: motor starting, microgrid islanding, DER impact). Table in [voice-control.md §5](../voice-control.md).
    - `number`: one digit token alone or one grammatical English number (C3: "twenty five", "a hundred and fifty",
      "two point five", "20 percent"); "one fifty", "twelve fifteen", "20 30", "20 percent 30 percent" are
      unresolved.
    - `zoom_level` / `zoom_percent` (C2): a `number` that fits the view's unit, a map level 0–22 in the geo view (or
      with no view) for `zoom.level` ("Zoom to level N"), a percentage 10–800 in the Schematic view for
      `zoom.percent` ("Zoom to N percent"); the browser reads the same `zoom: N` per view. Any other combination is
      unresolved and goes to the chat.
    - `view`, `panel`: fixed maps; `text`: the words unchanged.
22. **Unresolved** (unknown or ambiguous feeder, no feeder open, no study on screen, an unknown study name, a number
    that is not one number, a zoom in the other view's unit): the next commands are tried; if
    none resolves, the decision is `kind: "chat"`, `tier: 3`, `chat_text` = the original transcript, so the agent
    asks. Nothing is guessed.
23. **Unmatched**: `kind: "chat"`, `tier: 3`, `chat_text` = the transcript as heard, `model: null`.
24. **Gate (F1)**: when the final is unreliable (`no_speech_prob` > `GRIDWRIGHT_VOICE_NO_SPEECH_MAX` 0.6 or
    `avg_logprob` < `GRIDWRIGHT_VOICE_LOGPROB_MIN` -1.0), a `ui` or `dictate` decision stands, but a `control` (any) or
    `chat` (tier 1 or 3) decision becomes `kind: "none"` with `low_confidence: true` and `say: 'Did you say
    "<text>"?'` (the heard text without its trailing `.`, `?` or `!`, C10: `Did you say "New chat"?`); `command_id`,
    `control` and `chat_text` stay filled. The browser shows the `say` as an info toast.

### 4.6 Applying the decision in the browser

25. **`applyDecision(decision, mode, target)`** ([voice-decision.ts](../../frontend/src/app/features/voice/voice-decision.ts),
    a pure function; `VoiceController.target` wires it to the store, the chat and the composer):
    - `ui` → success toast with `say`, then `store.applyActions(actions)` (view-only actions do not reload data);
    - `chat` → `ChatService.send(chat_text || text, [], {model})`: the decision's `model` (for example
      `builtin::planner`) overrides the composer's choice for that message only; while a turn runs nothing is sent and
      an info toast says to say "cancel" first;
    - `control`: `stop` → stop listening; `cancel` → `ChatService.stop()` (aborts the browser's SSE stream; no server
      endpoint cancels a turn) or "Nothing is running to cancel"; `confirm` / `reject` → `ChatService.decide` on the
      **oldest** pending approval or "No action is waiting for your approval"; `dictate_on` / `dictate_off` → mode;
      `new_chat` → `ChatService.newChat()`; `help` → the "What can I say?" popover;
    - `dictate` → `slots.text` or the transcript appended to the draft, nothing sent;
    - `none` → ignored, except that a `none` with a non-empty `say` ("Did you say ...?") shows an info toast with
      `say` and does nothing else, in both modes (F1: a low-confidence phrase is not typed in dictate mode either).
    In dictate mode every other decision's transcript is typed into the draft; only the controls `dictate_off` and
    `stop` act. With `LiveDraft` a settled phrase already stands in the draft while it is routed: `dictate_off` /
    `stop` act and their words are removed; any other decision leaves the settled text (a `dictate` decision such as
    "type hello" replaces "type hello" with "hello"); a failed route still types; words still in progress when
    listening stops stay as text. **Stale finals (F7)**: when the composer sends a message it calls
    `VoiceService.messageSent()`: in dictate mode the draft as shown goes out, the live state is forgotten, listening
    stops (Gridwright Voice: `{type:"reset"}` then `{type:"stop"}`, the session marked "stopped by a send"; browser speech
    aborted) and later finals are dropped with their words; a decision that would type into the draft is also
    dropped when applied within 1,500 ms (`STALE_AFTER_SEND_MS`) after the send, so late words never land in the
    emptied composer. Controls still act.
26. The label returned ("Schematic view") is shown in the composer's voice line as "✓ Schematic view" for 2.6 s
    (`RECOGNISED_MS`). Tooltips of the mic and the mode toggle name the engine ("Gridwright Voice (local speech service)" or
    "Browser speech"). A decision with `is_answer` (V4.4) has no toast: `VoiceService.showReply` shows the question and the
    answer in a card above the composer, until it is closed or something else is said, at most 60 s (`REPLY_MS`); with the
    chat collapsed it is a toast as well.

    **26a. A look at the screen (V4.4).** A decision with `look` has its actions carried out first; then `VoiceController.look`
    ([voice-controller.ts](../../frontend/src/app/features/voice/voice-controller.ts)) takes a picture of the view on screen
    ([screen-picture.ts](../../frontend/src/app/features/voice/screen-picture.ts): the map's canvas in the frame it is drawn in,
    [map-picture.ts](../../frontend/src/app/features/map/map-picture.ts), or the visible part of the diagram,
    `SldEditorApi.picture()`; the views register themselves in `WorkspaceStore.pictures`), sends it as a JPEG to
    `POST /voice/look` and applies the decision that comes back like any other. The voice line shows "Looking at the
    screen…" meanwhile. Whatever is said next, "cancel" too, ends the look, and an answer that comes late is dropped, in the
    browser and in the backend. Without a picture within 6 s (`PICTURE_WAIT_MS`: a browser tab in the background, a map that
    does not load) `image` is `null`, and the model answers from what the app knows.

    **26b. What the user shows (V4.5).** With `look_at` `camera` or `clip` the picture comes from the camera panel, which registers
    itself as `WorkspaceStore.lens` once the camera shows something (`cameraOn()` waits up to 20 s for that: the browser may be
    asking for permission). [camera-capture.ts](../../frontend/src/app/features/camera/camera-capture.ts): a still is the sharpest
    of five frames (`still`); a clip is made of the frames kept from the 6 s before the words ended (`clipOf`), the sharpest of
    each second, side by side and numbered (`sheet`). A camera that has only just come on gives 5 s to hold something up to it
    (`SETTLE_MS`, a countdown in the panel). The panel shows the picture that went out, with the time; the voice line shows "Looking
    at what you show…".

    **26c. A drawing on paper (V4.5).** The action `read_sketch` (`WorkspaceStore.readSketch`), or the panel's "Read the drawing",
    takes a still of up to 4096 px, uploads it with the name, substation and voltage that were said, turns the camera off and opens
    the review ([21](21-sld-sketch-import.md)).

### 4.6a The reply read aloud (V4.6)

1. `VoiceRuntime._aloud` puts `speak` into the decision (`voice/aloud.py`): answers, questions, edits, failures. A view change has none.
2. `VoiceController.reply` hands it to the `Speaker` ([speaker.ts](../../frontend/src/app/features/voice/speaker.ts)), unless the button in the
   composer is off; it then stays for "say that again".
3. `AppVoice` ([voice-output.ts](../../frontend/src/app/features/voice/voice-output.ts)) posts to `/voice/speak`, which streams the samples of
   Gridwright Voice's `/v1/audio/speech`, and plays them as they come. 503 → an offline voice of the browser for 30 s, or none.
4. With its first sound the browser sends `speaking {text, played_ms}` up the stream, and without `text` when it stops.
   `OwnVoice` ([echo.py](../../backend/src/gridwright/voice/echo.py)) takes these words out of what is heard meanwhile.
5. `speech_start` makes the voice quiet, 0.35 s later it pauses; the `final`'s decision ends it or lets it go on.
6. After a chat turn that was asked for by voice, `/voice/gist` gives what to read of the answer.

### 4.7 The browser engine (Web Speech)

27. **`startBrowser()`**: without the Web Speech API (Firefox) an error toast says to use Chrome or Edge. Otherwise a
    `VoiceInput` (continuous recognition, `en-IN` fallback locale, restarted after pauses) is created. The browser
    engine behaves like Gridwright Voice in both modes (F7): every settled phrase goes to `VoiceController.route()` →
    `POST /voice/route {text, context, thread_id, session_id, mode}`, one phrase after the other (no confidence fields,
    so no gate; dictated phrases are never the voice agent's), and the decision is applied as
    in 4.6 — in command mode nothing is typed; in dictate mode only `control.dictate_off` and `control.stop` act and
    every other decision's transcript is typed into the draft through `LiveDraft` (interim words live after the typed
    text, the settled phrase kept while it is routed). When `/voice/route` fails (older server) the text is typed (dictate) or sent to the assistant as a
    tier-3 chat decision (`chatFallback`, command). The catalogue decides what "stop dictation" means (the earlier
    local regex is gone), and a mode change no longer restarts the recogniser. `messageSent()` ends dictation
    (4.6); command mode keeps listening hands-free.

### 4.8 Stop, failures, fallback

28. **Stop (F4)**: `VoiceService.stop()` → `VoiceController.stop()` → `GridVoiceSession.stop()` closes the microphone
    at once and sends `{"type":"stop"}`; the socket stays open until the server closes it, capped at 30 s
    (`STOP_WAIT_MS`), and every `final` arriving meanwhile is applied. The voice line shows "Finishing…" and the mic
    button its wait style; no `context` messages are sent after `stop`; pressing the mic again gives up the remaining
    finals (`close()`); at the cap an error toast says "The last words were not recognised in time". A close with 1013
    or an `engine_unavailable` event while listening sets the
    engine to `browser`, toasts "Gridwright Voice is not available; using browser speech" and starts Web Speech when the
    user was listening; any other unexpected close shows "Voice input stopped (reason)".

### 4.9 The screen context in a chat turn

29. **`post_message`** ([chat.py](../../backend/src/gridwright/api/v1/chat.py)) validates `MessageIn.context` as a
    `ScreenContext` ([context.py](../../backend/src/gridwright/voice/context.py)): every field optional, unknown fields
    dropped at every level, `selection` cut to 50, `active_feeder` at most 64 characters (422 above). The old
    `{active_feeder, view}` body is still valid. The browser fills the fields by view: `selection` includes the SLD
    editor's selection only in the Schematic view; `map` (centre and bbox rounded to 5 decimals, zoom to 2, refreshed
    on `moveend`) only in the geo view; `sld` and `panels.sld_strip` only in the Schematic
    view; `panels.properties` only while the drawer shows a selected device's properties; ids longer than the backend
    limits are left out and names shortened ([voice-control.md §4](../voice-control.md)).
30. **`ChatService._run_turn`** ([service.py](../../backend/src/gridwright/agents/service.py)) parses it again, stores
    only `active_feeder` in `thread.entities` (as before) and puts `ScreenContext.summary()` on the turn's
    `ToolContext.screen`. Nothing else of the screen is stored.
31. **`_prepare`** adds the `Screen: {...}` line after `Working context`, and `_entity_context`
    ([runtime.py](../../backend/src/gridwright/agents/runtime.py)) gives the same line to specialists. The common prompt
    ([prompts.py](../../backend/src/gridwright/agents/prompts.py)) says what it means. `summary()` keeps a fixed key
    order (view, active_feeder, active_feeder_name, selection, selection_count, selected, panels, map, sld, tool,
    overlay, last_study_id, draw_cursor), drops empty and false values and `map.bbox`, rounds the map centre and
    zoom, lists at most 10 selected ids as `type:id`, and stays at most 600 characters by dropping the least useful
    parts first, so it is always valid JSON.

## 5. Data contracts

Binding contracts: [docs/voice-control.md](../voice-control.md) sections 4 (screen context), 5 (catalogue), 6
(decision, gate, new UI actions) and 7 (streams, status, health); the Gridwright Voice side in
[`gridwright-voice/docs/contracts/stream-events.schema.json`](../../gridwright-voice/docs/contracts/stream-events.schema.json).

```http
POST /api/v1/voice/route
{"text": "Run a load flow.", "context": {"view": "geo", "active_feeder": "2LK1-11KV-081869"},
 "no_speech_prob": 0.01, "avg_logprob": -0.4}          # the two confidence fields are optional

200 {"kind": "chat", "command_id": "study.load_flow", "tier": 1, "text": "Run a load flow.",
     "normalised": "run a load flow", "actions": [], "chat_text": "Run a load flow on feeder 2LK1-11KV-081869",
     "model": "builtin::planner", "control": null, "say": "Running a load flow on NORTHFIELD VIA LAKESIDE",
     "slots": {"feeder": "2LK1-11KV-081869", "feeder_name": "NORTHFIELD VIA LAKESIDE"}, "low_confidence": false}
```

```http
GET /api/v1/voice/status
200 {"engine": "gridwright-voice", "configured": true, "reachable": true, "model": "base", "language": "en", "error": null, "camera": true}
200 {"engine": "browser", "configured": true, "reachable": true, "model": "small", "language": "en", "error": "loading"}
200 {"engine": "browser", "configured": true, "reachable": true, "model": "small", "language": "en", "error": "degraded"}
200 {"engine": "browser", "configured": true, "reachable": false, "model": null, "language": "en", "error": null}
```

Browser → proxy on the stream: `start {type, language, context, thread_id, session_id, mode}`, binary PCM16LE 16 kHz, `context
{type, context}`, `stop`. Stream events to the browser: Gridwright Voice's `ready`, `speech_start`, `partial`, `error`
unchanged; `final` plus `decision`; the proxy's own `error` codes `engine_unavailable` (close 1013), `bad_request`
(close 1008), `bad_message` (stream goes on), `internal_error` (close 1013), `unavailable` (app still starting,
close 1013).

Gridwright Voice `GET /health`: `{status, version, model, device, compute_type, loaded, vad, language, inference_ms,
partials, sessions, max_sessions, error, auth}` with `auth` = `not_required` | `ok` | `invalid`.

`POST /api/v1/voice/look {look, image, context, thread_id, session_id}` (V4.4) answers with a `VoiceDecision`, the rest of the
one that asked for the picture ([voice-agent.md §12](../voice-agent.md)); `look_at` in that one says what the picture is to be of
(V4.5: `screen`, `camera`, `clip`).

`speak` (V4.6) is what to read aloud; `POST /voice/speak {text}` gives the samples, `POST /voice/gist {text}` the `{speak}` of a chat
answer.

UI actions a `ui` decision may carry: those of the chat agents ([14](14-agent-tools-and-specialists.md) 5.4) plus `set_view`, `zoom`, `open_panel`, `close_panel`,
`clear_selection`, `clear_route` and the voice agent's own ([voice-agent.md §12](../voice-agent.md)) (`gridwright.voice.actions.UI_ACTION_TYPES`, checked against
`frontend/src/app/core/models.ts` by a test). The catalogue's action values are validated per action when it loads
(F8, `ACTION_VALUES` in `catalogue.py`): `view` in the known views (`set_view`, `focus_feeder`), `zoom` a known step
or a slot placeholder, `panel` a known panel (`close_panel` also `all`).

Catalogue (`backend/src/gridwright/voice/catalogue.yaml`, version 2026.12.7, 38 commands):

| Kind | Commands |
|---|---|
| ui (21) | `camera.on`, `camera.off`, `camera.sketch` (the camera is on), `view.schematic`, `view.geo`, `zoom.in`, `zoom.out`, `zoom.fit`, `zoom.selected`, `zoom.level` (geo), `zoom.percent` (Schematic), `panel.close_all`, `panel.open`, `panel.close`, `selection.clear`, `route.clear`, `overlay.clear`, `overlay.clear_named`, `overlay.show`, `feeder.open_view`, `feeder.open` |
| chat (6) | `study.load_flow`, `feeder.validate`, `edit.undo` (the feeder on screen), `study.what_if_load`, `study.what_if_load_drop` (all `builtin::planner`), `study.run` (`{study_model}`: the planner, or the user's model for motor starting, microgrid and DER impact) |
| control (11) | `replies.on`, `replies.off`, `replies.repeat` (V4.6), `control.new_chat`, `control.dictate_on`, `control.dictate_off`, `control.stop`, `control.cancel`, `control.confirm`, `control.reject`, `control.help` |

TypeScript mirrors ([models.ts](../../frontend/src/app/core/models.ts), [22 §5](22-frontend-architecture.md)):
`ScreenContext`, `VoiceDecision` (with `low_confidence`), `UiAction`, `UiPanel`; `VoiceStatus` in `voice.service.ts`
(the UI reads `engine`, `reachable`, `language`, `error`); `StreamEvent` in `gridwright-voice-session.ts`.

## 6. State, persistence and side effects

| Where | What |
|---|---|
| `services.extras["voice"]` (`VoiceRuntime`) | the catalogue, the router with its in-memory `FeederIndex` (rebuilt from `hierarchy.get()` when older than 30 s, in the background), the cached Gridwright Voice status (10 s; 2 s while loading), the shared health HTTP client; V4: per browser tab (`Session`, the latest 64) the recent turns, what was drawn and asked, and the picture that is waited for; what is known of the feeder on screen (`Facts`, 15 s or until it is edited). A picture itself is not kept |
| `VoiceStreamProxy` (one per socket) | the latest screen context, the upstream stream; nothing is stored |
| `VoiceService` / `VoiceController` (browser) | mode (also `localStorage['gridplan.voiceMode']`), engine, the open `GridVoiceSession`, the last context JSON sent, the send time for stale finals, the help list (fetched once per page); in dictate mode `LiveDraft` (typed text, settled phrases awaiting their decision, words in progress) until the message is sent |
| Gridwright Voice `app.state` | the engine, the `SttRunner`, the VAD factory, the session count, the load error; nothing on disk but the model cache (`GRIDWRIGHT_VOICE_MODELS_DIR`, default `~/.cache/gridvoice-models`) |
| `Thread.entities` | `active_feeder` from the screen context, as before; the rest of the screen is per turn (`ToolContext.screen`) |
| Network data | drawing by voice (V4.3) goes through `NetworkService.apply`, one history record (actor `voice`) per utterance; everything else through the chat turn and its tools |

## 7. Errors, edge cases and fallbacks

| Case | Behaviour |
|---|---|
| `GRIDWRIGHT_VOICE_URL` unset | `/voice/status` says `browser` (`configured: false`); the browser uses Web Speech; the stream, if opened, answers `engine_unavailable` and closes 1013 |
| Gridwright Voice down or slow | `/voice/status` → `engine: "browser"`, `reachable: false` (1.5 s probe on the shared client, 1.50–1.55 s measured, cached 10 s); stream open fails → `engine_unavailable`, 1013 (2.0 s measured); the browser toasts "Gridwright Voice is not available; using browser speech" and asks `/voice/status` again before the next start |
| Gridwright Voice still loading the model (`GRIDWRIGHT_VOICE_PRELOAD=0`, or a download) | `/health` `loaded: false` → `/voice/status` `browser` with `error: "loading"`, cached 2 s; toast "Gridwright Voice is loading the speech model; using browser speech for now"; browser speech until it is in |
| Gridwright Voice degraded (`/health` `status` not `ok`) | `/voice/status` `browser` with `error: "degraded"` (checked after `auth`, before `loaded`), cached 10 s; toast "Gridwright Voice is not available (degraded); using browser speech" |
| Wrong or missing `GRIDWRIGHT_VOICE_API_KEY` | `/health` `auth: "invalid"` → `browser` with `error: "unauthorised"`; if a stream is opened anyway, the upstream `unauthorised` is logged at warning, the browser gets that `error` event and then `engine_unavailable` (also when the service closed before `start` was sent), and the status is cached as `browser` + `error` for the TTL; toast "Gridwright Voice rejected the app's API key; using browser speech" |
| Gridwright Voice full (`GRIDWRIGHT_VOICE_MAX_SESSIONS`) | upstream `busy` relayed, then `engine_unavailable` and 1013; status cached as `browser` + `error: "busy"` for the TTL; toast "Gridwright Voice is busy with other sessions; using browser speech" |
| Gridwright Voice breaks off mid-stream | `engine_unavailable`, close 1013, upstream closed; the browser continues with Web Speech |
| Low-confidence final (`no_speech_prob` > 0.6 or `avg_logprob` < -1.0) | `ui` / `dictate` apply; `control` / `chat` → `none`, `low_confidence: true`, toast "Did you say ...?" |
| Browser `stop` with an utterance still being transcribed | the proxy relays until Gridwright Voice closes (cap 30 s); the browser shows "Finishing…" and waits (cap 30 s, `STOP_WAIT_MS`); the final is applied; at the cap the socket is closed and an error toast says "The last words were not recognised in time"; pressing the mic again gives the remaining finals up |
| No `start` first / no message within 10 s | `bad_request`, close 1008 (10 ms measured) |
| Wrong or missing API key (with `GRIDWRIGHT_API_KEYS` set) | close 1008 before the socket is accepted |
| Empty, noise-only or "thank you" transcript | `kind: "none"`, nothing shown |
| Unknown or ambiguous feeder, no active feeder, no study for an overlay | `kind: "chat"` with the original text (the agent asks); never a wrong `focus_feeder` |
| Invalid screen context on the stream or `/voice/route` | treated as an empty context; the route never fails on it |
| Hierarchy cannot be read | logged; feeder slots then go to the chat; everything else still works |
| Feeder created in the last 30 s | not yet in the index: the sentence goes to the chat, which resolves it |
| Microphone blocked or missing | error toast, no engine change (both engines need it) |
| No Web Speech (Firefox) and no Gridwright Voice | "Voice input is not available in this browser. Use Chrome or Edge." |
| Chat decision while a turn runs | not sent; info toast says to say "cancel" first |
| `confirm` / `reject` with nothing pending, `cancel` with nothing running | info toast, nothing done |
| Dictate mode, a final from before the message was sent (either engine) | the send stops listening (Gridwright Voice `reset` + `stop`, browser speech aborted); a decision that would type is dropped when it comes from that stopped session or arrives within 1,500 ms of the send; controls still act |
| `/voice/route` fails (older server) | the text is typed (dictate mode) or goes to the assistant as a tier-3 chat decision (command mode) |
| No model for pictures answers (V4.4) | the reading model answers from what the app knows and says that it cannot look at the screen now; no picture is asked for in the next 120 s (`BLIND_S`) |
| `/voice/look` fails, or the id is not the open one | "The picture could not be looked at. Ask again"; an unknown id: `kind: "none"`, nothing shown |
| No model for pictures answers about the camera's (V4.5) | "I can't look at the camera's picture right now. Try again in a minute"; no other model is asked, because none has seen it |
| The camera is blocked, missing or in use by another app (V4.5) | error toast with the reason (`cameraProblem`), the panel closes; a question that was waiting for it gets "The camera gave no picture. Turn it on and ask again" |
| No voice yet: the service is downloading or loading it, or there is none (V4.6) | an offline voice of the browser reads, else the reply is only shown |
| A cough or an echo while the app speaks (V4.6) | it pauses and goes on where it was; after two of them it waits for words |
| The camera is on and nobody uses it (V4.5) | off after 3 minutes (`IDLE_MS`), with a toast |
| A transcript that is not sure, or the audio alone, asks for the camera (V4.5) | nothing goes on: "Did you say ...?", or the transcript is waited for |

## 8. Configuration

| Setting | Default | Effect |
|---|---|---|
| `GRIDWRIGHT_VOICE_URL` | unset | Gridwright Voice base URL, e.g. `http://localhost:8096` (`start.ps1` sets `http://127.0.0.1:8096` when it started the service); unset = browser speech only |
| `GRIDWRIGHT_VOICE_API_KEY` | unset | sent as `X-API-Key` to the service (its `GRIDWRIGHT_VOICE_API_KEY`), on `/health` and the stream |
| `GRIDWRIGHT_VOICE_TIMEOUT_SECONDS` | `5` | opening the upstream stream |
| `GRIDWRIGHT_VOICE_LANGUAGE` | `en` | `en`, `hi` or `auto`, when the browser does not choose |
| `GRIDWRIGHT_VOICE_NO_SPEECH_MAX` | `0.6` | a final with `no_speech_prob` above it is unreliable (gate, F1) |
| `GRIDWRIGHT_VOICE_LOGPROB_MIN` | `-1.0` | a final with `avg_logprob` below it is unreliable (gate, F1) |
| `GRIDWRIGHT_API_KEYS` | empty | also guards `WS /voice/stream` |
| `GRIDWRIGHT_VOICE_AGENT` and `GRIDWRIGHT_VOICE_AGENT_*` | see [voice-agent.md §10](../voice-agent.md) | the voice agent: its mode, early answers, time limits, read-backs, how often it may look something up (`_MAX_STEPS`), pictures (`_LOOK`, `_LOOK_TIMEOUT_SECONDS`), the camera (`_CAMERA`); its models are `GRIDWRIGHT_LLM_MODEL_VOICE`, `_VOICE_TEXT` and `GRIDWRIGHT_LLM_MODELS_VOICE_LOOK` |

Backend constants:

- runtime.py: `FEEDER_TTL_S = 30.0`, `STATUS_TTL_S = 10.0`, `LOADING_TTL_S = 2.0` (the status cache while Gridwright Voice
  loads its model), `STICKY_STREAM_ERRORS = ("unauthorised", "busy")` (after these upstream errors the status is
  cached as `browser` with that `error` for the normal TTL); `VoiceRuntime.http_client()` (the shared httpx client
  for `/health`, created on first use) and `VoiceRuntime.aclose()` (closes it on app shutdown, through
  `services.extras["closers"]`).
- gridwright_voice_client.py: `health_http_client()` (`trust_env=False`, 1.5 s, plain `http://` without TLS context
  set-up), `HEALTH_TIMEOUT_S = 1.5` (the whole health check), `REFUSAL_WAIT_S = 1.0` (reading the service's `error`
  event after it closed a stream at once), `GridVoiceStreamError` (`upstream_code`, `close_code`).
- stream.py: `START_TIMEOUT_S = 10.0`, `SAMPLE_RATE = 16000`, `STOP_FLUSH_S = 30.0` (the stop flush cap).
- router.py: `NO_SPEECH_MAX = 0.6`, `LOGPROB_MIN = -1.0` (defaults of the settings `GRIDWRIGHT_VOICE_NO_SPEECH_MAX` /
  `GRIDWRIGHT_VOICE_LOGPROB_MIN`).
- slots.py: `FEEDER_SCORE_MIN = 0.8`, `FEEDER_MARGIN_MIN = 0.15`, `FEEDER_TOKEN_MIN = 0.8`; `PANEL_NAMES`,
  `OVERLAY_NAMES` (display names for `say`; the drawer is "side panel"); `ZOOM_LEVEL_RANGE = (0, 22)`,
  `ZOOM_PERCENT_RANGE = (10, 800)`; `STUDY_TYPES`, `STUDY_WORDS`, `PLANNER_MODEL = "builtin::planner"` (equal to
  `agents.service.BUILTIN_PLANNER`, a test checks); `SLOT_EXTRAS` (derived slots per resolver).
- catalogue.py: `PROMPT_MAX_CHARS = 900` (long names push out terms, never the sentences of `spoken`), `ACTION_VALUES`
  (allowed literal action values per action type and field).
- context.py: `SUMMARY_MAX_CHARS = 600`, `SELECTION_MAX = 50`.

Frontend constants: `RECOGNISED_MS = 2600` (voice.service.ts, how long "✓ command" shows); `CONTEXT_DEBOUNCE_MS = 400`
(voice-controller.ts); `readyTimeoutMs` 20 s, `STOP_WAIT_MS = 30000` (the wait for the server's close after `stop`;
was `STOP_GRACE_MS` 6 s), `MAX_BUFFERED` 1 MiB (gridwright-voice-session.ts); `STALE_AFTER_SEND_MS = 1500` (a typed
decision this soon after a send is dropped); `FRAME = 2048` captured samples (~43 ms at 48 kHz, audio-capture.ts);
`TARGET_RATE = 16000` (pcm.ts); `SELECTION_CAP = 50` and the field limits `id 64, name 120, itemType 40, itemId 128,
tab 32, status 32` (screen-context.ts); `DIAGRAM_ZOOM_STEP = 1.4` (sld-view.component.ts, one spoken zoom step in the
Schematic view); `CAMERA_WAIT_MS` 20 s (workspace.store.ts), `SETTLE_MS` 5 s, `IDLE_MS` 180 s, `TICK_MS` 500 (camera.component.ts),
`TRIES` 5, `CLIP_FRAMES` 6, `CLIP_MS` 6 s, `KEEP_MS` 30 s (camera-capture.ts). `proxy.conf.json` has `ws: true` so `ng serve` proxies the
WebSocket.

Service settings (`gridwright-voice/.env.example`, prefix `GRIDWRIGHT_VOICE_`): `MODEL` (`auto`; `base` recommended on a CPU
laptop), `DEVICE`, `COMPUTE_TYPE`, `LANGUAGE`, `BEAM_SIZE` 5, `CPU_THREADS` 0 (= one per core), `RAISE_PRIORITY` true
(`serve` before ordinary programs, on Windows), `STT_WORKERS` 1, `MODELS_DIR`, `PRELOAD` true, `VAD` auto,
`VAD_THRESHOLD` 0.5, `PARTIAL_INTERVAL_MS` 600, `SILENCE_MS` 500, `MIN_SPEECH_MS` 120, `MAX_UTTERANCE_S` 15,
`SAMPLE_RATE` 16000, `MAX_SESSIONS` 4, `API_KEY`, `HOST`, `PORT` 8096.

## 9. Tests

Backend (`cd backend && uv run pytest tests/unit/test_voice_*.py`, or the venv's python `-m pytest`): 518 voice
tests after review round 3 and the coordinator's check (226 before). The whole backend unit suite: 983 passed, 1 failed —
`test_live_progress.py::test_chat_opens_the_review_at_once_and_narrates_the_reading` (failing before this work);
`test_sketch_api.py::test_chat_tool_reads_the_photo` fails only when an gridwright-vision server is running on 8090 and
`GRIDWRIGHT_VISION_URL` is set (environmental). The reviewers' scripts (`C:/Users/.../Temp/gpvoice/review/` and
`review2/`) were re-run after round 3 with every finding fixed.

| File | What it covers |
|---|---|
| [test_voice_catalogue.py](../../backend/tests/unit/test_voice_catalogue.py) | every catalogue example routes to its own command (one case per example; `zoom.percent` in the Schematic view); every pattern is matched by one of its command's examples (C11, one case per pattern); the prompt starts with the active feeder and ends with the sentences, however long the names are, names no other feeder (C4) and has no word that acts on its own (F1); `STUDY_TYPES` are Gridwright Study ids (all but `powerflow`) and `PLANNER_MODEL` equals `BUILTIN_PLANNER`; a `model` template with an unknown slot is rejected; V1 coverage; catalogue actions ⊆ `UI_ACTION_TYPES`; action field values (`view`, `zoom`, `panel`) validated at load (F8); `UiAction.type` in `models.ts` equals `UI_ACTION_TYPES` (drift); help lists every command; invalid catalogues rejected |
| [test_voice_router.py](../../backend/tests/unit/test_voice_router.py) | fillers, punctuation, corrections, noise → none; feeder names (code, name, underscores, spoken digits, number words, misheard), strictness (F5: "ASHB 1" and "ashbrook" unresolved, "RIVERBEND WTP I" and "2LK1 11KV 081899" resolve; a name said exactly resolves, two "STONEBRIDGE" stay unresolved; a prefix is no match; the runner-up must be clearly behind), ambiguous/unknown → chat; "this feeder" → active; word numbers; `zoom.level` as a level and as a percentage; `say` display names; overlays need a study; views and panels; unmatched → tier 3; controls; the confidence gate (F1: `ui` / `dictate` stand, `control` / `chat` → `none` with `low_confidence` and "Did you say"); 5,000-feeder index stays under 50 ms per route. Review round 3 (`TestReviewRound3`): a question never confirms or rejects (C1); zoom per view and unit, other combinations → chat (C2); grammatical numbers and two numbers → chat (C3); the load drop and the planner's 0.9 factor (C5); every study type's id, `say`, chat text and model, checked against the real `RulePlanner.reply` with a recording `run_step` (C6); unknown study names → chat; the common phrasings (C7); Roman numerals and spelled codes (C8); undo names its feeder, none open → chat (C9); the gated `say` and "side panel" (C10) |
| [test_voice_context.py](../../backend/tests/unit/test_voice_context.py) | old `UiContext` body valid; unknown fields dropped; caps; summary order, rounding, 600-character cap with valid JSON; the agent sees the `Screen:` line; only `active_feeder` stored |
| [test_voice_facts.py](../../backend/tests/unit/test_voice_facts.py), [test_voice_steps.py](../../backend/tests/unit/test_voice_steps.py) (V4.4) | what is told of one element, of many, of a feeder, and in words; answers with a figure nobody gave; a lookup and what follows from it (selecting, drawing, reading back), at most three replies, nothing drawn twice, nothing looked up on the audio alone; pictures: asked for, sent, refused, late, without a model, never a reason to change the network; `POST /voice/look` |
| [test_voice_camera.py](../../backend/tests/unit/test_voice_camera.py) (V4.5) | when the camera goes on (words that name it, a yes, nothing less) and off; what goes on after the yes; a drawing for the import, with only what was said of it; what is read off a picture is drawn after a yes; the last seconds; no picture, no model, no camera, switched off by the setting |
| [test_voice_api.py](../../backend/tests/unit/test_voice_api.py) | `/voice/route` (with and without the confidence fields), `/voice/status` (unconfigured, healthy and cached, down, `loaded: false` → `error: "loading"`, `auth: "invalid"` → `error: "unauthorised"`, `degraded` → `error: "degraded"`, the key sent on `/health`, one shared HTTP client per runtime), `/voice/commands`, chat message with a full screen context; stream proxy with a fake Gridwright Voice: relay, latest context in the decision, confidence passed to the router, audio forwarded, `stop` relays until the upstream closes then 1000 (F4); not configured / unreachable / broken off → `engine_unavailable` + 1013; upstream `unauthorised` / `busy` logged and the status cached (F2); a refusal while opening gives the upstream `error` then `engine_unavailable`; no start → 1008; API key; `GridVoiceClient` against a real `websockets` server (API key header, start, audio, final, close 1000) and with nothing listening |

Frontend (`cd frontend && npx ng test --watch=false`; 104 specs in 16 files pass, 75 before the fixes):

| File | What it covers |
|---|---|
| [features/voice/voice-decision.spec.ts](../../frontend/src/app/features/voice/voice-decision.spec.ts) | `applyDecision` with a fake target: ui (toast then actions), chat (decision model, else the user's; not while a turn runs), every control, dictate, dictate mode (everything typed except `dictate_off` / `stop`; a low-confidence `none` not typed), none (ignored; with `say` an info toast in both modes), stale finals after a send, `chatFallback`, `parseCommands` |
| voice service / controller / live-draft specs (`features/voice/`) | the status `error` → toast mapping (loading, unauthorised, busy, other code, message, generic), the stop wait (`STOP_WAIT_MS`, finals applied meanwhile, cap toast), browser speech routed in both modes, `LiveDraft` (interim words after the typed text, a settled phrase kept while routed, decisions replacing or removing their words, user edits win, Gridwright Voice partials per utterance id), `messageSent()` and stale finals in dictate mode |
| [features/voice/screen-context.spec.ts](../../frontend/src/app/features/voice/screen-context.spec.ts) | empty values dropped (false and 0 kept); feeder, selection, overlay and rounded map camera; selection capped at 50 without duplicates; SLD state only in the Schematic view; long names shortened, long ids left out; `dropEmpty` |
| [features/voice/screen-picture.spec.ts](../../frontend/src/app/features/voice/screen-picture.spec.ts), [features/map/map-picture.spec.ts](../../frontend/src/app/features/map/map-picture.spec.ts) (V4.4) | the picture of the view on screen as a JPEG, waiting for a view that loads, none in time; the map's canvas read in the frame that drew it, made smaller. The diagram's: `ngx-sldeditor` `tests/core/canvas/view-picture.test.ts` |
| [features/camera/camera.component.spec.ts](../../frontend/src/app/features/camera/camera.component.spec.ts), [camera-capture.spec.ts](../../frontend/src/app/features/camera/camera-capture.spec.ts) (V4.5) | the camera starts, stops and is stopped when it came too late; the countdown; a still, a clip; the photo for the import and for the chat; what was sent is shown; off when unused; which frames a clip has, which of them is sharp |
| [features/voice/pcm.spec.ts](../../frontend/src/app/features/voice/pcm.spec.ts) | float → PCM16 clipping; 48 kHz → 16 kHz averaging; 16 kHz passthrough; output length at 44.1 / 48 kHz; chunked = whole; speech-band tone kept; invalid rates rejected; little-endian bytes |
| [core/workspace.store.spec.ts](../../frontend/src/app/core/workspace.store.spec.ts) | the voice UI actions in `applyActions`: `set_view` without a data reload (an agent action still reloads), `zoom` steps / levels / fit (selected device, active feeder, Schematic `sldFocus`), `open_panel` / `close_panel` for every panel and `all` (assistant stays open), findings, `clear_selection`, `clear_route`, `fly_to` keeps its numeric zoom |

Gridwright Voice (`cd gridwright-voice && uv run pytest -q`, no model needed; `GRIDWRIGHT_VOICE_TEST_REAL=1` adds the real-model tests):
176 tests with `FakeStt` and synthetic audio (segmenter, VAD, audio decode/resample, session with chained finals and
best-effort partials, API and stream protocol incl. `/health` `auth` / `loaded` and the `stream_failed` log, local-first
model loading with no hub call when cached, config, contract drift against `stream-events.schema.json` and the design
doc, rules, a live-server test) plus 4 real-model tests (`tiny` by default, skipped unless `GRIDWRIGHT_VOICE_TEST_REAL=1`)
that validate a real engine's events against the contract.

**Live end-to-end test (2026-12-20, before the fixes; `C:/Users/.../Temp/gpvoice/`)**: Gridwright Voice with
`GRIDWRIGHT_VOICE_MODEL=base` (health 4 s after start), the backend database-less on a temp workspace (63 feeders) with no
LLM, a WebSocket client sending real-time 40 ms PCM frames of synthesised commands, and headless Chromium with a fake
microphone (`--use-file-for-fake-audio-capture`). Results: `/voice/status`, `/voice/commands` (28) and 10
`/voice/route` cases as designed; 5 of 6 streamed commands transcribed exactly ("switch to schematic", "zoom to
fit", "run a load flow", "What if load grows by 20 percent?", a context switch mid-stream picked up by the next
decision), `ready` 13–25 ms, last sound → `final` 2.28–2.55 s (mean 2.40 s; the service's `latency_ms` 1.84 s mean),
`stop` → close 6–24 ms, `bad_request` in 10 ms with 1008, `engine_unavailable` after 2.0 s with 1013 when the service
was killed and the status flipped to `browser` after the cache; the spoken chat text ran a real rule-planner load
flow in 0.12 s; in the browser, click → listening 1.95 s and click → Schematic view 8.7 s with 0 console errors. Two
findings became fixes: "open feeder ashbrook" heard as "ASHB 1" opened `MAPL-11KV-027403` (F5), and
`/voice/status` took 1.1–1.4 s (2.6–3.9 s with the service down) because each call built a new HTTP client (F3).

## 10. How to extend or change this flow

- **New spoken command**: add it to `catalogue.yaml` (id, kind, patterns, slots, examples, actions / chat / control,
  say with display names), keep the examples realistic (they are test cases and the help text), and bump `version`.
  A `ui` command may only use `UI_ACTION_TYPES` and known action values (the load-time validation fails otherwise).
  The Whisper prompt has sentences of its own (`spoken`); words that act on their own stay out of it on purpose.
- **New UI action**: add it to `VOICE_UI_ACTION_TYPES` in `voice/actions.py`, to `UiAction` in
  `frontend/src/app/core/models.ts` and to `WorkspaceStore.applyActions` (and `workspace.store.spec.ts`), and to
  docs/voice-control.md section 6.1; the drift test fails until both lists match.
- **New slot resolver**: a function in `voice/slots.py` registered in `RESOLVERS`, a row in docs/voice-control.md
  section 5. A resolver must return `None` rather than guess; if it reads the screen, remember which fields exist in
  which view (docs/voice-control.md §4).
- **New screen-context field**: `voice/context.py` (and its place in `_compact` for the summary),
  `features/voice/screen-context.ts` (with its length limit in `MAX`), `screen-context.spec.ts`, docs/voice-control.md
  section 4.
- **New decision field or kind**: `voice/models.py`, `models.ts` `VoiceDecision`, `applyDecision` in
  `voice-decision.ts` (+ spec), docs/voice-control.md section 6.
- **Changing the gate**: the two `GRIDWRIGHT_VOICE_*` settings in `config.py`, `.env.example`, section 8 here and
  docs/voice-control.md section 6; keep `ui` / `dictate` ungated unless the design changes.
- **New stream event or proxy error code**: `voice/stream.py`, `gridwright-voice-session.ts` (`StreamEvent`,
  `onClosed`), docs/voice-control.md section 7.1; a Gridwright Voice event also goes in
  `gridwright-voice/docs/contracts/stream-events.schema.json` and `events.py`.
- **Tier 2** (built 2026-12-21): `voice/intent.py` (`IntentModel`), called from `VoiceRuntime.route` when Tier 1
  gives tier 3. It sends the catalogue (minus `confirm` / `reject`) and the screen summary to the fast model, takes
  one command id and raw slot words (strict JSON), resolves them with the Tier 1 resolvers (`resolve_slots`), builds
  the decision with the router's `_decide` and applies `VoiceRouter.gate`. Anything it cannot use returns `None`
  (Tier 3, as before). Settings `GRIDWRIGHT_VOICE_INTENT_*` in `config.py`; tests `tests/unit/test_voice_intent.py`.
- Update this doc's diagrams and steps, its Change history, the [README](README.md) change log
  section 24; the Gridwright Voice side also has `gridwright-voice/docs/` (models, api, integration/main-app).

## 11. Change history

| Date | Change |
|---|---|
| 2026-12-28 | V4.6 ([voice-agent.md](../voice-agent.md)): replies read aloud and interrupted (4.6a), the end of a turn heard by Gridwright Voice (4.4), three commands for the voice (5) |
| 2026-12-27 | V4.5 ([voice-agent.md](../voice-agent.md)): the camera, for something the user shows (26b) and for a drawing on paper (26c), and when it may go on (18); `camera` in the status and the screen context (7); three catalogue commands, version 2026.12.6; the "What can I say?" list opens and closes by voice (8). |
| 2026-12-27 | "Open the tools" and "close the tools" fold the toolbar at the bottom of the map and of the diagram (it was a signal nothing showed), and the screen context tells its state in both views (step 29). Catalogue 2026.12.5: "tool" and other names of it, "Opened toolbar". The help shows an example of every command (8). |
| 2026-12-27 | V4.4 ([voice-agent.md](../voice-agent.md)): the agent looks up what is on the feeder and goes on with it (step 18); answers in a card above the composer (26), a picture of the map or the diagram on request (26a, `POST /voice/look`), examples of questions in the help (8). |
| 2026-12-27 | The prompt for Whisper: the vocabulary as a list, then the plain sentences of `spoken`; no `hotwords` in `start` (step 12, 8, 10). A final the quick pass is unsure of is decoded again with a beam of 5, a single word without the prompt; a transcript has at most as many tokens as can be said in the clip, and what a stuck model repeats is cut (step 16). Speech counts from 120 ms, so that a quick "no" is heard (step 15), and `serve` raises its priority on Windows: on a busy machine a command took up to a minute without it. The answer on the audio and the transcript are held against each other (step 18, [voice-agent.md](../voice-agent.md) section 4). |
| 2026-12-26 | V4.3 ([voice-agent.md](../voice-agent.md)): drawing by voice (step 18), one voice session per browser tab, the open question with Yes / No buttons in the composer, phrases of browser speech routed one after the other with their mode, catalogue 2026.12.4 (8). |
| 2026-12-25 | V4.2 ([voice-agent.md](../voice-agent.md), ADR 0016): Gridwright Voice's `speech_end` (step 15); the proxy's audio ring, early agent call and per-final decision tasks, the browser's `mode` (step 12); `VoiceRuntime.decide` and the voice agent (step 18); the new UI actions `select_elements`, `zoom_to_element`, `open_properties`, a `chat` decision's actions applied first, and "Working…" in the voice line on `speech_end` (frontend). |
| 2026-12-20 | Coordinator check after round 3: `overlay.clear_named` uses the resolver `overlay_named`, which refuses "remove" and the bare network words in `AMBIGUOUS_OVERLAY_WORDS` (load, fault, dip, loss, placement), so "remove the load" goes to the chat (step 21, 8); 518 voice tests (9). |
| 2026-12-20 | **Review round 3** (two reviewers ran the router on ~320 transcripts): step 20 (a "?" skips confirm / reject, C1; `study.run`'s model per study type), step 21 (`study_type`, strict `number`, `zoom_level` / `zoom_percent`, Roman numerals and spelled codes in feeder names), step 22 (more unresolved cases), step 24 (the gated `say` without end punctuation); catalogue 2026.12.3 with 31 commands (`zoom.percent`, `overlay.clear_named`, `study.what_if_load_drop`; undo names its feeder; common phrasings; an example per pattern) (5); constants (8); 513 voice tests, the unit suite 983 passed, 1 failed (9). The rule planner reads "decreases", "reduces", "drops", "falls", "goes down" as a load decrease (`rules_planner._study_intent`). |
| 2026-12-20 | Aligned with the finished backend fixes: `/voice/status` check order (`unauthorised`, then a non-ok status → `degraded`, then `loading`) and measured times (7.6–7.9 ms up, 0.9 ms cached, 1.50–1.55 s down) (step 7); the Whisper prompt also leaves out undo (`PROMPT_SKIP`) and a refusal before `start` was sent gives the upstream `error` then `engine_unavailable` (step 11); a `stop` right after the audio still delivers the final 0.42–0.47 s later (step 13); feeder resolver rewritten to the code (exact match of one feeder first, named thresholds, length-weighted score, equal numbers, no prefix matches, more dropped words, "STONEBRIDGE" unresolved) (step 21); catalogue 2026.12.2, `ACTION_VALUES` per action, `say` with the feeder name as stored (5); degraded row (7); backend constants by name (8); backend test counts (226 voice tests; unit suite 687 passed, 2 failed) (9) |
| 2026-12-20 | **Review fixes F1–F10 after the live end-to-end test** (all three sides): confidence gate (`low_confidence`, `GRIDWRIGHT_VOICE_NO_SPEECH_MAX`, `GRIDWRIGHT_VOICE_LOGPROB_MIN`; the proxy and `/voice/route` carry `avg_logprob` / `no_speech_prob`; unreliable `control` / `chat` → `none` + "Did you say ...?" toast; control examples out of the Whisper prompt); `/health` `auth` + `loaded` and `/voice/status` `error` (`loading` cached 2 s, `unauthorised`, `busy`) with the reason in the browser's toast; upstream errors logged at warning and the status cached after `unauthorised` / `busy`; one shared `httpx.AsyncClient` per runtime (`trust_env=False`, 1.5 s); `stop` flush relayed until Gridwright Voice closes (cap 30 s) and awaited by the browser ("Finishing…", `STOP_WAIT_MS` 30 s, was 6 s; cap toast); strict feeder resolver (score ≥ 0.8, lead ≥ 0.15, every token matched); `say` with display names (`feeder_name`), `zoom.level` as level or percent; browser speech routed through `/voice/route` in both modes (dictate: only `dictate_off` / `stop` act, the rest is typed; the local "stop dictation" regex gone); stale finals after a send dropped (`messageSent()` sends the draft as shown, forgets the live state, stops listening; `STALE_AFTER_SEND_MS` 1.5 s); live writing in dictate mode restored with `live-draft.ts` (`LiveDraft`: typed text + settled phrases awaiting their decision + words in progress, user edits win; Gridwright Voice partials per utterance id, finals replace or remove them); catalogue action values validated at load; `websockets` declared; Gridwright Voice loads cached models offline (`model_loaded source=`), logs `stream_failed` at warning, 176 + 4 tests; frontend 104 specs in 16 files, lazy chunks 11.4 / 6.2 / 5.0 kB. Doc: browser and Gridwright Voice steps (4.1, 4.4, 4.6–4.8), three diagrams, frontend and service constants, all three test suites and the live-test figures |
| 2026-12-20 | V1 frontend built: `features/voice/` (`VoiceService` in the initial bundle; lazy `VoiceController`, `gridwright-voice-session` + `audio-capture` + `pcm`, `VoiceHelpComponent`), `buildScreenContext` with every chat message and utterance, composer mic in Command / Dictate mode with the voice line, six UI actions in `WorkspaceStore.applyActions`, `ChatService.send(..., {model})`, `?uiHook=1` `state().screen`, dev proxy `ws: true`; specs for decisions, screen context, PCM and the store actions |
| 2026-12-20 | V1 Gridwright Voice built: `gridwright-voice/` (package `gridwright_voice`, port 8096): `WS /v1/stream` (Silero VAD segmenter, faster-whisper through a bounded `SttRunner`, best-effort partials, chained finals), `/health`, `/v1/models`, OpenAI-compatible `/v1/audio/transcriptions`, CLI `serve \| transcribe \| models`, `.env.example`, contracts and docs; measured `small` 2.96 s / `base` 1.33 s / `tiny` 1.00 s from the end of speech to the final on this CPU; `start.ps1` / `stop.ps1` start and stop it (optional, `-NoVoice`, `-VoicePort`, 180 s model-load wait) |
| 2026-12-20 | V1 backend built: `gridwright.voice` (ScreenContext, catalogue with 28 commands, normaliser, slot resolvers with an in-memory feeder index, Tier 1 router), `/api/v1/voice/status`, `/commands`, `/route`, `WS /voice/stream` proxy to Gridwright Voice, `services/gridwright_voice_client.py`, settings `GRIDWRIGHT_VOICE_*` and `GRIDWRIGHT_VOICE_LANGUAGE`; the chat's `UiContext` replaced by `ScreenContext` and the `Screen:` line added to the agents' context |
