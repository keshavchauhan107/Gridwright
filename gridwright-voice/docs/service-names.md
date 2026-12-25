# Service names

Chosen 2026-12-20, with the design in `../../docs/voice-control.md` (section 1); renamed with the project to the
Gridwright family on 2026-12-25 (see `../../docs/naming.md`). Every service has a hyphenated folder and CLI
(`gridwright-voice`) and an underscored Python package (`gridwright_voice`).
This service follows the same pattern, so the three services read as a family: Gridwright Study computes, Gridwright Voice
listens.

## Chosen

| What | Name |
|---|---|
| Product name (UI, docs) | **Gridwright Voice** |
| Folder | `gridwright-voice/` |
| Python package | `gridwright_voice` |
| CLI | `gridwright-voice` |
| Env prefix | `GRIDWRIGHT_VOICE_` |
| HTTP port | 8096 (main app 8010, gridwright-vision 8090, gridwright-study 8095) |
| Virtualenv | `~/.venvs/gridwright-voice` (outside OneDrive) |
| Models folder | `~/.cache/gridvoice-models` (outside OneDrive) |
| Main-app settings | `GRIDWRIGHT_VOICE_URL`, `GRIDWRIGHT_VOICE_API_KEY`, `GRIDWRIGHT_VOICE_TIMEOUT_SECONDS`, `GRIDWRIGHT_VOICE_LANGUAGE` |
| Main-app module, API, frontend feature | `gridwright.voice`, `/api/v1/voice/*`, `frontend/src/app/features/voice/` |
| Stream endpoint | `WS /v1/stream` |
| OpenAI-compatible endpoint | `POST /v1/audio/transcriptions` |

Internal component names (code, docs, logs): Audio decoder, Resampler, VAD (Silero, energy), Segmenter, Stream
session, STT engine (faster-whisper), STT runner, Stream client.

## Alternatives considered

| Candidate | Why not |
|---|---|
| `voice-engine` / `voiceengine` | Generic: says nothing about the platform, collides with OS and SDK names ("Windows voice engine"), and sits badly beside `gridwright-study` and `gridwright-vision`. |
| `gridspeech` | Close second. "Speech" is the technology; "voice" is what users call the feature ("voice control", the mic button), and the main app already uses `voice` for its module, API and frontend feature. One word for both sides is easier. |
| `gridear` | Cute but opaque; reads as "grid-ear" or "gride-ar". Engineers searching the repo for voice or speech would not find it. |
| `gridcommand` | Wrong job. The service does not know commands; the catalogue, the router and the meaning of a sentence live in `gridwright.voice` (ADR 0014). The name would invite command logic into the speech service. |
| `dispatcher` | Wrong job, and an overloaded word in power systems (load dispatch, a dispatcher console) that would confuse the domain. |
| A `gridwright.voice` module inside the backend | Rejected by [ADR 0001](adr/0001-standalone-speech-service.md) and main ADR 0014: CTranslate2 and onnxruntime are heavy native dependencies, inference is CPU-bound and would block the chat API's process, and the service should restart, scale and move to a GPU host on its own. The name `gridwright.voice` is used for the main app's side (catalogue, screen context, router, proxy). |

If a brand name is wanted later, keep `gridwright_voice` as the identifier and put the brand in the UI only, as with
"Gridwright" over `gridwright`.

## Change history

| Date | Change |
|---|---|
| 2026-12-20 | First version |
| 2026-12-20 | `GRIDWRIGHT_VOICE_TIMEOUT_SECONDS` added to the main-app settings (DOC-10) |
