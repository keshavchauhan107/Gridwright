# HTTP and WebSocket API

Base URL `http://localhost:8096`. Auth: when `GRIDWRIGHT_VOICE_API_KEY` is set, every endpoint except `/health` needs the
`X-API-Key` header or the `api_key` query parameter (the parameter is for browsers, which cannot set headers on a
WebSocket). `/health` is never rejected; when it is given a key it reports whether that key would be accepted
(`auth`). Errors have one body everywhere: `{"error": code, "message": text, "details"?: ...}`
(`contracts/transcription.schema.json#/$defs/Error`).

| Method | Path | Body / query | Response |
|---|---|---|---|
| GET | `/health` | optional `X-API-Key` header or `api_key` query | `{status: ok\|degraded, version, model, device, compute_type, loaded, auth: not_required\|ok\|invalid, vad, turn_detection, voice, language, inference_ms, partials, sessions, max_sessions, error}` |
| GET | `/v1/models` | — | `{object: "list", data: [{id, object: "model", owned_by, active, loaded, cached}]}` |
| POST | `/v1/audio/transcriptions` | multipart: `file`, `model`, `language`, `prompt`, `response_format`, `temperature`, `hotwords` | `json`: `{text}`; `text`: text/plain; `verbose_json`: `{task, language, duration, text, segments[], model, latency_ms}` |
| POST | `/v1/audio/speech` | JSON: `input`, `voice`, `response_format`, `speed`, `language`, `model` | `wav` or `pcm`, see below |
| WS | `/v1/stream` | see below | events, see below |

## `GET /health`

Open (never rejected, with or without a key), for the main app's `/api/v1/voice/status` and for start scripts.
`status` is `degraded` when no engine is installed or the model failed to load (`error` says why). `loaded` says
whether the model is in memory: it is `false` while the model is still loading at startup (or until the first request
when `GRIDWRIGHT_VOICE_PRELOAD=false`), so the main app can report "loading" instead of switching engines. `auth` judges
the key the request carried, so a misconfigured key is diagnosed here instead of by a failed stream:
`not_required` (no `GRIDWRIGHT_VOICE_API_KEY` set), `ok` (the key matches), `invalid` (a key is set and the request's is
missing or wrong). `inference_ms` is the moving average of one engine call (seeded by the warm-up at startup when
`GRIDWRIGHT_VOICE_PRELOAD=true`); `partials` says whether partials are currently sent (the engine answers within
`GRIDWRIGHT_VOICE_PARTIAL_INTERVAL_MS`). `turn_detection` is the model that finds the end of a turn, `null` while silence alone
decides. `voice` is `{model, state, name, error}`; its state is `idle` until somebody asks for speech.

```
{"status": "ok", "version": "0.1.0", "model": "base", "device": "cpu", "compute_type": "int8", "loaded": true,
 "auth": "not_required", "vad": "silero", "turn_detection": "smart-turn-v3.2",
 "voice": {"model": "supertonic-3", "state": "ready", "name": "F3", "error": null}, "language": "en", "inference_ms": 702, "partials": false,
 "sessions": 0, "max_sessions": 4, "error": null}
```

## `POST /v1/audio/transcriptions` (OpenAI-compatible)

| Field | Notes |
|---|---|
| `file` | Required. Any format PyAV reads (WAV, MP3, M4A, OGG, WebM, FLAC...), at most 25 MB (413 `too_large`). |
| `model` | Accepted for OpenAI clients (`whisper-1`) and ignored: one model runs, listed by `GET /v1/models`. |
| `language` | `auto` or a Whisper language code (`en`, `hi`, ...); default `GRIDWRIGHT_VOICE_LANGUAGE`. Unknown → 422. |
| `prompt` | Initial prompt (vocabulary, spelling, style); first 1000 characters used. |
| `response_format` | `json` (default), `text` or `verbose_json`. `srt`/`vtt` → 422. |
| `temperature` | Accepted and ignored: decoding is at 0 (bounded latency; see `models.md`). |
| `hotwords` | Gridwright Voice extension: comma-separated words to bias towards (first 64 used). |

