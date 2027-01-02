# Gridwright user and operator guide

This guide covers everything beyond the [quick start](../README.md#quick-start): starting and stopping, where data
lives, importing your own networks, AI providers, the database, the rule book, diagram import, and every command.

- [Start and stop on Windows](#start-and-stop-on-windows)
- [Run for development](#run-for-development)
- [Where your data is stored](#where-your-data-is-stored)
- [Import your own data](#import-your-own-data)
- [Generative UI (OpenUI)](#generative-ui-openui)
- [AI agents and model providers](#llm-agents-openrouter)
- [The database: SQLite or PostgreSQL](#the-database-sqlite-or-postgresql)
- [Network creation rule book](#network-creation-rule-book)
- [Hand-drawn SLD import](#hand-drawn-sld-import)
- [Other commands](#other-entry-points)
- [Quality gates](#quality-gates)

## Start and stop on Windows

Double-click `start.bat`, or run `.\start.ps1` in PowerShell. It starts the main app on port 8010 and every
[connector](connectors.md) whose Python environment exists, then opens http://localhost:8010. Only the main app is
required: a connector that is missing, whose port is busy or that fails to start is skipped with a warning, and the
app runs without that feature.

| Option | Effect |
|---|---|
| `-NoStudy`, `-NoVision`, `-NoVoice`, `-No3D` | Do not start that connector |
| `-Build` | Rebuild the Angular app first |
| `-Local` | Never use the database; work on a copy of the workspace file |
| `-NoBrowser` | Do not open the browser |
| `-InstallAtLogon` / `-RemoveAtLogon` | Start automatically when you log in to Windows (a scheduled task), or remove that |
| `-AppPort`, `-StudyPort`, `-VisionPort`, `-VoicePort`, `-ScenePort` | Use other ports (defaults 8010, 8095, 8090, 8096, 8097) |

The script expects one Python environment per project in `%USERPROFILE%\.venvs\` (`gridwright`, `gridwright-study`,
`gridwright-vision`, `gridwright-voice`, `gridwright-3d`) and prints the command to create any that is missing. Stop everything with
`.\stop.ps1` (`-Ports` also stops servers started another way). Logs are in `.run\`.

If the PostgreSQL database in `backend/.env` cannot be reached, the app starts in local mode on a copy of
`backend/var/workspace.nahb` kept in `%USERPROFILE%\.gridplan-local`, so nothing in the database or the original
file changes.

On a CPU-only laptop, set `GRIDWRIGHT_VOICE_MODEL=base` in `gridwright-voice/.env` for about 1.3 s instead of 3 s per
voice command.

For the 3D view on real ground, download the elevation model of your area and set `GRIDWRIGHT_3D_TERRAIN_DIR` in
`gridwright-3d/.env` ([how](../gridwright-3d/README.md#run)). Without it, everything stands on flat ground.

## Run for development

```bash
# backend environment (once)
cd backend
uv sync

# frontend build (once, and after UI changes)
cd ../frontend && npm ci && npx ng build && cd ../backend

# start: API + UI on http://127.0.0.1:8010
uv run gridwright serve
```

For UI development with live reload, run `npx ng serve` in `frontend/` (http://localhost:4200, proxied to the API
on port 8010).

> **Repository inside OneDrive or Dropbox?** Sync tools lock files inside virtual environments. Keep the
> environment outside the synced folder: `export UV_PROJECT_ENVIRONMENT=~/.venvs/gridwright UV_LINK_MODE=copy`
> before `uv sync` (this is what `start.ps1` expects on Windows).

## Where your data is stored

Everything (networks, equipment, edit history, chats, memories, the knowledge graph, the rule book, validation
history and AI usage) is kept in **one database**. Out of the box that is a SQLite file, so there is nothing to
install:

| Setup | Where the data is |
|---|---|
| Default (no `GRIDWRIGHT_DATABASE_URL`) | `backend/var/gridwright.db`, a SQLite file (never committed). Back it up by copying it while the app is stopped. |
| `GRIDWRIGHT_DATABASE_URL=postgresql://...` | Your PostgreSQL server, for a team or a server deployment |

`.nahb` files are not storage: they are how you **import and export** networks (and back up or share them). See
[The database](#the-database-sqlite-or-postgresql).

## Make room for the drawing

Below 1260 pixels wide, use the bottom bar to switch between the drawing, **Network** and
**Chat**. On phones each uses the full width. On tablets a single panel opens over the
drawing. Choose a feeder to return to the drawing, or tap **Map** or **Schematic** to
close a panel. Switching panels keeps your selection and unfinished chat message.

On wider screens, click **Focus** in the status bar to hide the Network and Assistant panels. Click **Exit focus**
to restore the panels that were open before. You can open a side tab temporarily while in focus
mode. The usual panel preferences are kept for the next visit.

When space is tight, the map tools switch to icons and the view controls move to a separate
row. The schematic toolbar also wraps. Hover over an icon to see its action. Use **Hide the
toolbar** to fold the editing tools and **Tools** to bring them back.

## Recover a missing network hierarchy

Open the Network panel and choose **Retry** if the hierarchy cannot load. If a refresh fails,
the panel keeps the previous list and shows the time of its last successful update. Retry before
relying on that list for a new edit. The current feeder stays selected if it still exists.
**No feeders yet** means the server successfully returned a hierarchy without feeders.

If the map overview is incomplete, the panel names the missing lines. **Retry** reloads only
the affected map layers. You can still browse the hierarchy during a map outage.

## Import your own data

Gridwright ships with **no network data**. A new workspace is empty: create feeders in the chat, draw them with the
map tools, or import your own.

**Automatic import on first start.** Put your files in a folder named `training data/` at the repository root
(ignored by git; `GRIDWRIGHT_TRAINING_DATA_DIR` points elsewhere):

| File | What is imported |
|---|---|
| `training data/EQP.mdb` (+ `NET.mdb`) | A CYME equipment library and its networks. Needs the Microsoft Access ODBC driver. |
| `training data/CIM/` | IEC CIM reference feeders, validated against the rule book on import |

On the first start with an empty workspace, these are imported into the workspace (or the database), and the
design profile in `knowledge/design_profile.json` can be learned from them with `uv run gridwright profile`. Without
a profile, the rule book uses engineering defaults.

**By hand:** `uv run gridwright import-cyme`, `uv run gridwright import-cim` and `.nahb` files (from the app's import
button or the API). See [Other commands](#other-entry-points).

**Open data, and any other source:** the package [`gridwright-etl`](../gridwright-etl/README.md) inspects, checks and loads
network data. It reads substations of a Brazilian utility, with their feeders, low-voltage
network, poles, loads and the high-voltage grid around them. The regulator ANEEL publishes one file per utility. See
[the BDGD guide](../gridwright-etl/docs/bdgd.md).

> Utility network data is usually confidential. Keep it out of commits, issues, screenshots and test fixtures.

## Generative UI (OpenUI)

The findings panel names the active feeder and identifies the results as **Validation** or **Study**.
Switching feeders or editing the active network clears its findings and study overlay. Run validation
again after an edit. A late response from a previous selection cannot replace the current findings.

Every study is kept. On the map, **About this result** in the study legend says when it ran, on which network, with which
solver and which assumed values, and **Runs of this feeder** lists the earlier ones. A study that ran before the last edit
opens as an **Earlier result**: **Run again** runs the same study on the network as it is now, and **Back to current
result** returns to the newer one.

Answers show interactive cards under the text (validation findings, load flow, feeder tables and charts,
bill of quantities, a feeder planning form), rendered with [OpenUI](https://github.com/thesysdev/openui).
Buttons send follow-up messages; feeder links and map buttons move the map. `frontend/.npmrc` sets
`legacy-peer-deps` because the OpenUI Angular package declares Angular 22; see
[ADR 0006](adr/0006-openui-generative-ui.md). Set `OPENUI_TELEMETRY_DISABLED=1` before `npm ci` to
skip OpenUI's install telemetry.

## LLM agents (OpenRouter)

Model providers are tried in this order when configured: a self-hosted OpenAI-compatible server, Google Gemini,
OpenRouter, then Hugging Face. Every provider setting is in [`.env.example`](../.env.example).

Without keys the chat uses the built-in deterministic planner, which understands the common planning
commands. With keys the LangGraph supervisor and its specialist agents take over:

```bash
export GRIDWRIGHT_OPENROUTER_API_KEYS=sk-or-key1,sk-or-key2,sk-or-key3   # rotated; rate-limited keys cool down
export GRIDWRIGHT_OPENROUTER_API_KEYS_FILE=secrets/openrouter_keys.txt   # or: one key per line, # comments (relative to backend/)
export GRIDWRIGHT_LLM_MODEL_PLANNER=~anthropic/claude-sonnet-latest        # optional overrides
export GRIDWRIGHT_LLM_MODEL_FAST=openai/gpt-4.1-mini
```

`GET /api/v1/chat/status` shows key health and token usage per model.

### AI usage: `/usage`

Type `/usage` in the chat (or `/metrics`; `/usage today`, `7d`, `30d`, `all`) for a live panel of the AI calls:

- **Overview**: the calls running now, calls, failures, answer times (typical and p95), tokens, a chart over time and
  the latest failures.
- **Calls**: the latest calls. Click one for its prompt, reply, reasoning, tool calls and the providers that failed
  before one answered.
- **Models**: figures per model and per purpose, and the state of each API key with its free requests of today.
- **Tools**: how often each agent tool ran and how long it took.

The figures come from the `llm_call` table, so they survive a restart. Prompts and replies do not: the text of the
latest 150 calls is kept in memory only, and is never written to disk or sent to a tracing service. Like the chats,
it can be read by anyone who can use the app. Without a database the history starts when the app does. The same data
is at `GET /api/v1/chat/usage?period=7d` and `GET /api/v1/chat/usage/calls/{id}`.

### Web search

With LLM keys, the supervisor and the designer, analyst and engineer agents have a `web_search` tool for facts
that are not in the platform: CEA/CERC regulations, state commission orders, IS/IEC standards, manufacturer
datasheets, tariffs and news. The agent gets titles, links and short excerpts (never whole pages), cites the links
in its answer, and a **Web sources** card lists them under the answer. The utility's own rules, equipment and
feeders still come from the platform's tools. It uses [Tavily](https://tavily.com) (free plan: 1,000 searches a
month):

```bash
export GRIDWRIGHT_TAVILY_API_KEYS=tvly-key1,tvly-key2             # rotated; a refused key cools down
export GRIDWRIGHT_TAVILY_API_KEYS_FILE=secrets/tavily_keys.txt    # or one key per line (relative to backend/)
```

Without a key the tool answers that web search is not configured. Other settings are in `.env.example`.

### Scope: domain questions only

The agent answers only questions about electricity distribution, the power sector and this platform; anything else
("what is binary search") gets a one-line refusal and a **Scope** step saying why. Three layers
([`agents/scope.py`](../backend/src/gridwright/agents/scope.py)): a scope rule in the supervisor's prompt; a check before
the agents run, by the fast model with a strict JSON answer, which sees the last messages so follow-ups pass
(questions with domain words such as feeder, kVA or DISCOM skip it, so they cost no extra call; if the check fails
the question passes and the prompt rule still applies); and the fixed refusal. `GRIDWRIGHT_SCOPE_GUARD` =
`classifier` (default), `prompt` (prompt rule only) or `off`; `GRIDWRIGHT_SCOPE_DOMAIN` changes what is in scope.

## The database: SQLite or PostgreSQL

Gridwright keeps everything in one database. Both kinds run the same code, tables and features
([ADR 0015](adr/0015-sqlite-default-database.md)):

| | SQLite (default) | PostgreSQL |
|---|---|---|
| Set up | Nothing: `backend/var/gridwright.db` is created on first start | `GRIDWRIGHT_DATABASE_URL` in `backend/.env` |
| Good for | One person, a laptop, trying Gridwright, development | A team, a server, several app instances |
| Backup | Copy the file while the app is stopped | Your usual PostgreSQL backups |

**SQLite** needs no configuration. On the first start with an empty database, an existing database-less workspace
(`backend/var/workspace.nahb`, `threads.json`, `memories.json` from older versions) is imported automatically; the
files are left in place. To keep the database elsewhere:

```bash
GRIDWRIGHT_DATABASE_URL=sqlite:///D:/gridwright-data/gridwright.db
```

**PostgreSQL** (14 or newer). The user needs rights only inside the schema; no PostGIS or pgvector needed.

```bash
GRIDWRIGHT_DATABASE_URL=postgresql://USER:PASSWORD@HOST:5432/DATABASE
GRIDWRIGHT_DATABASE_SCHEMA=grid_planning          # created if missing (when the user may), default gridplan
```

Then `uv run gridwright serve`. On first start the app creates its tables, synchronises the rule book, imports the
training data (CYME and the CIM reference feeders) if you have provided it, learns the design profile and builds the
knowledge graph (about a minute); later starts take seconds. To move from SQLite to PostgreSQL, export your networks as
`.nahb` files and import them, or run `uv run gridwright db import-files` against a database-less workspace.

**No database at all** (an empty `GRIDWRIGHT_DATABASE_URL`) keeps everything in memory, loaded from and saved to
`backend/var/workspace.nahb` plus JSON files. The test suite and `start.ps1 -Local` use this mode.

| Command                             | Purpose                                                                                  |
| ----------------------------------- | ---------------------------------------------------------------------------------------- |
| `uv run gridwright db upgrade`      | Create or upgrade the tables (SQLite or PostgreSQL)                                      |
| `uv run gridwright db status`       | Row counts per table                                                                     |
| `uv run gridwright db import-files` | Copy an existing `backend/var` workspace (networks, chats, memories) into the database |

Network modelling follows the IEC Common Information Model (IEC 61970-301 / IEC 61968-11): `GET /api/v1/feeders/{code}/cim` shows a feeder in CIM terms. See [ADR 0007](adr/0007-database-system-of-record-and-cim.md).

## Network creation rule book

[`docs/rulebook.md`](rulebook.md) is the rule book: its sources, the analysis of the CIM training data, the
step-by-step construction procedure, and 51 rules with rationale, evidence and citations. Every feeder is validated
against it when it is created, edited or imported, and each run is stored. With a database the rules are read from
it (`rule_definition`). Operators can disable a rule, change its severity or override its parameters with
`PATCH /api/v1/rules/{id}`, and every change is audited. See
[ADR 0009](adr/0009-rulebook-as-data-and-cim-reference-feeders.md).

| Command                                                                     | Purpose                                                                                     |
| --------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------- |
| `uv run gridwright rulebook list`                                           | Rules in the built-in rule book                                                             |
| `uv run gridwright rulebook sync`                                           | Synchronise the rule book into the database (also done on every start)                      |
| `uv run gridwright rulebook export`                                         | Regenerate the catalogue in `docs/rulebook.md` after editing `rules/rulebook.yaml`      |
| `uv run gridwright import-cim "../training data/CIM" [--db] [--out x.nahb]` | Import the 65 CIM reference feeders and validate them (first start does this automatically) |

## Hand-drawn SLD import

Planners can turn a photo, scan or PDF of a hand-drawn single-line diagram into an editable feeder: use the pen
button in the map's tool column, or send the photo in the chat with "convert this SLD into a network". The vision
model reads the symbols and handwritten ratings; the wires are traced from the image, so a crossing without a
junction dot is never joined. Anything uncertain (a near miss, a connection only the model sees, a missing rating)
is shown in the review panel, and nothing is created until the planner approves. The feeder then behaves like any
other: schematic view, editing, validation, load flow, `.nahb` and CIM RDF/XML export (`GET /api/v1/feeders/{code}/cim.xml`).
It needs the OpenRouter keys (one vision call per page). See [`docs/sld-sketch-import.md`](sld-sketch-import.md)
and [ADR 0010](adr/0010-hand-drawn-sld-import.md).

| Command | Purpose |
| --- | --- |
| `uv run gridwright sketch read drawing.jpg [--out ir.json]` | Read one drawing and print what was recognised (nothing is stored) |
| `uv run gridwright sketch eval FOLDER` | Symbol and connection precision / recall against `<name>.golden.json` files |

## Other entry points

| Command                                                        | Purpose                                                                                           |
| -------------------------------------------------------------- | ------------------------------------------------------------------------------------------------- |
| `uv run gridwright import-cyme --eqp .. --net .. --out x.nahb` | Convert CYME databases to a `.nahb` file                                                        |
| `uv run gridwright-etl run PATH [-s CODE] [--db [--replace]]` (in `gridwright-etl/`) | Check and load a utility's network data ([README](../gridwright-etl/README.md)) |
| `uv run gridwright profile --eqp .. --net ..`                  | Re-learn `knowledge/design_profile.json`                                                        |
| `uv run gridwright inspect x.nahb`                             | Show a `.nahb` file's manifest and feeders                                                      |
| `uv run gridwright mcp`                                        | MCP server (stdio) exposing the agent tools to external MCP clients                               |
| `http://127.0.0.1:8010/docs`                                 | OpenAPI documentation                                                                             |
| `npm run genui:prompt` (frontend)                            | Regenerate the OpenUI prompt and spec for the backend after changing `features/genui/schema.ts` |

## Quality gates

```bash
cd backend && uv run ruff check src tests && uv run ruff format --check src tests && uv run mypy src && uv run pytest
cd ../frontend && npm run build && npm run test:all
```

The connectors' checks are listed in [CONTRIBUTING](../CONTRIBUTING.md#quality-gates).

`pytest` includes the real-MDB import (when the ODBC driver exists), agent evaluations
(`tests/evals`), and a browser end-to-end test (`tests/e2e`, needs Chrome and a built frontend).
The database tests (`uv run pytest -m database`) run on a temporary SQLite file by default. Set
`GRIDWRIGHT_TEST_DATABASE_URL` (and optionally `GRIDWRIGHT_TEST_DATABASE_SCHEMA`) to run them on a disposable
PostgreSQL schema instead; they drop the tables in that schema.
