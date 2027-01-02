# Gridwright Study service (standalone `gridwright-study/`)

> Part of the [flow docs](README.md). Last verified against the code: 2027-01-02.

## 1. What it does

For converged single-feeder power flows, the comparison card shows remaining thermal capacity in percentage points and voltage margin in pu at the first requested load level. The closest thermal constraint opens in the feeder schematic. The isolation note lists modeled source connectivity and connected nameplate load. The input revision identifies the network and equipment used for the comparison and DSS export.

`gridwright-study/` is a separate Python project (package `gridwright_study`, port 8095) that runs OpenDSS studies and what-if
scenarios on a feeder and returns metrics, violations, verified recommendations and map overlays. In the app, the
`engineer` specialist (or the built-in planner) turns a question such as "What if I add 1 MW PV at Meadow
Vihar?" or "what happens if load increases by 20 %?" into a study request; the answer comes back as a short text,
a study card, coloured feeder on the map, and the new violations in the findings panel. Design:
[`gridwright-study/docs/architecture.md`](../../gridwright-study/docs/architecture.md); service code map:
[`gridwright-study/.claude/CLAUDE.md`](../../gridwright-study/.claude/CLAUDE.md).

## 2. Entry points

| Trigger | Where | Calls |
|---|---|---|
| Chat question (LLM) | supervisor delegates to `engineer` ([prompts.py](../../backend/src/gridwright/agents/prompts.py)) | `what_if` / `run_study` tools |
| Chat question (built-in planner) | `_study_intent()` in [rules_planner.py](../../backend/src/gridwright/agents/rules_planner.py) | same tools |
| Card buttons "Map: ..." | `UiBuilder._study_result` ([genui](../../backend/src/gridwright/agents/genui/__init__.py)) | chat message -> `show_study_overlay` |
| "Which / top 5 / how many above" questions | `intent()` in [study_table.py](../../backend/src/gridwright/agents/study_table.py), or the model | `study_table` tool |
| Legend chips, runs of this feeder, **Run again** | [study-legend.component.ts](../../frontend/src/app/features/map/study-legend.component.ts) | `WorkspaceStore.switchStudyOverlay()`, `showStudyOverlay()`, `rerunStudy()` |
| `GET /api/v1/studies/{id}[/overlays/{name}]` | [api/v1/studies.py](../../backend/src/gridwright/api/v1/studies.py) | proxy to the service; a result also gets `network_state` |
| `GET /api/v1/studies?feeder=`, `POST /api/v1/studies/{id}/rerun` | the same file | [study_history.py](../../backend/src/gridwright/services/study_history.py) |
| "Run study st_… again" (chat, or the button of an earlier result's card) | `_study_intent()` or the specialist | `rerun_study` tool |
| Playwright (MCP or `tools/ui_walkthrough.py`) | `?uiHook=1` -> `window.gridplanUi.apply` ([app.ts](../../frontend/src/app/app.ts)) | `applyActions` |
| `gridwright-study serve | mcp | run | export | catalogue` | [cli.py](../../gridwright-study/src/gridwright_study/cli.py) | service directly |

## 3. Flow at a glance

```mermaid
sequenceDiagram
    participant U as User
    participant T as tool what_if (backend)
    participant G as GeoService
    participant C as GridStudyClient
    participant A as gridwright_study API
    participant W as worker (OpenDSS)
    participant S as WorkspaceStore + map
    U->>T: "What if I add 1 MW PV at Meadow View?"
    T->>G: geocode("Meadow View", near feeder head)
    T->>C: payload(feeder) = network + referenced equipment
    C->>A: POST /what-if?wait=20
    A->>W: feeder -> DSS -> base solves -> scenario -> solves -> violations -> overlays -> store
    A-->>C: StudyResult (or 202 + polling up to SYNC_WAIT)
    T-->>U: digest to the model, study card, actions focus_feeder + show_overlay
    S->>A: GET /api/v1/studies/{id} and /overlays/{name} (proxied)
    S->>S: colour sections/points by legend stops, findings panel, fly to worst
```

## 4. Step-by-step walkthrough

1. **Tool** `what_if` (end of [tools.py](../../backend/src/gridwright/agents/tools.py)): `resolve_feeder`, then
   `_locate_places` turns `at.place` (a string or `{label}`) into `{label, lonlat}` with `ctx.geo.geocode(near=head)`;
   no hit -> a `ValidationFailedError` the model reads. `studies` defaults to `der_impact` when an `add_der` edit is
   present, else `powerflow`.
2. **Client** [gridwright_study_client.py](../../backend/src/gridwright/services/gridwright_study_client.py): `payload()` dumps the
   network, the equipment it references (`referenced_equipment`) and what the scenario asks for
   (`scenario_equipment`: an id is found whatever its case, an unknown one is refused with the closest ids);
   `submit()` posts with `wait`, then polls
   until done or `GRIDWRIGHT_STUDY_SYNC_WAIT`; HTTP errors become `DependencyUnavailableError` / `NotFoundError` /
   `ValidationFailedError`.
3. **Service** ([studies.py](../../gridwright-study/src/gridwright_study/studies/runner.py) `run`): `build_feeder` orients the tree and
   assigns phases and voltage levels; `export_feeder` writes DSS commands; the engine solves each load level for
   the base, the `Composer` applies the scenario, the levels are solved again; `violations.check` per solve;
   `diff` gives new and cleared violations; `overlay.build` per level; a PV overvoltage triggers the verified
   volt-var and export-limit search. Results, overlays and `feeder.dss` go to the result store.
4. **Back in the tool** `_after_study`: `study_digest` for the model; `ctx.focus`; `ctx.ui.from_tool("study_result")`
   builds the card; `ctx.act(show_overlay{study_id, feeder, overlay: primary, lonlat: worst})` streams the action.
5. **Frontend** `WorkspaceStore.showStudyOverlay` fetches the result (overlay names, levels, violations) and the
   overlay, focuses the feeder in the map view, shows it (§6) and flies to the worst point.
   `MapViewComponent.studyCollection` joins overlay values onto the active feeder's features by id;
   `paintStudy` sets an `interpolate` colour from the legend stops.

### Phase-2 studies (2026-12-12)

6. `run_study` with `protection_adequacy`, `capacitor_placement` or `hosting_capacity` goes through the same client.
   In the service, `studies._phase2` compiles a fresh circuit (scenario re-applied if any) and runs
   [protection.py](../../gridwright-study/src/gridwright_study/studies/protection_adequacy/protection.py), [placement.py](../../gridwright-study/src/gridwright_study/studies/capacitor_placement/placement.py)
   or [hosting.py](../../gridwright-study/src/gridwright_study/studies/hosting_capacity/hosting.py); their figures lead `summary`, their table goes to
   `table`, their overlays (`fault_margin`/`fault_current`, `placements`, `hosting_kw`) to the store.
7. The card is `UiBuilder._study_phase2`; the legend shows `table` (`store.study.shown().table`, rows call
   `showStudyRow` -> fly + highlight) and switches overlays at a level each one exists at (`overlay_levels_by_name`).

### Phase-3 studies (2026-12-12)

8. `bess_siting`, `losses_energy` and `contingency_n1` run through the same `_phase2` path
   ([bess.py](../../gridwright-study/src/gridwright_study/studies/bess_siting/bess.py), [energy.py](../../gridwright-study/src/gridwright_study/studies/losses_energy/energy.py),
   [contingency.py](../../gridwright-study/src/gridwright_study/studies/contingency_n1/contingency.py); daily runs in
   [timeseries.py](../../gridwright-study/src/gridwright_study/core/timeseries.py)). Their cards add a `LineChart` (24-hour curves),
   a new generative-UI component ([16](16-generative-ui-openui.md)).

### Phase-4 studies and applying recommendations (2026-12-12)

9. `voltage_regulation` and `unbalance` run like the other study types (folders under
   `gridwright-study/src/gridwright_study/studies/`). `set_phase` scenarios rewrite the network and compile it again
   ([netedit.py](../../gridwright-study/src/gridwright_study/core/netedit.py)).
10. **Apply.** A card button sends "Apply recommendation N of study X"; the planner or the engineer calls
    `apply_study_recommendation`, which `execute` parks as a pending action (approval card). On approval
    (`ChatService.decide`), the tool fetches the study, maps its edits with
    [study_apply.py](../../backend/src/gridwright/services/study_apply.py) `commands_for`, applies them with
    `NetworkService.apply` (audited, undoable, re-validated), re-runs a power flow in the study service and shows it
    on the map. Skipped edits are listed with the reason.

## 5. Data contracts

Request, scenario, result and overlay schemas: [`gridwright-study/docs/contracts/`](../../gridwright-study/docs/contracts/).
UI action: `{"type": "show_overlay", "study_id", "feeder", "overlay"?, "level"?, "lonlat"?, "view"?}` (`view: "3d"`: in the
[3D view](29-3d-view.md)) and
`{"type": "clear_overlay"}`. Findings use the platform `Finding` shape with rule ids `STUDY-*`.

## 6. State, persistence and side effects

The platform network is never changed. Results live in the service's store (`gridwright-study/var/results/<study_id>/`
plus `index.sqlite`). The app keeps only the study id in the chat message's actions and card.

