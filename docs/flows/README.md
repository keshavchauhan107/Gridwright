# Flow docs — how every feature works, end to end

These pages explain how each feature of Gridwright works at code level. They follow a request from the
user's click or chat message through the Angular app, the HTTP API, the services, the domain model and the store
(workspace file or PostgreSQL), and back. Every step links to the function that does the work, so you can read the
doc and the code side by side.

- **Why it was built that way** is in the [ADRs](../adr/) and [architecture.md](../architecture.md); the data flow from
  an SLD image to every consumer is drawn in [architecture-data-flow.md](../architecture-data-flow.md).
- **How it works, step by step** is in this folder.

References such as "`prompt.md` §3.3" point to the original product specification, which the maintainers keep
and do not publish. Everything a contributor needs is in these pages, the ADRs and the code.

Last full review against the code: **2026-10-19**.

## Start here

1. [00 — Folder structure](00-folder-structure.md): what each folder and module holds, the layering rules, and where
   new code goes.
2. [01 — Startup and configuration](01-startup-and-configuration.md): what happens when you run `gridwright serve`.
3. [02 — HTTP request pipeline](02-http-request-pipeline.md): the path every API call takes.
4. [12 — Chat turn, end to end](12-chat-turn-end-to-end.md): the central feature. Most other flows are reached
   from a chat turn through an agent tool.

## The system in one picture

```mermaid
flowchart LR
    subgraph Browser["Angular app (frontend/src/app)"]
        UI["Components<br/>map · chat · sketch review"]
        Store["workspace.store.ts<br/>chat.service.ts (signals)"]
        Api["api.service.ts"]
        UI --> Store --> Api
    end
    subgraph Server["FastAPI (backend/src/gridwright)"]
        MW["api/middleware · security · errors"]
        R["api/v1 routers"]
        Ag["agents/<br/>LangGraph supervisor + specialists<br/>or rule planner"]
        T["agents/tools.py"]
        S["services/<br/>network · hierarchy · equipment · import"]
        D["domain/ · design/ · rules/ · analysis/<br/>cim/ · sketch/ · layout/"]
        K["knowledge/ (Graph RAG)"]
        St["store/ port"]
        MW --> R
        R --> S
        R --> Ag --> T --> S
        T --> K
        S --> D
        S --> St
    end
    Api -- "REST + SSE" --> MW
    St --> WS[(".nahb workspace<br/>backend/var")]
    St --> PG[("PostgreSQL schema<br/>GRIDWRIGHT_DATABASE_SCHEMA")]
    Ag -. "LLM calls" .-> OR["OpenRouter<br/>(llm/gateway.py)"]
    S -. "geocode / route" .-> OSM["Nominatim · Photon<br/>OSRM · Overpass"]
    S -. "scenes, clearances" .-> TD["Gridwright 3D<br/>(optional)"]
    MCP["External MCP clients"] --> T
```

## Doc index

