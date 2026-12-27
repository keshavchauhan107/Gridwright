# ADR 0016: An LLM voice agent in front of every spoken request, on free models

Status: accepted (2026-12-25); the gateway part (V4.1) built the same day, app control (V4.2) on 2026-12-26, drawing by
voice (V4.3) and questions with a look at the screen (V4.4) on 2026-12-27. Design and contracts: [docs/voice-agent.md](../voice-agent.md). Changes two decisions
of [ADR 0014](0014-voice-control-gridwright-voice.md) ("deterministic first" and "mutations go through the chat
turn"); its other decisions stay.

## Context
Voice control V1 (ADR 0014) matches a fixed command catalogue first and sends everything else to the chat as text.
The product owner wants the opposite: an LLM that handles every spoken request, especially step-by-step drawing
("draw a vertical busbar, then two lines, then two transformers, select the 630 kVA one, open its properties,
change its rating, show the Riverside feeder on the map"), with the catalogue used only when no LLM is available or to
save requests. They want the model to hear the voice and to see the screen or the camera when useful, on one
OpenRouter key and **free models only**, with a later switch to paid models by settings.

Found while designing (2026-12-25):
- On OpenRouter, `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free` is the only free model that takes audio. It
  takes tool calls but not a JSON schema. Its own description calls it a perception sub-agent.
- Live test with synthetic voice: 5 of 6 drawing commands mapped to the right tool calls straight from the audio,
  in 2.8–3.5 s each at no cost; reasoning on was slower and dropped an action.
- Every free image and video request failed that day (NVIDIA's screening down, Google's free models rate-limited).
- Free models allow 20 requests a minute and 1,000 a day per account (with $10 bought); audio needs a balance of at
  least $0.50.
- Research (2026): for tool-heavy voice agents, speech → text → LLM with tools → speech remains the reliable
  pattern, with audio-native models as the listener; structured screen state beats screenshots for app control.

## Decision
- **A voice agent** (`gridwright.voice.agent`) handles every utterance when a voice model is configured
  (`GRIDWRIGHT_VOICE_AGENT=llm_first`). It gets the utterance audio, the screen context, the draw state, the last
  few turns and, on request, a picture of the screen or camera, and answers with tool calls: view tools, drawing
  and editing tools, `find`, `look`, `answer`, `ask_user`, `plan_network`.
- **Gridwright Voice stays speech-only.** It gains a `speech_end` event so the agent starts before Whisper finishes;
  Whisper's text still drives the display, the confidence gate and the fallback.
- **The model names targets; code resolves them** (selectors over the network); ambiguous targets become a
  question, unknown ones a refusal, never a guess.
- **Drawing tools compile to network commands** and go straight through `NetworkService.apply` (validation, audit,
  undo), one batch per utterance. Changes to or removal of existing equipment are read back and confirmed by Tier 1
  words. Approvals are never decided by a model; other mutations still go through the chat turn.
- **The catalogue and rule planner become the fallback** (no model, model failed, allowance used up) and an
  optional shortcut (`cost_saver`). Tier 2 stays only for `off`.
- **Models by role and capability.** A new `voice` role; reasoning per role; a free-only guard
  (`GRIDWRIGHT_LLM_FREE_ONLY`) that also covers a model picked in the chat; a budget guard for free calls; a
  capability registry read from OpenRouter that shapes each request. Switching to paid is settings only.

## Consequences
- Spoken requests no longer need to match the catalogue's phrasing; drawing by voice works step by step.
- About 4 s per one-step command on this laptop (2.8–3.5 s model time), slower than Tier 1's instant match, and
  each utterance uses a request of the free allowance.
- Free endpoints change and fail; fallbacks and the registry are essential, and vision is best effort until free
  vision works again.
- The utterance audio and, when used, camera pictures leave the machine; NVIDIA logs free-endpoint inputs (accepted
  by the product owner, 2026-12-25).
