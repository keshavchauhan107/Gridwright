# Startup and configuration

> Part of the [flow docs](README.md). Last verified against the code: 2026-10-19.

## 1. What it does

`uv run gridwright serve` starts one Uvicorn process. It serves the REST API under `/api/v1`, the health probes, the
OpenAPI pages and, when it has been built, the Angular app, all on port 8010. Startup reads the `GRIDWRIGHT_*` settings,
picks a persistence adapter, wires the services, migrates the database and fills an empty workspace from the training
data. It then attaches the optional parts (map services, knowledge base, agents, chat, sketch import) and starts a
background warm-up.

The app runs in one of two modes. The mode depends only on whether `GRIDWRIGHT_DATABASE_URL` is set:

| Mode | Adapter | Where data lives | Decided by |
|---|---|---|---|
| **Workspace (no DB)** | `MemoryStore` | `backend/var/workspace.nahb` plus `threads.json`, `memories.json`, `attachments/`, `sketches/` next to it | `GRIDWRIGHT_DATABASE_URL` unset or blank |
| **Database** | `PostgresStore` and the other Postgres repositories | Every table in schema `GRIDWRIGHT_DATABASE_SCHEMA`. Nothing is written to `backend/var`. | `GRIDWRIGHT_DATABASE_URL` set. Alembic upgrades the schema on startup. |

Related ADRs: [0005 store port](../adr/0005-store-port.md) (two adapters behind one protocol) and
[0007 database as system of record](../adr/0007-database-system-of-record-and-cim.md) (one schema, no extensions,
migrate and import on first start). Persistence details are in
[03-persistence-store-and-database.md](03-persistence-store-and-database.md).

## 2. Entry points

