y 

# CLI and MCP server

> Part of the [flow docs](README.md). Last verified against the code: 2026-10-19.

## 1. What it does

`gridwright` is the backend's command-line tool (Typer). It starts the API server, imports training data, learns the
design profile, manages the database and the rule book, inspects `.nahb` files, tests the hand-drawn SLD reader and
runs the MCP server. The **MCP server** exposes the same agent tools the chat uses (hierarchy search, feeder design,
validation, load flow, knowledge search, ...) to external MCP clients such as Claude Desktop or an IDE, over stdio, SSE
or streamable HTTP. Tools that need user approval in the chat (deleting a feeder) are not exposed.

Related ADRs: [0003](../adr/0003-llm-plans-code-builds.md) (the LLM plans, typed tools build; MCP clients call the same
tools), [0004](../adr/0004-repository-layout.md) (repository layout) and
[0007](../adr/0007-database-system-of-record-and-cim.md) (`db upgrade`, `db status`, `db import-files`).

## 2. Entry points

| Trigger                                           | Where                                                                             | Calls                                                                                            |
| ------------------------------------------------- | --------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------ |
| `uv run gridwright <command>` (from `backend/`) | `[project.scripts] gridwright = "gridwright.cli:app"` in `backend/pyproject.toml` | [`app`](../../backend/src/gridwright/cli.py#L18) (Typer, `no_args_is_help=True`)                |
| Any command                                       | [cli.py:25](../../backend/src/gridwright/cli.py#L25) `_main` callback              | `get_settings()` (env + `backend/.env`) and `configure_logging(log_level, log_json)`       |
| `uv run gridwright mcp [--transport ...]`         | [cli.py:428](../../backend/src/gridwright/cli.py#L428)                               | [`build_mcp_server`](../../backend/src/gridwright/mcp_server.py#L50) → `server.run(transport)` |
| Tests                                             | `tests/unit/test_agents.py::test_mcp_server`                                    | `build_mcp_server(services)` → `list_tools()` / `call_tool()`                             |

### Command reference

Commands run from `backend/`; relative default paths are relative to that folder. `[--db]` flags need
`GRIDWRIGHT_DATABASE_URL`.

| Command                  | Arguments and options                                                                                                                                 | What it calls                                                                                                                                                                     | Output / side effects                                                                                                                                                                                                                                           |
| ------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `serve`                | `--reload/--no-reload` (default off)                                                                                                                | [cli.py:600](../../backend/src/gridwright/cli.py#L600): `uvicorn.run("gridwright.main:create_app", factory=True, host=GRIDWRIGHT_HOST, port=GRIDWRIGHT_PORT, reload=...)`                | Runs the API and the built frontend. See [01](01-startup-and-configuration.md).                                                                                                                                                                                  |
| `import-cyme`          | `--eqp PATH` (required, must exist), `--net PATH`, `--out FILE.nahb`, `--report FILE.json`, `--db`                                          | [cli.py:31](../../backend/src/gridwright/cli.py#L31): `import_cyme` → `ImportReport.to_text` → `write_nahb(prune_equipment=net given)` → `persist_import`                 | Prints both import reports; writes the `.nahb` / JSON report; with `--db` upserts into PostgreSQL in one transaction with an `import_job` row. See [18](18-import-cyme-and-cim.md).                                                                        |
| `import-cim`           | `PATH` (folder with `combined.csv`, or a terminal CSV), `--out FILE.nahb`, `--validate/--no-validate` (default on), `--db`                  | [cli.py:82](../../backend/src/gridwright/cli.py#L82): `import_cim` → `_print_validation` → `write_nahb(prune_equipment=True)` → `_persist_cim`                            | Prints the report and a validation summary per rule; `--db` imports via `import_cim_reference` with recorded validation runs.                                                                                                                               |
| `profile`              | `--eqp PATH` (required), `--net PATH` (required), `--out FILE` (default `../knowledge/design_profile.json`), `--db`                         | [cli.py:207](../../backend/src/gridwright/cli.py#L207): `import_cyme` → `build_design_profile` → file or `_store_profile` (`migrate` + `put_document("design_profile")`) | Writes the design profile JSON, or stores it in `kb_document`. See [17](17-knowledge-graph-rag-and-memory.md#48-design-profile-knowledgeprofilepy).                                                                                                            |
| `rulebook list`        | —                                                                                                                                                    | [cli.py:161](../../backend/src/gridwright/cli.py#L161): `builtin_rulebook()`                                                                                                       | Prints id, severity, category and title of every built-in rule.                                                                                                                                                                                                 |
| `rulebook export`      | `--out FILE` (default `../docs/rulebook.md`)                                                                                                      | [cli.py:172](../../backend/src/gridwright/cli.py#L172): `render_catalogue` + `replace_catalogue`                                                                                 | Regenerates the catalogue section of `docs/rulebook.md` from `rules/rulebook.yaml`.                                                                                                                                                                         |
| `rulebook sync`        | —                                                                                                                                                    | [cli.py:187](../../backend/src/gridwright/cli.py#L187): `migrate` → `RulebookService(PostgresRulebookRepository).sync()`                                                        | Copies the built-in rules into the database (also done on every server start); prints changed rule ids. See [11](11-validation-and-rulebook.md).                                                                                                                 |
| `db upgrade`           | —                                                                                                                                                    | [cli.py:253](../../backend/src/gridwright/cli.py#L253): `migrate(engine, schema)`                                                                                                  | Creates or upgrades the tables in `GRIDWRIGHT_DATABASE_SCHEMA` (Alembic).                                                                                                                                                                                       |
| `db status`            | —                                                                                                                                                    | [cli.py:270](../../backend/src/gridwright/cli.py#L270): `pg_tables` + `count(*)` per table (quoted identifiers)                                                                  | Prints row counts of every table in the schema.                                                                                                                                                                                                                 |
| `db import-files`      | `--var DIR` (default: the folder of `GRIDWRIGHT_WORKSPACE_FILE`)                                                                                    | [cli.py:303](../../backend/src/gridwright/cli.py#L303): [`import_workspace_files`](../../backend/src/gridwright/services/file_migration.py#L26)                                       | Copies `workspace.nahb`, `threads.json` and `memories.json` into the database; files are left in place.                                                                                                                                                   |
| `schemas`              | `--out DIR` (default `../docs/nahb-schema`)                                                                                                       | [cli.py:316](../../backend/src/gridwright/cli.py#L316): `json_schemas()`                                                                                                           | Writes `manifest`, `hierarchy`, `network`, `equipment` JSON Schemas. See [19](19-nahb-files-and-cim-export.md).                                                                                                                                          |
| `inspect`              | `PATH` (must exist)                                                                                                                                 | [cli.py:331](../../backend/src/gridwright/cli.py#L331): `read_manifest` → `read_nahb` → `FeederNetwork.summary()`                                                            | Prints the manifest (without `entries`) and the summary of up to 10 feeders. Needs the `.nahb` key (ADR 0013). Plain, hostile or invalid files raise `FileFormatError`.                                                                                                                              |
| `demo-network`         | `--out FILE.nahb` (default `demo-network.nahb`) | [cli.py](../../backend/src/gridwright/cli.py): `demo_document` ([demo.py](../../backend/src/gridwright/demo.py)) → `write_nahb` | Writes the small made-up network for the example capture of the 3D view ([29](29-3d-view.md)). A command, because `.nahb` files are sealed with the key of each installation. |
| `nahb keygen`          | `--id ID` (default `k<YYYYMMDD>`), `--file` (default `secrets/nahb_keys.txt`) | [cli.py:351](../../backend/src/gridwright/cli.py#L351): `generate_key_entry` | Prepends a new active AES-256 key; older keys stay to open older files. Back the file up (ADR 0013). |
| `nahb seal`            | `PATHS...` | [cli.py:383](../../backend/src/gridwright/cli.py#L383): `unseal`/`read_inner_zip` → `seal` | Seals legacy plain `.nahb` files in place after validating them; re-seals sealed files with the active key (rotation). |
| `nahb unpack`          | `PATH`, `--out FILE` | [cli.py:415](../../backend/src/gridwright/cli.py#L415): `open_inner` | Writes the decrypted inner ZIP for debugging; the app refuses that output. |
| `mcp`                  | `--transport stdio\|sse\|streamable-http` (default `stdio`; any other value falls back to stdio)                                                    | [cli.py:428](../../backend/src/gridwright/cli.py#L428): `build_mcp_server(settings=get_settings())` → `server.run(...)`                                                         | Blocks serving MCP. See section 4.3.                                                                                                                                                                                                                            |
| `sketch read`          | `PATH` (file), `--page N` (≥ 1, default 1), `--out FILE.json`                                                                                  | [cli.py:462](../../backend/src/gridwright/cli.py#L462): `validate_upload` → `prepare_drawing` → `recognise(prepared, VlmDetector, builtin_catalogue())`                      | Prints model, token usage, timings, recognised equipment and open issues; `--out` writes the intermediate representation. Nothing is stored. See [21](21-sld-sketch-import.md).                                                                                |
| `sketch eval`          | `FOLDER` (drawings with `<name>.golden.json`)                                                                                                     | [cli.py:497](../../backend/src/gridwright/cli.py#L497): `load_dataset` → `recognise` per drawing → `score`                                                                   | Prints one JSON score per drawing and a total (symbol and connection precision/recall).                                                                                                                                                                         |
| `sketch fetch-samples` | `--dest DIR` (default `<training data>/SLD`), `--overwrite/--no-overwrite` (default off)                                                        | [cli.py:528](../../backend/src/gridwright/cli.py#L528): `sketch.samples.fetch_commons_slds(folder, user_agent, overwrite)`                                                         | Downloads the curated, freely licensed SLD drawings from Wikimedia Commons; licences go to `SOURCES.json`.                                                                                                                                                    |
| `sketch convert`       | `[FOLDER]` (default `<training data>/SLD`), `--out DIR` (default `<folder>/nahb`), `--limit N`, `--skip-done/--no-skip-done` (default on) | [cli.py:544](../../backend/src/gridwright/cli.py#L544): `_vision_detector` → `import_cyme(EQP.mdb, None).library` → `sketch.batch.convert_drawing` per drawing               | Reads every drawing (`.png .jpg .jpeg .webp .pdf`) with the vision model and writes one unreviewed `.nahb` per drawing plus `report.json`; a failing drawing is reported and the batch continues. Needs LLM keys and the Access driver (for `EQP.mdb`). |

`sketch read`, `sketch eval` and `sketch convert` build the detector with [`_vision_detector`](../../backend/src/gridwright/cli.py#L445),
which needs `GRIDWRIGHT_OPENROUTER_API_KEYS` or `GRIDWRIGHT_HUGGINGFACE_API_KEYS` (else `BadParameter`) and uses
`GRIDWRIGHT_SKETCH_VLM_TILE_PX` and `GRIDWRIGHT_SKETCH_VLM_MAX_TOKENS`.

## 3. Flow at a glance

```mermaid
sequenceDiagram
    autonumber
    participant MC as MCP client (Claude Desktop / IDE)
    participant CLI as gridwright mcp
    participant B as build_mcp_server
    participant S as Services (build_services)
    participant SRV as MCPServer
    participant W as _wrap handler
    participant EX as agents.tools.execute
    participant H as tool handler

    MC->>CLI: spawn process (stdio) or connect (HTTP / SSE)
    CLI->>B: build_mcp_server(settings)
    B->>S: build_services(settings) (store, hierarchy, networks, equipment, rulebook)
    B->>B: GeoService, KnowledgeService(services), ToolContext(thread="MCP session", emit=no-op)
    loop every tool in TOOLS
        B->>SRV: add_tool(_wrap(spec, ctx)) unless needs_approval or write_todos
    end
    CLI->>SRV: run("stdio" | "sse" | "streamable-http")
    MC->>SRV: tools/list
    SRV-->>MC: 25 tools with JSON Schemas from the args models
    MC->>SRV: tools/call hierarchy_search {"query": "hilltop grid"}
    SRV->>W: handler(**kwargs)
    W->>EX: execute(ctx, name, args without None)
    EX->>EX: validate args (Pydantic), approval check
    EX->>H: handler(ctx, args)
    H-->>EX: dict result (errors become {"error": ...})
    EX-->>SRV: dict
    SRV-->>MC: tool result (JSON)
```

## 4. Step-by-step walkthrough

### 4.1 The CLI process

1. `uv run gridwright ...` imports [cli.py](../../backend/src/gridwright/cli.py). Heavy imports (importers, database,
   uvicorn, MCP) happen inside each command, so `--help` stays fast.
2. The [`_main`](../../backend/src/gridwright/cli.py#L25) callback loads settings and configures logging before any
   command.
3. Async work (database, persistence, vision calls) runs inside the command with `asyncio.run(...)`. Commands that touch
   the database create their own engine with `create_engine(settings)` and dispose it in `finally`; they do not start
   the FastAPI app.
4. `typer.Option(..., exists=True)` / `typer.Argument(..., exists=True)` reject missing input paths before the command
   body runs.

### 4.2 Commands that build services

Only two commands build the full `Services` container:

- `import-cim --db` ([`_persist_cim`](../../backend/src/gridwright/cli.py#L137)): `build_services` → `prepare_database`
  → `rulebook.sync()` → `load_database_profile` → `import_cim_reference` → `services.close()`.
- `mcp` (below).

### 4.3 The MCP server: `mcp_server.py`

[`build_mcp_server(services=None, settings=None)`](../../backend/src/gridwright/mcp_server.py#L50):

1. `services = services or build_services(settings or Settings())`. This is the same composition root as the API (see
   [01](01-startup-and-configuration.md)), but **none of the lifespan steps run**: no migration, no `rulebook.sync()`,
   no first-start import, no database design profile (the profile comes from `knowledge/design_profile.json`), no
   `attach_extensions`.
2. Creates a `GeoService` (with the gazetteer) and a `KnowledgeService(services)` with the default `HashingEmbedder`
   and a `FileKnowledgeRepository(None)`. The knowledge index is built lazily on the first knowledge call and kept for
   the process; `remember` stores memories only in memory.
3. Builds **one** `ToolContext` with `Thread(title="MCP session")` and a no-op `emit`. Every call from every client
   shares this context (thread entities such as the active feeder, the accumulated `actions`, the UI builder).
4. Creates `MCPServer(name="gridwright", title="Gridwright", instructions=INSTRUCTIONS)` (from the `mcp`
   package 2.x, `mcp.server.mcpserver`). [`INSTRUCTIONS`](../../backend/src/gridwright/mcp_server.py#L22) tells the client
   which tools to start with.
5. For every tool in `agents.tools.TOOLS` except those with `needs_approval` (`delete_feeder`) and `write_todos`, it
   registers [`_wrap(spec, ctx)`](../../backend/src/gridwright/mcp_server.py#L29):
   - the wrapper is an `async def handler(**kwargs)` whose `__signature__`, `__annotations__`, `__name__` and `__doc__`
     are synthesised from the tool's Pydantic args model (required fields have no default), so the MCP SDK derives the
     tool's input JSON Schema from it;
   - on call it drops `None` values and calls [`execute(ctx, name, args)`](../../backend/src/gridwright/agents/tools.py#L138),
     the same function the chat uses: Pydantic validation, approval check, the handler, `GridPlanError` → `{"error": ...}`, generative UI hook (see [14](14-agent-tools-and-specialists.md)).
6. `cli.mcp` calls `server.run("stdio" | "sse" | "streamable-http")`. Without extra arguments the HTTP transports bind
   `127.0.0.1:8000`; streamable HTTP serves `/mcp`, SSE serves `/sse` and `/messages/` (mcp SDK defaults).

Exposed tools (besides the study tools of [27](27-gridwright-study-standalone.md)):

| Group        | Tools                                                                                                                                                 |
| ------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
| Hierarchy    | `hierarchy_search`, `hierarchy_overview`, `create_hierarchy_element`, `update_hierarchy_element`                                              |
| Feeders      | `list_feeders`, `feeder_summary`, `plan_route`, `create_feeder`, `edit_feeder`, `set_switch`, `undo_last_change`, `set_feeder_status` |
| Analysis     | `validate_feeder`, `auto_fix`, `run_load_flow`, `check_clearances`                                                                              |
| Equipment    | `search_equipment`, `recommend_equipment`                                                                                                         |
| Knowledge    | `search_knowledge`, `similar_feeders`, `remember`, `recall`                                                                                   |
| UI and files | `change_view`, `export_nahb`, `import_sld_sketch`                                                                                               |
| Guidance     | `load_skill`                                                                                                                                        |

Not exposed: `delete_feeder` (needs approval) and `write_todos`. Some exposed tools only make sense in the chat:
`change_view` records a UI action nobody receives, `export_nahb` returns a relative URL on the API server, and
`import_sld_sketch` returns `{"error": "Sketch import is not available"}` because the MCP process has no sketch
service or chat attachments.

### 4.4 Connecting a client

**Claude Desktop (stdio)**: add a server to `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "gridwright": {
      "command": "uv",
      "args": ["--directory", "C:/path/to/gridwright/backend", "run", "gridwright", "mcp"]
    }
  }
}
```

Environment variables for the server (`GRIDWRIGHT_DATABASE_URL`, `GRIDWRIGHT_GEO_OFFLINE`, ...) can be set in an `env`
block; `backend/.env` is read when the working directory is `backend/`.

**HTTP clients**: run `uv run gridwright mcp --transport streamable-http` and point the client at
`http://127.0.0.1:8000/mcp` (or `--transport sse` and `http://127.0.0.1:8000/sse`). There is no authentication on
these endpoints and `GRIDWRIGHT_API_KEYS` does not apply; keep them on localhost.

**From Python** (as the unit test does): `server = build_mcp_server(services)`, then `await server.list_tools()` and
`await server.call_tool("hierarchy_search", {"query": "hilltop grid"})`.

## 5. Data contracts

- MCP input schema: derived by the SDK from the synthesised signature, so it lists the same fields as the tool's args
  model. Example `validate_feeder`: `{"type": "object", "title": "validate_feederArguments", "properties": {"feeder": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": null}}}`; the output schema is a free
  object (`validate_feederDictOutput`). `create_feeder` lists `substation`, `name`, `mode`, `dt_count`,
  `like_feeder`, ... (see [08](08-feeder-design-and-builder.md)).
- MCP tool result = the tool's `dict` (for example `{"results": [...]}` from `search_knowledge`,
  `{"error": "...", "details": [...]}` on invalid arguments or a `GridPlanError`). Results are not truncated; the 6000
  character `compact()` limit applies only to the chat's LLM messages.
- CLI outputs: plain text on stdout (`typer.echo`), JSON for `inspect`, `sketch read` and `sketch eval`, files for
  `--out` / `--report`.

## 6. State, persistence and side effects

| Process                                                                                                         | Store                                                                             | Side effects                                                                                                                                                                                                                                                                                                                      |
| --------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `serve`                                                                                                       | Full app lifespan                                                                 | See [01](01-startup-and-configuration.md)                                                                                                                                                                                                                                                                                          |
| `mcp`                                                                                                         | `build_services`: `MemoryStore(GRIDWRIGHT_WORKSPACE_FILE)` or `PostgresStore` | Mutating tools write to the same workspace file or database as the API server. Two processes on one `workspace.nahb` each keep their own in-memory copy and overwrite each other's autosaves; use a database when both run. Knowledge index and memories live only in the MCP process. Approval-free mutations run immediately. |
| `import-* --db`, `profile --db`, `rulebook sync`, `db *`                                                | Own engine                                                                        | Direct database writes (Alembic migration first where noted)                                                                                                                                                                                                                                                                      |
| `import-* --out`, `profile`, `schemas`, `rulebook export`, `sketch fetch-samples`, `sketch convert` | Files                                                                             | Write or overwrite the target files                                                                                                                                                                                                                                                                                               |

## 7. Errors, edge cases and fallbacks

- Missing input paths → Typer usage error (exit code 2).
- `--db` / `db *` without `GRIDWRIGHT_DATABASE_URL` → `DependencyUnavailableError` from `create_engine` (traceback), or
  `BadParameter` for `import-cim --db`.
- `import-cyme` without the Access ODBC driver → `DependencyUnavailableError` (see [18](18-import-cyme-and-cim.md)).
- `sketch read/eval/convert` without LLM keys → `BadParameter`.
- `mcp` with an unknown transport value → stdio.
- MCP tool errors never raise to the client: `execute` returns `{"error": ...}` for unknown tools, invalid arguments and
  `GridPlanError`s. Other exceptions propagate to the MCP SDK, which reports a tool error.
- The MCP server does not sync the rule book; against a fresh database run `gridwright rulebook sync` or start the API
  once first.

## 8. Configuration

| Setting                                                                           | Default                         | Effect                                                                                                 |
| --------------------------------------------------------------------------------- | ------------------------------- | ------------------------------------------------------------------------------------------------------ |
| `GRIDWRIGHT_HOST`, `GRIDWRIGHT_PORT`                                              | `127.0.0.1`, `8010`         | `serve` bind address (not used by `mcp`)                                                           |
| `GRIDWRIGHT_LOG_LEVEL`, `GRIDWRIGHT_LOG_JSON`                                     | `INFO`, `false`             | Logging for every command                                                                              |
| `GRIDWRIGHT_DATABASE_URL`, `GRIDWRIGHT_DATABASE_SCHEMA`                           | unset, `gridplan`             | Target of `--db` and `db *`; store of `mcp`                                                      |
| `GRIDWRIGHT_WORKSPACE_FILE`                                                       | `backend/var/workspace.nahb`  | `mcp` store without a database; default `--var` of `db import-files`                             |
| `GRIDWRIGHT_KNOWLEDGE_DIR`                                                        | `<repo>/knowledge`            | Profile read by `mcp` (and by `serve` without a database)                                          |
| `GRIDWRIGHT_GEO_OFFLINE`                                                          | `false`                       | Stops `mcp` geo tools from calling public map services                                               |
| `GRIDWRIGHT_OPENROUTER_API_KEYS`, `GRIDWRIGHT_HUGGINGFACE_API_KEYS` (+ `_FILE`) | empty                           | Needed by `sketch read/eval/convert`                                                                 |
| `GRIDWRIGHT_TRAINING_DATA_DIR`                                                    | `<repo>/training data`        | Default folder of `sketch fetch-samples` / `convert` (`SLD/`) and of `EQP.mdb` for `convert` |
| `GRIDWRIGHT_OSM_USER_AGENT`                                                       | `Gridwright/0.1 (...)` | User-Agent prefix for the Wikimedia downloads of `sketch fetch-samples`                              |
| `GRIDWRIGHT_SKETCH_VLM_TILE_PX`, `GRIDWRIGHT_SKETCH_VLM_MAX_TOKENS`               | 1200, 16000                     | Vision reading in `sketch` commands                                                                  |

## 9. Tests

| Test                                                  | Covers                                                                                     |
| ----------------------------------------------------- | ------------------------------------------------------------------------------------------ |
| `tests/unit/test_agents.py::test_mcp_server`        | tool list (create/validate/search present, `delete_feeder` absent) and one `call_tool` |
| `tests/unit/test_nahb_format.py::test_json_schemas` | what `gridwright schemas` writes                                                           |
| `tests/unit/test_rulebook.py`                       | the rule book that `rulebook list/export/sync` use                                       |

There are no direct CLI tests (no `CliRunner`). Smoke-test commands by hand:

```bash
cd backend
uv run pytest tests/unit/test_agents.py -k mcp
uv run gridwright --help
uv run gridwright inspect var/workspace.nahb
```

## 10. How to extend or change this flow

- **Add a CLI command**: add a function with `@app.command()` (or to `rulebook_app`, `db_app`, `sketch_app`) in
  `cli.py`; import heavy modules inside the function; use `asyncio.run` for async work and dispose engines in
  `finally`. Add it to the command table above and to `prompt.md` if users need it.
- **Add an agent tool**: register it with `@tool(...)` in `agents/tools.py` (see [14](14-agent-tools-and-specialists.md));
  it is exposed over MCP automatically unless it has `needs_approval=True`. If it only makes sense in the chat, add it
  to the skip condition in `build_mcp_server`.
- **Make MCP mutations safer**: give MCP clients their own `ToolContext` per session, or exclude `mutating` tools.
- **Run the lifespan for MCP**: call `prepare_database`, `rulebook.sync()` and `load_database_profile` before building
  the server, as `_persist_cim` does.
- Update this doc (command table, tool list), its change history, the change log in [README.md](README.md) and
  `prompt.md` (sections 11 and 15).

## 11. Change history

| Date       | Change                                                                                      | Files                                                  |
| ---------- | ------------------------------------------------------------------------------------------- | ------------------------------------------------------ |
| 2026-10-11 | CLI with `import-cyme`, `inspect`, `schemas`, `profile`, `serve` (Phases 0 and 1) | `cli.py`                                             |
| 2026-10-12 | `db upgrade`, `db status`, `db import-files`; `--db` options (ADR 0007)             | `cli.py`, `services/file_migration.py`             |
| 2026-10-14 | `import-cim`, `rulebook list/export/sync` (ADR 0009)                                    | `cli.py`                                             |
| 2026-10-15 | `sketch read`, `sketch eval` (ADR 0010)                                                 | `cli.py`                                             |
| 2026-10-19 | `sketch fetch-samples`, `sketch convert` (batch conversion of sample SLDs to `.nahb`) | `cli.py`, `sketch/samples.py`, `sketch/batch.py` |
| 2026-10-19 | Flow documented                                                                             | —                                                     |
| 2026-11-15 | `nahb keygen`, `nahb seal`, `nahb unpack` (ADR 0013); `inspect` needs the key | `cli.py` |
| 2026-12-28 | `demo-network` ([29](29-3d-view.md)) | `cli.py`, `demo.py` |
| 2026-12-27 | MCP: `check_clearances`, with Gridwright 3D ([29](29-3d-view.md)) | `agents/tools.py` |
| 2026-12-26 | Data of other utilities is imported with `gridwright-etl` (ADR 0018), a command of its own; see [18](18-import-cyme-and-cim.md) | `gridwright-etl/`, `services/import_service.py` |