**Runs are history.** A run is never overwritten: each has its own id, and running one again makes a new one
(`rerun_of`). A result says what produced it: run id, time, `input_revision`, solver and service version, assumptions
([api.md](../../gridwright-study/docs/api.md)).

**Is it still true?** `input_revision` is the SHA-256 of the network, its equipment and the substation as they were
solved. `study_history.with_state` asks the service for the revision of the same feeders as they are stored now
(`POST /revision`, nothing is solved; about 2 s for a whole substation) and answers `current`, `changed` (also when the feeder is gone) or `unknown` (the
service is older than 0.2). An edit that is undone makes the result current again. Load curves are not part of the
revision: importing other curves does not mark a result.

**On the map.** [study-state.ts](../../frontend/src/app/core/study-state.ts) has two places. Only a `current` result
becomes the current study and writes the findings panel. Any other opens over it as an *earlier result*: the legend
says so and offers **Run again** and **Back to current result**; the findings stay those of the network as it is.
Going back asks again, because the network may have been edited in another window. Another overlay or load level of the
study on the map only loads that overlay (`switchStudyOverlay`). `rerunStudy` sends today's network
with the stored question, waits for the result and shows it as the current study. Switching feeder or editing closes
both.

## 7. Errors, edge cases and fallbacks

- No `GRIDWRIGHT_STUDY_URL`: the tools answer "not configured"; the rest of the chat is unaffected.
- A rerun on a network that no longer has an element of the scenario: a failed study; the message says which element,
  and the earlier result stays on the map.
