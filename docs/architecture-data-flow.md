# Architecture and data flow: from SLD image to everything

> Companion to [architecture.md](architecture.md). Verified against the code on 2026-10-28. Code-level detail for each
> box is in the flow docs: gridwright-vision [23](flows/23-gridwright-vision-standalone.md), SLD document [24](flows/24-sld-diagram.md),
> sketch import [21](flows/21-sld-sketch-import.md), `.nahb` and CIM [19](flows/19-nahb-files-and-cim-export.md),
> validation [11](flows/11-validation-and-rulebook.md), load flow [10](flows/10-load-flow-analysis.md), chat
> [12](flows/12-chat-turn-end-to-end.md), knowledge [17](flows/17-knowledge-graph-rag-and-memory.md).

This page follows one drawing from an image file to every part of the system that uses it. It has seven diagrams:

1. [System context](#1-system-context): every component and how they are linked.
2. [gridwright-vision pipeline](#2-gridwright-vision-pipeline-data-at-every-step): the data at each step.
3. [Recognition](#3-recognition-vision-model-ensemble-and-local-reader): the vision-model ensemble and the local reader.
4. [Hand-off into the platform](#4-hand-off-gridwright-vision-output-into-the-platform): the contract, and the routes that exist and the ones that are missing.
5. [Inside the platform](#5-inside-the-platform-from-stored-feeder-to-every-consumer): from the stored feeder to every consumer.
6. [End-to-end sequence](#6-end-to-end-sequence): one drawing, from conversion to editing to export.
7. [Document relationships](#7-document-relationships): network, SLD, report and database tables.

[Section 8](#8-gaps-found-while-drawing-this) lists the gaps found while drawing this.

Legend used throughout: solid arrows are implemented data flows. **Dashed arrows are manual steps or flows that do not
exist yet** (see section 8).

---

## 1. System context

```mermaid
flowchart LR
    subgraph Inputs["Inputs"]
        IMG["SLD images<br/>PNG · JPEG · WebP · PDF<br/>photo / scan / hand-drawn"]
        TD["training data/SLD<br/>34 Wikimedia SLDs<br/>(gridwright sketch fetch-samples)"]
        SYN["Synthetic sheets<br/>gridwright-vision synth / dataset"]
    end

    subgraph SV["gridwright-vision/  (standalone, package gridwright_vision, no gridwright imports)"]
        SVCLI["CLI: gridwright-vision convert · view · export<br/>eval · synth · dataset · train · serve"]
        SVAPI["FastAPI: POST /convert"]
        SVP["pipeline.convert"]
        SVOUT[("--out folder<br/>network.json · sld.json · underlay.jpg<br/>report.json · csv · cim.xml · pandapower.json")]
        SVCACHE[(".cache/<br/>vision responses")]
        SVCLI --> SVP
        SVAPI --> SVP
        SVP --> SVOUT
        SVP <--> SVCACHE
    end

    subgraph EXT["External services"]
        LLM["Vision LLM providers<br/>OpenRouter · Gemini · OpenAI · Anthropic<br/>Hugging Face · Ollama/vLLM"]
        LOCAL["Local models<br/>YOLO weights · RapidOCR / EasyOCR<br/>PaddleOCR / Tesseract"]
        OSM["OSM<br/>Nominatim · OSRM · Overpass"]
    end

    subgraph CONTRACT["Contract (docs/nahb-schema, vendored + drift-tested)"]
        NS["network.schema.json 1.1"]
        SS["sld.schema.json 1.0"]
    end

    subgraph BE["Backend: FastAPI gridwright (port 8010)"]
        API["api/v1<br/>files · feeders · sketches · chat · geo · rules"]
        SK["sketch/<br/>in-backend SLD import (ADR 0010)"]
        SVC["services/<br/>network · sld · hierarchy · equipment · import"]
        SLD["sld/<br/>model · layout · reconcile · geometry · info"]
        RUL["rules/ + analysis/<br/>rule book · engine · load flow"]
        CIM["cim/<br/>mapping · RDF/XML export"]
        AG["agents/<br/>supervisor + specialists · tools · genui"]
        KN["knowledge/<br/>Graph RAG · memory"]
        NAHB["formats/nahb<br/>codec"]
        ST["store/<br/>MemoryStore (.nahb) | PostgresStore"]
    end

    DB[("PostgreSQL schema<br/>system of record")]
    WS[("backend/var/workspace.nahb<br/>(dev, no database)")]

    subgraph FE["Angular app: gridwright"]
        MAP["features/map<br/>MapLibre geo view"]
        SLDV["features/sld<br/>SLD editor (ngx-sldeditor)"]
        SKV["features/sketch<br/>review panel"]
        CHAT["features/chat + genui<br/>OpenUI cards"]
    end

    IMG --> SVCLI
    TD --> SVCLI
    SYN --> SVCLI
    IMG --> SK
    SVP <--> LLM
    SVP <--> LOCAL
    SVOUT -. "conforms to" .-> NS
    SVOUT -. "conforms to" .-> SS
    SVOUT -. "no automated import<br/>(section 8)" .-> API
    NAHB -. "conforms to" .-> NS
    NAHB -. "conforms to" .-> SS

    API --> SVC
    API --> SK
    SK --> SVC
    SVC --> SLD
    SVC --> RUL
    SVC --> CIM
    SVC --> ST
    AG --> SVC
    AG --> KN
    AG <--> LLM
    SK <--> LLM
    API <--> OSM
    ST --> DB
    ST --> WS
    NAHB <--> ST
    KN --> ST

    MAP <-->|"REST: GeoJSON"| API
    SLDV <-->|"REST: GET/PUT /sld"| API
    SKV <-->|"REST: /sketches"| API
    CHAT <-->|"SSE: chat turns"| API
```

Two routes turn an image into a feeder:

- **gridwright-vision** (standalone, accuracy-first, offline batch) writes files that match the platform schemas. It has no
  runtime link to the backend.
- **`gridwright.sketch`** (in the backend) runs upload → IR → review → approve, and writes the network and its SLD
  straight into the store.

---

## 2. gridwright-vision pipeline: data at every step

Rectangles are functions. Rounded nodes are the data that passes between them; the type names come from the code.

```mermaid
flowchart TB
    IN(["image bytes + feeder_code<br/>+ Settings (votes, models, provider, tile_px, verify_rounds)"])

    subgraph PRE["1 · Preprocess  (image.py)"]
        LOAD["image.load<br/>PDF→raster (pypdfium2) · alpha→white · EXIF"]
        PREP["image.prepare<br/>resize 1400–3200 px · perspective · flatten light<br/>binarise (Otsu ∧ adaptive) · deskew · despeckle"]
        LOAD --> PREP
    end
    P1(["Prepared<br/>colour · binary · stroke width · steps"])

    subgraph INK["2 · Ink analysis  (ink.py)"]
        AN["ink.analyse<br/>wire layer (H/V openings + Hough slants)<br/>free-end strokes · boxed symbols<br/>residual → symbol blobs + text groups"]
    end
    P2(["InkLayers<br/>numbered marks (S#, B# busbar lines)<br/>text boxes · wire mask"])

    subgraph REC["3 · Recognition  (recognise.py, see diagram 3)"]
        PLAN["plan_jobs<br/>whole sheet + overlapping tiles"]
        READ["read_marks<br/>votes × models (round-robin)"]
        VOTE["weighted vote<br/>tile 1.0 · sheet 0.6"]
        PLAN --> READ --> VOTE
    end
    P3(["Reading<br/>per mark: kind · class sequence · text · confidence<br/>wiring-pair votes"])

    subgraph TOP["4 · Topology  (topology.py + wires.py + ratings.py)"]
        SPLIT["components_from_reading<br/>split multi-symbol marks · parse ratings"]
        TRACE["wires.trace<br/>skeleton graph · merge artefacts<br/>4-way without dot → straight-through<br/>attach ends · bridge gaps"]
        TERM["terminals<br/>2-terminal split · 1-terminal join<br/>busbar / CT pass-through"]
        XCHK["model wiring cross-check<br/>repairs open ends only (≥50% votes)<br/>→ proposed_connection issue, conf × 0.8"]
        SPLIT --> TRACE --> TERM --> XCHK
    end
    P4(["Diagram<br/>components · nets · TracedNet.paths<br/>terminal_points · Net.extent · issues"])

    subgraph VER["5 · Verify  (verify.py + render.py), verify_rounds times"]
        REN["render.render_diagram"]
        CRIT["critique × critic_votes<br/>original+marks vs reconstruction"]
        AGREE{"every critic<br/>agrees?"}
        REN --> CRIT --> AGREE
    end
    PATCH(["patches: set_class · set_open · connect<br/>(disconnect → issue only)"])

    CHK["6 · checks.check<br/>label_mismatch · rating_mismatch<br/>missing_rating · duplicate_name · no_source"]

    subgraph BLD["7 · Build  (build.py)"]
        BN["build_network<br/>nets → nodes · head = source / highest-kV bus<br/>BFS-oriented sections<br/>switch from · transformer to · conductor body<br/>N.O. → open/NONE · RMU = bus + ways"]
    end
    NET(["network dict<br/>FeederNetwork, nodes WITHOUT lonlat<br/>device.attributes = evidence"])
    PTS(["points<br/>drawn node positions"])

    subgraph SLDB["8 · SLD over the drawing  (sld.py)"]
        BS["build_sld<br/>× SCALE 0.5 · busbars at drawn extent<br/>symbols between drawn terminals, rotated + scaled<br/>wires follow traced paths (tol 14) else 1 bend"]
        VS["validate_sld<br/>vendored sld.schema.json + refs"]
        BS --> VS
    end
    SLDJ(["sld dict<br/>source = vision · underlay href<br/>elements · buses · junctions · wires"])

    VAL["9 · validate.validate<br/>JSON Schema 2020-12 + id references"]
    REP(["report<br/>summary · issues · assumptions · patches<br/>schema_errors · sld_errors · usage · timings · diagram"])

    subgraph OUT["Outputs  (cli.py → --out)"]
        O1[("&lt;name&gt;.network.json")]
        O2[("&lt;name&gt;.sld.json")]
        O3[("&lt;name&gt;.underlay.jpg")]
        O4[("&lt;name&gt;.report.json")]
        O5[("exports (--export)<br/>.buses/.branches/.loads.csv<br/>.cim.xml (CIM16) · .pandapower.json")]
        O6[("sld-view.html<br/>gridwright-vision view")]
    end

    IN --> LOAD
    PREP --> P1 --> AN --> P2 --> PLAN
    P2 -. "no marks" .-> DIRECT["direct.read_direct<br/>model netlist, evidence = vlm"]
    DIRECT --> P4
    VOTE --> P3 --> SPLIT
    XCHK --> P4
    P4 --> REN
    AGREE -- yes --> PATCH --> SPLIT
    AGREE -- "no / rounds done" --> CHK
    CHK --> BN
    BN --> NET
    BN --> PTS
    NET --> BS
    PTS --> BS
    P4 --> BS
    P1 -- "colour image" --> O3
    BS --> SLDJ
    NET --> VAL
    VAL --> REP
    VS --> REP
    NET --> O1
    SLDJ --> O2
    REP --> O4
    NET --> O5
    SLDJ -- "bus x/y" --> O5
    O1 --> O6
    O2 --> O6
    O3 --> O6
```

---

## 3. Recognition: vision-model ensemble and local reader

Both readers answer the same request (a marked image, a clean image and `CLASSIFY_SCHEMA`) with the same reply
shape, so they can be mixed in one ensemble (`SLDV_MODELS=openrouter::…,local::reader`).

```mermaid
flowchart LR
    JOB(["job: sheet or tile<br/>marked image + clean image<br/>+ _local_meta (ink, stroke, text boxes)"])
    ROUTE{"model id<br/>local::… ?"}
    JOB --> ROUTE

    subgraph VLM["Vision model client  (vlm/client.py, vlm/prompts.py)"]
        KEYS["key pool per provider<br/>401/402/403/429 → cool down, next key"]
        FMT["response_format json_schema<br/>→ json_object → schema in prompt"]
        CACHE[(".cache/&lt;call&gt;-&lt;hash&gt;.json<br/>key: model·prompt·schema·temp·vote·image")]
        CALL["HTTP call<br/>OpenRouter · Gemini · OpenAI<br/>Anthropic (tool call) · HF · Ollama"]
        KEYS --> FMT --> CACHE
        CACHE -- miss --> CALL
    end

    subgraph LR2["Local reader  (local/reader.py), deterministic, one run"]
        DET{"YOLO weights?<br/>SLDV_DETECTOR"}
        YOLO["detections → marks<br/>(centre inside mark)"]
        SHAPE["local/detector.classify_shape<br/>holes · plates · bars · blade · triangle<br/>per ink group (1.5-stroke gap)"]
        OCR["local/ocr<br/>upscale under 40 px · 90° turns"]
        ASSOC["text → nearest symbol (4 text heights)<br/>bus labels → nearest B# line"]
        FUSE["vote: shape + keyword (labels.keyword_class)<br/>+ inner letter → class, confidence"]
        DET -- yes --> YOLO --> FUSE
        DET -- no --> SHAPE --> FUSE
        OCR --> ASSOC --> FUSE
    end

    ROUTE -- no --> KEYS
    ROUTE -- yes --> DET
    ROUTE -- yes --> OCR

    REPLY(["reply per mark<br/>kind · classes · text · confidence<br/>connections (VLM only; local = empty)"])
    CALL --> REPLY
    CACHE -- hit --> REPLY
    FUSE --> REPLY
    REPLY --> AGG["read_marks aggregation<br/>majority kind + class sequence<br/>share = confidence (× local confidence)<br/>wiring pairs voted the same way"]
    AGG --> OUTR(["Reading"])

    subgraph TRAIN["Detector training loop (offline)"]
        GLY["glyphs.SERIES / ENDS<br/>19 catalogue classes"]
        DS["gridwright-vision dataset<br/>synthetic sheets, YOLO format"]
        TR["gridwright-vision train<br/>Ultralytics YOLO11 / v8"]
        W[("weights .pt")]
        GLY --> DS --> TR --> W
    end
    W -. "--detector" .-> DET
```

---

## 4. Hand-off: gridwright-vision output into the platform

The only contract is the pair of schemas. gridwright-vision vendors copies of them, and
`test_vendored_schema_matches_platform` / `test_sld` fail when they drift from `docs/nahb-schema/`.

```mermaid
flowchart TB
    subgraph SVOUT["gridwright-vision --out"]
        N1(["&lt;name&gt;.network.json<br/>source=vision evidence, lonlat = null"])
        S1(["&lt;name&gt;.sld.json<br/>source = vision, underlay href relative"])
        U1(["&lt;name&gt;.underlay.jpg"])
        R1(["&lt;name&gt;.report.json<br/>issues for review"])
        X1(["csv · cim.xml · pandapower.json"])
    end

    subgraph SCH["docs/nahb-schema/"]
        NS["network.schema.json"]
        SS["sld.schema.json"]
    end
    N1 -. "validates against" .-> NS
    S1 -. "validates against" .-> SS

    PKG["package as .nahb 1.1.0 (ZIP)<br/>manifest + SHA-256 · hierarchy.json<br/>feeders/&lt;f&gt;.json · diagrams/&lt;f&gt;.sld.json<br/>equipment"]
    N1 -. "manual today:<br/>no packager" .-> PKG
    S1 -. "manual today" .-> PKG

    subgraph ROUTES["Ways into the store"]
        REST["POST /api/v1/files/nahb/import<br/>files.py import_nahb"]
        MIG["gridwright db import-files<br/>services/file_migration.py"]
        WSL["MemoryStore load<br/>backend/var/workspace.nahb"]
    end
    PKG --> REST
    PKG --> MIG
    PKG --> WSL

    subgraph STORE["Store port"]
        SN["save_entity · save_equipment<br/>save_network"]
        SD["save_diagram"]
    end
    REST --> SN
    MIG --> SN
    WSL --> SN
    WSL --> SD
    REST -. "diagram dropped (gap)" .-> SD
    MIG -. "diagram dropped (gap)" .-> SD

    U1 -. "no route serves it (gap)" .-> UND["underlay URL the canvas can load"]

    subgraph EXTT["External tools (no platform needed)"]
        PP["pandapower load flow"]
        CIMT["CIM16 tools"]
        XL["spreadsheets"]
    end
    X1 --> PP
    X1 --> CIMT
    X1 --> XL

    subgraph SKETCH["Parallel route inside the backend: gridwright.sketch (ADR 0010)"]
        UP["POST /sketches (upload)"]
        IR["preprocess · detect (VLM) · trace · fuse<br/>→ IR revision (sketch_revision)"]
        RV["review panel · typed corrections<br/>(sketch_correction)"]
        AP["approve → interpret<br/>edit commands + validation run"]
        SKD["review only: sketch_diagram(ir) over the drawing →<br/>sld.geometry.diagram_from_geometry"]
        UP --> IR --> RV --> IR
        RV --> SKD
        RV --> AP
    end
    AP --> SN
    AP -->|"auto_layout"| SD
```

---

## 5. Inside the platform: from stored feeder to every consumer

After a feeder is in the store, every consumer reads the **network** (what exists and how it is connected, in
`EPSG:4326`) and, where it draws, the **SLD document** (where things are drawn, in `SLD-GRID`). Both are reconciled
on every read.

```mermaid
flowchart LR
    subgraph DBT["PostgreSQL (one schema) or MemoryStore"]
        H[("region · sub_region<br/>substation · feeder (map_crs)")]
        GR[("structure · power_transformer · hv_line<br/>lv_segment · lv_load · load_profile · …")]
        NT[("node · section · device<br/>customer_load · equipment")]
        SD[("sld_diagram<br/>JSONB parts · revision · source")]
        CS[("coordinate_system<br/>EPSG:4326 · SLD-GRID")]
        EC[("edit_command<br/>undo history")]
        VR[("rulebook · rule_definition · rule_change<br/>validation_run · validation_finding")]
        KB[("kb_document · kb_chunk<br/>kb_node · kb_edge · memory_item")]
        CT[("chat_thread · chat_message<br/>chat_attachment · llm_call")]
        SKT[("sketch_job · sketch_file<br/>sketch_revision · sketch_correction")]
    end

    subgraph NSV["NetworkService"]
        GET["get / feeder"]
        APPLY["apply(commands)<br/>inverse recorded"]
        VAL["validate<br/>rules/engine + rule book"]
        LF["load_flow<br/>analysis/loadflow (unbalanced radial)"]
    end

    subgraph SLDS["SldService"]
        SGET["get: stored (over a drawing → auto_layout) → reconcile"]
        SPUT["save: base_revision check (409)<br/>refs check (422) → source = user, no underlay"]
        SLAY["relayout: auto_layout"]
    end

    subgraph SLDP["sld/ package"]
        REC["reconcile<br/>keep placed items · drop deleted<br/>place new next to neighbours<br/>rebuild wires, keep routes"]
        LAY["layout.auto_layout<br/>BFS tree · 160-unit columns<br/>busbars over branches"]
        GEO["geometry.diagram_from_geometry<br/>drawn hints → oriented symbols"]
        INFO["info.diagram_info<br/>labels · states · kVA · confidence"]
    end

    subgraph CIMP["cim/"]
        F2C["mapping.feeder_to_cim<br/>(+ DiagramObjects from SLD)"]
        RDF["export_rdf.feeder_to_rdf"]
        CIMR["CIM-001..009 rules"]
    end

    subgraph GJ["services/geojson"]
        GV["GEO view: node.lonlat only"]
        SV2["Schematic view: SLD anchors"]
    end

    subgraph AGT["agents/"]
        SUP["supervisor + specialists<br/>hierarchy · designer · validator · analyst"]
        TLS["tools: feeder_summary · run_load_flow<br/>set_switch · undo_last_change<br/>export_nahb · change_view · …"]
        GUI["genui → OpenUI cards"]
        SUP --> TLS --> GUI
    end
    KS["knowledge.service<br/>reindex after network changes<br/>Graph RAG retrieval"]

    subgraph UI["Angular"]
        MAPV["map (MapLibre)"]
        CAN["SLD editor (ngx-sldeditor)<br/>draw · edit · equipment<br/>autosave 700 ms → network commands"]
        CH["chat + OpenUI cards"]
        DL["downloads<br/>.nahb · cim.xml"]
    end

    H --> GET
    NT --> GET
    GET --> VAL --> VR
    GET --> LF
    APPLY --> NT
    APPLY --> EC
    SD --> SGET
    GET --> SGET
    SGET --> REC
    REC --> LAY
    REC --> SD
    SGET --> LAY
    SPUT --> REC
    SLAY --> LAY
    SGET --> INFO
    GET --> F2C
    SD --> F2C
    F2C --> RDF
    F2C --> CIMR --> VR
    F2C --> KS
    GET --> GV
    SD --> SV2
    TLS --> APPLY
    TLS --> VAL
    TLS --> LF
    SUP --> KS
    KS --> KB
    SUP --> CT

    GV --> MAPV
    SV2 --> MAPV
    INFO --> CAN
    SGET --> CAN
    CAN -->|"PUT /sld"| SPUT
    MAPV -->|"edit tools"| APPLY
    CAN -->|"SLD tools (network edits)"| APPLY
    GUI --> CH
    CH -->|"SSE turn"| SUP
    RDF --> DL
    TLS --> DL
    APPLY -. "sldVersion + 1 → GET /sld again" .-> SGET
```

---

## 6. End-to-end sequence

One drawing, from `gridwright-vision convert` to editing on the canvas, validation and CIM export. The `.nahb` packaging step
is manual today (section 8).

```mermaid
sequenceDiagram
    autonumber
    actor Eng as Engineer
    participant CLI as gridwright_vision CLI
    participant PL as pipeline.convert
    participant M as Vision models / local reader
    participant FS as --out folder
    participant API as gridwright API
    participant ST as Store (Postgres)
    participant SS as SldService
    participant NS as NetworkService
    participant UI as Angular (map · SLD canvas · chat)

    Eng->>CLI: gridwright-vision convert drawing.jpg --out out/ [--provider local] [--export cim,csv]
    CLI->>PL: bytes, Settings, feeder_code
    PL->>PL: prepare → ink.analyse (marks)
    PL->>M: read_marks (sheet + tiles) × votes × models
    M-->>PL: per-mark class, text, confidence, wiring votes
    PL->>PL: assemble (trace wires, terminals, cross-check)
    loop verify_rounds
        PL->>M: critique(original+marks, render)
        M-->>PL: patches (applied only on agreement)
    end
    PL->>PL: checks → build_network → build_sld → validate
    PL-->>CLI: Result{network, sld, report, images}
    CLI->>FS: network.json · sld.json · underlay.jpg · report.json (+ exports)
    Eng->>FS: gridwright-vision view out/ → review issues in sld-view.html

    Note over Eng,API: manual: package network.json (+ hierarchy, equipment) as .nahb
    Eng->>API: POST /files/nahb/import
    API->>ST: save_equipment · save_entity · save_network
    Note right of API: diagrams/*.sld.json in the file are not saved today

    Eng->>UI: open feeder, Schematic view
    UI->>API: GET /feeders/{code}/sld
    API->>SS: get(code)
    SS->>ST: get_network · get_diagram (none)
    SS->>SS: reconcile(net, None) → auto_layout
    SS->>ST: save_diagram(revision 1, source auto)
    SS-->>UI: {diagram, info}
    Eng->>UI: drag symbol / bend wire
    UI->>API: PUT /sld {diagram, base_revision}
    API->>SS: save → reconcile (source user) → revision + 1

    Eng->>UI: chat: "validate and run load flow"
    UI->>API: POST /chat (SSE)
    API->>NS: validate → validation_run + findings
    API->>NS: load_flow → voltage drop, loading, losses
    API-->>UI: OpenUI cards (findings, results)

    Eng->>API: GET /feeders/{code}/cim.xml
    API->>NS: feeder_to_cim(net, library, diagram) → feeder_to_rdf
    API-->>Eng: application/rdf+xml
```

---

## 7. Document relationships

The network and the SLD are separate documents (ADR 0011). The SLD only **refers** to the network: element `ref` =
device uid `<type>:<id>` (or `source:<id>`), bus and junction `node`, wire `section`. The report is gridwright-vision's
evidence and is never stored by the platform.

```mermaid
erDiagram
    FEEDER ||--|{ NODE : has
    FEEDER ||--|{ SECTION : has
    FEEDER ||--o| SOURCE : "fed by"
    FEEDER ||--o| SLD_DIAGRAM : "drawn as"
    SECTION }|--|| NODE : from_node
    SECTION }|--|| NODE : to_node
    SECTION ||--o{ DEVICE : carries
    SECTION ||--o{ CUSTOMER_LOAD : serves
    DEVICE }o--o| EQUIPMENT : "equipment id"
    SLD_DIAGRAM ||--|{ SLD_ELEMENT : elements
    SLD_DIAGRAM ||--o{ SLD_BUS : buses
    SLD_DIAGRAM ||--o{ SLD_JUNCTION : junctions
    SLD_DIAGRAM ||--o{ SLD_WIRE : wires
    SLD_DIAGRAM ||--o| SLD_UNDERLAY : underlay
    SLD_DIAGRAM }o--|| COORDINATE_SYSTEM : "SLD-GRID"
    FEEDER }o--|| COORDINATE_SYSTEM : "map_crs EPSG:4326"
    SLD_ELEMENT }o--|| DEVICE : "ref = type:id"
    SLD_BUS }o--|| NODE : node
    SLD_JUNCTION }o--|| NODE : node
    SLD_WIRE }o--|| SECTION : section
    VISION_REPORT ||--|| FEEDER : "evidence for (file only)"

    FEEDER {
        string code PK
        string map_crs
    }
    NODE {
        string id PK
        float_pair lonlat "null from gridwright-vision"
        string label
    }
    SECTION {
        string id PK
        string from_node FK
        string to_node FK
        string phase
    }
    DEVICE {
        string id PK
        string type
        string section_id FK
        string location "from | to | body"
        string state "open | closed"
        json attributes "sld_class, cim_type, confidence, marks, evidence, ratings"
    }
    SLD_DIAGRAM {
        string feeder_code PK
        string source "auto | sketch | vision | user | migrated"
        int revision
    }
    SLD_ELEMENT {
        string ref PK
        string kind
        point at
        int rot
        float scale
    }
    SLD_WIRE {
        string id PK
        json ends "id + terminal"
        json route "bend points"
    }
    SLD_UNDERLAY {
        string href
        float scale "0.5 units per pixel"
    }
    VISION_REPORT {
        json issues
        json summary
        json sld_errors
    }
```

---

## 8. Gaps found while drawing this

These are the dashed arrows above, checked against the code on 2026-10-28.

| # | Gap | Where | Effect |
|---|---|---|---|
| 1 | No automated route from gridwright-vision output into the platform. Nothing packages `network.json` + `sld.json` into a `.nahb` with a hierarchy and equipment, and the backend never calls `POST /convert`. | `prompt.md` §19.8 (open question) | Converted drawings stay in `--out` until someone builds a `.nahb` by hand. |
| 2 | `.nahb` import over REST and `gridwright db import-files` save networks but not `diagrams/<f>.sld.json`. Only the `MemoryStore` workspace load keeps them. | [files.py `import_nahb`](../backend/src/gridwright/api/v1/files.py#L41), [file_migration.py](../backend/src/gridwright/services/file_migration.py) | An imported vision SLD is replaced by an automatic layout on the first `GET /sld`, so the "over the drawing" placement is lost. |
| 3 | gridwright-vision's underlay `href` is a relative file name, and no backend route serves it. Sketch underlays use `/api/v1/sketches/{job}/files/processed`. | `sld.build_sld`, [sld_service.py](../backend/src/gridwright/services/sld_service.py) | Even with gap 2 fixed, the canvas cannot show the drawing under a vision SLD. |
| 4 | Vision networks have `lonlat = null` on every node. | `build.build_network`; [geojson.py `node_coordinates`](../backend/src/gridwright/services/geojson.py#L55) | The feeder is missing from the geo map and GEO rules have nothing to check until it is placed on the map. The schematic view still works from the SLD anchors. |
| 5 | Resolved by design on 2026-11-02: the SLD view always shows the automatic layout, never the drawing. `POST /sld/redraw` is gone, and a stored diagram over a drawing (`source = sketch` or an underlay) is laid out again on read. | [`_over_drawing`](../backend/src/gridwright/services/sld_service.py#L114), [`SldService.get`](../backend/src/gridwright/services/sld_service.py#L62) | The drawing with the SLD over it is shown only in the sketch review; a vision SLD over its drawing would also be laid out again (gaps 2 and 3 only matter for that review-style view). |
| 6 | The two image→feeder routes duplicate the symbol catalogue and kind boxes: `catalogue.SYMBOLS` ↔ `sketch/symbols.yaml`, and `sld.KINDS` ↔ backend `KINDS` ↔ `sld-symbols.ts`. | flow docs [23](flows/23-gridwright-vision-standalone.md) §10, [24](flows/24-sld-diagram.md) | They must be changed together. Only the schemas are drift-tested. |

A small fix for gaps 1 to 3 would be a backend `vision` import that takes `network.json` + `sld.json` +
`underlay.jpg` (or calls gridwright-vision's `POST /convert`), stores the underlay like a sketch file, and calls
`save_network` and `save_diagram`. Whether the backend should call gridwright-vision instead of `gridwright.sketch` is still
an open question in `prompt.md` §19.8.
