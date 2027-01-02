# Gridwright Voice — instructions for Claude Code

You are working in `gridwright-voice/`, a **standalone** Python project beside the Gridwright main app (`../backend`,
`../frontend`). It is the speech service for voice control: audio in, text out, and text read aloud. Read `README.md` first, then
`docs/architecture.md`. The binding design is `../docs/voice-control.md` (sections 1, 3, 7.2 and 8 are this
service's) and the decision is `../docs/adr/0014-voice-control-gridwright-voice.md`.

## Non-negotiables

1. **Speech only.** No language model, no grid or domain knowledge, no imports from `gridwright` (a test fails on any
   such import). The vocabulary bias (`prompt`, `hotwords`) comes from the client in the `start` message; never
   hard-code feeder names, equipment terms or commands here. What a sentence means is decided in `gridwright.voice`.
2. **Engines sit behind small Protocols** (`SpeechToText` in `stt.py`, `Vad` in `vad.py`, `TurnDetector` in `turn.py`,
   `TextToSpeech` in `tts.py`), injected into
   `create_app(settings, stt=, vad_factory=)`. Tests use `FakeStt` and `EnergyVad` with synthetic audio and never need
   a model, a GPU or the network. Only `tests/test_real_model.py` touches a real model, and only with
   `GRIDWRIGHT_VOICE_TEST_REAL=1`.
3. **Every event validates against `docs/contracts/stream-events.schema.json`.** The contract tests enforce this,
   and also that the typed models in `events.py`, the schema and the table in `../docs/voice-control.md` section 7.2
   list the same fields. Add a field to all three at once, or not at all.
4. **Blocking engine calls never run on the event loop.** CTranslate2 calls go through `SttRunner` (a bounded thread
   pool). Only cheap per-frame work (PCM decode, resampling, the VAD) runs on the loop.
5. **Finals are never dropped and go out in utterance order.** Partials are best effort: skipped while one is in
   flight or while the engine is slower than `GRIDWRIGHT_VOICE_PARTIAL_INTERVAL_MS`, and never sent after their final.
6. **Keep the docs in step.** A change to the API, an event, a setting or a CLI command updates its page under
   `docs/` (api, architecture, models, contracts) with a dated row in that page's change history, and also
   `../docs/voice-control.md` (with a dated change-history row) when it changes the contract with the main app.
   The main repo's rule applies to the hand-off: what changes how the platform calls this service is also reflected
   in `../docs/flows/28-voice-control.md` and `../docs/connectors.md` (owned by the main-app side: tell them).

## Environment

- Windows, repo inside OneDrive: the virtualenv lives **outside** the repo:
  `UV_PROJECT_ENVIRONMENT=~/.venvs/gridwright-voice UV_LINK_MODE=copy uv sync --extra api --extra stt --extra dev`.
- Run anything with `~/.venvs/gridwright-voice/Scripts/python.exe` (or `uv run` with the env vars in
  `.claude/settings.json`). Set `PYTHONIOENCODING=utf-8`: the console is cp1252.
- Models are downloaded into `GRIDWRIGHT_VOICE_MODELS_DIR` (default `~/.cache/gridvoice-models`, outside OneDrive) with
  `gridwright-voice models pull small`. Never put models in the repo.
- This machine has **no NVIDIA GPU**: CPU int8 is the tested path. `small` takes ~2.3 s per command here, `base`
  ~0.7 s (docs/models.md).
- faster-whisper 1.2.1's `decode_audio` is broken with PyAV 19 (`metadata_errors`); `audio.decode_file` calls PyAV
  directly with the same steps. Do not switch back without checking the installed versions.
- Ports: main app 8010, gridwright-vision 8090, gridwright-study 8095, **this service 8096**.
- Never put the user's name, email or paths into outbound requests. Model downloads go to Hugging Face with
  telemetry off; nothing else leaves the machine.
- Synthesised test speech (Windows SAPI, `tools/make_samples.ps1`) goes to `var/samples/` (git-ignored). The
  measurement scripts are in `tools/`; see docs/models.md, "Measuring". The laptop is shared and throttles: compare
  timings only when taken back to back (`tools/ab_bias.py` interleaves the arms for that reason).

## How to work here

- Bash heredocs in this shell mangle backslashes and backticks: write files with the Write/Edit tools.
- Before you finish: `uv run pytest -q`, `uv run ruff check`, `uv run ruff format --check`, `uv run mypy` (src and
  tests). All four must be clean.
- Timing rules (when an utterance starts, ends, gets a partial) live in `session.Segmenter` and run on the audio
  clock, so they are tested exactly with tone bursts. Keep them there, not in the transport.
- Coding standard: `docs/coding-standards.md`.

## Code map

```
src/gridwright_voice/
  config.py    settings (GRIDWRIGHT_VOICE_), resolve "auto" model/device/precision     errors.py   error codes
  audio.py     PCM16LE <-> float32, streaming resampler, file decoding (PyAV)     logging.py  structlog setup
  vad.py       Vad protocol, SileroVad (streaming ONNX), EnergyVad, factory
  stt.py       SpeechToText protocol, FasterWhisperStt, FakeStt, SttRunner (executor + timing), model download
  hub.py       the small models: where they are, download
  turn.py      TurnDetector protocol, SmartTurn: is the speaker done?
  tts.py       TextToSpeech protocol, SupertonicTts, phrases, TtsRunner (executor, kept phrases)
  segmenter.py Segmenter (pure, audio clock)
  session.py   StreamSession (PCM -> events through the runner)
  events.py    wire messages (the contract as pydantic models)
  api.py       FastAPI: /health, /v1/models, /v1/audio/transcriptions, /v1/audio/speech, WS /v1/stream
  client.py    reference stream client (latency measurement, CLI `stream`)
  cli.py       Typer: serve, transcribe, say, models list|pull, check, bench, stream
```
