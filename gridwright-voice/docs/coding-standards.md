# Coding standards

The same rules as the backend and Gridwright Study, plus what a real-time audio service needs.

## Python

- Python 3.12. Every module starts with `from __future__ import annotations` (a test checks it).
- Full type hints on every function and method; `uv run mypy` (src and tests) is clean. A `# type: ignore[code]`
  names its code and says why when it is not obvious.
- `uv run ruff check` and `uv run ruff format --check` are clean (line length 120; rules E, F, W, I, B, UP, SIM,
  ASYNC, S, RUF, N, C4, PT, as in Gridwright Study). No `assert` in library code (S101): model invariants in the types.
- Small modules with one job each (see the code map in `.claude/CLAUDE.md`). A module that grows past ~400 lines
  is split.
- Docstrings say **why** (the constraint, the measured number, the trade-off), not what the next line does.
- No `print` in library code (a test checks it). Log with structlog through `gridwright_voice.logging.get_logger`, with
  key-value fields (`log.info("final", utterance_id=..., latency_ms=...)`); only `cli.py` writes to stdout, with
  `typer.echo`. Transcribed text is logged only at debug level.
- Errors are `VoiceError` subclasses with a stable `code`; the HTTP status and the WebSocket close code live on the
  class. New codes go into both contract schemas (a test compares them).

## Real-time rules

- Nothing blocking on the event loop: engine calls go through `SttRunner`; file decoding uses `asyncio.to_thread`.
  Per-frame work on the loop (PCM decode, resample, VAD) must stay well under the frame duration (it is ~0.1 ms per
  32 ms frame).
- Timing decisions use the **audio clock** (samples received), never wall time, so they are deterministic and
  testable. Wall time is only measured for reporting (`latency_ms`).
- Finals are never dropped and keep utterance order; partials are best effort.
- State that must survive across frames (split PCM samples, resampler phase, VAD LSTM state and context) lives in
  one object per stream, never in module globals. Shared read-only resources (the Whisper model, the Silero ONNX
  session) are loaded once.

## Contracts and docs

- The JSON Schemas in `docs/contracts/` are the contract. The pydantic models in `events.py` mirror them, and
  `tests/test_contract.py` checks the models, the schema and the design doc's table against each other, and that
  every emitted event validates.
- A change to the API, an event, a setting or a CLI command updates its doc page with a dated change-history row,
  and `../docs/voice-control.md` when it changes the contract with the main app.

## Tests

- Unit tests use `FakeStt`, `EnergyVad` and synthetic audio (tone bursts as speech, zeros as silence) from
  `tests/synth.py`; they need no model, GPU or network and run in seconds.
- Assert timing exactly on the 32 ms frame grid (see `tests/test_segmenter.py`); assert contracts with the schema
  fixtures from `tests/conftest.py`.
- Real models only in `tests/test_real_model.py`, behind `GRIDWRIGHT_VOICE_TEST_REAL=1`.

## Change history

| Date | Change |
|---|---|
| 2026-12-20 | First version |
