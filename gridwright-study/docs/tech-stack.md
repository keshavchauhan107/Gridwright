# Tech stack

Chosen 2026-12-11. The rule: reuse what Gridwright already runs (Python 3.12, uv, FastAPI,
pydantic, structlog, Typer, PostgreSQL, Angular + MapLibre, MCP), and add only what the studies need.

## 1. Gridwright Study service (`gridwright-study/`)

| Layer | Choice | Why |
|---|---|---|
| Language / runtime | Python 3.12 | Same as the backend; all solver bindings are Python |
| Package manager | uv, venv outside OneDrive (`~/.venvs/gridwright-study`) | Same as backend; OneDrive locks files in a local `.venv` |
| Power-system engine | **OpenDSS** via `opendssdirect-py` (DSS C-API from DSS-Extensions, `dss_python`) | Unbalanced multi-phase distribution, all study modes; cross-platform; one engine per process; no COM, no installer |
| Numerics | NumPy | Voltage/current arrays from the engine, sensitivities |
| Topology | networkx | Radial tree from the head, zones downstream of a device, protection zones, N-1 islands |
| Geometry | Shapely | Place (lon/lat) → nearest energised node, distances |
| Optimisation | HiGHS (`highspy`) through PuLP; greedy fallback without them | BESS MILP (24 steps × containers, binaries for sites); open-source, fast; capacitor placement uses greedy + local search and needs no solver |
| Models and validation | pydantic v2 (typed models), jsonschema (contract tests) | Typed request/result; JSON Schemas are the contract with the main app |
| HTTP API | FastAPI + uvicorn, httpx (client in tests) | Same framework as the backend |
| MCP server | `mcp` Python SDK 2.x (`MCPServer`, as the backend uses; stdio, SSE, streamable HTTP) | Same tools for the main app, Claude Code and other MCP clients |
| Jobs | `concurrent.futures.ProcessPoolExecutor`, `GRIDWRIGHT_STUDY_WORKERS` processes, an in-process queue | OpenDSS is not thread-safe; processes isolate engines; no Redis or Celery needed at this scale |
| Results store | SQLite (Python's `sqlite3`) index + one folder per study; PostgreSQL schema `gridwright_study` with SQLAlchemy 2 + psycopg 3 + Alembic is planned (the `db` extra) | Local use with no setup; shared storage in the platform's database when wanted |
| Artifacts | Files under `var/results/<study_id>/` (`feeder.dss`, `result.json`, overlays, CSV, PNG) | Easy to inspect, attach to reports, replay |
| Config | pydantic-settings, prefix `GRIDWRIGHT_STUDY_`; `defaults/assumptions.yaml` (PyYAML) | Same pattern as `GRIDWRIGHT_`; defaults are data, not code |
| Logging | structlog (JSON optional) | Same as backend |
| CLI | Typer: `serve`, `mcp`, `run`, `export`, `validate`, `bench`, `catalogue` | Same as `gridwright` CLI |
| Tests and quality | pytest, pytest-asyncio, ruff, mypy | Same as backend |

## 2. Main app additions (`backend/`, `frontend/`)

| Area | Choice |
|---|---|
| Client | `services/gridwright_study_client.py` on httpx (async, 3 s connect timeout) |
| Agent | New `engineer` specialist in the existing LangGraph supervisor, using the existing LLM gateway (OpenRouter first, then local, Gemini, Hugging Face) |
| Tools | `run_study`, `what_if`, `study_status`, `get_study`, `compare_studies`, `show_study_overlay` in `agents/tools.py`; also exposed on the existing `gridwright` MCP server |
| Chat cards | Existing OpenUI generative UI (`agents/genui`): Metrics, BarChart, Table, LineChart |
| Live updates | Existing SSE chat stream with new UI actions `show_overlay`, `clear_overlay`, `open_panel` |
| Map | Angular 21 (signals, zoneless) and MapLibre GL. Overlays use `feature-state` on the loaded feeder source, plus three new layers for sections, nodes and markers |
| Test hook | `window.gridplanUi.apply(actions)` behind `?uiHook=1`, and `data-testid` attributes |

## 3. Agent tooling and UI direction

| Tool | Use |
|---|---|
| Claude Code with `gridwright-study/.claude/` | 5 agents, 5 slash commands, permissions, project rules |
| Playwright MCP (`@playwright/mcp` via npx, Node 18+, Chrome) | Director mode: walkthroughs, screenshots, UI checks |
| Playwright for Python (already a backend dev dependency) | Automated end-to-end tests of the overlays in CI |

## 4. Later or optional

- pandapower as a cross-check backend on balanced cases.
- PowerModelsDistribution (Julia) if optimal power flow is ever needed.
- Redis + RQ only if several app servers share one study queue.
- OpenTelemetry once the main app adds it (main phase 8).

## Change history

| Date | Change |
|---|---|
| 2026-12-11 | First version; `networkx` and `alembic` added to `pyproject.toml` |
| 2026-12-12 | Phase 3 uses PuLP 4.3 + HiGHS for the BESS MILP (PuLP 4 API differences handled in bess.py) |
| 2026-12-12 | Phase 2 adds no dependency: capacitor placement and hosting capacity are greedy/bisection searches over real solves (HiGHS stays for BESS in phase 3) |
| 2026-12-12 | Phase 1 uses: OpenDSSDirect.py 0.9.4 (DSS C-API 0.14.5), stdlib `sqlite3`, `ProcessPoolExecutor`, `mcp` 2.3; networkx and Shapely not needed yet (topology and distances are plain Python) |
