# ADR 0014: Voice control through a separate speech service and a deterministic command catalogue

Status: accepted (2026-12-20). Design and contracts: [docs/voice-control.md](../voice-control.md). Flow:
[docs/flows/28-voice-control.md](../flows/28-voice-control.md).

## Context
The product owner wants to plan the network by speaking: "create a source, now a node from it as the feeder head,
then a circuit breaker, then a line, then a horizontal busbar", and also to move around the app ("switch to
schematic", "open the layers"), start studies ("run a load flow", "what if the load grows 20 percent") and control
the conversation ("yes go ahead", "cancel"). They asked which open model to use (an "omni" speech-in, speech-out
model such as Qwen3.8 Omni Flash was raised), whether the speech part should be a separate service, and how an agent
that only hears the voice can know what is on the screen.

Constraints found while designing:
- The chat already turns sentences into tool calls (rule planner without any model, LLM agents through the
  gateway), with steps, approvals, undo, validation and history. Voice should reuse that, not bypass it.
- The user's local CPU model runs at about 3 tokens/s, and remote LLM keys can run out of credit. Most spoken
  commands are short and repetitive, so a model per utterance would be slow and fragile.
- This machine has no NVIDIA GPU. Speech recognition must run on a CPU (int8) and stay optional.
- The browser already has a microphone button that uses the Web Speech API (`composer/voice-input.ts`).
- "This feeder", "it", "here", "the selected breaker" only make sense with the state of the screen.

## Decision
- **A separate speech service, Gridwright Voice** (`gridwright-voice/`, package `gridwright_voice`, port 8096, env `GRIDWRIGHT_VOICE_`), like
  `gridwright-study/` and `gridwright-vision/`. It only turns audio into text: Silero VAD finds utterances, faster-whisper
  (CTranslate2) transcribes them (`small` int8 on CPU, `large-v3-turbo` float16 on CUDA). It has no language model,
  no grid knowledge and no imports from `gridwright`. The vocabulary it is biased with (`prompt`, `hotwords`) is sent by
  the main app at the start of each stream.
- **The main app decides what a sentence means** (`gridwright.voice`): the command catalogue, the screen context, the
  router and the stream proxy live there, because they need tools, threads, approvals, undo and the database. The
  browser talks only to the main app (`/api/v1/voice/*`, one origin, one place for auth); the main app proxies the
  audio WebSocket to Gridwright Voice.
- **Deterministic first.** A YAML catalogue (`voice/catalogue.yaml`, structured like the rule book) is matched
  before anything else (Tier 1, well under a millisecond). It produces UI actions, chat texts and control words.
  A small LLM picking a catalogue command is Tier 2 (V2, optional). Anything else goes unchanged to the chat turn
  (Tier 3), where the rule planner or the LLM agents answer as for typed text.
- **Mutations go through the chat turn.** Drawing, editing and studies are sent to the chat pipeline as text
  (`chat_text`, sometimes with `model: builtin::planner` for deterministic handling). Voice never calls a mutating
  tool directly. Navigation and view changes are UI actions the browser applies at once.
- **Structured screen context instead of screenshots.** Every chat message and every utterance carries a
  `ScreenContext` built from the browser's signals (view, active feeder, selection, open panels, map, SLD, tool,
  study overlay). The agent sees it as one compact `Screen: {...}` line (at most 600 characters) in its working
  context; the router uses it to fill slots ("run a load flow" → the active feeder). Only `active_feeder` is kept
  in the thread; the rest is per turn.
- **When a slot cannot be resolved, nothing is guessed**: an unknown or ambiguous feeder, no feeder open, no study
  on screen → the original text goes to the chat, where the agent asks.
- **Fallback**: when `GRIDWRIGHT_VOICE_URL` is unset or the service is down, the browser keeps using the Web Speech
  API and sends the final text to `POST /api/v1/voice/route`. The decision and how it is applied are the same.
- **A pipeline, not an omni model.** Speech-to-text, then the catalogue, then the existing agents; text-to-speech
  (Kokoro-82M) only in V3, for one short sentence per reply.

## Alternatives considered
- **An omni model (speech in, speech out, e.g. Qwen3.8 Omni Flash or Qwen2.5-Omni)**: one model hears, reasons and
  speaks. It would need a GPU for acceptable latency, would bypass the tools, approvals and undo of the chat turn
  unless re-wired to them, cannot be tested deterministically, and its open weights are large. Its reasoning is not
  needed for most commands, which are short and repetitive.
- **Speech recognition inside the main backend**: no new service, but it adds heavy native dependencies
  (CTranslate2, onnxruntime) and CPU-bound inference to the API process, and couples restarts and scaling of the
  two. The service boundary also matches how studies and SLD vision are already run.
- **Browser speech only (Web Speech API)**: free and already there, but it depends on the browser vendor's cloud
  (Chrome sends audio to Google), works poorly with grid vocabulary ("busbar", "RMU", feeder codes), cannot be biased
  with hotwords, and is unavailable in some browsers. It stays as the fallback.
- **Screenshots for the agent**: shows everything, but costs a vision model per utterance (about 1 MB of image
  tokens instead of about 1 kB of JSON), is slower, gives pixels instead of ids, and does not work with the
  rule planner. A screenshot can be added later for questions about pixels ("what is this?").
- **An LLM for every utterance**: flexible, but about 3 tokens/s on the local CPU model and a dependency on
  remote credit. Kept as Tier 2 for the cases the catalogue misses.

## Consequences
- Common commands work without any language model, in about a millisecond after the transcript, and are
  testable: every catalogue example is a test case that must route to its own command.
- New spoken commands are data (a catalogue entry with patterns, slots and examples), not code; the same file feeds
  the help panel and the speech recogniser's vocabulary.
- Gridwright Voice is optional. Without it voice still works through the browser's speech API, with the same decisions.
- One more process to run (`start.ps1` starts it) and one more virtual environment (`~/.venvs/gridwright-voice`).
- Six new UI actions (`set_view`, `zoom`, `open_panel`, `close_panel`, `clear_selection`, `clear_route`) are now part
  of the `UiAction` contract for voice, the chat agents and director mode; a test keeps the backend list and
  `frontend/src/app/core/models.ts` in step.
- The agent sees the screen on every typed message too, so "the selected breaker" works in typed chat as well.
- Drawing by voice ("now a breaker below it") needs a drawing cursor in the screen context and `draw.*` commands
  mapped to `edit_feeder`; that is V2. Spoken replies, a wake word, per-user vocabulary and an utterance log are V3.