- A rerun that ends after the user opened another feeder: a message, and the map stays as it is.
- Service down: "not reachable at <url>"; the legend shows a toast if an overlay cannot load.
- A study still running after `SYNC_WAIT`: the tool returns `status: running` and the id; `study_status` finishes it.
- Unknown ids, a place that cannot be located, a later-phase study type: a failed result with `error_code`.
- Not converged: result kept, `engine.converged: false`, finding `STUDY-PF-005`.

## 8. Configuration

`GRIDWRIGHT_STUDY_URL`, `GRIDWRIGHT_STUDY_API_KEY`, `GRIDWRIGHT_STUDY_SYNC_WAIT` (25 s),
`GRIDWRIGHT_STUDY_TIMEOUT_SECONDS` (30 s). Service settings: `gridwright-study/.env.example` (`GRIDWRIGHT_STUDY_*`).

### Phase-5 studies (2026-12-13)

11. `harmonics` ([harmonics.py](../../gridwright-study/src/gridwright_study/studies/harmonics/harmonics.py)): fault study for
    capacitor resonance, spectra on the loads, one `Solve mode=harmonics` per order, THD per node against IEEE 519;
    overlay `thd`. `reliability` ([reliability.py](../../gridwright-study/src/gridwright_study/studies/reliability/reliability.py)):
    analytic SAIFI/SAIDI/CAIDI/ENS from failure rates and protection zones, greedy fuse/recloser placement as
    `add_protection` edits; overlay `interruptions`.
12. **Apply.** `add_protection` becomes an `add_device` command (fuse or recloser at the `from` end of the section,
    equipment from the library when it has an item of that type) through the same approval flow as step 10.
