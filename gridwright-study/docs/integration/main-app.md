# Integration with the Gridwright main app

What the main app (`../backend`, `../frontend`) has so the chat agent can run studies and the map can show them.
Implemented 2026-12-12 (roadmap phase 1); the section "As implemented" at the end lists where the code differs from
the plan below.

## 1. Backend

### Settings (`gridwright/config.py`)

| Setting | Default | Meaning |
|---|---|---|
| `GRIDWRIGHT_STUDY_URL` | unset | base URL of the service; unset = the engineer specialist and its tools are not registered |
| `GRIDWRIGHT_STUDY_API_KEY` | unset | sent as `X-API-Key` |
| `GRIDWRIGHT_STUDY_SYNC_WAIT` | 25 | seconds a tool waits for a result before returning `status: running` |
| `GRIDWRIGHT_STUDY_TIMEOUT_SECONDS` | 600 | hard limit per study |

Blank values become `None` through the existing `_blank_url` validator (add the two keys to its list).

### Client (`gridwright/services/gridwright_study_client.py`)

- `submit(kind, payload) -> study_id`, `status(id)`, `result(id)`, `overlay(id, name)`; `httpx.AsyncClient`
  with the 3 s connect timeout the LLM gateway uses.
- Builds the payload from the store: `network = store.get_network(code).model_dump()` and the equipment items it
  references (`equipment_service.get_many(ids)`), so the service never needs database access.
- 503 / connection refused → `DependencyUnavailableError("Gridwright Study service is not running")`, which `execute`
  already turns into a tool error the agent can explain.

### Tools (`gridwright/agents/tools.py`)

| Tool | Args | Returns | UI |
|---|---|---|---|
| `run_study` | `feeder?`, `study_type`, `options{}` | digest: `study_id`, `status`, `summary`, top 5 violations, recommendations titles, overlay names, assumptions count | study card; `show_overlay` (primary), `fly_to` worst |
| `what_if` | `feeder?`, `scenario`, `studies[]`, `compare_with` | same + `delta`, `violations_new`, `resolved`, `compared_with`, `sweep`, `warnings` | compare card; `show_overlay delta_voltage` |
| `study_table` | `feeder?`, `study_id?`, `kind`, `sort`, `order`, `top`, `ids`, `where`, `at_least`, `at_most`, `case`, `level` | rows of the [results table](../results-table.md) | table card |
| `study_status` | `study_id` | status + progress | progress line |
| `get_study` | `study_id` | digest | card |
| `compare_studies` | `study_ids[]` | table | compare card |
| `show_study_overlay` | `study_id`, `overlay` | ok | `show_overlay`, `fly_to`, `open_panel legend` |

All read-only: no approval. `resolve_feeder()` is reused, so "this feeder" means the active one. Place names in a
scenario are resolved by the tool through `GeoService` before submit (`place.label` without `lonlat`); failure →
tool error "could not locate <label>".

### Specialist (`gridwright/agents/prompts.py`)

```python
"engineer": (
    COMMON + "\n\n" + load_prompt("gridwright-study/prompts/study-planner.system.md"),
    ["run_study", "what_if", "study_status", "get_study", "compare_studies", "show_study_overlay",
     "feeder_summary", "hierarchy_search", "plan_route", "search_knowledge", "load_skill"],
),
```

Add `engineer` to the supervisor prompt's delegation list with the cue "studies, what-if, capacitor, protection,
PV, BESS, hosting capacity, contingency". The rule planner (no LLM) gets intents for "load +N %", "add N MW PV at
X", "capacitor placement", "protection check", "BESS" that build the same requests deterministically.

### Generative UI (`agents/genui`)

`UiBuilder._run_study`, `_what_if`: title "<Study> · <feeder>", `Metrics` (min V, max loading, losses, violations),
`BarChart` base vs scenario, `Table` for rankings/devices/containers, `LineChart` for BESS schedules, buttons
"Show on map" (sends `show_study_overlay`), "Apply recommendation" (sends a chat message the designer specialist
turns into edit commands, with approval).

