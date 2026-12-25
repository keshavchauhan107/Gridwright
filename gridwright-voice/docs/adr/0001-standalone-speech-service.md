# ADR 0001 — A standalone speech service with no language model

Date: 2026-12-20. Status: accepted. Platform decision: main ADR 0014
(`../../../docs/adr/0014-voice-control-gridwright-voice.md`); design: `../../../docs/voice-control.md`.

## Context

Voice control of Gridwright needs speech-to-text that works offline on the user's laptop (no NVIDIA
GPU; CPU int8), handles English, Hindi and mixed speech, and streams: the user should see that they were heard while
speaking and get the text within a second or two of stopping. The main app already turns text into actions (the
rule planner, the LLM agents, approvals, undo); what is missing is reliable text from audio.

## Decision

1. **A separate project `gridwright-voice/` (package `gridwright_voice`, port 8096)**, like `gridwright-study/` and `gridwright-vision/`: own
   virtualenv, own release cadence, HTTP and WebSocket API, contracts as JSON Schemas, no imports from `gridwright`.
2. **Speech only.** No LLM and no domain knowledge in the service. The main app sends the vocabulary bias (`prompt`,
   `hotwords`, built from its command catalogue) in the `start` message of each stream; the service treats it as
   opaque text. What a sentence means is decided in `gridwright.voice`.
3. **faster-whisper (CTranslate2)** for recognition: `small` int8 on CPU, `large-v3-turbo` float16 on CUDA, chosen by
   `GRIDWRIGHT_VOICE_MODEL=auto`. **Silero VAD** (the ONNX model bundled with faster-whisper, run by onnxruntime) cuts the
   stream into utterances; a numpy energy detector is the fallback and the test double.
4. **Two interfaces**: `WS /v1/stream` (PCM16LE frames in; `ready`, `speech_start`, `partial`, `final`, `error` out)
   for live voice control, and an OpenAI-compatible `POST /v1/audio/transcriptions` for files and for any client
   that already speaks that API.
5. **Engines behind Protocols** (`SpeechToText`, `Vad`), injected into the app, so the segmentation, the stream and the
   API are tested with a fake engine and synthetic audio.

## Consequences

- The main app runs without the service: when `GRIDWRIGHT_VOICE_URL` is unset or the service is down, the browser
  falls back to the Web Speech API and the same router (design section 3).
- Heavy native dependencies (CTranslate2, onnxruntime, PyAV) and CPU-bound inference stay out of the chat API's
  process; the service can move to a GPU host by changing one URL.
- Each utterance costs one Whisper call (the encoder always sees a 30 s window), so latency is set by the model and
  the CPU, not by the utterance length. On this laptop: `small` ~2.3 s, `base` ~0.7 s, `tiny` ~0.4 s per command
  (`docs/models.md`). Partials are skipped automatically when the engine cannot keep up.
- Accuracy on domain words and names depends on the vocabulary the main app sends: with it, file transcription of
  the test commands was 10/10 on `tiny`, `base` and `small`; without it, all three misheard "busbar" (7–8/10,
  `docs/models.md`).

## Alternatives considered

- **Recognition inside the main backend (`gridwright.voice`)**: no new service, but it couples the chat API to native
  ML libraries and to CPU-bound work, and both would restart and scale together.
- **An omni model (speech in, reasoning, speech out)**: see main ADR 0014; it needs a GPU, bypasses the chat turn's
  tools and approvals, and cannot be tested deterministically.
- **whisper.cpp / Vosk**: whisper.cpp is fast on CPU but its Python bindings and Windows builds are less mature than
  CTranslate2's wheels; Vosk is light but clearly less accurate on accented English and Hindi.
- **Browser Web Speech only**: kept as the fallback; it depends on the browser vendor's cloud, cannot be biased
  with the catalogue vocabulary, and does not work offline.