Errors: 400 `bad_audio` (not decodable), 401 `unauthorised`, 413 `too_large`, 422 `invalid_request` (missing or
empty file, bad option), 500 `transcription_failed`, 503 `engine_unavailable`.

## `POST /v1/audio/speech` (OpenAI-compatible)

| Field | Notes |
|---|---|
| `input` | Required: the text, up to 4,096 characters. It is read as written: the client spells out what is to be spelt. |
| `voice` | `F1` to `F5`, `M1` to `M5`; default `GRIDWRIGHT_VOICE_TTS_VOICE`. Unknown → 422. |
| `response_format` | `wav` (default; whole) or `pcm`: 16-bit little-endian mono samples, sent phrase by phrase while the next one is made. Their rate is in `X-Sample-Rate` (44100). |
| `speed` | 0.7 to 2; default `GRIDWRIGHT_VOICE_TTS_SPEED`. |
| `language` | Gridwright Voice extension: a language code; default: read off the script of the text. |
| `model` | Accepted for OpenAI clients and ignored. |

The first request loads the voice, and the very first one downloads it (0.4 GB). While there is none, and with
`GRIDWRIGHT_VOICE_TTS=off`, the answer is 503 `engine_unavailable`, and a client does without. Also: 422 `invalid_request` (nothing to
say in the text), 500 `speech_failed`. **A client has to say that the voice is a computer's**: the model's licence asks for it
(`models.md`, section 8).

## `WS /v1/stream`

Contract: [`contracts/stream-events.schema.json`](contracts/stream-events.schema.json) (design section 7.2).

Client → service:

1. Text `{"type": "start", "sample_rate": 16000, "language": "en", "prompt": "...", "hotwords": ["busbar", ...]}`,
   first. All fields but `type` are optional (`sample_rate` 8000–48000, default `GRIDWRIGHT_VOICE_SAMPLE_RATE`; `language` `en|hi|auto`,
   default `GRIDWRIGHT_VOICE_LANGUAGE`; `prompt` up to 2000 characters, the first 1000 used; `hotwords` up to 200 items of
   at most 64 characters, the first 64 used). Unknown fields are ignored.
2. Binary frames: PCM 16-bit little-endian mono at `sample_rate`. Any size (a frame may even split a sample); 20–100
   ms is typical. Other rates are resampled to 16 kHz.
3. Text `{"type": "reset"}`: drop the open utterance (no final); the stream stays open.
4. Text `{"type": "stop"}`: flush (the open utterance becomes a final), send every pending final, close with 1000.

Service → client:

| Event | Fields | When |
|---|---|---|
| `ready` | `session_id`, `model`, `device`, `language`, `sample_rate` | After a valid `start` (the model is loaded first if it was not). |
| `speech_start` | `utterance_id`, `at_ms` | Once speech has lasted `GRIDWRIGHT_VOICE_MIN_SPEECH_MS`; `at_ms` is the onset on the stream's audio clock. |
| `partial` | `utterance_id`, `text` | Every `GRIDWRIGHT_VOICE_PARTIAL_INTERVAL_MS` of speech (0 = off). Best effort: skipped while one is running or while the engine is slower than the interval; never empty, never repeated unchanged, never after its final. |
| `speech_end` | `utterance_id`, `start_ms`, `end_ms` | As soon as the end of an utterance is detected (the same moments as the final below), **before** transcription. Where the utterance's audio lies on the stream's audio clock: `start_ms` is the onset minus the 300 ms pre-roll, `end_ms - start_ms` the length of the audio the engine transcribes. A client that keeps the audio it sent can cut out exactly that clip (the main app's voice agent hears it). Always followed by the utterance's `final`, or by an `error` if transcription fails. |
| `final` | `utterance_id`, `text`, `language`, `audio_ms`, `latency_ms`, `avg_logprob`, `no_speech_prob`, `start_ms`, `end_ms` | When the turn is over (`TURN_DETECTION` below) or after `GRIDWRIGHT_VOICE_SILENCE_MS` of silence, at `GRIDWRIGHT_VOICE_MAX_UTTERANCE_S`, or on `stop`. Always sent, in utterance order. `text` may be empty (noise). `latency_ms` is the service's time from detecting the end to sending (queue + inference); the user also waits the silence. `avg_logprob` / `no_speech_prob` are `null` when nothing was recognised. `start_ms` / `end_ms` as in `speech_end` (`end_ms - start_ms = audio_ms`). |
| `error` | `code`, `message` | See below. |

Utterance ids are `u1`, `u2`, ... per session. Events of two utterances can interleave (`speech_start` of `u2` before
the `final` of `u1`), so match by `utterance_id`.

Errors and closes:

| Code | When | Then |
|---|---|---|
| `unauthorised` | Missing or wrong key | close 1008 |
| `busy` | `GRIDWRIGHT_VOICE_MAX_SESSIONS` streams open | close 1013 |
| `engine_unavailable` | No engine installed, or the model cannot load | close 1013 (the main app falls back to Web Speech) |
| `protocol_error` | First message not a JSON `start` (audio first, `stop` first, unknown type), or no `start` within 10 s | close 1002 |
| `invalid_request` | `start` with a bad field (`sample_rate` 4000, `language` `fr`) | close 1008 |
| `protocol_error` / `invalid_request` | A bad text message after `start` (unknown type, not JSON, a second `start`) | the stream goes on |
| `transcription_failed` | The engine raised on one utterance | the stream goes on |

Every error that closes the stream is also logged at warning as `stream_failed` with `code`, `message` and
`close_code`, so a wrong key or a full service shows up in the service's log and not only as a closed socket on the
main app's side.

## Settings (`GRIDWRIGHT_VOICE_*`, or `gridwright-voice/.env`)

| Setting | Default | Meaning |
|---|---|---|
| `HOST`, `PORT` | `127.0.0.1`, `8096` | Bind address |
| `LOG_LEVEL`, `LOG_JSON` | `INFO`, `false` | structlog to stderr |
| `API_KEY` | empty | Shared secret; empty = no auth (local use only) |
| `MODEL` | `auto` | `auto` = `large-v3-turbo` on CUDA, `small` on CPU; or `tiny`, `base`, `small`, `medium`, `large-v3`, `large-v3-turbo`, `distil-large-v3`, or a path to a CTranslate2 model |
| `DEVICE` | `auto` | `auto`, `cpu`, `cuda` |
| `COMPUTE_TYPE` | `auto` | `auto` = `float16` on CUDA, `int8` on CPU; any CTranslate2 type |
| `LANGUAGE` | `en` | `en`, `hi`, `auto` (detect per utterance); a stream's `start` can override |
| `BEAM_SIZE` | `5` | Beam of the second pass, for finals the first, greedy one is unsure of (`models.md`, section 5); `1` = one pass |
| `CPU_THREADS` | `0` | CTranslate2 threads; `0` = one per core, at most 8 |
| `RAISE_PRIORITY` | `true` | `serve` runs at "above normal" priority on Windows, so that transcription stays fast on a busy machine (`models.md`, section 6) |
| `STT_WORKERS` | `1` | Engine calls in parallel (thread pool size and CTranslate2 workers) |
| `MODELS_DIR` | `~/.cache/gridvoice-models` | Where models are downloaded (outside OneDrive). A model that is there loads without contacting Hugging Face; a missing one is downloaded (`models.md`, section 4) |
| `PRELOAD` | `true` | Load and warm up the model at startup |
| `VAD` | `auto` | `auto` (Silero when installed, else energy), `silero`, `energy` |
| `VAD_THRESHOLD` | `0.5` | Speech probability that starts or continues speech (silence below threshold − 0.15) |
| `ENERGY_THRESHOLD_DB` | `-45` | Level for the energy detector |
| `PARTIAL_INTERVAL_MS` | `600` | Partial every N ms of speech; `0` = off |
| `SILENCE_MS` | `500` | Silence that ends an utterance, when no turn detector says otherwise |
| `TURN_DETECTION` | `auto` | `auto`: Smart Turn (9 MB, downloaded at the first start) hears after `TURN_MS` of silence whether the speaker is done; `off`: silence only |
| `TURN_MS`, `PAUSE_MS` | `250`, `1500` | When it is asked, and the silence that ends what it took for unfinished |
| `TURN_THRESHOLD` | `0.7` | How sure it has to be, of a yes or of a no; in between `SILENCE_MS` decides (`models.md`, section 7) |
| `MIN_SPEECH_MS` | `120` | Speech needed before `speech_start` (shorter blips are ignored; `models.md`, section 5) |
| `MAX_UTTERANCE_S` | `15` | Longest utterance before it is cut (the next one continues) |
| `SAMPLE_RATE` | `16000` | Rate of stream audio when `start` gives no `sample_rate` (8000–48000; the engine always runs at 16 kHz and other rates are resampled) |
| `MAX_SESSIONS` | `4` | Concurrent streams |
| `TTS` | `auto` | `auto`: the voice loads when somebody asks for speech, and is downloaded the first time (0.4 GB); `off`: none |
| `TTS_VOICE`, `TTS_SPEED`, `TTS_STEPS` | `F3`, `1.05`, `5` | The voice, its speed, and how much work goes into a phrase (more: clearer and slower; `models.md`, section 8) |

## CLI (`gridwright_voice`)

| Command | Does |
|---|---|
| `serve [--host --port]` | Run the API (uvicorn). |
| `transcribe FILE [--model --device --language --prompt --hotwords --json]` | One file; prints the text (and timings on stderr). |
| `say TEXT [--out --voice --speed --steps]` | Reads a text aloud into a WAV file. |
| `models list` | Known models, which one `auto` picks here, which are downloaded. |
| `models pull NAME` | Download a model into `GRIDWRIGHT_VOICE_MODELS_DIR` (always asks the hub, so it also completes an interrupted download). |
| `check [--model --device]` | Device, resolved model, package versions, VAD, whether the model files are already local (`found locally (cache: path)` or `not found locally: downloading`); loads the model and runs a test transcription. |
| `bench FILE... [--runs --model --device --beam-size --language --prompt --hotwords]` | Inference time per file after a warm-up, real-time factor, transcript. |
| `stream FILE [--url --frame-ms --realtime/--no-realtime --tail-ms --language --prompt --hotwords --api-key --json]` | Stream a file to a running service like a microphone (frames sent at the end of the time they cover, silence appended, then `stop`); prints every event with its arrival time and the latency from the end of speech to each final. |

## Change history

| Date | Change |
|---|---|
| 2026-12-20 | First version, as implemented in V1 |
| 2026-12-20 | Review fixes (F2, F10): `/health` takes an optional `X-API-Key` / `api_key` and answers `auth: not_required \| ok \| invalid` (never rejected; `loaded` documented); errors that close a stream are logged at warning (`stream_failed`: code, message, close code); models load from `GRIDWRIGHT_VOICE_MODELS_DIR` without a hub request and download only when missing; `check` reports whether the model files were found locally; `serve --port/--host` also apply to the settings, so the `ready` log line shows the real port |
| 2026-12-25 | V4 (`../../docs/voice-agent.md` §12): new event `speech_end {utterance_id, start_ms, end_ms}`, sent when the end of an utterance is detected and before transcription; `final` gains `start_ms` / `end_ms`. Lets the main app send the utterance audio to its voice agent while Whisper transcribes. Still speech only: no model or grid knowledge here |
| 2026-12-27 | New setting `RAISE_PRIORITY`; `CPU_THREADS` 0 is one per core; `BEAM_SIZE` 5, for the second pass only; `MIN_SPEECH_MS` 120 |
| 2026-12-28 | V4.6 (`../../docs/voice-agent.md`): `POST /v1/audio/speech` and the settings `TTS*`; the end of a turn (`TURN_*`, `PAUSE_MS`); `turn_detection` and `voice` in `/health`; error `speech_failed`; the command `say` |