13. **Routing.** The planner sends THD/harmonics/power quality/resonance questions to `harmonics`, and
    SAIFI/SAIDI/interruptions per year/where to add fuses to `reliability`, before the N-1 rule (so "outages per
    year" is not read as a single outage).

### Several studies in one what-if (2026-12-13)

14. `what_if` sends `studies` with any study type; the service applies the scenario and runs each study on the changed
    circuit ([runner.py](../../gridwright-study/src/gridwright_study/studies/runner.py) `_phase2`). `UiBuilder._study_result`
    draws the what-if card, then one `_study_phase2` card per study (block `study:<id>:<kind>`). The built-in
    planner's `_with_studies` adds studies named in a DER or load-growth question. All questions are catalogued in
    [what-if-question-catalogue.xlsx](../../gridwright-study/docs/what-if-question-catalogue.xlsx).

### Phases 6-10 (2026-12-13, built in parallel)

15. **Profiles and money.** `set_profile` / `add_load.profile` make loads follow a daily shape in daily studies
    ([engine.py](../../gridwright-study/src/gridwright_study/core/engine.py) `solve(hour=)`); every priced recommendation gets
    `economics` ([economics.py](../../gridwright-study/src/gridwright_study/core/economics.py)); the card shows Benefit and Payback.
16. **New study types**, each a folder under `gridwright-study/src/gridwright_study/studies/`: `protection_coordination`,
    `arc_flash`, `motor_starting`, `yearly_energy`, `microgrid_island`; reliability gains MAIFI, fuse-saving,
    customers and `islanding`.
17. **Several feeders.** `run_study` / `what_if` with `substation` send `networks` + `substation`
    (`GridStudyClient.payload_substation`); the service merges them at the bus
    ([multifeeder.py](../../gridwright-study/src/gridwright_study/core/multifeeder.py)) and returns `by_feeder`; the chat adds a
    per-feeder card; the map shows one feeder.
18. **DER devices.** `pv`, `bess`, `generator` are device types (`backend/src/gridwright/domain/der.py`); the export
    writes them like `add_der`, so `apply_study_recommendation` can add DER and the study's figures hold.

### Networks that know more (2026-12-26)

19. **What the network says goes before what the service assumes.** The system frequency is the network's
    `Source.frequency_hz`. Climate (sunlight and temperature through the year) and costs with their currency depend on
    where the feeder is: `regions` in [assumptions.yaml](../../gridwright-study/defaults/assumptions.yaml), chosen by the
    position of its head. Measured load curves of the feeder and its consumer classes travel in
    the request (`profiles`), and customer counts and yearly energy per load feed reliability and energy studies.
20. **Substation transformer.** When the source is a transformer datasheet, its impedance and rating are part of the
    circuit. Its on-load tap changer holds the busbar at the operating voltage
    ([engine.py](../../gridwright-study/src/gridwright_study/core/engine.py) `hold_bus`), and every power flow reports
    `substation_transformer_loading_pct`, shown in the card, the scenario table and the comparison.
21. **Run time.** A power flow of a whole substation (16 feeders, 11,000 nodes) takes seconds. Studies that calculate a
    fault at every node (protection, coordination, arc flash, harmonics) take about three minutes there, capacitor
    placement up to five and N-1 contingencies about seven: longer than `GRIDWRIGHT_STUDY_SYNC_WAIT`, so the chat
    answers with `status: running` and `study_status` fetches the result. The same studies on one feeder take seconds.

## 9. Tests

`gridwright-study/tests` (125 since phase 10, 63 since phase 5, 39 in phase 1: hand-checked voltage drop, energy balance, voltage levels, scenarios, contracts, API, MCP,
12 real feeders when `var/platform` exists); `backend/tests/unit/test_grid_study.py` (16, canned service) and `test_der_devices.py` (14);
history and reruns: `gridwright-study/tests/test_history.py`, `backend/tests/unit/test_study_history.py`,
`workspace.store.spec.ts`, `study-legend.spec.ts` and one browser test in `backend/tests/e2e/test_ui.py` (set
`GRIDWRIGHT_E2E_STUDY_URL` to run that one against a real service);
`gridwright-study/tools/ui_walkthrough.py` for the browser.

## 10. How to extend or change this flow

- New study type: `gridwright-study/docs/studies/README.md` checklist, then add the id to `StudyArgs.study_type` in
  tools.py, a cue in `ENGINEER`, and a card branch in `_study_result` if it has its own table.
- New scenario op: `gridwright-study/docs/scenario-dsl.md`, `Composer._op_<name>`, `STUDY_SCENARIO_HELP` in tools.py.
- New overlay: `overlay.LEGENDS` in the service, `OVERLAYS` in the study legend component.

### Results table, sweeps and comparisons (2027-01-02)

- **Results table.** The service stores a row for every section, transformer, node, load, switching device and lateral
  ([results-table.md](../../gridwright-study/docs/results-table.md)). `study_table` ranks, filters and looks up rows
  through `GET /studies/{id}/elements`. Without a study id it runs a power flow of today's network first; after a what-if
  "in that scenario" reads the scenario. The card is `UiBuilder._study_rows`; the model gets at most 4,500 characters of
  rows. When the service is missing, questions about loading, losses and voltage drop fall back to the built-in load
  flow.
- **Sweep.** `scenario.sweep` steps one number through up to 30 values in one what-if. The card shows a line chart and
  the value at which each limit is first broken.
- **Comparison.** `what_if.compare_with` sets the scenario beside an earlier study, besides today's network.
- **Far places.** More than 100 m from the network a straight new line is modelled, and the card shows its length and
  the voltage at its end. Beyond 20 km the place is refused.
- **Nothing is dropped in silence.** Values the scenario left open (power factor, battery energy, inverter size) are on
  the card as "Assumed for this scenario" and reach the model as `scenario_defaults`; settings or edits without effect
  are `warnings`.

## 11. Change history

| Date | Change |
|---|---|
| 2027-01-02 | Results are traceable: `network_state`, runs of a feeder, `rerun_study` and **Run again**; a result of an earlier network opens over the current one instead of replacing it; the map shows studies of a whole substation again (the check of 2026-12-30 refused them, as they are named after the substation) |
| 2027-01-02 | Results table and `study_table`; `sweep`, `compare_with`, switched capacitors and battery schedules; a new line to far places; any library conductor or transformer in a scenario; assumed values and ignored settings on the card |
| 2026-12-27 | Overlays also colour the 3D view: card button "See in 3D", `/overlay <study> [name] 3d` |
| 2026-12-26 | Values per region, the network's own frequency, measured load profiles, customer counts and energy; substation transformer with tap changer and its loading; settings file read once (whole-substation protection studies 4 times faster) |
| 2026-12-13 | Phases 6-10 (in parallel): EV and load profiles (`set_profile`, `add_load.profile`), cost / benefit on recommendations, MAIFI / fuse-saving / customer weighting, spectra per class; `protection_coordination` (TCC), `arc_flash` (IEEE 1584-2018), `motor_starting` (locked rotor + IndMach012 dynamics), `yearly_energy` (representative days / 8760), `microgrid_island` and reliability islanding, several feeders of a substation (`networks`, `substation` tool argument, per-feeder card); stored PV / battery / generator devices exported like `add_der` and applicable; device ids keyed by type (fuse/cable id clash fixed) |
| 2026-12-11 | Design written: architecture, names, contracts, scenario DSL, study pages, prompts, `.claude/` agents and commands |
| 2026-12-13 | A what-if runs any study type on the changed network (one card per study); planner adds studies named in the question; question catalogue workbook; harmonics with added PV fixed |
| 2026-12-13 | Phase 5: harmonics (THD, IEEE 519, capacitor resonance) and reliability (SAIFI/SAIDI/CAIDI/ENS, fuse/recloser placement); `add_protection` op applied as a new device after approval; capacitor `disable_element` fixed |
| 2026-12-12 | Phase 4: voltage regulation and CVR, unbalance, set_control/set_phase, compare card, apply recommendations after approval; service code arranged by study type |
| 2026-12-12 | Phase 3: BESS siting with schedules, daily energy losses, N-1 contingencies; LineChart card component |
| 2026-12-12 | Phase 2: protection adequacy, capacitor placement, hosting capacity; results table in the legend; planner intents; "this feeder" no longer read as a feeder name |
| 2026-12-12 | Phase 1 implemented: service (engine, scenarios, three study types, API, MCP, CLI) and app integration (engineer specialist, 6 tools, planner intents, card, map overlay and legend, test hook) |
