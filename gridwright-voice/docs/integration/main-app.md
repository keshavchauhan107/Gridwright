# Integrating Gridwright Voice into the main app

For whoever builds `gridwright.voice` (backend) and `features/voice` (frontend). The binding design is
`../../../docs/voice-control.md`; this page says how to call this service correctly.

## 1. Settings

| Main app (`backend/.env`) | Value |
|---|---|
| `GRIDWRIGHT_VOICE_URL` | `http://127.0.0.1:8096` (unset = voice uses the browser's Web Speech API only) |
| `GRIDWRIGHT_VOICE_API_KEY` | the same value as `GRIDWRIGHT_VOICE_API_KEY` here (empty = no auth) |
| `GRIDWRIGHT_VOICE_TIMEOUT_SECONDS` | `5`; how long the main app waits for this service to accept the stream (`ready` after `start`) |
| `GRIDWRIGHT_VOICE_LANGUAGE` | `en`, `hi` or `auto`; sent as `language` in each `start` |

Stream URL: replace `http` with `ws` and add `/v1/stream`. Send the key as the `X-API-Key` header from the backend
(the browser never talks to Gridwright Voice directly).

## 2. Status

`GET {URL}/health` (1–2 s timeout) for `/api/v1/voice/status`. Send the configured key with it as `X-API-Key`:
`/health` is never rejected, but answers `auth` (`not_required` | `ok` | `invalid`) so a wrong or missing key is
found here instead of by a failed stream on every mic press. `status == "ok"` means the engine is installed and the
model did not fail to load; `loaded` says whether it is in memory yet (false while the model is still loading at
startup).

What `/voice/status` makes of it (`error: string | null` next to `engine`). The rows are checked in this order
(`VoiceRuntime.status()` in `backend/src/gridwright/voice/runtime.py`):

| `/health` says | `/voice/status` | Cache |
|---|---|---|
| unreachable (no answer within 1.5 s, not 200, no JSON) | `engine: "browser"`, `reachable: false`, `error: null` | 10 s |
| `auth == "invalid"` | `engine: "browser"`, `reachable: true`, `error: "unauthorised"` | 10 s |
| `status` not `ok` (`"degraded"`) | `engine: "browser"`, `reachable: true`, `error: "degraded"` (the status itself) | 10 s |
| `loaded == false` | `engine: "browser"`, `reachable: true`, `error: "loading"` | 2 s, `LOADING_TTL_S` (so the next check sees it loaded) |
| `status == "ok"`, `loaded` not false, `auth` not `invalid` | `engine: "gridwright-voice"` | 10 s |

The frontend shows why it fell back ("Gridwright Voice is loading the speech model", "Gridwright Voice rejected the app's API
key") and then uses browser speech. Also useful in the status: `model`, `device`, `inference_ms` (expected wait per
utterance after the pause) and `partials` (whether live partial text will come; on a slow CPU it will not).

## 3. The stream proxy (`WS /api/v1/voice/stream` → `WS /v1/stream`)

1. Browser connects to the main app and sends its `start` (`language`, `context`, `thread_id`).
2. The backend opens `ws://.../v1/stream` with `X-API-Key` and sends Gridwright Voice's `start`:
   `{"type": "start", "sample_rate": 16000, "language": ..., "prompt": ..., "hotwords": [...]}`.
   If the connection fails or the first event is an `error`, send the browser
   `{"type": "error", "code": "engine_unavailable", ...}` and close with 1013 (design 7.1). When Gridwright Voice sent an
   `error` before `ready` (or closed before `start` could be sent; the main app then reads its `error` event for up
   to 1 s), the browser first gets that event (`{"type": "error", "code": <upstream code>, "message": ...}`) and then
   `engine_unavailable`. Log any `error` seen before `ready` at warning (its `code` and `message`) and keep Grid
   Voice's close code in the message ("Gridwright Voice refused the stream: unauthorised (Missing or wrong X-API-Key);
   close code 1008"); after an
   upstream `unauthorised` or `busy`, cache `/voice/status` as `{engine: "browser", error: <code>}` for the normal
   TTL instead of forgetting it, so the browser does not open a doomed stream on every mic press. (Gridwright Voice logs the
   same refusal on its side as `stream_failed`.)
3. Relay binary frames from the browser to Gridwright Voice unchanged (PCM16LE mono 16 kHz; any frame size).
4. Relay `ready`, `speech_start`, `partial`, `error` to the browser unchanged. On `final`, run
   `VoiceRouter(text, latest screen context)` and add `"decision"` before relaying.
5. Browser `{"type": "context"}` messages stay in the backend (the latest is used for routing); do **not** forward
   them: Gridwright Voice answers unknown types with a `protocol_error` event (the stream goes on, but it is noise).
6. Browser `stop` → send `{"type": "stop"}`; Gridwright Voice sends the remaining finals and closes with 1000; then close
   the browser side.

Two tasks (browser → service, service → browser) with `asyncio.gather` and cancellation on either side closing is
enough; Gridwright Voice keeps no state beyond the socket.

## 4. Vocabulary bias (important for accuracy)

Build both from `catalogue.yaml` and the hierarchy, once per stream:

- `hotwords`: the catalogue `vocabulary` plus the names of feeders and substations the user is likely to say (the
  active feeder's name first). Gridwright Voice uses the first 64 (Whisper's prompt budget); order by importance.
- `prompt`: one or two sentences in the style of the commands, for example
  `"Voice commands for a power distribution planning app: switch to schematic, open feeder Ashbrook, run a load
  flow, add a busbar."` Gridwright Voice uses the first 1000 characters; keep it short (long prompts slow decoding a
  little and can leak into the transcript of very short utterances).

Measured on synthetic speech (models.md): without the bias every model heard "buzz bar" for "busbar", and `base` and
`tiny` garbled "Ashbrook" ("begwantper", "Big One for"); with it, file transcription was 10/10 on `tiny`, `base`
and `small`.

## 5. Using a final

- `text` can be empty (noise): route as `kind: "none"`.
- Confidence: treat `no_speech_prob > 0.6` or `avg_logprob < -1.0` as unreliable (the main app's
  `GRIDWRIGHT_VOICE_NO_SPEECH_MAX` and `GRIDWRIGHT_VOICE_LOGPROB_MIN`; it asks "Did you say ...?" instead of running a
  control or chat command, and still types dictation); `null` means nothing was recognised.
- Whisper writes numbers as digits and adds punctuation and capitals ("What if load grows by 20%?"): the catalogue
  normaliser must lower-case, strip final punctuation, and map `%` to "percent" (and digits ↔ words) before matching.
- `latency_ms` is the service time after the end was detected. What the user feels after they stop talking is about
  `GRIDWRIGHT_VOICE_SILENCE_MS` (500 ms) + `latency_ms` + network.
- Events of the next utterance may arrive before the previous final: key UI state by `utterance_id`.

## 6. Without a stream

For the push-to-talk fallback or tests, `POST /v1/audio/transcriptions` (OpenAI-compatible multipart) accepts a
recorded clip with the same `language`, `prompt` and `hotwords` (comma-separated) and returns `{"text": ...}`.

## 7. Trying it by hand

```
cd gridwright-voice
uv run gridwright-voice serve                                     # port 8096
uv run gridwright-voice stream var/samples/switch_to_schematic.wav --hotwords "busbar,feeder,schematic"
```

## Change history

| Date | Change |
|---|---|
| 2026-12-20 | First version |
| 2026-12-20 | Review fixes: `GRIDWRIGHT_VOICE_TIMEOUT_SECONDS` listed (DOC-10); status section rewritten for `/health`'s `auth` and `loaded` and the main app's `/voice/status` `error` (`unauthorised` / `loading`) (F2); proxy step 2 logs errors before `ready` and caches the status after `unauthorised` / `busy`; confidence thresholds named as the main app's settings (F1) |
| 2026-12-20 | Aligned with the main app's finished code: the status table in check order, with `degraded` → `error: "degraded"` (was `null`) and unreachable → `reachable: false`; proxy step 2: the upstream `error` reaches the browser before `engine_unavailable`, also when the service refused before `start` was sent |
