# Architecture

The Gridwright Study Service is a deterministic compute service beside Gridwright. The main app's agent
plans and narrates; this service exports the feeder to OpenDSS, applies scenarios, solves, checks limits,
optimises, and returns results with map overlays. Decisions: [ADR 0001](adr/0001-standalone-opendss-service.md)
(standalone, no LLM), [ADR 0002](adr/0002-scenario-dsl.md) (scenario language),
[ADR 0003](adr/0003-ui-direction-via-playwright-mcp.md) (UI direction).

## 1. The system in one picture

```mermaid
flowchart LR
    subgraph Browser["Gridwright UI (Angular, MapLibre)"]
        Chat["Chat panel"]
        Map["Map · study overlay layers · legend · Study panel"]
        Hook["window.gridplanUi.apply(actions)  (test hook)"]
    end
    subgraph Main["Gridwright backend (FastAPI, port 8010)"]
        Sup["Supervisor"]
        Eng["engineer specialist<br/>prompts/study-planner.system.md"]
        Tools["tools: run_study · what_if · study_status · get_study<br/>compare_studies · show_study_overlay"]
        Client["services/gridwright_study_client.py<br/>GRIDWRIGHT_STUDY_URL"]
        Geo["geo (place → lonlat)"]
        Store[("PostgreSQL / .nahb")]
    end
    subgraph GS["Gridwright Study Service (FastAPI + MCP, port 8095)"]
        API["api · mcp"]
        Q["job queue · worker pool"]
        EXP["export: network + library → .dss"]
        SC["scenario composer"]
        ENG["engine: OpenDSS (opendssdirect)"]
        ST["studies catalogue"]
        OPT["optimize: capacitor · BESS"]
        VIO["violations → findings"]
        OV["overlay builder (GeoJSON + legend)"]
        RES[("results store<br/>SQLite | PostgreSQL schema gridwright_study<br/>artifacts: .dss, csv, png")]
    end
    PW["Playwright MCP<br/>(director mode: walkthroughs, checks, screenshots)"]

    Chat -- "SSE: steps, card, UI actions" --> Map
    Chat --> Sup --> Eng --> Tools --> Client
    Tools --> Geo
    Client -- "POST /studies, /what-if  (network + equipment inline)" --> API
    Client -- "GET /studies/{id}, /overlays/{id}/{name}" --> API
    Map -- "GET overlay GeoJSON (proxied by main app)" --> API
    API --> Q --> EXP --> SC --> ENG --> ST --> VIO --> OV --> RES
    ST --> OPT --> ST
    Tools --> Store
    PW -. "browser_evaluate" .-> Hook --> Map
```

## 2. Components and names

