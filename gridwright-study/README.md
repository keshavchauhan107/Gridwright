# Gridwright Study (`gridwright-study/`, package `gridwright_study`)

> **An optional [Gridwright](../README.md) connector.** Without it, the main app works normally and its study tools answer that studies are unavailable. See [docs/connectors.md](../docs/connectors.md)
> for how connectors plug in.

A standalone engineering-study service for Gridwright. It runs every kind of OpenDSS study
(power flow, what-if scenarios, hosting capacity, capacitor placement, protection adequacy, BESS siting,
contingency, losses) on a feeder expressed in the platform's `network.schema.json`, and returns numbers,
violations, recommendations and **map overlays** that the main app draws.

It shares no code with `gridwright`. Its contracts with the platform are:

| Contract | File | Direction |
|---|---|---|
| Feeder network | `docs/nahb-schema/network.schema.json` (vendored copy in `schema/`) | main app → service |
| Equipment library subset | `docs/nahb-schema/equipment.schema.json` (vendored) | main app → service |
| Study request | [`docs/contracts/study-request.schema.json`](docs/contracts/study-request.schema.json) | main app → service |
| Scenario (what-if) | [`docs/contracts/scenario.schema.json`](docs/contracts/scenario.schema.json) | main app → service |
| Study result | [`docs/contracts/study-result.schema.json`](docs/contracts/study-result.schema.json) | service → main app |
| Map overlay | [`docs/contracts/overlay.schema.json`](docs/contracts/overlay.schema.json) | service → main app UI |

The service has **no language model inside it**. The main app's agent (a new `engineer` specialist) turns
a question into a study request, calls this service over HTTP or MCP, narrates the result, and tells the
UI what to show. The prompts for that agent live here in [`prompts/`](prompts/) so the study vocabulary and
the service evolve together. See [ADR 0001](docs/adr/0001-standalone-opendss-service.md).

## Example questions it answers

- "What if I add 1 MW of PV generation at Meadow View?"
- "What happens to the network if load grows by 20 %? Where do violations appear?"
- "Where are the best locations for capacitor banks on this feeder, and how much does each improve voltage and reduce losses?"
- "Are our protective devices adequately rated for fault conditions? Where could a breaker fail to clear a short circuit?"
- "Find the optimal BESS locations and the minimum number of containers for peak-load reduction, with sizes and charge/discharge schedules."

Each one maps to a study type in the [study catalogue](docs/studies/README.md) and to an overlay the map draws.

## Layout

```
gridwright-study/
├── .claude/            instructions, agents, commands for Claude Code working in this project
├── .mcp.json           MCP servers: this service (gridwright-study mcp) + Playwright (UI direction)
├── prompts/            system prompts and examples for the main app's engineer specialist
├── docs/
│   ├── architecture.md          components, sequence diagrams, deployment
│   ├── service-names.md         naming decisions and alternatives
│   ├── scenario-dsl.md          the what-if edit language
│   ├── results-table.md         a row per section, transformer, node, load, device and lateral
│   ├── studies/                 one page per study type: inputs, DSS, outputs, overlay, example prompts
│   ├── mapping/                 network.schema.json → OpenDSS objects
│   ├── integration/             main-app tools, UI actions, Playwright MCP direction
│   ├── contracts/               JSON Schemas (request, scenario, result, overlay)
│   ├── adr/                     decisions
│   ├── flows/                   step-by-step flows (same 11-section format as the main repo)
│   └── roadmap.md               delivery phases
├── schema/             vendored platform schemas (drift-tested once code exists)
├── src/gridwright_study/      core/ (shared machinery), studies/<study_type>/ (one folder per study), api, mcp, cli
├── tests/
├── pyproject.toml
└── .env.example
```

## Running

```
cd gridwright-study
# the venv lives outside OneDrive (see .claude/CLAUDE.md)
UV_PROJECT_ENVIRONMENT=~/.venvs/gridwright-study UV_LINK_MODE=copy uv sync --extra api --extra mcp --extra optimize --extra dev
uv run gridwright-study serve --port 8095          # HTTP API (docs/api.md)
uv run gridwright-study mcp --transport stdio      # MCP server for agents / Claude Code
uv run gridwright-study run request.json           # one study from a request file, prints a digest
uv run gridwright-study export feeder.json --out feeder.dss    # .dss script + compile check + assumptions
uv run pytest -q                            # 39 tests (12 of them on real platform feeders when var/platform exists)
```

Main app side: set `GRIDWRIGHT_STUDY_URL=http://localhost:8095` in `backend/.env` and restart `gridwright serve`. Then
ask in the chat, for example "What if I add 1 MW PV at Meadow View?" or "what happens if load increases by 20 %?"
(this works with the built-in planner too, without an AI model).

Real feeders for tests: `~/.venvs/gridwright/Scripts/python.exe tools/export_platform_feeders.py
../backend/var/workspace.nahb var/platform --limit 12` (runs with the backend's environment; output is real data and
stays in `var/`, which git ignores).

## Status

- **Phase 1 done (2026-12-12):** exporter, OpenDSS engine, scenario composer (9 of 11 ops), `powerflow`,
  `load_growth`, `der_impact`, violation checker, overlays, verified PV recommendations, result store, job queue,
  HTTP API, MCP server, CLI. Main app: `engineer` specialist, 6 study tools, rule-planner intents, study card, map
  overlay with legend, `?uiHook=1` test hook. 39 service tests, 4 backend tests, browser walkthrough.
- Measured on 12 real platform feeders (11 kV distribution feeders and US CIM 4.16/17.28 kV, up to 1,382 nodes): all compile, each
  solves in under 0.1 s, energy balances within 1 %. One CIM feeder does not converge because 3 MVA of load sits on
  25 kVA transformers in its data.
- **Phase 2 done (2026-12-12):** `protection_adequacy`, `capacitor_placement`, `hosting_capacity`, results table
  in the map legend, cards and planner intents; 46 service tests.
- **Phase 3 done (2026-12-12):** `bess_siting`, `losses_energy`, `contingency_n1`, daily profiles, schedule chart in the
  card; 52 service tests.
- **Phase 4 done (2026-12-12):** `voltage_regulation` (controls, CVR), `unbalance` (VUF, lateral moves), `set_control`
  / `set_phase`, compare card, apply recommendations to the stored feeder after approval; code arranged by study
  type (`core/`, `studies/<study_type>/`); 57 service tests.
- **Phase 5 done (2026-12-13):** `harmonics` (THD against IEEE 519, capacitor resonance), `reliability` (SAIFI,
  SAIDI, CAIDI, ENS, fuse/recloser placement), `add_protection` scenario op; every planned study type is now
  implemented; 63 service tests.
- **Question catalogue (2026-12-13):** [docs/what-if-question-catalogue.xlsx](docs/what-if-question-catalogue.xlsx),
  229 questions (one sheet per study type + several-study questions) with the tool call, scenario edits, routing in
  no-AI mode and how each answer is shown. Rebuild with `tools/question_catalogue.py` (backend venv). A what-if
  can now run any study type on the changed network (`studies`).
- **Phases 6-10 done (2026-12-13, built in parallel):** load / EV profiles, cost / benefit, MAIFI and customers,
  spectra per class; protection coordination (TCC) and arc flash; a year of energy and microgrids; several feeders
  of a substation in one request; PV / battery / generator device types (applicable); motor starting with
  dynamics. 125 service tests; catalogue of 287 questions.
- Later: transient stability, ground/directional relays, real relay settings, a pandapower cross-check. See [docs/roadmap.md](docs/roadmap.md).