| Trigger | Where | Calls |
|---|---|---|
| `.\start.ps1` / `start.bat` (repo root) | [start.ps1](../../start.ps1) | starts Gridwright Study (8095), gridwright-vision (8090, optional) and Gridwright Voice (8096, optional: `python -m gridwright_voice.cli serve` from `~/.venvs/gridwright-voice`, up to 180 s for the speech model to load; a missing environment, busy port or failed start only warns and voice control uses the browser's speech recognition; `-NoVoice`, `-VoicePort`) and Gridwright 3D (8097, optional; `-No3D`, `-ScenePort`), then `gridwright serve` with `GRIDWRIGHT_STUDY_URL` / `GRIDWRIGHT_VISION_URL` / `GRIDWRIGHT_VOICE_URL` / `GRIDWRIGHT_SCENE_URL` set for the services that are up; `stop.ps1` stops them (`-Ports` covers 8010, 8095, 8090, 8096 and 8097) |
| `uv run gridwright serve [--reload]` | [cli.py:600](../../backend/src/gridwright/cli.py#L600) `serve` | `uvicorn.run("gridwright.main:create_app", factory=True, host, port)` |
| Any `gridwright …` command | [cli.py:25](../../backend/src/gridwright/cli.py#L25) `_main` callback | `get_settings()` then `configure_logging()` |
| Uvicorn imports the factory | [main.py:39](../../backend/src/gridwright/main.py#L39) `create_app` | builds the `FastAPI` app, middleware, routers and SPA fallback |
| ASGI lifespan startup | [main.py:45](../../backend/src/gridwright/main.py#L45) `lifespan` | `build_services` → `prepare_database` → `rulebook.sync` → `ensure_seed_data` → `load_database_profile` → `ensure_cim_reference` → `attach_extensions` |
| ASGI lifespan shutdown | [main.py:60](../../backend/src/gridwright/main.py#L60) | cancel warm-up, run `closers` (geo and LLM HTTP clients), `services.close()` (flush workspace or dispose engine) |
| Tests | `create_app(settings, store, seed=False, llm=fake)` | a `MemoryStore` is injected and seeding is skipped |
| `gridwright mcp` | [cli.py:428](../../backend/src/gridwright/cli.py#L428) | builds its own services. See [20-cli-and-mcp-server.md](20-cli-and-mcp-server.md). |

## 3. Flow at a glance

```mermaid
sequenceDiagram
    autonumber
    participant CLI as cli.serve
    participant UV as Uvicorn
    participant APP as main.create_app
    participant LS as lifespan
    participant C as container.build_services
    participant DB as services.database
    participant RB as RulebookService
    participant BS as services.bootstrap
    participant EXT as extensions.attach_extensions
    participant W as warm-up task

    CLI->>CLI: get_settings() (env + .env), configure_logging()
    CLI->>UV: uvicorn.run("gridwright.main:create_app", factory=True)
    UV->>APP: create_app()
    APP->>APP: CORS, GZip, security_middleware, request_context, error handlers
    APP->>APP: include routers (/health, /ready, /api/v1/...), _mount_frontend(static_dir)
    UV->>LS: startup
    LS->>C: build_services(settings, store=None)
    alt GRIDWRIGHT_DATABASE_URL set
        C->>C: create_engine() + PostgresStore + Postgres rule/validation repos
    else
        C->>C: MemoryStore(workspace_file) (reads .nahb if present)
    end
    LS->>DB: prepare_database() (Alembic upgrade head, Postgres + auto-migrate only)
    LS->>RB: sync() (built-in rulebook.yaml → repository)
    LS->>BS: ensure_seed_data() (EQP.mdb/NET.mdb when the library is empty)
    LS->>DB: load_database_profile() (Postgres only: kb_document "design_profile")
    LS->>BS: ensure_cim_reference() (region CIMREF absent → import + validate)
    LS->>EXT: attach_extensions(app, services, llm)
    EXT->>EXT: GeoService, KnowledgeService, thread/attachment/sketch stores, LLMGateway, ChatService, SketchService
    EXT-)W: create_task(warm): store.overview(), knowledge.build()
    LS->>LS: app.state.services = services, log "startup"
    UV-->>UV: serving on host:port (default 127.0.0.1:8010)
```

## 4. Step-by-step walkthrough

### 4.1 CLI and settings

1. **`gridwright` entry point.** `pyproject.toml` maps the `gridwright` script to `gridwright.cli:app`, a Typer app. The
   callback [`_main`](../../backend/src/gridwright/cli.py#L25) runs before every command. It calls `get_settings()` and
   [`configure_logging(level, json)`](../../backend/src/gridwright/core/logging.py#L12).
2. **`get_settings()`** ([config.py:195](../../backend/src/gridwright/config.py#L195)) is `lru_cache`d. Every caller in
   the process gets the same `Settings` instance. `Settings` ([config.py:18](../../backend/src/gridwright/config.py#L18))
   is a `pydantic_settings.BaseSettings` with:
   - `env_prefix="GRIDWRIGHT_"`, so field `database_url` is read from `GRIDWRIGHT_DATABASE_URL`.
   - `env_file=".env"`, which is **relative to the current working directory**. The documented workflow runs commands
     from `backend/`, so `backend/.env` is loaded. Real environment variables take precedence over `.env`. The
     repository root has a `.env.example` template that lists the commonly set names.
   - `extra="ignore"`, so unknown variables are ignored.
   - Field validators:
     - `_blank_url` turns a blank `GRIDWRIGHT_DATABASE_URL` into `None`, which selects workspace mode.
     - `_split_origins` splits `GRIDWRIGHT_CORS_ORIGINS` on commas.
     - `_split_keys` splits the API-key and model lists on commas. These fields are `NoDecode`, so they are not
       parsed as JSON.
     - `_blank_path` treats a blank key-file path as unset.
   - Model validator [`_load_key_files`](../../backend/src/gridwright/config.py#L303) →
     [`_merge_key_file`](../../backend/src/gridwright/config.py#L304). It appends the keys from
     `GRIDWRIGHT_OPENROUTER_API_KEYS_FILE` / `GRIDWRIGHT_HUGGINGFACE_API_KEYS_FILE` / `GRIDWRIGHT_GEMINI_API_KEYS_FILE` and
     the `.nahb` encryption keys `GRIDWRIGHT_NAHB_KEYS_FILE` (ADR 0013, entries `<id>:<base64url>`, first = active) to
     the env lists and skips duplicates. These files hold one key per line, `#` starts a comment, and a relative path is resolved from
     `backend/`. A missing file raises `ValueError`, so the process fails at settings load.
   - Derived properties: `database_enabled` (URL set), `llm_enabled` (any OpenRouter or Hugging Face key) and
     `llm_providers` (the configured providers in `GRIDWRIGHT_LLM_PROVIDER_ORDER`, default `openrouter, local, gemini, huggingface`).
3. **`serve`** ([cli.py:600](../../backend/src/gridwright/cli.py#L600)) calls
   `uvicorn.run("gridwright.main:create_app", factory=True, host=settings.host, port=settings.port, reload=reload)`. The
   app is built by the factory inside Uvicorn. With `--reload`, Uvicorn re-imports the factory on every code change.

### 4.2 Logging

[`configure_logging`](../../backend/src/gridwright/core/logging.py#L12) sets up structlog on top of stdlib logging:

- Shared processors: `merge_contextvars` (this is how the per-request `request_id` reaches every log line; see
  [02](02-http-request-pipeline.md)), log level, logger name, and an ISO UTC timestamp.
- Renderer: `JSONRenderer` when `GRIDWRIGHT_LOG_JSON=true`, otherwise an uncoloured `ConsoleRenderer`.
- Stdout is reconfigured to UTF-8 with `errors="replace"`, because Windows consoles default to a legacy code page.
- One handler replaces all root handlers. The root level is `GRIDWRIGHT_LOG_LEVEL`.

Modules get loggers with [`get_logger(name)`](../../backend/src/gridwright/core/logging.py#L47). `create_app` calls
`configure_logging` again, so tests and the MCP server get the same format.

### 4.3 App factory: `create_app`

[`create_app(settings=None, store=None, *, seed=True, llm=None)`](../../backend/src/gridwright/main.py#L39) runs
synchronously when Uvicorn imports it. It does no I/O apart from checking for the frontend `index.html`.

1. It resolves the settings, configures logging and defines the `lifespan` closure (4.4).
2. It creates the `FastAPI` app (title "Gridwright API", `version=__version__`) and stores
   `app.state.settings`.
3. It adds middleware in this order ([main.py:77-87](../../backend/src/gridwright/main.py#L77)):
   - `CORSMiddleware` with `GRIDWRIGHT_CORS_ORIGINS`, methods GET/POST/PUT/PATCH/DELETE, and exposed headers
     `X-Request-ID` and `Content-Disposition`.
   - `GZipMiddleware(minimum_size=2048, compresslevel=5)`.
   - `security_middleware(settings)`.
   - `request_context`.

   The last middleware added is the outermost, so the effective order is described in
   [02-http-request-pipeline.md](02-http-request-pipeline.md).
4. [`install_error_handlers(app)`](../../backend/src/gridwright/api/errors.py#L38) installs the RFC 9457 problem-details
   mapping.
5. Routers:
   - `system.health_router` has no prefix. It serves `/health` and `/ready`.
   - `system`, `hierarchy`, `feeders`, `equipment`, `files`, `rules`, `sld`, `studies` and `voice` are mounted under
     `API_PREFIX = "/api/v1"` (the `voice` router also holds the app's only WebSocket route, `WS /voice/stream`, which
     the HTTP middleware never sees: it checks `GRIDWRIGHT_API_KEYS` itself, [28](28-voice-control.md)).
   - [`extensions_router.routers()`](../../backend/src/gridwright/api/v1/extensions_router.py#L10) supplies `chat`,
     `geo`, `knowledge` and `sketches`.

   All routes are registered at import time. The extension routes answer **503** until the lifespan attaches their
   services (see `_chat()` / `_geo()` / `_sketches()` raising `DependencyUnavailableError`).
6. [`_mount_frontend(app, settings.static_dir)`](../../backend/src/gridwright/main.py#L100) serves the built Angular app.
   - If `static_dir/index.html` does not exist, nothing is mounted and the API runs alone.
   - Otherwise a catch-all `GET /{path:path}` is registered **last**, so it never shadows API routes. A request path
     that resolves to an existing file inside `static_dir` is served as that file. The `root in candidate.parents`
     check blocks path traversal.
   - Any other path falls back to `index.html`, the SPA deep-link fallback.
   - If `index.html` disappears while the app is running (`ng build` empties the folder while it rebuilds), the route
     returns `503` with `Retry-After: 5`.

   `static_dir` defaults to `frontend/dist/gridwright/browser`.

### 4.4 Lifespan startup (the order matters)

[`lifespan`](../../backend/src/gridwright/main.py#L45) runs once when Uvicorn starts the app:

1. **[`build_services(settings, store)`](../../backend/src/gridwright/services/container.py#L89)**, the composition root:
   - Loads the file profile `knowledge_dir/design_profile.json` with
     [`load_profile`](../../backend/src/gridwright/services/container.py#L23). It returns `{}` when the file is missing
     or unreadable.
   - Store selection, unless a store was injected:
     - Database mode: `create_engine(settings)` ([db/session.py:30](../../backend/src/gridwright/db/session.py#L30)),
       then `PostgresStore(engine, session_factory(engine))`. Creating the engine does not connect yet.
     - Workspace mode: `MemoryStore(settings.workspace_file)`. Its constructor reads the `.nahb` file synchronously
       with `read_nahb` when the file exists ([store/memory.py:34](../../backend/src/gridwright/store/memory.py#L34)).
   - [`_rulebook_service(store)`](../../backend/src/gridwright/services/container.py#L120): with a `PostgresStore` it uses
     `PostgresRulebookRepository` + `PostgresValidationRunRepository` on `store.sessions`. Otherwise it uses a
     `RulebookService()` backed by in-memory repositories, so validation history is lost on restart in workspace mode.
   - Builds `HierarchyService(store)`, `NetworkService(store, hierarchy, params_from_profile(profile), typical,
     rulebook)` and `EquipmentService(store, typical)`.
     [`params_from_profile`](../../backend/src/gridwright/services/container.py#L33) turns the profile envelope maxima
     (`transformers.max`, `installed_kva.max`, `length_3p_m.max`) into `RuleParams` overrides. `typical` is the
     profile's non-empty `typical` map (default equipment per type).
   - Returns the [`Services`](../../backend/src/gridwright/services/container.py#L53) dataclass with fields `settings`,
     `store`, `profile`, `hierarchy`, `networks`, `equipment`, `rulebook`, and `extras`. `extras` is a dict filled
     later.
2. **[`prepare_database(services)`](../../backend/src/gridwright/services/database.py#L25)** runs only in database mode
   and only with `GRIDWRIGHT_DATABASE_AUTO_MIGRATE=true`. It calls `migrate(engine, schema)`, which opens a transaction
   and runs Alembic `upgrade head` in the configured schema. The schema is created first if it is missing (see
   [03 §4.6](03-persistence-store-and-database.md)). This is the first real database connection, so a wrong URL fails
   startup here.
3. **`services.rulebook.sync()`** loads the built-in `rules/rulebook.yaml` into the repository. In database mode,
   `PostgresRulebookRepository.sync` returns early when the stored `content_hash` matches. Otherwise it upserts the
   rules, keeps operator overrides, retires removed rules and writes `rule_change` rows. See
   [11-validation-and-rulebook.md](11-validation-and-rulebook.md).
4. **[`ensure_seed_data(services)`](../../backend/src/gridwright/services/bootstrap.py#L17)** runs only when `seed=True`.
   - It returns `False` if the store already has equipment (`len(await store.library()) > 0`) or
     `GRIDWRIGHT_AUTO_IMPORT_CYME=false`.
   - It needs `training_data_dir/EQP.mdb`. `NET.mdb` is optional. If EQP.mdb is missing it logs a warning and returns.
   - It runs `import_cyme(eqp, net)` in a worker thread (`asyncio.to_thread`), because the Access/ODBC reads block.
     Any exception, such as a missing ODBC driver, is logged and swallowed.
   - It then writes through the **store port**: `save_equipment(library)`, `save_entity` for every hierarchy entity
     (parents first, see `hierarchy_entities`), and `save_network` per feeder. In database mode each call is its own
     transaction. See [18-import-cyme-and-cim.md](18-import-cyme-and-cim.md).
5. **[`load_database_profile(services)`](../../backend/src/gridwright/services/database.py#L48)** runs in database mode
   only.
   - It reads the `kb_document` row `design_profile` through `PostgresKnowledgeRepository`.
   - On first start that row is absent. The profile is then learned from the networks just imported
     ([`learn_profile`](../../backend/src/gridwright/services/database.py#L35), via `build_design_profile`). If there
     are no networks it falls back to the file profile. The result is stored as `design_profile`.
   - It calls [`services.apply_profile(profile)`](../../backend/src/gridwright/services/container.py#L69), which
     **rebuilds** `NetworkService` and `EquipmentService` with the new rule limits and typical equipment.

   This step runs after the CYME seed and before the CIM import, so the learned profile reflects the CYME training
   networks only.
6. **[`ensure_cim_reference(services)`](../../backend/src/gridwright/services/bootstrap.py#L47)** runs only when
   `seed=True`.
   - It needs `GRIDWRIGHT_AUTO_IMPORT_CIM=true` and the folder `training_data_dir/CIM`.
   - It is skipped when a region with code `CIMREF` already exists.
   - Otherwise [`import_cim_reference`](../../backend/src/gridwright/services/bootstrap.py#L67) runs `import_cim` in a
     thread, saves equipment, hierarchy and networks through the store, and validates every feeder with
     `services.networks.validate(..., trigger="import", actor="cim-import")`. In database mode this records a
     `validation_run` per feeder.
   - Failures are logged, and the app still starts.
7. **[`attach_extensions(app, services, llm)`](../../backend/src/gridwright/services/extensions.py#L42)** (via
   `_attach_optional`) builds the optional services:
   - `GeoService(settings, gazetteer=make_gazetteer(services))`, for OSM geocoding, routing and roads with an
     in-app gazetteer of substations and feeders.
   - The per-mode stores:

     | | Database mode | Workspace mode |
     |---|---|---|
     | Knowledge | `KnowledgeService(..., repository=PostgresKnowledgeRepository)` | `KnowledgeService(..., memory_path=<workspace dir>/memories.json)` |
     | Threads | `PostgresThreadStore` | `FileThreadStore(<workspace dir>/threads.json)` |
     | Attachments | `PostgresAttachmentStore` | `FileAttachmentStore(<workspace dir>/attachments)` |
     | Sketches | `PostgresSketchStore` | `FileSketchStore(<workspace dir>/sketches)` |

   - Embedder ([`_embedder`](../../backend/src/gridwright/services/extensions.py#L31)): an `OpenAICompatibleEmbedder`
     only when `GRIDWRIGHT_EMBEDDING_MODEL` **and** an OpenRouter key are set. Otherwise the local `HashingEmbedder`.
   - LLM: when no `llm` was injected and `settings.llm_enabled`, an `LLMGateway(settings, usage_sink=…)`. The usage
     sink is a `PostgresLlmCallLog` in database mode, which writes `llm_call` rows. Without keys, `llm` stays `None`
     and the chat uses the rule-based planner. See [15-llm-gateway.md](15-llm-gateway.md).
   - `ChatService(services, geo, knowledge, threads, llm, attachments)` and `SketchService(services, sketch_store)`.
   - Everything goes into `services.extras`: `geo`, `knowledge`, `chat`, `threads`, `llm`, `sketches`, and
     `closers = [geo.close, llm.close?]`.
   - **Warm-up**: `extras["warmup"]` is a background task. It runs `store.overview()`, which primes the map-overview
     cache (see [05](05-map-overview-and-feeder-loading.md)), and then `knowledge.build()`, which builds the Graph RAG
     corpus and reuses embeddings whose content hash is unchanged (see
     [17](17-knowledge-graph-rag-and-memory.md)). Errors are only logged. **The server accepts requests before the
     warm-up finishes.**
8. `app.state.services = services`. From this point on,
   [`get_services`](../../backend/src/gridwright/api/deps.py#L14) stops raising "Application is still starting".
   A `startup` log line records `version`, `database` and `llm`.

### 4.5 Shutdown

The `finally` block of the lifespan ([main.py:60](../../backend/src/gridwright/main.py#L60)) runs these steps in order:

1. Cancel the warm-up task if it is still running, and await it so it unwinds before the engine closes.
2. Await every closer (the geo and LLM `httpx` clients).
3. Call `services.close()` → `store.close()`.
   - `MemoryStore.close` cancels a pending delayed flush and writes the workspace synchronously, so the last edits are
     not lost.
   - `PostgresStore.close` disposes the engine pool.

### 4.6 The two run modes side by side

| Step | Workspace mode | Database mode |
|---|---|---|
| Store | `MemoryStore(backend/var/workspace.nahb)` | `PostgresStore(engine)` |
| Migration | none | Alembic `upgrade head` in `GRIDWRIGHT_DATABASE_SCHEMA` when auto-migrate is on |
| Rule book / validation runs | in memory, rebuilt each start | `rulebook`, `rule_definition`, `rule_change`, `validation_run`, `validation_finding` |
| First-start seed | CYME → workspace file (written after a coalesced 0.5 s delay) | CYME → tables (about 1 minute on the training data, ADR 0007) |
| Design profile | `knowledge/design_profile.json` | `kb_document['design_profile']`, learned on first start |
| Chats, memories, photos, sketches | JSON files and folders next to the workspace | `chat_*`, `memory_item`, `chat_attachment`, `sketch_*` tables |
| Knowledge graph | in memory (rebuilt by warm-up) | `kb_chunk`, `kb_node`, `kb_edge` (embeddings reused) |
| `/ready` `database` field | `"workspace"` | `"ok"` or `"unreachable"` (status `degraded`) |

To move a workspace into a database, run `gridwright db import-files`. See [03 §4.7](03-persistence-store-and-database.md).

## 5. Data contracts

**`Settings`** is the only configuration object. Read it in routes through `SettingsDep` or `services.settings`.
Never call `os.environ` directly.

**`Services`** ([container.py:53](../../backend/src/gridwright/services/container.py#L53)):

```text
Services(settings, store: Store, profile: dict, hierarchy: HierarchyService, networks: NetworkService,
         equipment: EquipmentService, rulebook: RulebookService,
         extras: {geo, knowledge, chat, threads, llm, sketches, closers, warmup})
```

**Design profile** is a dict produced by `build_design_profile`. Startup uses:

```json
{"profile_version": 1, "source": "NET.mdb", "feeders": 63,
 "envelope": {"transformers": {"max": 510}, "installed_kva": {"max": 12750.0}, "length_3p_m": {"max": 18180.6}},
 "typical": {"trunk_cable_3p": "11KV_3P_300_AL_XLPE", "dt_3p": "3P_11/0.415KV_100KVA", "rmu_switch": "11KV_3P_400A"},
 "equipment_usage": {}, "section_patterns": {}, "per_feeder": {}}
```

**`GET /ready`** after startup (workspace mode, no keys): `{"status":"ok","database":"workspace","llm":"rule-based","feeders":2}`.
Before the lifespan has finished it returns `{"status":"starting", ...}`.

## 6. State, persistence and side effects

- `get_settings()` is process-wide cached. Tests build `Settings(...)` directly and pass them to `create_app`.
- `services` lives on `app.state.services`. `services.extras` holds the long-lived clients and caches: the
  `GeoService` cache, the gazetteer cache, LLM key cooldowns and the knowledge index.
- On first start the files or tables are filled by the seed and CIM import (§4.4).
- `apply_profile` replaces the `NetworkService`/`EquipmentService` objects. Anything that captured the old instances
  before step 5 would hold stale limits. Only the lifespan touches them before step 5.
- The warm-up task fills `PostgresStore._overview` (an ETag-keyed cache) and the knowledge index.

## 7. Errors, edge cases and fallbacks

| Situation | Behaviour |
|---|---|
| Key file path set but missing | `ValueError` from `Settings` and the process exits before serving |
| Database unreachable at startup | `migrate()` raises (or the first query does when auto-migrate is off), and startup fails |
| Database unreachable later | `/ready` → `status: degraded, database: unreachable`. Requests fail with 500 problem responses. |
| `EQP.mdb` missing, or ODBC driver missing | warning or exception logged. The app starts with an empty library. You can import a `.nahb` instead. |
| CIM export unreadable | logged, and the app starts without the `CIMREF` feeders |
| No LLM keys | `extras["llm"] = None`, so chat uses the rule-based planner and `/api/v1/chat/status` reports `"rule-based"` |
| Request before the lifespan finished | `/api/v1/*` routes using `ServicesDep` → **503** `dependency_unavailable` "Application is still starting". `/ready` → `starting`. |
| Frontend not built | only the API is served. `GET /` returns 404. |
| Frontend rebuilding | `503` HTML with `Retry-After: 5` |
| Warm-up failure | logged only. The first overview or knowledge request builds lazily. |
| `start.ps1` run twice in one shell (local, then database) | fixed 2026-12-17: the local run's `GRIDWRIGHT_WORKSPACE_FILE` / `GRIDWRIGHT_DATABASE_URL` are removed after launch, so they cannot leak as empty values (empty workspace path = `Path('.')`, blank URL = no database) |

## 8. Configuration

All settings are fields of [`Settings`](../../backend/src/gridwright/config.py#L18). The environment variable is
`GRIDWRIGHT_` + the upper-cased field name. Values for the deployment live in `backend/.env`. Do not commit them. The
defaults below come from the code.

**Application**

| Setting | Default | Effect |
|---|---|---|
| `GRIDWRIGHT_ENVIRONMENT` | `development` | `development` / `test` / `production` (informational) |
| `GRIDWRIGHT_LOG_LEVEL` | `INFO` | root log level |
| `GRIDWRIGHT_LOG_JSON` | `false` | JSON log lines instead of console format |
| `GRIDWRIGHT_HOST` / `GRIDWRIGHT_PORT` | `127.0.0.1` / `8010` | Uvicorn bind address (`serve`) |
| `GRIDWRIGHT_CORS_ORIGINS` | `http://localhost:4200` | comma-separated allowed origins |

**Database** (see [03](03-persistence-store-and-database.md))

| Setting | Default | Effect |
|---|---|---|
| `GRIDWRIGHT_DATABASE_URL` | unset | selects database mode. `postgres://`/`postgresql://` URLs are rewritten to `postgresql+asyncpg://`. |
| `GRIDWRIGHT_DATABASE_SCHEMA` | `gridplan` | target schema. Must match `^[A-Za-z_][A-Za-z0-9_]{0,62}$`. |
| `GRIDWRIGHT_DATABASE_AUTO_MIGRATE` | `true` | run Alembic `upgrade head` on startup |
| `GRIDWRIGHT_DB_POOL_SIZE` | `10` | SQLAlchemy pool size |
| `GRIDWRIGHT_DB_POOL_PRE_PING` | `false` | liveness ping on checkout. Off because each ping is a remote round trip. |
| `GRIDWRIGHT_DB_POOL_RECYCLE_S` | `300` | replace connections older than this |
| `GRIDWRIGHT_DB_ECHO` | `false` | log SQL |

**Storage without PostgreSQL / first start**

| Setting | Default | Effect |
|---|---|---|
| `GRIDWRIGHT_WORKSPACE_FILE` | `backend/var/workspace.nahb` | MemoryStore file. Its folder also holds threads, memories, attachments and sketches. |
| `GRIDWRIGHT_AUTO_IMPORT_CYME` | `true` | seed from `EQP.mdb`/`NET.mdb` when the library is empty (both modes) |
| `GRIDWRIGHT_AUTO_IMPORT_CIM` | `true` | import `training data/CIM` once (both modes) |
| `GRIDWRIGHT_TRAINING_DATA_DIR` | `<repo>/training data` | source of the seed files |
| `GRIDWRIGHT_KNOWLEDGE_DIR` | `<repo>/knowledge` | `design_profile.json` and other knowledge files |
| `GRIDWRIGHT_CYME_SOURCE_CRS` | India LCC PROJ string | CRS of CYME coordinates |

**LLM** (see [15](15-llm-gateway.md)): `GRIDWRIGHT_OPENROUTER_BASE_URL`, `GRIDWRIGHT_OPENROUTER_API_KEYS`,
`GRIDWRIGHT_OPENROUTER_API_KEYS_FILE`, `GRIDWRIGHT_LLM_MODEL_PLANNER` (`~anthropic/claude-sonnet-latest`),
`GRIDWRIGHT_LLM_MODEL_FAST` (`openai/gpt-4.1-mini`), `GRIDWRIGHT_LLM_MODEL_VISION`, `GRIDWRIGHT_LLM_FALLBACK_MODELS`,
`GRIDWRIGHT_HUGGINGFACE_BASE_URL`, `GRIDWRIGHT_HUGGINGFACE_API_KEYS`, `GRIDWRIGHT_HUGGINGFACE_API_KEYS_FILE`,
`GRIDWRIGHT_HUGGINGFACE_MODEL_PLANNER`, `GRIDWRIGHT_HUGGINGFACE_MODEL_FAST`, `GRIDWRIGHT_HUGGINGFACE_MODEL_VISION`,
`GRIDWRIGHT_HUGGINGFACE_FALLBACK_MODELS`, `GRIDWRIGHT_LLM_TIMEOUT_SECONDS` (90), `GRIDWRIGHT_LLM_MAX_RETRIES` (3),
`GRIDWRIGHT_LLM_KEY_COOLDOWN_SECONDS` (60), `GRIDWRIGHT_LLM_MAX_AGENT_STEPS` (12), `GRIDWRIGHT_LLM_TEMPERATURE` (0.1),
`GRIDWRIGHT_LLM_MAX_TOKENS` (4096), `GRIDWRIGHT_EMBEDDING_MODEL`, `GRIDWRIGHT_EMBEDDING_BASE_URL`.

**Maps** (see [09](09-geo-routing-and-geocoding.md)): `GRIDWRIGHT_NOMINATIM_URL`, `GRIDWRIGHT_OSRM_URL`,
`GRIDWRIGHT_OVERPASS_URL`, `GRIDWRIGHT_PHOTON_URL`, `GRIDWRIGHT_GEOCODE_COUNTRIES` (empty: search everywhere), `GRIDWRIGHT_OSM_USER_AGENT`, `GRIDWRIGHT_GEO_OFFLINE` (`false`; `true`
never calls public map services), `GRIDWRIGHT_HTTP_TIMEOUT_SECONDS` (20).

**Security** (see [02](02-http-request-pipeline.md)): `GRIDWRIGHT_API_KEYS` (empty, which disables auth) and
`GRIDWRIGHT_RATE_LIMIT_PER_MINUTE` (1200; `0` disables the limit).

**Frontend / files / sketches**: `GRIDWRIGHT_STATIC_DIR` (built Angular `browser` folder), `GRIDWRIGHT_MAX_UPLOAD_MB`
(512, `.nahb` uploads), `GRIDWRIGHT_SKETCH_MAX_FILE_MB` (15), `GRIDWRIGHT_SKETCH_VLM_TILE_PX` (1200),
`GRIDWRIGHT_SKETCH_VLM_MAX_TOKENS` (16000), `GRIDWRIGHT_SKETCH_VERIFY_PASS` (`false`). See [21](21-sld-sketch-import.md).

**3D view** (see [29](29-3d-view.md)): `GRIDWRIGHT_SCENE_URL` (unset = no 3D view), `GRIDWRIGHT_SCENE_API_KEY` (secret, sent as
`X-API-Key` to Gridwright 3D), `GRIDWRIGHT_SCENE_TIMEOUT_SECONDS` (60).

**Voice control** (see [28](28-voice-control.md)): `GRIDWRIGHT_VOICE_URL` (unset = the browser's speech API only;
e.g. `http://localhost:8096`; `start.ps1` sets `http://127.0.0.1:8096` when it started Gridwright Voice),
`GRIDWRIGHT_VOICE_API_KEY` (secret, sent as `X-API-Key` to Gridwright Voice on `/health` and the stream),
`GRIDWRIGHT_VOICE_TIMEOUT_SECONDS` (5, opening the speech stream), `GRIDWRIGHT_VOICE_LANGUAGE` (`en`; `hi`, `auto`),
and the confidence gate `GRIDWRIGHT_VOICE_NO_SPEECH_MAX` (0.6) and `GRIDWRIGHT_VOICE_LOGPROB_MIN` (-1.0): a transcript
whose `no_speech_prob` is above the first or whose `avg_logprob` is below the second may navigate or be typed but
not confirm, cancel or start a chat turn. Blank values count as unset (`_blank_url`). Nothing is contacted at
startup: `/api/v1/voice/status` checks the service when the browser asks (one shared `httpx.AsyncClient`, 1.5 s,
cached 10 s), and the feeder-name index for voice commands is built on first use. The voice agent has settings of its own,
`GRIDWRIGHT_VOICE_AGENT*`, `GRIDWRIGHT_LLM_MODEL_VOICE`, `_VOICE_TEXT` and `GRIDWRIGHT_LLM_MODELS_VOICE_LOOK`:
[voice-agent.md §10](../voice-agent.md).

## 9. Tests

| Test | Covers |
|---|---|
| `tests/conftest.py::test_settings` | the settings used by unit tests: workspace in `tmp_path`, no seed, offline geo, no keys, no rate limit |
| `tests/unit/test_api.py::test_health_ready_meta` | app factory + lifespan with an injected `MemoryStore`, `/ready` in workspace mode |
| `tests/unit/test_services.py::test_workspace_persists`, `test_params_from_profile` | workspace round trip and profile → `RuleParams` |
| `tests/unit/test_llm_geo.py` (key-file tests near the end) | `_merge_key_file`, comma splitting, missing key file raising |
| `tests/integration/test_postgres.py::test_app_keeps_everything_in_the_database` | full startup in database mode. A restart reads the same data, and nothing is written to `backend/var`. |

```bash
cd backend
uv run pytest tests/unit/test_api.py tests/unit/test_services.py
# database tests: SQLite by default; PostgreSQL with a disposable schema:
uv run pytest -m database
GRIDWRIGHT_TEST_DATABASE_URL=... GRIDWRIGHT_TEST_DATABASE_SCHEMA=gridwright_test uv run pytest -m database
```

## 10. How to extend or change this flow

- **Add a setting:**
  1. Add a typed field to `Settings` in the right section. Use `SecretStr` for secrets and `NoDecode` + a split
     validator for lists.
  2. Read it via `services.settings`.
  3. Add it to `.env.example` if users should set it.
  4. Add it to §8 of this doc and to the flow doc of the feature it changes.
- **Add a startup step:** put it in `lifespan` at the right point.
  - Steps that need the final profile go after `load_database_profile`.
  - Steps that need the database schema go after `prepare_database`.
  - Long work belongs in the warm-up task, not in the blocking startup.
  - Make the step idempotent, because it runs on every start.
- **Add a long-lived service:**
  1. Create it in `attach_extensions`, in both the database and workspace branches if it persists anything.
  2. Store it in `services.extras`.
  3. Register its `close` in `closers`.
  4. Fetch it in routes with a helper that raises `DependencyUnavailableError` when it is absent.
- **Add a router:** see [02 §10](02-http-request-pipeline.md).
- Update this doc's diagram and steps, its Change history, the README change log.

## 11. Change history

| Date | Change | Files |
|---|---|---|
| 2026-12-27 | Settings `GRIDWRIGHT_SCENE_URL`, `GRIDWRIGHT_SCENE_API_KEY`, `GRIDWRIGHT_SCENE_TIMEOUT_SECONDS`; `/meta` says whether there is a 3D view (`scenes`); `start.ps1` starts Gridwright 3D | `config.py`, `api/v1/system.py`, `start.ps1`, `stop.ps1` |
| 2026-12-20 | Voice review fixes: settings `GRIDWRIGHT_VOICE_NO_SPEECH_MAX` (0.6) and `GRIDWRIGHT_VOICE_LOGPROB_MIN` (-1.0) for the confidence gate; the voice runtime keeps one shared `httpx.AsyncClient` (`trust_env=False`, 1.5 s) for Gridwright Voice's `/health`; `websockets` declared in `pyproject.toml`. Doc: `start.ps1` / `stop.ps1` Gridwright Voice block (port 8096, `-NoVoice`, `-VoicePort`, 180 s wait, `GRIDWRIGHT_VOICE_URL`), the mounted router list (`sld`, `studies`, `voice`) and the WebSocket's own API-key check | `config.py`, `voice/runtime.py`, `services/gridwright_voice_client.py`, `pyproject.toml`, `.env.example`, start.ps1, stop.ps1 |
| 2026-12-20 | Voice control settings `GRIDWRIGHT_VOICE_URL`, `GRIDWRIGHT_VOICE_API_KEY` (secret), `GRIDWRIGHT_VOICE_TIMEOUT_SECONDS`, `GRIDWRIGHT_VOICE_LANGUAGE`; the `voice` router is mounted with the core routers; the voice runtime is created on first use (no startup work); `start.ps1` also starts Gridwright Voice (optional, port 8096) and `stop.ps1` stops it | `config.py`, `main.py`, `voice/runtime.py`, `.env.example`, start.ps1, stop.ps1 |
| 2026-12-17 | `start.ps1` `Start-Server` removes variables it set that were not set before instead of restoring them as `''` (PowerShell 7.5+/.NET 9 keeps empty variables): a local-mode start no longer leaks an empty `GRIDWRIGHT_WORKSPACE_FILE` / `GRIDWRIGHT_DATABASE_URL` into the next start in the same shell, which crashed startup with `WindowsPath('.') has an empty name` | start.ps1 |
| 2026-12-13 | `start.ps1` also starts gridwright-vision (port 8090, optional) before the app and passes `GRIDWRIGHT_VISION_URL`; a missing environment, busy port or failed start only warns; `-NoVision`, `-VisionPort`; `stop.ps1 -Ports` covers 8090 | start.ps1, stop.ps1, .env.example, README.md |
| 2026-12-12 | `start.ps1` / `start.bat` / `stop.ps1` at the root: start Gridwright Study and the app together, fall back to local mode (workspace copy) when the database is unreachable, optional start at logon | start.ps1, stop.ps1, start.bat |
| 2026-10-11 | Store port with `MemoryStore` (.nahb workspace) and `PostgresStore` selected by `GRIDWRIGHT_DATABASE_URL` (ADR 0005) | `services/container.py`, `store/*` |
| 2026-10-12 | Database is the system of record: auto-migrate, first-start import into the DB, design profile stored as `kb_document` (ADR 0007) | `services/database.py`, `db/session.py` |
| 2026-10-14 | Rule-book sync on every start. CIM reference feeders imported once and validated (`ensure_cim_reference`). | `main.py`, `services/bootstrap.py` |
| 2026-10-17 | Pool pre-ping off by default (`GRIDWRIGHT_DB_POOL_PRE_PING`, `GRIDWRIGHT_DB_POOL_RECYCLE_S`). Overview cache warmed at startup. | `config.py`, `services/extensions.py` |
| 2026-10-19 | Flow documented | — |
| 2026-11-15 | `.nahb` encryption keys: `GRIDWRIGHT_NAHB_KEYS` / `GRIDWRIGHT_NAHB_KEYS_FILE` merged by `_load_key_files`; the workspace `MemoryStore` gets `NahbKeyring.from_settings`, so a sealed workspace without its key stops startup (ADR 0013) | `config.py`, `services/container.py` |
