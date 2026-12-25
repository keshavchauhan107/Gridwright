# 0006. Generative UI in chat with OpenUI

Status: accepted (2026-10-12)

## Context

Chat answers were markdown plus fixed widgets (tool steps, todos, approval card, suggestion chips). Results
such as validation findings, load flow figures, feeder lists and bills of quantities read poorly as prose,
and the agent had no way to offer a form or buttons that act on the map.

[OpenUI](https://github.com/thesysdev/openui) lets a model (or code) describe UI in OpenUI Lang, a compact
line-based language, which a renderer turns into components from a registered library. It has an
Angular-native runtime, `@openuidev/angular-lang`.

## Decision

- Every assistant message carries `ui: list[str]`, a list of OpenUI Lang programs rendered under the text
  with `<openui-renderer>` and a Gridwright component library (`frontend/src/app/features/genui`):
  Stack, Card, Metrics, Table, Findings, BarChart, Callout, Actions, Button, MapButton, FeederForm.
- **Cards are built from tool results by code**, not by the model (`agents/genui`, hooked into
  `tools.execute`). This keeps ADR 0003 (the LLM plans, code builds): numbers in cards are exactly the tool
  output, and the rule planner gets rich answers without an LLM.
- **The LLM may add its own block.** The supervisor prompt includes the OpenUI system prompt (inline mode);
  a fenced `openui-lang` block in the answer is moved out of the text into `ui`, after the tool cards.
- Component schemas live once, framework-free, in `schema.ts`. `npm run genui:prompt` generates the
  backend's `system_prompt.txt` and `spec.json` from them; `scripts/genui-check.mts` parses programs with
  OpenUI's parser to check backend output.
- Buttons send their message as the next chat turn; map buttons and feeder links in tables raise a
  `focus_feeder` action that moves the map without a turn.
- The renderer and zod are loaded with `@defer`, so the initial bundle stays under budget.

## Consequences

- `@openuidev/angular-lang` 0.4 declares a peer dependency on Angular ^22.1; the app is on Angular 21.
  Its partial declarations need Angular >= 17 and it uses only APIs Angular 21 has, so it is installed
  with `legacy-peer-deps` (`frontend/.npmrc`). Remove that setting after upgrading to Angular 22.
- OpenUI's install script sends anonymous telemetry unless `OPENUI_TELEMETRY_DISABLED=1`; CI sets it. Runtime telemetry is off in browsers and opt-in on Node.
- Positional argument order in `agents/genui` must follow the Zod key order in `schema.ts`.
- Old threads load unchanged (`ui` defaults to an empty list).
