# Gridwright Voice (`gridwright-voice/`, package `gridwright_voice`)

> **An optional [Gridwright](../README.md) connector.** Without it, the main app uses the browser's own speech recognition, and voice commands still work. See [docs/connectors.md](../docs/connectors.md)
> for how connectors plug in.

The speech service for voice control of Gridwright. It listens to a stream of microphone audio, finds
where each utterance starts and ends (Silero VAD, Smart Turn), and turns it into text (faster-whisper), with partial text while
the user speaks. It also reads text aloud (Supertonic 3, a computer voice) and offers an OpenAI-compatible transcription endpoint for files.

It does **speech only**: no language model, no knowledge of grids, no imports from `gridwright`. The main app
(`gridwright.voice`) sends the vocabulary to listen for (`prompt`, `hotwords`, built from its command catalogue) with
each stream, and decides what every final sentence means (a UI action, a chat turn, a control word). Design:
[`../docs/voice-control.md`](../docs/voice-control.md); decisions: main ADR 0014 and
[ADR 0001](docs/adr/0001-standalone-speech-service.md).

| Contract | File | Direction |
|---|---|---|
| Stream messages (`WS /v1/stream`) | [`docs/contracts/stream-events.schema.json`](docs/contracts/stream-events.schema.json) | both ways |
| Transcription response (`POST /v1/audio/transcriptions`) | [`docs/contracts/transcription.schema.json`](docs/contracts/transcription.schema.json) | service → client |

## Layout

```
gridwright-voice/
├── .claude/            instructions and permissions for Claude Code in this project
├── docs/
│   ├── architecture.md          components, sequence diagram, threading model, latency budget
│   ├── api.md                   HTTP, WebSocket, settings, CLI
│   ├── models.md                model choice, sizes, CPU vs CUDA, downloads, measured accuracy and latency
│   ├── tech-stack.md            libraries and versions
│   ├── service-names.md         naming decision and alternatives
│   ├── coding-standards.md
│   ├── roadmap.md               V1 / V2 / V3
│   ├── integration/main-app.md  how gridwright.voice calls this service
│   ├── contracts/               JSON Schemas
│   └── adr/                     decisions
├── src/gridwright_voice/      config, errors, logging, audio, vad, stt, session, events, api, client, cli
├── tests/              unit tests (FakeStt, synthetic audio), contract tests, a live-server test, opt-in real-model tests
├── tools/              measurement scripts: make_samples.ps1 (SAPI speech), vocabulary.py (the bias used in the measurements), smoke_stream.py, ab_bias.py
├── var/                git-ignored: synthesised samples (var/samples)
├── pyproject.toml      extras: api, stt (the voice needs it too), dev
└── .env.example
```

## Running

```
cd gridwright-voice
# the venv and the models live outside OneDrive (see .claude/CLAUDE.md)
UV_PROJECT_ENVIRONMENT=~/.venvs/gridwright-voice UV_LINK_MODE=copy uv sync --extra api --extra stt --extra dev
uv run gridwright-voice models pull small            # ~490 MB into ~/.cache/gridvoice-models (base: 150 MB, tiny: 80 MB)
uv run gridwright-voice check                        # device, model, VAD, a test transcription
uv run gridwright-voice serve                        # http://127.0.0.1:8096 (docs/api.md)
uv run gridwright-voice transcribe clip.wav --hotwords "busbar,feeder,schematic"
uv run gridwright-voice say "Added a line."          # reads it aloud into said.wav
uv run gridwright-voice stream clip.wav              # play a file into a running service like a microphone
uv run gridwright-voice bench var/samples/*.wav      # inference time and transcripts
uv run pytest -q                              # 176 tests in ~10 s, no model needed
GRIDWRIGHT_VOICE_TEST_REAL=1 uv run pytest -q tests/test_real_model.py    # 4 tests on a real model (tiny by default)
uv run ruff check && uv run ruff format --check && uv run mypy
```

Main app side: set `GRIDWRIGHT_VOICE_URL=http://127.0.0.1:8096` (and `GRIDWRIGHT_VOICE_API_KEY` if
`GRIDWRIGHT_VOICE_API_KEY` is set) in `backend/.env`. Without it, voice falls back to the browser's Web Speech API. See
[docs/integration/main-app.md](docs/integration/main-app.md).

## Status

- **V1 built (2026-12-20):** streaming STT with Silero VAD (energy fallback), partials gated by engine speed, finals
  in order, OpenAI-compatible transcription, `/health` (with `auth` and `loaded` for the main app's status),
  `/v1/models`, API-key auth, CLI, contracts with drift tests against the design doc. 176 tests + 4 real-model tests.
  Review fixes the same day: cached models load without a request to Hugging Face; refused streams are logged.
- Measured on this laptop (Intel i5-1235U, no GPU, int8, 10 commands spoken by Windows SAPI): with the main app's
  vocabulary bias, file transcription was 10/10 on `small`, `base` and `tiny` (without it, 7–8/10: "buzz bar").
  Over the WebSocket, from the end of speech to the final: `small` (the design's CPU default) 2.96 s and 9/10,
  `base` 1.33 s and 10/10, `tiny` 1.00 s and 10/10 with live partials. Details and the recommendation in
  [docs/models.md](docs/models.md).
- **Conversation (2026-12-28):** the end of a turn is heard, not only waited for, and `POST /v1/audio/speech` reads replies aloud. The
  first start downloads 9 MB for the one, the first request for speech 0.4 GB for the other. What is next:
  [docs/roadmap.md](docs/roadmap.md).
