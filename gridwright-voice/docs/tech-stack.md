# Tech stack

Chosen 2026-12-20. The rule, as in Gridwright Study: reuse what Gridwright already runs (Python 3.12, uv,
FastAPI, pydantic, structlog, Typer), and add only what speech needs.

| Layer | Choice | Why |
|---|---|---|
| Language / runtime | Python 3.12 | Same as the backend and Gridwright Study; all speech runtimes have Python wheels |
| Package manager | uv, hatchling; venv outside OneDrive (`~/.venvs/gridwright-voice`) | Same as the other projects; OneDrive locks files in a local `.venv` |
| Speech-to-text | **faster-whisper 1.2** on **CTranslate2 4.x** (`stt` extra) | Whisper accuracy (multilingual: English, Hindi, Hinglish) at 4x the speed of the reference implementation; int8 on CPU, float16 on CUDA; Windows wheels; MIT |
| Models | Whisper `small` (CPU default), `large-v3-turbo` (CUDA default); `tiny`, `base`, `medium`, `distil-large-v3` allowed | See [models.md](models.md) for sizes, speed and accuracy as measured |
| Voice activity detection | **Silero VAD v6** (the ONNX file bundled with faster-whisper) on **onnxruntime**; numpy energy detector as fallback | Robust to noise, about 0.1 ms per 32 ms frame on a CPU, no extra download, MIT |
| Audio decoding | **PyAV** (FFmpeg bindings, comes with faster-whisper) for files; stdlib `wave` when PyAV is missing; numpy for PCM and resampling | Any upload format; no system FFmpeg needed |
| HTTP and WebSocket API | FastAPI + uvicorn[standard] (`api` extra), python-multipart for uploads | Same framework as the backend; uvicorn[standard] brings the `websockets` library the stream client uses |
| Models and validation | pydantic v2 (wire messages, settings), jsonschema (contract tests) | JSON Schemas are the contract with the main app |
| Config | pydantic-settings, prefix `GRIDWRIGHT_VOICE_`, `gridwright-voice/.env` | Same pattern as `GRIDWRIGHT_` and `GRIDWRIGHT_STUDY_` |
| Concurrency | asyncio for I/O; a bounded `ThreadPoolExecutor` for engine calls | CTranslate2 releases the GIL, so threads parallelise; no processes or queues needed at this scale |
| Logging | structlog (console or JSON) | Same as the backend |
| CLI | Typer: `serve`, `transcribe`, `models list\|pull`, `check`, `bench`, `stream` | Same as `gridwright` and `gridwright_study` |
| Model download | huggingface-hub (comes with faster-whisper), telemetry off | Models in `~/.cache/gridvoice-models`, outside OneDrive |
| Tests and quality | pytest, pytest-asyncio, ruff, mypy, jsonschema (`dev` extra) | Same as the backend |
| End of a turn | **Smart Turn v3.2** on onnxruntime (`stt` extra) | BSD-2, 8.7 MB, downloaded at the first start (`models.md`, section 7) |
| Text-to-speech | **Supertonic 3** on onnxruntime (`stt` extra) | Code MIT, weights OpenRAIL-M, 0.4 GB, downloaded when first asked for (`models.md`, section 8) |

Extras: `api`, `stt`, `tts` (V3), `dev`. The base install (numpy, pydantic, pydantic-settings, structlog, typer) has
no native ML dependency, so the contracts, the segmenter and the tests import without CTranslate2.

## Versions verified (2026-12-20, Windows 11, Python 3.12.10)

faster-whisper 1.2.1, ctranslate2 4.9.4, onnxruntime 1.32.0, av 19.1.0, numpy 2.5.5, fastapi 0.168.3,
uvicorn 0.58.0, websockets 17.4, pydantic 2.14.4, structlog 26.1.0, typer 0.29.5.

Known incompatibility: faster-whisper 1.2.1's `decode_audio` passes `metadata_errors` to `av.open`, which PyAV 19
removed. `gridwright_voice.audio.decode_file` calls PyAV directly with the same steps (s16 mono resampler, skip damaged
packets), so nothing depends on that helper.

## Later or optional

- `large-v3-turbo` on a GPU host (CUDA 12, cuDNN 9) once one is available: the same code, `GRIDWRIGHT_VOICE_DEVICE=auto`.
- A wake word (openWakeWord) in V3, in the browser or here.
- whisper.cpp as a second `SpeechToText` implementation if a CPU-only deployment needs `small` accuracy at `base`
  speed.

## Change history

| Date | Change |
|---|---|
| 2026-12-20 | First version; python-multipart added to the `api` extra (FastAPI needs it for uploads); file decoding through PyAV directly (faster-whisper's helper fails with PyAV 19) |
| 2026-12-28 | Smart Turn and Supertonic 3, both on the onnxruntime that is there; the placeholder extra `tts` removed |
