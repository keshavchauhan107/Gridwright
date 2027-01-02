# Gridwright Study Service — instructions for Claude Code

You are working in `gridwright-study/`, a **standalone** Python project beside the Gridwright main app
(`../backend`, `../frontend`). It runs OpenDSS studies and what-if scenarios on feeders and returns numbers,
violations, recommendations and map overlays. Read `README.md` first, then `docs/architecture.md`.

## Non-negotiables

1. **No imports from `gridwright`.** The only contracts with the platform are the JSON Schemas in `schema/`
   (vendored) and `docs/contracts/`. A test must fail if a vendored schema drifts from `../docs/nahb-schema/`.
2. **No language model inside the service.** Every study is deterministic: same request, same result. The main
   app's agent plans and narrates; this service computes. Prompts for that agent live in `prompts/` and are the
   only place natural language is handled.
3. **Every assumption is reported.** When the network lacks data (no impedance, no transformer reactance, no fault
   level, no load profile), take the default from `defaults/assumptions.yaml` and append an entry to
   `result.assumptions` with the element id, the field, the value used and why. Never silently default.
4. **Results carry ids the map can join on.** Overlays reference `section:<id>`, `node:<id>`, `<device uid>` exactly
   as `services/geojson.py` in the main app emits them. If an id cannot be mapped back, the overlay entry is dropped
   and counted in `result.diagnostics.unmapped`.
5. **A study never mutates the platform's network.** Scenarios are applied to the in-memory OpenDSS circuit only.
   Recommendations are returned as scenario edits the user can apply through the main app's own edit commands.
6. **Keep the docs in step.** A change to a study, a contract, a CLI command, a setting or an overlay updates the
   matching page under `docs/` and `prompts/` in the same piece of work, with a dated row in the page's change
   history. New study type → new page in `docs/studies/`, a row in the catalogue table, an example in
   `prompts/examples.md`, a case in the main-app integration doc.
7. **The main repo's rules apply to the hand-off:** anything that changes how the platform calls this service is
   also reflected in `../docs/flows/27-gridwright-study-standalone.md` and `../docs/connectors.md`.

## Environment

- Windows, repo inside OneDrive: keep the virtualenv **outside** the repo:
  `UV_PROJECT_ENVIRONMENT=~/.venvs/gridwright-study UV_LINK_MODE=copy uv sync --extra api --extra mcp`.
- OpenDSS comes from `opendssdirect-py` (DSS C-API). No COM, no OpenDSS installer needed. Never call the COM
  interface; it is Windows-only and single-instance.
- One OpenDSS engine per process. Sweeps (hosting capacity, placement) fan out over `GRIDWRIGHT_STUDY_WORKERS` processes.
  Never share an engine across threads.
- Ports: main app 8010, gridwright-vision 8090, **this service 8095**.
- Run anything with `~/.venvs/gridwright-study/Scripts/python.exe` (or `uv run` with the env vars in
  `.claude/settings.json`). Print with `PYTHONIOENCODING=utf-8`: answers contain arrows and the console is cp1252.
- Loading `dss_python` raises and catches a native exception; pytest's fault handler would print it as
  "Windows fatal exception 0xe0465043". `pyproject.toml` turns the fault handler off; the noise is harmless.
- Real feeders for tests come from `tools/export_platform_feeders.py` (run with the backend venv) into
  `var/platform/`; never commit them.
- Never put the user's name, email or paths into outbound requests. This service makes none by design.

## How to work here

- Bash heredocs in this shell mangle backslashes and backticks: write files with the Write/Edit tools.
- Run tests with `uv run pytest -q`. A study module is done only when it has: a unit test on a synthetic 5-bus
  feeder in `tests/fixtures/`, a contract test that its result validates against `study-result.schema.json`, and an
  overlay test that every overlay id exists in the input network.
- Study ids and overlay names are the public vocabulary. Add new ones to `docs/studies/README.md` and to the
  `study_type` and `overlay` enums in the contracts before using them in code.
- When a question from the user is ambiguous between study types, prefer the one in `prompts/examples.md` that
  matches; do not invent a new study type without adding it to the catalogue.

## Agents available in this project (`.claude/agents/`)

| Agent | Use when |
|---|---|
| `study-engineer` | implementing or debugging a study, the OpenDSS engine, violations |
| `dss-exporter` | the network → `.dss` mapping, line codes, transformers, loads, defaults |
| `scenario-author` | the what-if DSL, scenario validation, turning recommendations into edits |
| `ui-director` | overlays, legends, the UI command vocabulary, driving the app through Playwright MCP |
| `results-reviewer` | checking a result for engineering sanity before it reaches the user |

Slash commands: `/run-study`, `/what-if`, `/export-dss`, `/ui-walkthrough`, `/verify-study`.

## Code map (by study type, 2026-12-13)

```
src/gridwright_study/
  core/                     shared machinery
    feeder.py               topology, phases, voltage levels          export.py      network -> DSS + NameMap
    engine.py               OpenDSS solve and read                    scenario.py    what-if edits -> DSS
    netedit.py              edits that rewrite the network (set_phase) timeseries.py  24 hourly solves
    violations.py           limits -> STUDY-* findings                overlay.py     map overlays + legends
    tables.py               a row per element, and the query over them (docs/results-table.md)
  studies/                  one folder per study type, named as the study id
    runner.py               request -> base solves, what-if comparison, dispatch to the folders below
    sweep.py                one field of a scenario stepped through values (not a study type)
    powerflow/              result figures of a solve (delta, worst points, load per node)
    load_growth/            load factor sweep                         der_impact/    PV volt-var / export limit
    protection_adequacy/    fault duty and reach                      capacitor_placement/  banks
    hosting_capacity/       PV per node                               bess_siting/   batteries, MILP schedule
    losses_energy/          daily energy losses                       contingency_n1/  outages and ties
    voltage_regulation/     controls over a day, CVR                  unbalance/     VUF, lateral moves
    harmonics/              THD per node (IEEE 519), cap resonance    reliability/   SAIFI/SAIDI/ENS, fuse placement
    protection_coordination/ TCC curves, CTI, time dials            arc_flash/     IEEE 1584-2018
    motor_starting/         locked rotor + IndMach012 dynamics       yearly_energy/ year of energy
    microgrid_island/       island energy + island power flow
  core/ also: economics.py (cost/benefit), multifeeder.py (several feeders), tcc.py (curves), yearly.py
  api.py, mcp_server.py, cli.py, jobs.py, results.py, digest.py, catalogue.py, model.py, config.py, errors.py
```

A new study type gets its own folder under `studies/` (an `__init__.py` exporting `run`), a branch in
`runner._phase2`, and the checklist in `docs/studies/README.md`. PuLP 4 API differences: see `bess_siting/bess.py`.