| Component                       | Module                       | Responsibility                                                                                                                                                                                                                                                                                |
| ------------------------------- | ---------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **API**                   | `gridwright_study.api`            | `POST /studies`, `POST /what-if`, `GET /studies/{id}`, `GET /studies/{id}/overlays/{name}`, `GET /studies/{id}/artifacts/{file}`, `GET /catalogue`, `GET /health`. Requests carry the network and the equipment items inline (the service has no access to the platform store). |
| **MCP server**            | `gridwright_study.mcp`            | The same operations as MCP tools for the main app's tool layer, Claude Code and other MCP clients: `run_study`, `what_if`, `study_status`, `get_study`, `list_studies`, `compare_studies`, `export_dss`, `catalogue`.                                                         |
| **Job queue and workers** | `gridwright_study.jobs`           | One OpenDSS engine per worker process (`GRIDWRIGHT_STUDY_WORKERS`). Single studies run in one worker; sweeps and placement searches fan out candidate evaluations. Status: `queued → running → done                                                                                              |
| **Exporter**              | `gridwright_study.core.export`         | `network.schema.json` + equipment → DSS script + `NameMap`; defaults recorded as assumptions. Spec: [mapping/network-to-opendss.md](mapping/network-to-opendss.md).                                                                                                                       |
| **Scenario composer**     | `gridwright_study.core.scenario`       | Validates a `Scenario`, resolves targets (ids, place → nearest node, zone), orders edits, emits DSS edit commands, records `resolved`. Spec: [scenario-dsl.md](scenario-dsl.md).                                                                                                          |
| **Engine**                | `gridwright_study.core.engine`         | Thin, typed wrapper over `opendssdirect`: compile, edit, set mode, solve, read voltages/currents/powers/losses/fault currents, reset.                                                                                                                                                       |
| **Study catalogue**       | `gridwright_study.studies.<type>` | One module per study type with `run(circuit, request) -> StudyResult`. Catalogue: [studies/README.md](studies/README.md).                                                                                                                                                                    |
| **Optimisers**            | `gridwright_study.optimize`       | Capacitor placement (loss-sensitivity ranking + greedy + 1-swap local search); BESS siting/sizing/schedule (candidate ranking by peak-shaving sensitivity, then a 24-step MILP with HiGHS when installed, else a greedy heuristic).                                                           |
| **Violation checker**     | `gridwright_study.core.violations`     | Limits → findings with rule ids `STUDY-PF-*`, `STUDY-SC-*`, `STUDY-DER-*`, in the main app's `Finding` shape so the findings panel shows them unchanged.                                                                                                                             |
| **Overlay builder**       | `gridwright_study.core.overlay`        | Metric per element → GeoJSON FeatureCollection keyed by the platform's feature ids (`section:<id>`, `node:<id>`, device uid) + legend (scale, stops, unit, direction). Spec: [contracts/overlay.schema.json](contracts/overlay.schema.json).                                              |
| **Results store**         | `gridwright_study.results`        | `study_run` table (id, feeder, type, status, times, summary JSON), `study_origin` table (input revision, scenario, engine and service version, the run it repeats) and an artifacts folder per study (`request.json`, `network.json`, `feeder.dss`, `result.json`, overlays, csv). SQLite by default; PostgreSQL schema `gridwright_study` when configured.               |
| **CLI**                   | `gridwright_study.cli`            | `serve`, `mcp`, `run`, `export`, `validate`, `bench`, `catalogue`.                                                                                                                                                                                                              |

## 3. A what-if, end to end

```mermaid
sequenceDiagram
    autonumber
    participant U as User (chat)
    participant S as Supervisor
    participant E as engineer specialist
    participant T as tool what_if
    participant G as geo
    participant C as gridwright-study client
    participant A as gridwright_study API
    participant W as worker
    participant M as Map

    U->>S: "What if I add 1 MW PV at Meadow View?"
    S->>E: delegate(task, working context: active_feeder)
    E->>G: plan_route / geocode "Meadow View" → lonlat
    E->>T: what_if(feeder, scenario{add_der pv 1000 kW at place}, studies[powerflow, protection_adequacy])
    T->>T: load network + referenced equipment from the store
    T->>C: POST /what-if {network, equipment, scenario, studies, limits}
    C->>A: HTTP (X-API-Key)
    A->>W: enqueue; 202 {study_id, status: queued}
    W->>W: export → compile base → solve base → apply scenario → solve → violations → overlays → store
    loop until done (SSE progress lines)
        T->>A: GET /studies/{id}
    end
    A-->>T: StudyResult (summary, delta, violations, recommendations, overlays[names], assumptions)
    T->>T: ctx.ui.from_tool → study card; ctx.actions += show_overlay(study_id, "delta_voltage"), fly_to(worst)
    T-->>E: digest
    E-->>S: report
    S-->>U: answer (table base→scenario, violations, recommendations, assumptions line)
    M->>A: GET /studies/{id}/overlays/delta_voltage (via main app proxy)
    M->>M: paint sections/nodes by data-driven style, show legend, fly to worst node
```

## 4. Data path for the map

1. The result lists overlay **names**, not geometry. Geometry stays in the main app's feeder GeoJSON.
2. An overlay is a FeatureCollection of **features without geometry**: `{id: "section:S3", properties: {value, unit, rank, label}}`. The frontend joins by feature id onto the already loaded feeder GeoJSON
   (MapLibre `feature-state`), so overlays are small and never disagree with the drawn network.
3. Markers (placements, worst element, failing devices) are the exception: they carry a Point geometry because they
   may sit at nodes the map does not draw at the current zoom.
4. The legend travels with the overlay (`legend: {kind: sequential|diverging|categorical, stops, unit, worse}`).

## 5. Deployment

- Local development: `gridwright-study serve` on 8095 beside `gridwright serve` on 8010 and `gridwright-vision serve` on 8090.
- Shared machine: run under a process manager with `GRIDWRIGHT_STUDY_WORKERS` = cores − 1; results on a local disk;
  PostgreSQL schema `gridwright_study` in the platform's database so results survive restarts and are visible to BI.
- The main app never blocks a chat turn on a long study: the tool returns after `GRIDWRIGHT_STUDY_SYNC_WAIT`
  seconds (default 25) with `status: running` and a study id; the card shows progress and the answer is completed
  when the result lands (same pattern as the sketch import's `open_sketch`).

## 6. What this service does not do

- Geocoding or hierarchy lookups (the main app resolves places and feeders).
- Editing the stored network (recommendations are scenario edits the user applies in the app).
- Electromagnetic transients, transmission OPF, cost models beyond energy losses.
- Narration. Every sentence the user reads is written by the main app's agent from the typed result.