### Proxy route

`GET /api/v1/studies/{id}/overlays/{name}` proxies to the service so the browser talks only to the main app
(same origin, same API key handling, ETag passthrough).

## 2. Frontend

### New UI actions (`core/models.ts`, `workspace.store.ts` → `applyActions`)

```ts
type: ... | 'show_overlay' | 'clear_overlay' | 'open_panel';
study_id?: string; overlay?: string; panel?: 'study' | 'findings' | 'legend' | 'compare';
```

- `show_overlay`: fetch `/api/v1/studies/{id}/overlays/{name}`, set `studyOverlay` signal; the map applies
  `feature-state` `{value, rank}` by feature id on the active feeder source and shows the legend.
- `clear_overlay`: remove states and markers, hide legend.
- `open_panel`: open the Study panel (results table, overlay select, compare) or findings.
- `show_findings` is reused for `violations` (same `Finding` shape).

### Map layers (`map-view.component.ts`)

| Layer id | Type | Style |
|---|---|---|
| `gridplan-study-sections` | line over `gridplan-active-sections` | colour from `feature-state.value` via the legend stops, width by loading |
| `gridplan-study-nodes` | circle | colour by value, radius 4–8 |
| `gridplan-study-markers` | symbol + circle | placements, worst element, failing devices, labelled |

### Test hook for director mode

```ts
// main.ts, only when environment.testHooks or ?uiHook=1
(window as any).gridplanUi = { apply: (actions: UiAction[]) => store.applyActions(actions), state: () => ({...}) };
```

### `data-testid`s to add

`map-canvas`, `hierarchy-search`, `study-panel-chip`, `study-panel`, `overlay-select`, `study-legend`,
`study-card`, `compare-table`, `findings-panel`.

## 3. Docs in the main repo

- `prompt.md` section 23 (this service), status line.
- `docs/flows/27-gridwright-study-standalone.md`, flows README index and change log, `00-folder-structure.md` tree.
- `docs/flows/14-agent-tools-and-specialists.md` when the tools land.

## As implemented (2026-12-12)

