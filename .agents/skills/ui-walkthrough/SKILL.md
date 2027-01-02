---
name: ui-walkthrough
description: "Show a study result in the running Gridwright UI through Playwright MCP (overlay, legend, fly-to, screenshots) and describe what is on screen."
---

# ui-walkthrough

Usage: `$ui-walkthrough <study_id> [overlay] [--url http://localhost:8010]`

Read gridwright-study/AGENTS.md from the repository root. Run commands and resolve relative paths in gridwright-study/.

Delegate to the `ui-director` agent with this brief:

- Fetch the result: `gridwright-study` MCP `get_study <study_id>`; the overlay list is `result.overlays`.
- Build the UI command list from the table in `../.codex/agents/ui-director.toml` for the study type, using the
  requested overlay or the primary one.
- Execute in director mode: navigate, `window.gridplanUi.apply(actions)` via `browser_evaluate`, wait for
  `data-testid=study-legend`, screenshot each overlay to `var/results/<study_id>/`.
- Switch overlays and load levels with the legend chips (`data-testid=overlay-chip-<name>`,
  `level-chip-<level>`); wait for `[data-testid=study-legend][data-overlay=<name>]` before each screenshot.
- If `window.gridplanUi` is missing (an older frontend build, or the page opened without `?uiHook=1`), say so and
  stop: the overlay cannot be opened by clicks alone yet (there is no Study panel before phase 2). Do not guess CSS
  classes.
- Report: for each screenshot, one line with the feeder, the overlay, the legend range and the worst element
  shown, plus any console error.

If Playwright MCP is not connected, run `tools/ui_walkthrough.py <study_id> --app <url>` with the backend venv's
Python instead; it does the same walk and prints rendered counts and console errors.

This command drives the director's own browser. It does not and cannot change what a user sees in their own
open session; for that the main app sends UI actions over SSE (`docs/integration/main-app.md`).