| # | Doc | Covers | Main code |
|---|---|---|---|
| 00 | [Folder structure](00-folder-structure.md) | Repository map, layering, where new code goes, feature → files matrix | whole repo |
| 01 | [Startup and configuration](01-startup-and-configuration.md) | `gridwright serve`, settings, dependency container, first-start seeding, migrations on start | `cli.py`, `config.py`, `main.py`, `services/container.py`, `services/bootstrap.py` |
| 02 | [HTTP request pipeline](02-http-request-pipeline.md) | Middleware, API keys, rate limits, error mapping, router map, frontend `ApiService` | `api/`, `core/errors.py`, `frontend/.../core/api.service.ts` |
| 03 | [Persistence: store and database](03-persistence-store-and-database.md) | Store port, `.nahb` workspace vs PostgreSQL, tables, migrations 0001–0008, single-statement reads | `store/`, `db/` |
| 04 | [Hierarchy management](04-hierarchy-management.md) | Region → sub-region → substation → feeder | `domain/hierarchy.py`, `services/hierarchy_service.py`, `api/v1/hierarchy.py` |
| 05 | [Map overview and feeder loading](05-map-overview-and-feeder-loading.md) | All-feeder overview, high-voltage lines, feeder GeoJSON, schematic layout, ETag/gzip, MapLibre layers | `services/geojson.py`, `layout/schematic.py`, `features/map/map-view.component.ts` |
| 06 | [Network editing and undo](06-network-editing-and-undo.md) | Edit commands and inverses, network tools rail, device properties panel, undo | `domain/commands.py`, `services/network_service.py`, `features/map/` |
| 07 | [Equipment library and picker](07-equipment-library-and-picker.md) | Equipment catalogue, search, searchable picker | `domain/equipment.py`, `services/equipment_service.py`, `equipment-picker.component.ts` |
| 08 | [Feeder design and builder](08-feeder-design-and-builder.md) | `FeederDesignSpec` → deterministic builder, design profile | `design/`, `knowledge/profile.py` |
| 09 | [Geo: routing and geocoding](09-geo-routing-and-geocoding.md) | Nominatim/Photon, OSRM, Overpass, gazetteer, CRS, `route_ref` | `geo/`, `api/v1/geo.py` |
| 10 | [Load flow analysis](10-load-flow-analysis.md) | Unbalanced radial load flow, voltage drop, bill of quantities | `analysis/loadflow.py` |
| 11 | [Validation and rule book](11-validation-and-rulebook.md) | `rulebook.yaml` → DB, rule engine, validation runs, overrides, findings panel | `rules/`, `services/rulebook_service.py`, `api/v1/rules.py` |
| 12 | [Chat turn, end to end](12-chat-turn-end-to-end.md) | Composer → SSE → LangGraph turn → tools → stored answer → UI actions | `agents/service.py`, `agents/runtime.py`, `api/v1/chat.py`, `core/chat.service.ts` |
| 13 | [Approvals, threads and attachments](13-approvals-threads-and-attachments.md) | Pending actions and approval cards, thread memory, sidebar, photo uploads | `agents/threads.py`, `agents/attachments.py`, `features/chat/` |
| 14 | [Agent tools and specialists](14-agent-tools-and-specialists.md) | Every tool, specialist allow-lists, delegation, skills | `agents/tools.py`, `agents/prompts.py`, `agents/skills/` |
| 15 | [LLM gateway](15-llm-gateway.md) | Gemini / OpenRouter / Hugging Face key pools, per-role models, fallbacks, usage logging | `llm/gateway.py` |
| 16 | [Generative UI (OpenUI)](16-generative-ui-openui.md) | Cards from tool results, LLM `openui-lang` blocks, Angular renderer | `agents/genui/`, `features/genui/` |
| 17 | [Knowledge, Graph RAG and memory](17-knowledge-graph-rag-and-memory.md) | Corpus, embeddings, knowledge graph, hybrid retrieval, remember/recall | `knowledge/` |
| 18 | [Import: CYME, CIM and BDGD](18-import-cyme-and-cim.md) | MDB, CIM and BDGD importers, first-start import, data-quality handling | `importers/`, `services/import_service.py`, `gridwright-etl/` |
| 19 | [.nahb files and CIM export](19-nahb-files-and-cim-export.md) | `.nahb` ZIP codec, file routes, CIM view and RDF/XML | `formats/nahb/`, `cim/`, `api/v1/files.py` |
| 20 | [CLI and MCP server](20-cli-and-mcp-server.md) | Every `gridwright` command, MCP tool exposure | `cli.py`, `mcp_server.py` |
| 21 | [Hand-drawn SLD import](21-sld-sketch-import.md) | Photo → preprocess → VLM + wire tracing → IR → review → feeder | `sketch/`, `api/v1/sketches.py`, `features/sketch/` |
| 22 | [Frontend architecture](22-frontend-architecture.md) | Angular shell, signals stores, component tree, build and serving | `frontend/src/app` |
| 23 | [Gridwright Vision service (standalone)](23-gridwright-vision-standalone.md) | Separate project: image → Set-of-Mark ensemble + wire tracing + critics → `network.schema.json` | `gridwright-vision/src/gridwright_vision/` |
| 24 | [Single-line diagram (SLD document)](24-sld-diagram.md) | SLD document 2.0 (the editor's `DiagramFile` with refs), rendered from the network, edits mapped back to network commands, equipment properties (nameplate / settings), drawn geometry over the image | `sld/`, `services/sld_service.py`, `features/sld/` |
| 25 | [Network hierarchy: what the map and SLD draw](25-network-hierarchy-view-selection.md) | Availability groups (Map + SLD / Map only / SLD only), per-view selections with tri-state ticks, several feeders on the map, and in the SLD as editor + viewer panes, chat collapse | `services/hierarchy_service.py` (`feeder_views`), `layers-panel.component.ts`, `workspace.store.ts`, `sld-view.component.ts`, `app.ts` |
| 26 | [SLD editor library (ngx-sldeditor)](26-sld-editor-angular.md) | The editor library inside the app workspace: port of the React sldeditor (same data model/store/tools), `<sld-editor>`, `<sld-viewer>`, platform additions (refs, inspector slot, underlay, drop-on-wire), tests | `frontend/projects/ngx-sldeditor/src/lib/{core,ui}`, `frontend/projects/ngx-sldeditor/docs/` |
| 27 | [Gridwright Study service (standalone)](27-gridwright-study-standalone.md) | Separate project: OpenDSS studies and what-if scenarios with map overlays, driven by the engineer specialist | `gridwright-study/`, `services/gridwright_study_client.py`, `api/v1/studies.py`, study tools in `agents/tools.py` |
| 28 | [Voice control (Gridwright Voice)](28-voice-control.md) | Speech → text in the Gridwright Voice service (or the browser), the screen context, the command catalogue and router, UI actions / chat / controls, the stream proxy and the Web Speech fallback | `gridwright-voice/`, `voice/`, `api/v1/voice.py`, `services/gridwright_voice_client.py`, `features/voice/` |
| 29 | [3D view (Gridwright 3D)](29-3d-view.md) | Scenes of the ticked feeders on real ground: finding or building them, drawing them in the map, clicking, study colours, the clearance check in the view and in the chat | `gridwright-3d/`, `services/gridwright_3d_client.py`, `api/v1/scenes.py`, `features/scene3d/`, `check_clearances` in `agents/tools.py` |

## How each doc is organised

Every feature doc uses the same eleven sections, so you always know where to look:

| Section | Answers |
|---|---|
| 1. What it does | What the user sees, and why the feature exists |
| 2. Entry points | Which button, route, tool, CLI command or startup hook starts it |
| 3. Flow at a glance | A sequence diagram of the participants and calls |
| 4. Step-by-step walkthrough | Each function in call order: what it receives, does, returns, and calls next |
| 5. Data contracts | Request/response JSON, Pydantic models, TypeScript interfaces, SSE events, tables |
| 6. State, persistence and side effects | What is cached, stored, or updated, and where |
| 7. Errors, edge cases and fallbacks | What can fail and what happens then |
| 8. Configuration | `GRIDWRIGHT_*` settings that change the flow |
| 9. Tests | Which tests cover it and how to run them |
| 10. How to extend or change this flow | A checklist of files to touch for typical changes |
| 11. Change history | Dated record of changes to this flow |

Code links use the form [`network_service.py:42`](../../backend/src/gridwright/services/network_service.py#L42). Line
numbers drift as code changes. If a link lands a few lines off, search for the function name, and fix the link when
you next edit that doc.

## Keeping these docs current

The docs are only useful while they match the code. **Every change that adds a feature or alters an existing flow
updates the flow docs in the same piece of work**.

### When a change is made

1. **Find the affected docs.** Use the doc index above, or the feature → files matrix in
   [00-folder-structure.md](00-folder-structure.md). A change to a shared layer (store, middleware, `ApiService`,
   tool registration) usually touches more than one doc.
2. **Update the content.**
   - Section 3: add or remove participants and calls in the diagram.
   - Section 4: add, remove or re-order steps, and fix the code links in the steps you touched.
   - Section 5: update JSON examples, models and tables when a contract changes.
   - Sections 7–8: add any new failure mode or `GRIDWRIGHT_*` setting.
   - Section 10: update the checklist if the way to extend the flow changed.
3. **Add a row to the doc's Change history** (section 11): date, what changed in the flow, main files.
4. **Add a row to the change log below**, linking to the docs you changed.
5. **For a new feature**, create a new doc from the template ([any feature doc](06-network-editing-and-undo.md) is a
   good model). Give it the next free number, add it to the doc index above, and add it to the feature → files matrix
   and the module tree in [00-folder-structure.md](00-folder-structure.md).
6. **For a new module, package or folder**, add it to [00-folder-structure.md](00-folder-structure.md).
7. **Update `architecture.md`** if the big picture changed.

### Review checklist (for pull requests)

- [ ] Every flow the change touches has updated diagrams, steps and contracts.
- [ ] The links in edited steps point at the right lines.
- [ ] Each changed doc has a new Change history row; the change log below has a row.
- [ ] New settings, routes, tools, tables or SSE events are listed in their docs.
- [ ] New files and folders appear in [00-folder-structure.md](00-folder-structure.md).

## Change log

Newest first. One row per change that altered a flow. Each doc's own Change history has the detail.

| Date | Change | Docs updated |
|---|---|---|
| 2026-12-28 | **Captures** (ADR 0020): real places as Gaussian splats under the 3D model; made from photos with `gridwright-3d capture make`, added and placed in the app, with the error of every point; example with `capture demo` and `gridwright demo-network` | [29](29-3d-view.md), [20](20-cli-and-mcp-server.md) |
| 2026-12-27 | **Voice agent V4.5**: the camera. The user shows a nameplate, a note or a device and asks about it, or holds up a drawing on paper, which becomes a sketch import; the camera goes on only when asked for, is always to be seen while it is on, and sends nothing until something is asked. What is read off a picture is drawn after a yes | [00](00-folder-structure.md), [21](21-sld-sketch-import.md), [22](22-frontend-architecture.md), [28](28-voice-control.md) |
| 2026-12-27 | **3D view** (ADR 0019): the service `gridwright-3d` turns feeders, poles, high-voltage lines and the substation into 3D Tiles on real ground and lists what it assumed; the button "3D" shows them with the app's selection and study colours; clearance check of the conductors against the ground, streets and buildings in the view and in the chat (`check_clearances`, `/clearances`), with what would help. The store tells when its data has changed (`revision`) and reads feeders with what stands around them in one go (`surroundings`) | [29](29-3d-view.md), [00](00-folder-structure.md), [01](01-startup-and-configuration.md), [03](03-persistence-store-and-database.md), [05](05-map-overview-and-feeder-loading.md), [12](12-chat-turn-end-to-end.md), [14](14-agent-tools-and-specialists.md), [16](16-generative-ui-openui.md), [20](20-cli-and-mcp-server.md), [22](22-frontend-architecture.md), [27](27-gridwright-study-standalone.md) |
| 2026-12-26 | **CIM grid model and BDGD import** (ADR 0017): the hierarchy follows the IEC CIM (region > sub-region > substation > feeder, was circle > division > sub-division > …); substations with their equipment, high-voltage lines, low-voltage network, poles, loads per class and load curves are stored around the feeders (migration 0008, `.nahb` 1.3.0 `grid.json`, `/grid` routes, CIM RDF/XML, high-voltage lines on the map); the package `gridwright-etl` (ADR 0018) inspects, checks and loads data of any utility with one command, the first new source being the regulator's open database of Brazilian utilities, with `--replace` for a whole new network; designs, rules, place search and new substations follow the utility's own voltage and practice; studies use the network's frequency, load curves, customer counts and substation transformer | [00](00-folder-structure.md), [01](01-startup-and-configuration.md), [02](02-http-request-pipeline.md), [03](03-persistence-store-and-database.md), [04](04-hierarchy-management.md), [05](05-map-overview-and-feeder-loading.md), [08](08-feeder-design-and-builder.md), [09](09-geo-routing-and-geocoding.md), [12](12-chat-turn-end-to-end.md), [14](14-agent-tools-and-specialists.md), [16](16-generative-ui-openui.md), [17](17-knowledge-graph-rag-and-memory.md), [18](18-import-cyme-and-cim.md), [19](19-nahb-files-and-cim-export.md), [20](20-cli-and-mcp-server.md), [25](25-network-hierarchy-view-selection.md), [27](27-gridwright-study-standalone.md), [data-model.md](../data-model.md), [gridwright-etl](../../gridwright-etl/README.md) |
| 2026-12-20 | Voice review fixes, rounds 2 and 3. Round 2 (backend fixes finished): catalogue 2026.12.2, an exact code, name or alias of one feeder resolves at once before the strict rule, undo left out of the Whisper prompt, action values validated per action, the `/voice/status` error order. Round 3 (two reviewers ran the router on ~320 transcripts; catalogue 2026.12.3, 31 commands): a question ("Yes?") never confirms or rejects; zoom has a unit (`zoom.level` on the map, `zoom.percent` in the schematic, anything else to the chat); numbers must be one grammatical number; no feeder names in the Whisper prompt; a load-drop what-if and the rule planner's decrease words; spoken study names resolved to Gridwright Study ids with a fixed chat text and model per type; common phrasings; Roman numerals and spelled codes in feeder names; undo names the feeder on screen; the gated `say` without end punctuation; an example for every pattern | [28](28-voice-control.md), [voice-control.md](../voice-control.md) |
| 2026-12-20 | Voice control verified end to end (service, proxy, headless browser with a fake microphone) and the cross-part review fixes F1–F10: a confidence gate (an unreliable transcript may navigate or be typed but never confirms, cancels or chats: "Did you say ...?"), `/voice/status` `error` and Gridwright Voice `/health` `auth` / `loaded` (the fallback toast says why), a shared health client, `stop` flushed until the service closes (30 s), a strict feeder resolver (no more wrong "open feeder" on a misheard name), display names in `say`, `zoom to N percent`, browser speech routed through the catalogue in both modes, dictate-mode live writing (`LiveDraft`) and stale finals dropped after a send; `start.ps1` / `stop.ps1` Gridwright Voice block and the WebSocket's own API-key check documented; flow 28 now covers the browser and Gridwright Voice sides | [28](28-voice-control.md), [22](22-frontend-architecture.md), [12](12-chat-turn-end-to-end.md), [13](13-approvals-threads-and-attachments.md), [01](01-startup-and-configuration.md), [02](02-http-request-pipeline.md), [00](00-folder-structure.md), [architecture.md](../architecture.md), [agents.md](../AGENTS.md) |
| 2026-12-20 | Voice control (ADR 0014): the Gridwright Voice speech service (`gridwright-voice/`, port 8096) or the browser's speech API turns speech into text; `gridwright.voice` matches it against a command catalogue with the screen context and returns a decision (UI actions, a chat message, or a control); `/api/v1/voice/status`, `/commands`, `/route` and the `WS /voice/stream` proxy; six new UI actions; every chat message carries the screen context, which the agents see as a `Screen:` line; `start.ps1` starts the service | [28](28-voice-control.md), [12](12-chat-turn-end-to-end.md), [13](13-approvals-threads-and-attachments.md), [14](14-agent-tools-and-specialists.md), [22](22-frontend-architecture.md), [01](01-startup-and-configuration.md), [00](00-folder-structure.md) |
| 2026-12-17 | Everything in the chat renders through OpenUI (text, steps, follow-ups, footer, live activity); steps Claude Code style with type tags, IN / OUT on click and specialist steps nested; `/examples` as clickable cards; `start.ps1` no longer leaks local-mode variables into the next start | [01](01-startup-and-configuration.md), [12](12-chat-turn-end-to-end.md), [14](14-agent-tools-and-specialists.md), [16](16-generative-ui-openui.md), [22](22-frontend-architecture.md) |
| 2026-12-13 | Slash commands in the chat (type / for a menu; /help lists them) run tools at once without the AI model; follow-up suggestions now come from the study's result (apply, the next study, a battery for reverse flow ...) | [12](12-chat-turn-end-to-end.md), [14](14-agent-tools-and-specialists.md), [22](22-frontend-architecture.md) |
| 2026-12-13 | Gridwright Study phases 6-10 built in parallel: EV / load profiles, payback of recommendations, MAIFI, protection coordination (TCC), arc flash, motor starting, a year of energy, microgrids, whole-substation studies; PV / battery / generator are network device types and DER recommendations can be applied | [27](27-gridwright-study-standalone.md), [14](14-agent-tools-and-specialists.md), [22](22-frontend-architecture.md), [06](06-network-editing-and-undo.md), [11](11-validation-and-rulebook.md), [18](18-import-cyme-and-cim.md), [24](24-sld-diagram.md) |
| 2026-12-13 | Gridwright Study: one what-if can run several study types ("add 1 MW PV - are the breakers still adequate?"), one card per study; question catalogue `gridwright-study/docs/what-if-question-catalogue.xlsx` | [27](27-gridwright-study-standalone.md), [14](14-agent-tools-and-specialists.md), [16](16-generative-ui-openui.md) |
| 2026-12-13 | Gridwright Study phase 5: harmonics (THD against IEEE 519, capacitor resonance) and reliability (SAIFI/SAIDI, where to add fuses or reclosers, applied after approval) from the chat; every planned study type is implemented | [27](27-gridwright-study-standalone.md), [14](14-agent-tools-and-specialists.md), [22](22-frontend-architecture.md) |
| 2026-12-13 | `start.ps1` also starts the gridwright-vision service (port 8090, optional) and connects the app to it; `stop.ps1` stops it | [01](01-startup-and-configuration.md) |
| 2026-12-12 | Gridwright Study phase 4: CVR and regulator study, phase unbalance with lateral moves, compare card, apply a study recommendation to the stored feeder after approval (undoable); planner study intents run before the "move ... to" rule | [27](27-gridwright-study-standalone.md), [14](14-agent-tools-and-specialists.md), [13](13-approvals-threads-and-attachments.md) |
| 2026-12-12 | Gridwright Study phase 3: battery siting with containers and schedules, daily energy losses, N-1 contingencies from the chat; new `LineChart` card component | [27](27-gridwright-study-standalone.md), [16](16-generative-ui-openui.md), [14](14-agent-tools-and-specialists.md) |
| 2026-12-12 | `start.ps1`/`start.bat`/`stop.ps1`: one command starts Gridwright Study and the app; local mode when the database is unreachable | [01](01-startup-and-configuration.md) |
| 2026-12-12 | Gridwright Study phase 2: protection adequacy, capacitor placement and PV hosting capacity from the chat (and the built-in planner); study table in the map legend; "this feeder ..." questions use the active feeder | [27](27-gridwright-study-standalone.md), [14](14-agent-tools-and-specialists.md), [22](22-frontend-architecture.md) |
| 2026-12-12 | Gridwright Study phase 1: OpenDSS power flow, load growth and what-if (PV/battery at a place, load +N %, switching, reconductoring) through the `engineer` specialist and the built-in planner; study card; feeder coloured on the map with a legend; study violations in the findings panel; `?uiHook=1` test hook | [27](27-gridwright-study-standalone.md), [14](14-agent-tools-and-specialists.md), [22](22-frontend-architecture.md), [00](00-folder-structure.md) |
| 2026-12-11 | Gridwright Study service designed (`gridwright-study/`: OpenDSS studies, what-if DSL, overlays, engineer specialist, Playwright UI direction) | [27](27-gridwright-study-standalone.md), [00](00-folder-structure.md) |
| 2026-12-07 | "Built-in planner" can be picked in the composer's model menu (rule-based answers, no AI model) | [12](12-chat-turn-end-to-end.md), [22](22-frontend-architecture.md) |
| 2026-12-07 | OpenRouter out of credit (402) → same key retried with free models (`GRIDWRIGHT_LLM_FREE_MODELS`) | [15](15-llm-gateway.md) |
| 2026-12-07 | LLM providers: OpenRouter tried first by default, order configurable (`GRIDWRIGHT_LLM_PROVIDER_ORDER`) | [15](15-llm-gateway.md) |
| 2026-12-07 | Knowledge base: a first chat during the start-up build waits for it instead of building again | [17](17-knowledge-graph-rag-and-memory.md) |
| 2026-11-15 | Map toolbar centred on the whole map | [22](22-frontend-architecture.md) |
| 2026-11-15 | Search box and left edge chips (Network, Library, Properties, SLDs) no longer overlap | [22](22-frontend-architecture.md) |
| 2026-11-15 | Schematic toolbar: one Export menu (SVG, PNG, DXF, .nahb, import) instead of Export + `.nahb` | [22](22-frontend-architecture.md), [26](26-sld-editor-angular.md) |
| 2026-11-15 | `.nahb` files sealed with AES-256-GCM and a server key (ADR 0013); plain ZIPs refused; `gridwright nahb keygen/seal/unpack` | [00](00-folder-structure.md), [01](01-startup-and-configuration.md), [03](03-persistence-store-and-database.md), [19](19-nahb-files-and-cim-export.md), [20](20-cli-and-mcp-server.md) |
| 2026-11-15 | Auto layout no longer leaves an imported drawing's unlinked joints and bars behind | [24](24-sld-diagram.md) |
| 2026-11-15 | Export menus: GeoJSON and .nahb of the open or ticked feeders, import a .nahb file (map and Schematic toolbars) | [19](19-nahb-files-and-cim-export.md), [22](22-frontend-architecture.md) |
| 2026-11-15 | The app's Import an SLD reads platform drawings (PNG export, SVG, editor screenshots) exactly through the gridwright-vision service, sketches as before | [21](21-sld-sketch-import.md), [23](23-gridwright-vision-standalone.md) |
| 2026-11-14 | The SLD editor's PNG export carries its diagram (`iTXt` `gridplan.sld`); gridwright-vision reads it back exactly | [23](23-gridwright-vision-standalone.md), [26](26-sld-editor-angular.md) |
| 2026-11-14 | gridwright-vision exact readers (SVG stroke by stroke, clean renders by geometry), document-level accuracy, 63-feeder platform test set; the editor writes `N/O` / `BLOWN` state marks | [23](23-gridwright-vision-standalone.md), [26](26-sld-editor-angular.md) |
| 2026-11-13 | Chat speed: 3 s connect timeout, unreachable LLM servers skipped for 60 s, turn and call timing logs, time and model under each answer, a note when the built-in planner answered; hierarchy overview intent; place an unlocated substation by clicking the map | [12](12-chat-turn-end-to-end.md), [15](15-llm-gateway.md), [04](04-hierarchy-management.md) |
| 2026-11-13 | Chat composer redesign (agents chip + agent graph, model menu, timer); map drops drawn from the top device's point so they stay connected | [12](12-chat-turn-end-to-end.md), [05](05-map-overview-and-feeder-loading.md) |
| 2026-11-13 | Chat: model picker (Auto + configured models), live dictation, steps as checkpoints before the answer, follow-up suggestions, busy / unread badge on the collapsed Assistant tab; one "SLDs" chip with a preview strip for several SLD feeders | [12](12-chat-turn-end-to-end.md), [15](15-llm-gateway.md), [22](22-frontend-architecture.md) |
| 2026-11-13 | Re-centre button; collapsible bottom toolbar (Tools chip); contextual drawer tabs; one-line footer | [22](22-frontend-architecture.md) |
| 2026-11-13 | SLD feeder chips instead of side panes; contextual left chips (Library, Properties); styled tooltips app-wide; map toolbar no longer overlaps with the chat open | [22](22-frontend-architecture.md), [25](25-network-hierarchy-view-selection.md) |
| 2026-11-13 | Clicking a validation finding highlights its location on the map and in the SLD | [22](22-frontend-architecture.md) |
| 2026-11-13 | Map uses the SLD's toolbars (same tools and hotkeys, map Library in the drawer, view bar) | [22](22-frontend-architecture.md) |
| 2026-11-13 | SLD library and properties in the left drawer (Network / Library / Properties, two edge chips); map toolbar made of the editor's toolbar parts; device stacks drawn as connected drops from the line | [22](22-frontend-architecture.md), [05](05-map-overview-and-feeder-loading.md), [26](26-sld-editor-angular.md) |
| 2026-11-13 | Import any SLD (not only hand-drawn); unnamed imports named by date and time; feeder rename in the hierarchy; a new imported feeder is the only SLD selection; viewer panes lose Fit/Edit | [21](21-sld-sketch-import.md), [25](25-network-hierarchy-view-selection.md) |
| 2026-11-13 | Left drawer (Hierarchy / Properties, resizable) replaces the device popup; map tools bar (Tools chip); SLD editor tools in its bottom bar, info in the footer; overlapping map symbols spread apart; map settings extended (OSM raster default) | [22](22-frontend-architecture.md), [05](05-map-overview-and-feeder-loading.md), [25](25-network-hierarchy-view-selection.md) |
| 2026-11-13 | Map: devices from zoom 18, nodes from zoom 22, max zoom 24 | [05](05-map-overview-and-feeder-loading.md) |
| 2026-11-13 | Network hierarchy docked as a collapsible left panel; network tools rail removed (devices placed in the SLD editor); edge tabs no longer overlap | [25](25-network-hierarchy-view-selection.md), [22](22-frontend-architecture.md), [06](06-network-editing-and-undo.md), [00](00-folder-structure.md) |
| 2026-11-13 | SLD editor UI restored to the original sldeditor floating layout (user request); app toolbar folded into the editor's top bar | [26](26-sld-editor-angular.md), [24](24-sld-diagram.md) |
| 2026-11-12 | **SLD document 2.0** (ADR 0012): the Schematic view is the SLD editor (`ngx-sldeditor`, moved into `frontend/projects/`, `sld-editor/` removed); the diagram is the editor's `DiagramFile` with `ref`/`equipment`, rendered from the network and mapped back to network commands on save; equipment properties split into read-only nameplate and editable settings; migration 0007 and `.nahb` 1.2.0 (existing diagrams converted on read); gridwright-vision writes the same document; local accuracy measured | [24](24-sld-diagram.md), [26](26-sld-editor-angular.md), [23](23-gridwright-vision-standalone.md), [22](22-frontend-architecture.md), [00](00-folder-structure.md) |
| 2026-11-12 | `ngx-sldeditor`: English-only UI by default (language picker hidden, no browser/stored language detection), demo sample drawings translated, missing English symbol description added | [26](26-sld-editor-angular.md) |
| 2026-11-10 | New standalone Angular workspace `sld-editor/` (npm `ngx-sldeditor`): port of React sldeditor 0.33.1, same data model and rules, new docked design, fully configurable, viewer with live bindings | [26](26-sld-editor-angular.md), [00](00-folder-structure.md) |
| 2026-11-02 | SLD view always a clean SLD (automatic layout), never the uploaded drawing: approval stores `auto_layout`, diagrams over a drawing laid out again on read, `POST /sld/redraw`, `tidy_layout`, "As drawn" and the drawing toggle removed; the SLD over the drawing stays in the sketch review | [24](24-sld-diagram.md), [21](21-sld-sketch-import.md), [02](02-http-request-pipeline.md), [22](22-frontend-architecture.md), [00](00-folder-structure.md), [architecture-data-flow.md](../architecture-data-flow.md) |
| 2026-11-02 | Auto-complete on substation diagrams: feeder voltage from busbars, source added, upstream side left out, loops opened, voltage-matched transformers | [21](21-sld-sketch-import.md) |
| 2026-11-02 | Auto-complete repairs shorted devices, aligns the source voltage and adds DT fuses (feeder rules pass) | [21](21-sld-sketch-import.md) |
| 2026-11-02 | Hand-drawn SLD auto-complete: build the feeder without review (assumed lengths and loads, likeliest readings, loose parts joined at the nearest point), from the review footer or "Build automatically" on upload | [21](21-sld-sketch-import.md) |
| 2026-11-02 | Sketch review: "Accept N suggestions" shown only when some attribute is a suggestion with a value | [21](21-sld-sketch-import.md) |
| 2026-10-29 | Network Hierarchy panel configures what the map and the SLD draw: feeders grouped Map + SLD / Map only / SLD only (`has_map`/`has_sld` from `feeder_views`, `Store.network_extent`), per-view selections with tri-state ticks, SLD-only feeders kept off the map, several feeders per view (map devices for ≤ 20, multi-frame SLD canvas), SLD rendering made linear (model-geometry anchors, `sldJump` connector), chat collapses to the right; equipment picker no longer closes as it opens | [25](25-network-hierarchy-view-selection.md), [04](04-hierarchy-management.md), [05](05-map-overview-and-feeder-loading.md), [07](07-equipment-library-and-picker.md), [22](22-frontend-architecture.md), [24](24-sld-diagram.md), [00](00-folder-structure.md) |
| 2026-10-28 | Architecture and data-flow diagrams (Mermaid) from gridwright-vision to every consumer, with the hand-off gaps found (no vision import, `.nahb` import drops diagrams, underlay not served, no `lonlat`) | [architecture-data-flow.md](../architecture-data-flow.md), [00](00-folder-structure.md) |
| 2026-10-28 | SLD document separate from the network (`SLD-GRID` vs map `EPSG:4326`): auto layout, reconcile, sketch SLD over its drawing, `/feeders/{code}/sld` API, migration 0006 (`coordinate_system`, `sld_diagram`, `feeder.map_crs`, `node.schematic_*` dropped), `.nahb` 1.1.0, JointJS canvas replaces the MapLibre schematic | [00](00-folder-structure.md), [02](02-http-request-pipeline.md), [03](03-persistence-store-and-database.md), [05](05-map-overview-and-feeder-loading.md), [06](06-network-editing-and-undo.md), [08](08-feeder-design-and-builder.md), [19](19-nahb-files-and-cim-export.md), [21](21-sld-sketch-import.md), [22](22-frontend-architecture.md), [24](24-sld-diagram.md) |
| 2026-10-28 | gridwright-vision: `<name>.sld.json` over the drawing (`.underlay.jpg`), `gridwright-vision view`, batch fixes (OCR cache key, empty mask) | [23](23-gridwright-vision-standalone.md) |
| 2026-10-28 | Google Gemini provider (AI Studio): per-role model lists, per-model rate-limit fallback, tried before OpenRouter | [15](15-llm-gateway.md) |
| 2026-10-24 | New standalone project `gridwright-vision/` (SLD image → `network.schema.json`, accuracy-first pipeline) | [00](00-folder-structure.md), [23](23-gridwright-vision-standalone.md) |
| 2026-10-19 | `gridwright sketch fetch-samples` and `sketch convert` (sample SLDs, batch conversion to unreviewed `.nahb`) | [00](00-folder-structure.md), [20](20-cli-and-mcp-server.md), [21](21-sld-sketch-import.md) |
| 2026-10-19 | Flow docs created: 23 docs covering every feature, verified against the code | all |
