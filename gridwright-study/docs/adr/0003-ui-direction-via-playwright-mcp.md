# ADR 0003 — UI direction: one command vocabulary, two channels (SSE actions and Playwright MCP)

Date: 2026-12-11. Status: accepted.

## Context

The request was that study results appear on the map and that the agent decides where to go and what to show,
using Playwright MCP. Playwright MCP controls a browser the agent launches. It cannot attach to a user's
existing tab, and driving the UI by clicks is slow and breaks when the layout changes.

## Decision

1. The agent's decision is a list of **UI commands** (`open_feeder`, `apply_overlay`, `fly_to`, `highlight`,
   `open_panel`, `say`, ...), produced by the UI director prompt.
2. **Live chat:** the main app maps commands to UI actions sent with the answer over SSE. This is what users see.
3. **Director mode:** Claude Code's `ui-director` agent executes the same list through Playwright MCP, calling a
   test hook `window.gridplanUi.apply(actions)` with `browser_evaluate`; clicks are the fallback. Used for
   walkthroughs, demos, screenshots in reports and UI acceptance checks.
4. Overlays are values joined by feature id onto the feeder GeoJSON already on the map, not new geometry.

## Consequences

- One vocabulary to document and test; a director run reproduces exactly what a chat user sees.
- The frontend must add the hook (behind a flag) and stable `data-testid`s.
- Playwright is never in the user's request path, so its latency and fragility do not affect chat.
