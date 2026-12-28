# HTTP request pipeline

> Part of the [flow docs](README.md). Last verified against the code: 2026-10-19.

## 1. What it does

Every HTTP request follows the same path before it reaches feature code. A request id is assigned and logged.
API-key authentication and a per-client rate limit apply to `/api/*`. Responses are gzip-compressed and get CORS
headers. Routes get the service container through a FastAPI dependency. Every error, whether expected or not, comes
back as an RFC 9457 `application/problem+json` body. On the browser side, the Angular app talks to the API through
one thin typed client, `ApiService`, using relative URLs (`/api/v1/...`). The Angular dev server proxies those to
port 8010. In production the same FastAPI process serves both the app and the API.

This doc covers the shared pipeline. Feature routes are described in their own flow docs, and the
[route table](#53-route-table) links to them.

## 2. Entry points

| Trigger | Where | Calls |
|---|---|---|
| Any HTTP request | Uvicorn → FastAPI app built in [main.py:39](../../backend/src/gridwright/main.py#L39) | middleware stack → router → route function |
| Angular component/service call | [api.service.ts:27](../../frontend/src/app/core/api.service.ts#L27) `ApiService` | `HttpClient` (`withFetch`) or `fetch` for SSE |
| `npx ng serve` (dev) | [proxy.conf.json](../../frontend/proxy.conf.json) | forwards `/api` and `/health` to `http://127.0.0.1:8010` |
| Probes | `GET /health`, `GET /ready` ([system.py:38](../../backend/src/gridwright/api/v1/system.py#L38)) | no auth, no prefix |
| Frontend bootstrap | `GET /api/v1/meta` ([system.py:67](../../backend/src/gridwright/api/v1/system.py#L67)) | enums, LLM status and typical equipment for the UI |

## 3. Flow at a glance

```mermaid
sequenceDiagram
    autonumber
    participant UI as Angular component
    participant API as ApiService (HttpClient/fetch)
    participant PX as ng serve proxy (dev only)
    participant SE as ServerErrorMiddleware
    participant RC as request_context
    participant SEC as security_middleware
    participant GZ as GZipMiddleware
    participant CO as CORSMiddleware
    participant EX as ExceptionMiddleware
    participant R as Route (api/v1/*.py)
    participant D as get_services (deps)
    participant S as Service / Store

    UI->>API: api.overview() / api.commands(...)
    API->>PX: GET /api/v1/... (relative URL)
    PX->>SE: http://127.0.0.1:8010/api/v1/...
    SE->>RC: dispatch
    RC->>RC: request_id = X-Request-ID or uuid4().hex, bind to structlog
    RC->>SEC: call_next
    alt path starts with /api/ and not OPTIONS
        SEC->>SEC: check X-API-Key / ?api_key (if keys configured) → 401
        SEC->>SEC: RateLimiter.allow(key or IP) → 429
    end
    SEC->>GZ: call_next
    GZ->>CO: 
    CO->>EX: 
    EX->>R: match route, validate params/body (Pydantic)
    R->>D: Depends(get_services) → app.state.services
    R->>S: services.networks.apply(...)
    S-->>R: result or GridPlanError
    R-->>EX: JSON / StreamingResponse
    EX-->>CO: (GridPlanError/HTTPException/422 → problem+json)
    CO-->>GZ: + CORS headers
    GZ-->>SEC: gzip if ≥ 2048 B and client accepts
    SEC-->>RC: + X-Content-Type-Options, Referrer-Policy
    RC-->>SE: + X-Request-ID, access log line
    SE-->>API: response (unhandled exception → 500 problem)
    API-->>UI: Observable value / HttpErrorResponse (err.error.detail)
```

## 4. Step-by-step walkthrough

### 4.1 Middleware order

[`create_app`](../../backend/src/gridwright/main.py#L39) adds the middleware in this order: CORS, GZip, security,
request context. Starlette puts each newly added middleware **outside** the ones added before it. The stack a
request passes through is therefore:

```
ServerErrorMiddleware (Starlette; runs the Exception → 500 handler)
 └ request_context      (api/middleware.py)
    └ security_middleware (api/security.py)
       └ GZipMiddleware
          └ CORSMiddleware
             └ ExceptionMiddleware (Starlette; GridPlanError / HTTPException / validation handlers)
                └ router → route → dependencies
```

### 4.2 `request_context`: request id and access log

[`request_context(request, call_next)`](../../backend/src/gridwright/api/middleware.py#L18):

1. Takes the incoming `X-Request-ID` header if it is 1–64 printable characters. Otherwise it generates
   `uuid.uuid4().hex` (32 hex characters).
2. `structlog.contextvars.bind_contextvars(request_id=...)`. Every log line emitted while the request runs carries
   `request_id`, because `merge_contextvars` is in the processor chain (see
   [01 §4.2](01-startup-and-configuration.md)).
3. Awaits the inner app, then unbinds the id in a `finally`.
4. Sets `X-Request-ID` on the response and logs one `request` line on logger `gridplan.access` with fields `method`,
   `path`, `status`, `ms` and `request_id`.

CORS exposes `X-Request-ID` to the browser.

### 4.3 `security_middleware`: API keys, rate limit, security headers

[`security_middleware(settings)`](../../backend/src/gridwright/api/security.py#L39) is a closure created once per app.
It captures the key list from `GRIDWRIGHT_API_KEYS` and a [`RateLimiter`](../../backend/src/gridwright/api/security.py#L19)
built with `GRIDWRIGHT_RATE_LIMIT_PER_MINUTE`. For each request:

1. Paths that do not start with `/api/`, and all `OPTIONS` requests (CORS preflight), pass straight through. This
   covers `/health`, `/ready`, `/docs`, `/openapi.json`, `/redoc` and the SPA files. They get no auth, no limit and
   no security headers.
2. `supplied` is the `X-API-Key` header, else the `api_key` query parameter, else `""`.
3. When keys are configured, `supplied` must match one of them. The comparison uses `hmac.compare_digest`
   (constant time). If it does not match, the response is `problem(401, "Missing or invalid API key",
   code="unauthorized")`.
4. Rate limit. The client key is the supplied API key, or else the client IP. `RateLimiter.allow` keeps a deque of
   timestamps per client and drops entries older than 60 s. When the window holds `per_minute` hits, the response
   is `problem(429, "Too many requests", code="rate_limited")`. `per_minute <= 0` disables the limit.
5. After the inner app runs, the middleware sets `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`
   with `setdefault`.

Limiter state lives in process memory. It is per worker and is reset on restart.

**WebSockets bypass this middleware.** `app.middleware("http")` functions (`security_middleware`, `request_context`)
run only for HTTP scopes; a WebSocket scope goes straight to its route. The app's first WebSocket route,
`WS /api/v1/voice/stream` ([voice.py](../../backend/src/gridwright/api/v1/voice.py), [28](28-voice-control.md)),
therefore checks `GRIDWRIGHT_API_KEYS` itself (`X-API-Key` header or `api_key` query parameter, `hmac.compare_digest`;
wrong or missing → close 1008 before the socket is accepted) and gets no rate limit, no security headers, no
`X-Request-ID` and no access-log line. Any future WebSocket route must do the same.

### 4.4 GZip and CORS

- **GZip** (`minimum_size=2048, compresslevel=5`) compresses responses of 2 KB or more when the client sends
  `Accept-Encoding: gzip`. Network GeoJSON shrinks about 10×. Starlette does not compress `text/event-stream`, so
  chat SSE is streamed unbuffered.
- **CORS** allows `GRIDWRIGHT_CORS_ORIGINS` (default `http://localhost:4200`), methods GET/POST/PUT/PATCH/DELETE and all
  request headers. It exposes `X-Request-ID` and `Content-Disposition`, the latter for `.nahb` and CIM downloads. In
  normal operation the UI is same-origin (proxy or served by FastAPI), so CORS matters only for other origins.

### 4.5 Routing and dependencies

1. **Router assembly.** `api/v1/__init__.py` is empty. The routers are mounted in
   [`create_app`](../../backend/src/gridwright/main.py#L39):
   - `system.health_router` (no prefix).
   - `system`, `hierarchy`, `feeders`, `equipment`, `files`, `rules`, `sld`, `studies` and `voice` under `/api/v1`
     (`main.py`'s module loop; `voice` includes the WebSocket route, see §4.3).
   - [`extensions_router.routers()`](../../backend/src/gridwright/api/v1/extensions_router.py#L10), which returns
     `[chat.router, geo.router, geo.knowledge_router, sketches.router]`, also under `/api/v1`.
   - Last, the SPA catch-all `GET /{path:path}`.
2. **Request validation.** FastAPI parses path, query and body parameters into Pydantic models or enums, for example
   `FeederDesignSpec`, `CommandBatch`, `HierarchyLevel`, `MessageIn`, and `Query(ge=1, le=200)` limits. A failure
   raises `RequestValidationError`, which becomes a 422 problem (§4.6).
3. **Dependencies.** [`api/deps.py`](../../backend/src/gridwright/api/deps.py) defines:
   - [`get_services(request)`](../../backend/src/gridwright/api/deps.py#L14) returns `request.app.state.services`, the
     `Services` container built in the lifespan. Before the lifespan finishes it raises
     `DependencyUnavailableError("Application is still starting")`, which becomes a 503.
   - `get_settings_dep` returns `app.state.settings`.
   - `ServicesDep = Annotated[Services, Depends(get_services)]` and `SettingsDep` are what routes declare, e.g.
     `async def overview(services: ServicesDep, request: Request)`.
4. **Optional services.** Extension routes fetch their service from `services.extras` through a small helper. Each
   helper raises `DependencyUnavailableError` (503) when the service is absent:
   - `_chat()` ([chat.py:44](../../backend/src/gridwright/api/v1/chat.py#L44))
   - `_geo()` and `_knowledge()` ([geo.py:20](../../backend/src/gridwright/api/v1/geo.py#L20))
   - `_sketches()` ([sketches.py:23](../../backend/src/gridwright/api/v1/sketches.py#L23))
5. **Route → service.** Routes contain no business logic. They call `services.hierarchy`, `services.networks`,
   `services.equipment`, `services.rulebook`, `services.store` or an `extras` service, and return a Pydantic model
   (serialised through `response_model`) or a dict.

### 4.6 Errors: exception → HTTP

The domain and services raise subclasses of
[`GridPlanError`](../../backend/src/gridwright/core/errors.py#L8). Each subclass carries a `status_code` and a `code`:

| Exception | HTTP | `code` | Typical source |
|---|---|---|---|
| `GridPlanError` (base) | 500 | `internal_error` | — |
| `NotFoundError` | 404 | `not_found` | unknown feeder / thread / attachment, nothing to undo |
| `ConflictError` | 409 | `conflict` | duplicate hierarchy code, delete without cascade |
| `ValidationFailedError` | 422 | `validation_failed` | invalid command batch, roads bbox too large, bad routing profile |
| `FileFormatError` | 400 | `invalid_file` | bad `.nahb`, upload over `GRIDWRIGHT_MAX_UPLOAD_MB` |
| `SourceDataError` | 422 | `source_data_error` | unreadable CYME/CIM source data |
| `DependencyUnavailableError` | 503 | `dependency_unavailable` | app starting, chat/geo/knowledge/sketch service missing, DB URL not configured |

[`install_error_handlers`](../../backend/src/gridwright/api/errors.py#L38) maps them with
[`problem(...)`](../../backend/src/gridwright/api/errors.py#L17):

| Handler | Response |
|---|---|
| `GridPlanError` | status `exc.status_code`, `title` = code with spaces and a capital first letter (e.g. "Not found"), `detail` = message, `code`, `instance` = path, plus `details` when the exception has them |
| `RequestValidationError` | 422 "Request validation failed", `code=request_validation`, `errors=[{loc, msg}]` |
| `StarletteHTTPException` (unknown route, 405, explicit `HTTPException`) | its status, `title` = detail |
| `Exception` | logged with `log.exception`, 500 "Internal server error", `code=internal_error` |

All of these use media type `application/problem+json`, and `type` is `https://gridplan.local/problems/<code>`.

### 4.7 Frontend side: `ApiService`

[`ApiService`](../../frontend/src/app/core/api.service.ts#L27) is a root-provided injectable around `HttpClient`.
[`app.config.ts`](../../frontend/src/app/app.config.ts) provides it with `provideHttpClient(withFetch())`, so requests
go through the browser `fetch`. Two consequences: browser HTTP caching applies, and an `ETag` on
`/feeders/overview/geojson` gives free 304 revalidation.

1. **Base URL.** `export const API = '/api/v1'` ([api.service.ts:23](../../frontend/src/app/core/api.service.ts#L23))
   is a relative path with no environment files. The app always calls its own origin.
2. **Methods.** Each method returns a typed `Observable<T>` built from interfaces in `core/models.ts`. Path segments
   are encoded with `encodeURIComponent`. In `device()`, a device id that contains `/` is encoded segment by segment
   to match the backend `{device_id:path}`.

   | Area | Methods |
   |---|---|
   | Meta and hierarchy | `meta`, `tree`, `createHierarchy` |
   | Feeders | `geojson`, `overview`, `commands`, `undo`, `validate`, `device` |
   | Equipment and places | `equipment` (`limit=500`), `searchPlaces` |
   | Chat | `threads`, `thread`, `deleteThread`, `uploadAttachment` (FormData), `decide` |
   | Sketches | `sketchCatalogue`, `uploadSketch`, `sketch`, `correctSketch`, `approveSketch`, `rejectSketch`, `reprocessSketch` |

3. **Chat streaming.** [`streamMessage`](../../frontend/src/app/core/api.service.ts#L242) uses `fetch` directly,
   because `HttpClient` cannot hand over a readable stream or be aborted mid-stream as easily.
   - It POSTs to `/api/v1/chat/threads/{id|new}/messages` with `Accept: text/event-stream`.
   - It reads `response.body` with a `TextDecoder` and splits on blank lines (`\n\n`).
   - It joins the `data: ` lines of each block, `JSON.parse`s them and calls `onEvent(event)`.
   - Aborting uses the `AbortSignal`.
   - A non-OK status throws `Error("Chat request failed (<status>)")`.

   See [12-chat-turn-end-to-end.md](12-chat-turn-end-to-end.md).
4. **Error handling.**
   - **There is no HTTP interceptor**, so no global error handling, retry or auth header.
   - Callers convert the Observable with `firstValueFrom` and `try/catch`. They show `err?.error?.detail`, the
     problem-details `detail`, or a fallback message in a toast (`WorkspaceStore.notify`) or in the chat. Examples:
     [workspace.store.ts:181](../../frontend/src/app/core/workspace.store.ts#L181) ("The edit was rejected") and
     [chat.service.ts:132](../../frontend/src/app/core/chat.service.ts#L132).
   - Some reads swallow errors with `.catch(() => [])`, e.g. thread list and place search.
   - The frontend never sends `X-API-Key`. With `GRIDWRIGHT_API_KEYS` set, the bundled UI gets 401 on every API call.
     API keys are meant for programmatic clients until the UI gains a key or session mechanism.
5. **Dev proxy.** [`proxy.conf.json`](../../frontend/proxy.conf.json) is wired as `serve.options.proxyConfig` in
   `angular.json`. It forwards `/api` and `/health` to `http://127.0.0.1:8010` (`secure: false`). `npx ng serve`
   therefore serves the UI on `:4200` and the browser sees a single origin. `/ready` and `/docs` are **not** proxied;
   open them on `:8010`.
6. **Production.** After `npx ng build`, FastAPI serves `frontend/dist/gridwright/browser` from the same port
   (see [01 §4.3](01-startup-and-configuration.md)), so the relative `/api/v1` URLs work without a proxy.

## 5. Data contracts

### 5.1 Problem details

```http
HTTP/1.1 404 Not Found
Content-Type: application/problem+json
X-Request-ID: 6f1c0e0b7d2a4c4b9b1f0d5f1e2a3b4c

{"type": "https://gridplan.local/problems/not_found", "title": "Not found", "status": 404,
 "detail": "Feeder 'XYZ' does not exist", "instance": "/api/v1/feeders/XYZ/network"}
```

```json
{"type": "https://gridplan.local/problems/request_validation", "title": "Request validation failed",
 "status": 422, "instance": "/api/v1/chat/threads/new/messages",
 "errors": [{"loc": ["body"], "msg": "Value error, A message needs text or a photo"}]}
```

### 5.2 System routes

`GET /health` returns `Health {status, version}`. `GET /ready` returns
`Readiness {status: ok|degraded|starting, database: workspace|ok|unreachable|unknown, llm: "openrouter+huggingface"|"rule-based"|..., feeders}`.
In database mode `/ready` runs `SELECT 1` through `db.session.ping`.

`GET /api/v1/meta` ([system.py:67](../../backend/src/gridwright/api/v1/system.py#L67)) is read once by
`WorkspaceStore` at startup and drives the UI dropdowns. Its `llm.keys` field is the key count, never the keys:

```json
{"version": "0.1.0", "nahb_format_version": "1.0.0", "database": false,
 "llm": {"enabled": true, "planner": "~anthropic/claude-sonnet-latest", "keys": 2, "providers": ["openrouter"]},
 "typical_equipment": {"trunk_cable_3p": "11KV_3P_300_AL_XLPE"}, "nominal_kv": 11.0,
 "enums": {"device_type": {"transformer": 5}, "phase": ["NONE", "A", "B", "C", "AB", "..."], "device_location": ["..."],
           "equipment_type": ["..."], "network_mode": ["geo", "schematic"], "hierarchy_level": ["region", "sub_region", "substation", "feeder"]}}
```

### 5.3 Route table

All routes below are under `/api/v1` except `/health` and `/ready`.

**system** ([system.py](../../backend/src/gridwright/api/v1/system.py)): this doc

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | liveness: `{status: ok, version}` |
| GET | `/ready` | readiness: DB ping, LLM mode, feeder count |
| GET | `/meta` | enums, LLM status, typical equipment and feeder voltage of the utility for the UI |

**hierarchy** ([hierarchy.py](../../backend/src/gridwright/api/v1/hierarchy.py)): [04](04-hierarchy-management.md)

| Method | Path | Purpose |
|---|---|---|
| GET | `/hierarchy` | the full `Hierarchy` (four levels) |
| GET | `/hierarchy/tree` | nested tree for the sidebar |
| GET | `/hierarchy/search?q=` | search entities by code, name or alias |
| POST | `/hierarchy/{level}` | create a region/sub-region/substation/feeder |
| PATCH | `/hierarchy/{level}/{code}` | update an entity |
| DELETE | `/hierarchy/{level}/{code}?cascade=` | delete (with children when `cascade`) |

**grid** ([grid.py](../../backend/src/gridwright/api/v1/grid.py)): substations, high-voltage lines, low voltage and poles
around the feeders ([data model](../data-model.md#the-grid-around-the-feeders))

| Method | Path | Purpose |
|---|---|---|
| GET | `/grid?substation=\|feeder=` | grid records of one substation or feeder; without a filter the high-voltage grid |
| GET | `/grid/overview` | high-voltage lines, power transformers and substations as GeoJSON |
| GET | `/grid/cim.xml?substation=\|feeder=` | the same as CIM RDF/XML |

**feeders** ([feeders.py](../../backend/src/gridwright/api/v1/feeders.py)):
[05](05-map-overview-and-feeder-loading.md), [06](06-network-editing-and-undo.md), [08](08-feeder-design-and-builder.md),
[10](10-load-flow-analysis.md), [11](11-validation-and-rulebook.md), [19](19-nahb-files-and-cim-export.md)

| Method | Path | Purpose |
|---|---|---|
| POST | `/feeders` | build and save a feeder from a `FeederDesignSpec` |
| POST | `/feeders/preview?view=` | build without saving (approval card preview) |
| GET | `/feeders/overview/geojson` | all georeferenced feeders as one collection, with ETag/304 |
| GET | `/feeders/{code}` | feeder entity + network summary |
| PATCH | `/feeders/{code}` | set design `status` and/or `mode` (geo/schematic) |
| GET | `/feeders/{code}/network` | raw `FeederNetwork` JSON |
| GET | `/feeders/{code}/cim?cls=` | CIM object view (optionally filtered by class) |
| GET | `/feeders/{code}/cim.xml` | CIM RDF/XML download |
| GET | `/feeders/{code}/geojson?view=&nodes=` | map GeoJSON of one feeder (`schematic`: preview at SLD node positions) |
| GET | `/feeders/{code}/devices/{type}/{device_id}` | properties-panel detail of one device |
| POST | `/feeders/{code}/commands` | apply an edit command batch (undoable) |
| POST | `/feeders/{code}/undo` | undo the last command batch |
| GET | `/feeders/{code}/history?limit=` | edit log, newest first |
| POST | `/feeders/{code}/validate` | run the rule book (optionally `rule_ids`) |
| POST | `/feeders/{code}/fix` | apply automatic fixes for findings |
| GET | `/feeders/{code}/sld` | single-line diagram document + display info (reconciled, stored) ([24](24-sld-diagram.md)) |
| PUT | `/feeders/{code}/sld` | store an edited diagram `{diagram, base_revision}`; 409 on a stale revision |
| POST | `/feeders/{code}/sld/layout` | replace the diagram with the automatic layout |
| GET | `/feeders/{code}/loadflow?detail=` | load-flow summary (+ per-section currents) |
| GET | `/feeders/{code}/boq` | bill of quantities |
| DELETE | `/feeders/{code}` | delete the feeder (hierarchy delete) |

**equipment** ([equipment.py](../../backend/src/gridwright/api/v1/equipment.py)): [07](07-equipment-library-and-picker.md)

| Method | Path | Purpose |
|---|---|---|
| GET | `/equipment?type=&q=&kv=&phases=&placeholders=&limit=&offset=` | list or search library items (`raw` excluded, `limit` ≤ 500) |
| GET | `/equipment/stats` | counts by type |
| GET | `/equipment/recommend?type=&load_kva=&kv=&phases=` | ranked recommendations for a requirement |
| GET | `/equipment/{type}/{equipment_id}` | one library record |

**files** ([files.py](../../backend/src/gridwright/api/v1/files.py)): [19](19-nahb-files-and-cim-export.md)

| Method | Path | Purpose |
|---|---|---|
| POST | `/files/nahb/validate` | validate an uploaded `.nahb` and summarise it |
| POST | `/files/nahb/import?overwrite=` | merge a `.nahb` into the store |
| GET | `/files/nahb/export?feeders=&substation=` | download selected feeders as `.nahb` |

**rules** ([rules.py](../../backend/src/gridwright/api/v1/rules.py)): [11](11-validation-and-rulebook.md)

| Method | Path | Purpose |
|---|---|---|
| GET | `/rulebook` | active rule-book metadata |
| GET | `/rules?category=` | effective rule catalogue |
| GET | `/rules/{rule_id}` | one rule |
| PATCH | `/rules/{rule_id}` | operator override (enabled, severity, params) |
| GET | `/rules/{rule_id}/changes` | rule audit trail |
| GET | `/feeders/{code}/validations` | validation runs of a feeder |
| GET | `/validations/{run_id}` | one run with findings |

**chat** ([chat.py](../../backend/src/gridwright/api/v1/chat.py)): [12](12-chat-turn-end-to-end.md), [13](13-approvals-threads-and-attachments.md)

| Method | Path | Purpose |
|---|---|---|
| GET | `/chat/threads?limit=` | thread summaries |
| POST | `/chat/threads` | create an empty thread |
| GET | `/chat/threads/{thread_id}` | full thread with messages |
| DELETE | `/chat/threads/{thread_id}` | delete a thread |
| POST | `/chat/attachments` | upload a photo (≤ 5 MB) |
| GET | `/chat/attachments/{attachment_id}` | photo bytes |
| POST | `/chat/threads/{thread_id\|new}/messages?stream=` | run one turn (SSE by default) |
| POST | `/chat/threads/{thread_id}/actions/{action_id}` | approve or reject a pending action |
| GET | `/chat/status` | LLM mode, key stats, usage by model |
| GET | `/chat/usage?period=today\|7d\|30d\|all` | Metrics of the LLM calls, live and over the period ([15](15-llm-gateway.md)) |
| GET | `/chat/usage/calls/{id}` | One recent call with its prompt and reply; 404 once it is no longer in memory |

**geo** and **knowledge** ([geo.py](../../backend/src/gridwright/api/v1/geo.py)): [09](09-geo-routing-and-geocoding.md), [17](17-knowledge-graph-rag-and-memory.md)

| Method | Path | Purpose |
|---|---|---|
| GET | `/geo/search?q=&lon=&lat=` | geocode (gazetteer + Nominatim/Photon) |
| POST | `/geo/route` | OSRM route between points |
| GET | `/geo/roads?west=&south=&east=&north=` | OSM roads in a small bbox (≤ 0.01 deg²) |
| GET | `/knowledge/search?q=` | Graph RAG search |
| POST | `/knowledge/rebuild` | rebuild the knowledge index |
| GET | `/knowledge/graph/{node}?depth=` | graph neighbourhood |

**sketches** ([sketches.py](../../backend/src/gridwright/api/v1/sketches.py)): [21](21-sld-sketch-import.md)

| Method | Path | Purpose |
|---|---|---|
| GET | `/sketches/catalogue` | symbol catalogue |
| GET | `/sketches?limit=` | list sketch jobs |
| POST | `/sketches` | upload a drawing (202, processed in background) |
| POST | `/sketches/from-attachment` | read a chat photo as a sketch |
| GET | `/sketches/{job_id}?revision=` | job + IR + proposed network view |
| GET | `/sketches/{job_id}/files/{original\|processed}` | stored images |
| POST | `/sketches/{job_id}/process` | re-read the drawing |
| POST | `/sketches/{job_id}/corrections` | apply planner corrections |
| GET | `/sketches/{job_id}/corrections` | correction history |
| POST | `/sketches/{job_id}/approve` | create or update the feeder |
| POST | `/sketches/{job_id}/reject` | reject the job |
| GET | `/sketches/{job_id}/cim.xml` | proposed network as CIM RDF/XML |

**studies** ([studies.py](../../backend/src/gridwright/api/v1/studies.py)): [27](27-gridwright-study-standalone.md) —
`GET /studies/{study_id}` and `GET /studies/{study_id}/overlays/{name}`, proxied to the Gridwright Study service. The SLD
routes of `sld.py` are listed under **feeders** above ([24](24-sld-diagram.md)).

**voice** ([voice.py](../../backend/src/gridwright/api/v1/voice.py)): [28](28-voice-control.md)

| Method | Path | Purpose |
|---|---|---|
| GET | `/voice/status` | which speech engine the browser should use: `{engine, configured, reachable, model, language, error}` (Gridwright Voice's `/health` probed with the app's key, 1.5 s, cached 10 s; `error` = `loading` / `unauthorised` / `busy` when the service is reachable but not usable) |
| GET | `/voice/commands` | the "What can I say?" help: `{version, commands: [{id, kind, examples, say}]}` |
| POST | `/voice/route` | `{text, context, no_speech_prob?, avg_logprob?}` → `VoiceDecision` (the browser's own speech engine; the two confidence fields enable the gate) |
| WS | `/voice/stream` | the microphone stream (`start`, PCM16 frames, `context`, `stop`) proxied to Gridwright Voice; `final` events carry the `decision`; `engine_unavailable` + close 1013 without the service; the only WebSocket route — it checks `GRIDWRIGHT_API_KEYS` itself (close 1008), see §4.3 |

**SPA fallback**: `GET /{path}` serves a static file or `index.html`. It exists only when the frontend is built.

## 6. State, persistence and side effects

- The request id lives in a structlog context variable for the request's lifetime.
- `RateLimiter.hits` is an in-process dict of deques. It is never persisted and grows with the number of distinct
  clients.
- The pipeline itself writes nothing. Persistence happens in services (see
  [03](03-persistence-store-and-database.md)).
- The access log writes one line per request to stdout.

## 7. Errors, edge cases and fallbacks

- **401/429 responses have no CORS headers.** The security middleware sits outside `CORSMiddleware`, so a
  cross-origin browser client sees these responses as opaque CORS failures. Same-origin use, through the proxy or
  FastAPI static serving, is unaffected.
- **Unhandled exceptions (500)** are produced by Starlette's outermost `ServerErrorMiddleware`, outside
  `request_context`. As a result:
  - The 500 response has no `X-Request-ID` header.
  - There is no `request` access-log line for it.
  - The `unhandled error` log entry is written after the request id was unbound.
- **Security headers** (`nosniff`, `no-referrer`) are added only to `/api/*` responses that come back through
  `call_next`. They are not added to `/health`, static files, or 401/429 responses.
- **Unknown `GET /api/v1/...` paths when the frontend is built** match the SPA catch-all and return `index.html` with
  status 200 instead of a 404 problem. Non-GET unknown paths still return a 404/405 problem. Without a built frontend,
  unknown paths return a 404 problem.
- **`OPEN_PATHS`** in `api/security.py` is declared but not used. The open set is defined by the `/api/` prefix test.
- **API key in the query string** (`?api_key=`) is accepted for links such as downloads, but it ends up in access logs
  and browser history.
- **The ETag check** on the overview compares `If-None-Match` to the exact string `"<etag>"`. A list of ETags or a weak
  ETag does not match and returns 200 with the body.
- The lifespan has not finished → 503 (see [01 §7](01-startup-and-configuration.md)); the voice WebSocket answers
  `{"type":"error","code":"unavailable"}` and closes 1013 instead.
- **WebSocket routes** (`WS /api/v1/voice/stream`) never pass through `security_middleware` or `request_context`: no
  rate limit, no `X-Request-ID`, no access-log line; the handler checks the API key itself and closes with 1008
  ([28](28-voice-control.md)).

## 8. Configuration

| Setting | Default | Effect |
|---|---|---|
| `GRIDWRIGHT_API_KEYS` | empty | comma-separated keys. Empty disables auth on `/api/*`. |
| `GRIDWRIGHT_RATE_LIMIT_PER_MINUTE` | `1200` | requests per client per 60 s sliding window. `0` disables the limit. |
| `GRIDWRIGHT_CORS_ORIGINS` | `http://localhost:4200` | allowed cross-origin callers |
| `GRIDWRIGHT_LOG_JSON`, `GRIDWRIGHT_LOG_LEVEL` | `false`, `INFO` | access-log format and level |
| `GRIDWRIGHT_STATIC_DIR` | `frontend/dist/gridwright/browser` | enables the SPA routes |
| `GRIDWRIGHT_MAX_UPLOAD_MB` | `512` | `.nahb` upload cap (`FileFormatError`, 400) |
| Frontend `API` | `/api/v1` | base path in `api.service.ts` |
| `proxy.conf.json` | `/api`, `/health` → `127.0.0.1:8010` | dev-server forwarding. Change it together with `GRIDWRIGHT_PORT`. |

GZip parameters (`minimum_size=2048`, `compresslevel=5`) are constants in `main.py`.

## 9. Tests

| Test | Covers |
|---|---|
| `tests/unit/test_api.py::test_health_ready_meta` | `X-Request-ID` generated (32 chars) and echoed, `/ready`, `/meta` |
| `tests/unit/test_api.py::test_api_key_and_rate_limit` | 401 without a key, `/health` open, `[200, 200, 200, 429]` with a limit of 3 |
| `tests/unit/test_api.py::test_bad_commands_are_rejected_atomically` | 422 problem for an invalid batch |
| `tests/unit/test_api.py` (other tests), `test_rules_api.py`, `test_sketch_api.py`, `test_attachments.py` | route contracts per router |
| `tests/e2e/test_ui.py` | browser against the built app (Playwright, `-m e2e`) |

```bash
cd backend && uv run pytest tests/unit/test_api.py
cd frontend && npx ng test --watch=false
```

## 10. How to extend or change this flow

- **Add a route to an existing router:**
  1. Declare `services: ServicesDep`.
  2. Validate input with Pydantic models or `Query`/`Body` constraints.
  3. Call a service method. Keep business logic out of the route.
  4. Raise `GridPlanError` subclasses, never `HTTPException`, for domain errors.
  5. Add a typed method to `ApiService` and the TS interface to `core/models.ts`.
  6. Add a test in `tests/unit/test_api.py` or the feature's API test.
- **Add a router:**
  1. Create `api/v1/<name>.py` with `router = APIRouter(prefix="/<name>", tags=[...])`.
  2. Mount it in `create_app`'s module loop, or in `extensions_router.routers()` if it depends on `services.extras`.
     In that case add a `_service()` helper that raises `DependencyUnavailableError`.
  3. Mount it before `_mount_frontend`. The SPA catch-all must stay last.
- **Add a new error kind:** subclass `GridPlanError` in `core/errors.py` with `status_code` and `code`. The handler
  picks it up automatically.
- **Add a middleware:** remember that the one added last runs first. Response headers that must appear on early
  rejections (401/429) belong outside `security_middleware`.
- **Add auth to the UI:** add an `HttpInterceptor` (`withInterceptors`) that sets `X-API-Key`, and send the same header
  in `streamMessage`'s `fetch`.
- Update this doc's route table and diagram, its Change history, the README change log.

## 11. Change history

| Date | Change | Files |
|---|---|---|
| before 2026-10-15 | Problem-details errors, request ids, API keys and rate limiting (part of Phase 8 hardening; prompt.md status 2026-10-15 lists Phase 8 as partly done) | `api/errors.py`, `api/middleware.py`, `api/security.py` |
| 2026-10-14 | Chat attachments and rules routers added | `api/v1/chat.py`, `api/v1/rules.py` |
| 2026-10-15 | Sketch import router added via `extensions_router` | `api/v1/sketches.py`, `api/v1/extensions_router.py` |
| 2026-10-17 | GZip middleware; overview served with ETag/304 | `main.py`, `api/v1/feeders.py` |
| 2026-10-19 | Flow documented | — |
| 2026-10-28 | `POST /feeders/{code}/layout` replaced by the SLD endpoints `GET/PUT /sld`, `POST /sld/layout`, `POST /sld/redraw` | `api/v1/feeders.py` |
| 2026-11-02 | `POST /feeders/{code}/sld/redraw` removed (the SLD view never shows the drawing) | `api/v1/feeders.py` |
| 2026-12-20 | `sld`, `studies` and `voice` routers mounted with the core routers; `WS /voice/stream` is the first WebSocket route: the HTTP middleware does not see it, so it checks `GRIDWRIGHT_API_KEYS` itself (close 1008) and gets no rate limit, request id or access log; voice route table added ([28](28-voice-control.md)) | `main.py`, `api/v1/voice.py` |
| 2026-12-26 | `grid` router (`/grid`, `/grid/overview`, `/grid/cim.xml`); hierarchy levels region, sub_region, substation, feeder; `/meta` carries `nominal_kv` | `api/v1/grid.py`, `api/v1/hierarchy.py`, `api/v1/system.py` |
