# UI direction: what to show, and Playwright MCP

The agent decides **where to go and what to show** after a study. The decision is a list of UI commands. They
reach the screen through one of two channels. Decision record: [ADR 0003](../adr/0003-ui-direction-via-playwright-mcp.md).

## Why two channels

Playwright MCP drives a browser the agent opens itself. It cannot reach the browser tab a user already has open
in a chat session. So:

| Channel | Who sees it | Used for | Mechanism |
|---|---|---|---|
| **In-app** (default) | the user in their own session | every live chat answer | UI actions in the SSE `message` (`show_overlay`, `fly_to`, `focus_feeder`, `open_panel`, `show_findings`) |
| **Director** (Playwright MCP) | the director's browser; screenshots | guided walkthroughs, demo recordings, acceptance checks, report images, verifying the UI after a frontend change | `browser_evaluate` → `window.gridplanUi.apply(actions)`, clicks as a fallback |

Both channels take the same command list, so a walkthrough recorded in director mode shows exactly what a user
would see in chat.

## Command vocabulary

| Command | Args | In-app UI action | Director (Playwright) |
|---|---|---|---|
| `open_feeder` | `code` | `focus_feeder` | hook, or type in `hierarchy-search` + click result |
| `set_view` | `view: geo\|sld` | `focus_feeder` with `view` | hook |
| `apply_overlay` | `study_id`, `overlay` | `show_overlay` | hook; wait for `study-legend` |
| `clear_overlay` | — | `clear_overlay` | hook |
| `toggle_layer` | `layer`, `on` | (map setting) | hook |
| `fly_to` | `lonlat`, `zoom` | `fly_to` | hook |
| `fit_feeder` | `code` | `focus_feeder` | hook |
| `highlight` | `ids[]`, `label` | `show_findings` with one synthetic finding | hook |
| `open_panel` | `panel` | `open_panel` | hook, or click `study-panel-chip` |
| `select_device` | `uid` | (device properties) | hook |
| `compare` | `study_a`, `study_b`, `overlay` | `open_panel compare` + `show_overlay` | hook |
| `screenshot` | `name` | — (ignored) | `browser_take_screenshot` |
| `say` | `text` | narration in the answer | reported in the director's text |

The UI director prompt ([`prompts/ui-director.system.md`](../../prompts/ui-director.system.md)) produces this
list; the main app's tool layer maps it to UI actions; the `ui-director` Claude Code agent executes it in a
browser.

## Default sequences

**What-if (PV at a place):** `open_feeder` → `apply_overlay delta_voltage` → `fly_to` connection node z17 →
`highlight` worst node "1.054 pu" → `fit_feeder` → `open_panel findings` → `say`.

**Capacitor placement:** `open_feeder` → `apply_overlay placements` → `fit_feeder` → `highlight` chosen set
"proposed" → `open_panel study` → `say`.

**Protection adequacy:** `open_feeder` → `apply_overlay fault_margin` → `fly_to` first failing device →
`highlight` failing devices → `open_panel findings` → `say`.

**BESS siting:** `open_feeder` → `apply_overlay placements` → `fit_feeder` → `open_panel study` (schedule chart)
→ `say`.

## Director mode with Playwright MCP

Config: `gridwright-study/.mcp.json` (`@playwright/mcp`, viewport 1600×1000). Steps used by `/ui-walkthrough`:

```
browser_navigate      http://localhost:8010/?uiHook=1
browser_wait_for      text or selector [data-testid=map-canvas]
browser_evaluate      () => window.gridplanUi.apply([...commands mapped to actions...])
browser_wait_for      [data-testid=study-legend]
browser_take_screenshot  var/results/<study_id>/<overlay>.png
browser_console_messages  (errors are reported)
```

The hook returns once actions are applied; overlay painting is async, so always wait for the legend. Clicking
through the UI is the fallback when the hook is not built in, and the only way to test the UI controls
themselves.

## What exists today (2026-12-12)

- Hook: open the app with `?uiHook=1`; `window.gridplanUi.apply(actions)` runs the same actions the chat sends,
  `window.gridplanUi.state()` returns `{feeder, view, overlay, study, findings}`.
- Commands that work end to end: `open_feeder`/`fit_feeder` (`focus_feeder`), `fly_to`, `apply_overlay`
  (`show_overlay`), `clear_overlay`, `highlight` (through `show_findings`). `open_panel`, `compare`, `select_device`
  and `toggle_layer` are planned.
- Selectors: `study-legend` (with `data-overlay`), `study-legend-close`, `overlay-chip-<name>`,
  `level-chip-<level>`, `study-table`, `study-row-<n>` (a click flies to the element and outlines it). The map element exposes its MapLibre instance as `.map` property `maplibre`.
- Without Playwright MCP, `tools/ui_walkthrough.py <study_id> --app <url>` does the same walk with Playwright for
  Python and prints what was rendered (verified on a real feeder: 4 overlays, no console errors).

## Safety

- Director mode only targets local or staging URLs given by the user; it never logs in with someone's
  credentials and never runs on the user's live session.
- Screenshots of real feeders stay under `var/` (git-ignored).

## Change history

| Date | Change |
|---|---|
| 2026-12-11 | First version |
| 2026-12-12 | Hook, selectors and walkthrough tool implemented |
