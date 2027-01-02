# Roadmap

The phases of the design (`../../docs/voice-control.md` section 9), as they touch this service. Each phase ends with
working, tested software and updated docs here and in the main repo.

| Phase | Gridwright Voice deliverables | Main-app side (not in this project) | Status |
|---|---|---|---|
| **V1** | Speech-to-text with VAD: `WS /v1/stream` (`ready`, `speech_start`, `partial`, `final`, `error`), OpenAI-compatible `POST /v1/audio/transcriptions`, `/health`, `/v1/models`; faster-whisper (`auto`: `small` int8 on CPU, `large-v3-turbo` float16 on CUDA), Silero VAD with energy fallback; vocabulary bias from the client; CLI (`serve`, `transcribe`, `models`, `check`, `bench`, `stream`); contracts, tests, docs | `gridwright.voice` (catalogue, ScreenContext, Tier 1 router, `/voice/route`, `/voice/stream` proxy, `/voice/status`, `/voice/commands`); screen context on every chat message; frontend voice feature with Web Speech fallback | **Built 2026-12-20**: 176 tests (+4 real-model tests behind `GRIDWRIGHT_VOICE_TEST_REAL=1`); smoke test on SAPI speech over the WebSocket: `small` 2.96 s from the end of speech to the final (9/10), `base` 1.33 s (10/10), `tiny` 1.00 s (10/10, with partials) (models.md) |
| V2 | Nothing required. Optional: per-stream `beam_size`/`model` override in `start`; word timestamps on finals if drawing by voice needs them | Drawing by voice (`draw_cursor`, `draw.*` commands through the rule planner), Tier 2 small-LLM matching against the catalogue | — |
| V3 | Spoken replies: **built 2026-12-28** (`POST /v1/audio/speech` with Supertonic 3, the end of a turn with Smart Turn). Open: a wake word (openWakeWord); per-user vocabulary through the same `prompt` | Spoken replies built (`../../docs/voice-agent.md`, V4.6). Open: wake word UI, per-user vocabulary, an utterance log with an evaluation set | partly |

## Open questions

- A GPU host: with CUDA, `auto` picks `large-v3-turbo` and latency falls to ~0.2–0.4 s per command. Is one planned?
- Default model on CPU: the design says `small` (~2.3 s per call, ~3 s from the end of speech on this laptop, no
  partials). `base` was as accurate on the test commands with the vocabulary bias and answers in ~1.3 s. Switch the
  default after testing with real voices (accents, Hindi, a laptop microphone)?
- Hindi: no Hindi test audio yet (SAPI on this machine has only an English voice). Record a small evaluation set
  with real speakers in V3, or earlier.

## Change history

| Date | Change |
|---|---|
| 2026-12-20 | First version; V1 built |
| 2026-12-20 | Test count after the review fixes (`/health` `auth`, warning log for refused streams, local-first model loading): 176 |
| 2026-12-28 | Spoken replies and the end of a turn built (V4.6 of the main app) |