| Piece | Where | Note |
|---|---|---|
| Settings | `backend/src/gridwright/config.py` | `GRIDWRIGHT_STUDY_URL`, `_API_KEY`, `_SYNC_WAIT` (25 s), `_TIMEOUT_SECONDS` (30 s per HTTP call) |
| Client | `backend/src/gridwright/services/gridwright_study_client.py` | `payload()` sends the network and only the equipment it references; `submit()` waits up to `SYNC_WAIT`; `study_digest()` is what the model sees |
| Tools | end of `backend/src/gridwright/agents/tools.py` | `run_study`, `what_if`, `study_status`, `get_study`, `show_study_overlay`, `compare_studies`. Always registered; without the URL they answer "not configured" |
| Place names | `_locate_places()` in tools.py | `at.place` as a string or `{label}` is geocoded with the app's `GeoService` near the feeder head |
| Specialist | `ENGINEER` and `SPECIALISTS["engineer"]` in `agents/prompts.py` | mirrors `prompts/study-planner.system.md`; the supervisor can also call `show_study_overlay` and `study_status` |
| No-AI path | `_study_intent()` in `agents/rules_planner.py` | "add N MW/kW PV/battery/generator at X", "increase load by N %", "load growth", "OpenDSS" |
| Card | `UiBuilder._study_result` / `_compare_studies` in `agents/genui/__init__.py` | metrics, today/scenario/change table, light-load callout, new violations, verified recommendations, overlay buttons |
| Proxy | `backend/src/gridwright/api/v1/studies.py` | `GET /api/v1/studies/{id}` and `/{id}/overlays/{name}?level=` |
| UI actions | `core/models.ts`, `WorkspaceStore.showStudyOverlay()` | `show_overlay {study_id, feeder, overlay?, level?, lonlat?}` and `clear_overlay`. There is no `open_panel`: the study's violations (new ones for a what-if) go to the existing findings panel, where a click highlights the element |
| Map | `features/map/map-view.component.ts` | source `gridplan-study`; layers `gridplan-study-sections`, `-points`, `-markers`, `-labels`; colours interpolated from the legend stops; legend top left with overlay and load-level chips |
| Test hook | `app.ts` | `?uiHook=1` exposes `window.gridplanUi.apply(actions)` and `.state()` |
| Tests | `backend/tests/unit/test_grid_study.py` | canned service answers; the service is tested in `gridwright-study/tests` |
| Several studies (2026-12-13) | tools.py (`WhatIfArgs.studies` takes every study type), rules_planner.py (`_EXTRA_STUDIES`, `_with_studies`; place names end before "- are", "what", "," ...), prompts.py, genui | A change + an engineering question is one `what_if` with studies [powerflow or der_impact, <study>...]; the chat shows the what-if card and one card per study. Question catalogue `gridwright-study/docs/what-if-question-catalogue.xlsx` (`tools/question_catalogue.py`) |
| Phases 6-10 (2026-12-13) | tools.py, prompts.py, rules_planner.py, gridwright_study_client.py (`payload_substation`, digest keys incl. economics and `by_feeder`), genui (`_recs_table` with Benefit/Payback, cards for coordination, arc flash, motor starting, yearly energy, microgrid, per-feeder card), study_apply (`add_der`), map labels | New study types in `run_study`; `substation` argument on `run_study` / `what_if`; motor `options.place` geocoded by the app; planner intents for EV, MAIFI, TCC, arc flash, motor starting, yearly energy, microgrids, substations |
| Phase 5 (2026-12-13) | tools.py, prompts.py, rules_planner.py, gridwright_study_client.py, `services/study_apply.py`, genui, map view | `run_study` takes `harmonics`, `reliability`; `add_protection` maps to `add_device` (fuse/recloser at the start of the section, rating from the library when it has one); cards for both (SAIDI today vs proposed bar chart); intents for THD/harmonics/power quality/resonance and SAIFI/SAIDI/interruptions per year/where to add fuses (before N-1, so "outages per year" is not an N-1 study); overlay labels `thd`, `interruptions` |
| Phase 4 (2026-12-12) | tools.py (`apply_study_recommendation`, needs approval), `services/study_apply.py`, narrate.py, service.py, rules_planner.py, genui | Study edits -> platform edit commands (`commands_for`), applied through `NetworkService.apply` after approval, re-validated, power flow re-run; undo works. `run_study` takes `voltage_regulation`, `unbalance`. Compare card: figures as rows, studies as columns. Cards get "Apply N to the network" buttons. Planner intents for CVR/regulators, unbalance, apply, compare; study intents now run before the loose "move ... to" hierarchy rule |
| Phase 3 (2026-12-12) | tools.py, prompts.py, rules_planner.py, genui, frontend genui library | `run_study` takes `bess_siting`, `losses_energy`, `contingency_n1`; new card component `LineChart` (frontend `features/genui`, spec regenerated with `npm run genui:prompt`) for the battery schedule and daily losses; intents for BESS (with a % target), energy losses, N-1 (named sections) |
| Phase 2 (2026-12-12) | tools.py, prompts.py, rules_planner.py, genui, map view | `run_study` takes `protection_adequacy`, `capacitor_placement`, `hosting_capacity`; `UiBuilder._study_phase2` card (figures, table, assumed-data callout); `_study_intent` routes the capacitor, protection and "how much solar" questions; the digest carries the table's first 8 rows; the legend shows the result table and switches overlays using `overlay_levels_by_name` |

## Change history

| Date | Change |
|---|---|
| 2026-12-11 | First version |
| 2026-12-12 | Implemented; "As implemented" table added |
