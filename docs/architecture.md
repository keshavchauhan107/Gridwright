# Architecture

This page describes what is built. For a
code-level, step-by-step walkthrough of every feature, see the [flow docs](flows/README.md). For the data flow from an
SLD image (gridwright-vision or the sketch import) to every part of the platform, in Mermaid diagrams, see
[architecture-data-flow.md](architecture-data-flow.md).

## Big picture

```
 Angular UI (MapLibre map + SLD editor · chat + OpenUI cards · mic: voice control)      External MCP clients
        │  REST + Server-Sent Events + one WebSocket (voice)                            │ MCP (stdio / HTTP)
        ▼                                                                               ▼
 FastAPI ── api/v1 (system, hierarchy, feeders, equipment, files, rules, sld, studies, scenes, voice; chat, geo, knowledge, sketches)
        │
        ├── agents/   LangGraph turn graph ─▶ supervisor + specialists (LLM gateway)  or  rule planner
        │             tools · skills · threads (per-chat memory) · approvals · genui (OpenUI cards)
        ├── voice/    screen context (what is on screen, sent with every message) · command catalogue · router ·
        │             WebSocket proxy to Gridwright Voice · voice agent (an LLM with view and drawing tools)  (ADR 0014, 0016)
        ├── services/ hierarchy · network (commands, undo, build, validate, load flow) · equipment · geojson ·
        │             clients for the standalone services (gridwright-study, -vision, -voice, -3d)
        ├── design/   FeederDesignSpec ─▶ deterministic builder
        ├── rules/    rule book (rulebook.yaml ─▶ DB) · rule engine (engineering, CIM, CIM-practice rules) ── analysis/ load flow
        ├── sld/      single-line diagram document (the editor's DiagramFile), rendered from the network      (ADR 0012)
        ├── cim/      IEC CIM ontology (IEC 61970-301, IEC 61968-11) · mapping · CIM view of a feeder and of the grid
        ├── knowledge/ corpus (incl. CIM classes) · embeddings · typed knowledge graph · Graph RAG · memory
        ├── geo/      CRS · OSM (Nominatim, OSRM, Overpass) · local gazetteer · polylines
        ├── importers/ CYME databases · CIM terminal exports
        ├── domain/   pure model: hierarchy, network, grid (substations, HV, LV, poles), equipment, commands, graph
        └── store/    port ─▶ MemoryStore (sealed .nahb workspace, dev) | PostgresStore + PostgresThreadStore
                      (one configurable schema holds networks, equipment, chats, memory, knowledge graph)

 Standalone services (own folders, own virtualenvs, no imports from gridwright; started by start.ps1):
   gridwright-study/ :8095  OpenDSS studies and what-if scenarios with map overlays        (flow 27)
   gridwright-vision/ :8090  exact reading of platform SLD drawings, optional               (flow 23)
   gridwright-voice/ :8096  speech to text and spoken replies (Silero VAD, Smart Turn, faster-whisper, Supertonic), optional; without it the
                      browser's Web Speech API is used                                 (flow 28, ADR 0014)
   gridwright-3d/ :8097  3D Tiles scenes of feeders, poles and substations on real ground, clearance check, optional;
                      without it there is no 3D view                                   (flow 29, ADR 0019)

 Command-line tool (own folder and virtualenv, uses the backend as a library; the app never calls it):
   gridwright-etl/          reads, checks and loads network data: BDGD, CYME, CIM, .nahb     (flow 18, ADR 0018)
```

Dependencies point inwards. The domain layer has no I/O; agents only act through typed tools; every
network change is an edit command with an inverse, so it is auditable and undoable. The standalone services only
compute (studies, image reading, speech, 3D scenes); what a result or a sentence means is decided in the main app.

## A chat turn

1. The UI uploads any photos (`POST /chat/attachments`), then posts the message with their ids and the **screen
   context** (`ScreenContext`: view, active feeder, selection, open panels, map camera, SLD state, study overlay;
   [voice-control.md §4](voice-control.md)), and reads the SSE stream. A spoken command reaches the same endpoint
   when the voice router decides it is a chat request.
2. `prepare` loads the thread, appends the message with its photos, adds the rolling summary, working
   entities, recalled long-term memories and one compact `Screen: {...}` line (at most 600 characters) to the
   context. Only this turn's photos go to the model, as image parts. Only the active feeder is kept in the thread.
3. `llm_agent` (when keys exist) runs the supervisor: it writes a todo plan, delegates steps to the
   hierarchy, designer, validator, analyst or engineer specialist, each with its own prompt and tool allow-list.
   On LLM failure the turn falls back to `rule_agent`, the deterministic planner.
4. Tools call services; destructive tools return a pending action that the user approves in the UI (or by saying
   "confirm" / "reject").
5. Each successful tool result also becomes an OpenUI card (`agents/genui`); an LLM answer may add its own
   fenced `openui-lang` block, which is moved out of the text.
6. `finalize` stores the answer with its tool steps, UI actions and generative UI programs (focus feeder, show route, findings),
   summarises old history when the thread grows, and refreshes the knowledge index if networks changed.

## A spoken command

1. The composer's mic streams 16 kHz PCM over `WS /api/v1/voice/stream`; the main app proxies it to Gridwright Voice,
   which returns `final` transcripts with their confidence. Without Gridwright Voice the browser's Web Speech API
   transcribes and the browser posts the text to `POST /api/v1/voice/route`.
2. The **voice agent** ([voice-agent.md](voice-agent.md)) answers every utterance: a model hears the audio at the end of
   speech, a second one reads the transcript, and both can only call checked tools, for the view (show, select, zoom,
   properties) and for drawing (add, connect, change, remove, undo). A drawing step is a batch of network commands and
   one history record; a change to existing equipment is read back first. Questions about the feeder are answered from facts
   that code reads off the network (`find`); only for what no record can tell does the model get a picture of the map, the
   diagram or what the user shows to the camera (`look`, `POST /voice/look`). A drawing on paper goes from the camera to the
   sketch import.
   The **voice router** matches the text against the YAML command catalogue (38 commands, deterministic, about 0.1 ms).
   It decides alone when no model is configured, and before the model for exact commands in `cost_saver`. Requests for
   the planner go to the chat turn as typed text; an unreliable transcript may not confirm, cancel or chat.
3. The browser applies the decision: UI actions at once (views, panels, zoom, overlays), chat requests through the
   normal turn (so planning and studies keep steps, approvals and undo), controls (stop, cancel, confirm,
   reject, dictation, new chat, help). Details: [voice-control.md](voice-control.md), [flow 28](flows/28-voice-control.md).

## Key decisions

| ADR | Decision |
|---|---|
| [0001](adr/0001-cyme-compatible-model.md) | Keep the CYME section/device model |
| [0002](adr/0002-nahb-zip-container.md) | `.nahb` is a ZIP of JSON with a manifest and checksums |
| [0003](adr/0003-llm-plans-code-builds.md) | The LLM plans, deterministic code builds and validates |
| [0004](adr/0004-repository-layout.md) | One repository: platform at the root, CYME training data in `training data/`, earlier prototype removed |
| [0005](adr/0005-store-port.md) | A store port with a `.nahb` workspace adapter and a PostgreSQL adapter |
| [0006](adr/0006-openui-generative-ui.md) | Generative UI in chat with OpenUI; cards built from tool results by code |
| [0007](adr/0007-database-system-of-record-and-cim.md) | One PostgreSQL schema is the system of record; IEC CIM is the network ontology |
| [0008](adr/0008-openui-chat-interface-and-photos.md) | Chat structured like OpenUI's AgentInterface; photo attachments sent to the planner model |
| [0009](adr/0009-rulebook-as-data-and-cim-reference-feeders.md) | The rule book is versioned data in the database; every validation is recorded; CIM reference feeders are training data |
| [0010](adr/0010-hand-drawn-sld-import.md) | Hand-drawn SLDs become networks through a reviewed intermediate representation (vision model for symbols, geometry for wires) |
| [0011](adr/0011-sld-diagram-document.md) | The single-line diagram is a separate document (`sld.schema.json`, coordinate system `SLD-GRID`, table `sld_diagram`), reconciled with the network; drawn with JointJS (document model superseded by 0012) |
| [0012](adr/0012-sld-editor-document-and-equipment-properties.md) | The SLD is the editor's `DiagramFile` with `ref`/`equipment`; edits in the editor map to network commands; device properties come from the equipment library (nameplate read-only, settings editable) |
| [0013](adr/0013-sealed-nahb-files.md) | `.nahb` files are sealed with AES-256-GCM under a server key; plain ZIPs are refused; `gridwright nahb keygen/seal/unpack` |
| [0014](adr/0014-voice-control-gridwright-voice.md) | Voice control through a separate speech service (Gridwright Voice: Silero VAD + faster-whisper, no language model) and a deterministic command catalogue in the main app; a structured screen context instead of screenshots; mutations always through the chat turn; the browser's Web Speech API as fallback |
| [0015](adr/0015-sqlite-default-database.md) | SQLite is the default database (`backend/var/gridwright.db`, nothing to install); PostgreSQL stays supported with the same models and queries; new migrations must run on both |
| [0016](adr/0016-llm-voice-agent.md) | A language model in front of every spoken request, on free models; the command catalogue is its fallback and saves requests; single drawing steps change the network directly, with read-back and undo |
| [0017](adr/0017-cim-grid-model-and-bdgd-import.md) | The hierarchy uses the CIM levels region > sub-region > substation > feeder; the grid around the feeders is stored as its own records; networks come from the open BDGD |
| [0018](adr/0018-gridwright-etl.md) | Imports are a package of their own, `gridwright-etl`: one adapter per source, shared checks and loading; the platform is its library |
| [0019](adr/0019-3d-view-own-layer-in-maplibre.md) | The 3D view is an own WebGL layer in MapLibre; a separate service turns the network into 3D Tiles and lists what it assumed |

## Phase status

| Phase | Status |
|---|---|
| 0. Discovery | Done: MDB analysis, design-profile extractor |
| 1. Foundation | Done: domain, CYME importer, `.nahb`, PostgreSQL schema, API, CLI |
| 2. Domain core | Done: graph, edit commands + undo, 26 rules, builder, REST editing API; single-line diagram document with automatic layout and reconciliation (2026-10-28, ADR 0011) |
| 3. Agents | Done: OpenRouter key pool, LangGraph supervisor + 4 specialists, tools, skills, thread memory, SSE chat, approvals, MCP server, rule-based fallback |
| 4. Frontend | Done: MapLibre map, single-line diagram view (the SLD editor `ngx-sldeditor`: editing the drawing edits the network; equipment properties with read-only nameplate and editable settings) with a right-side network tools rail (6 groups, 19 modelled tools, equipment picker), chat panel, layers, findings |
| 5. Geo intelligence | Done: Nominatim, OSRM road routing, Overpass roads, local gazetteer, GEO rules |
| 6. Knowledge & Graph RAG | Done: corpus, hashing or API embeddings, knowledge graph, hybrid retrieval, feeder archetypes, long-term memory |
| 7. Analysis | Done: unbalanced radial load flow, VD-001/LOAD-001, bill of quantities. CYME export not started (open question) |
| 9. Hand-drawn SLD import | Done (2026-10-15): preprocessing, vision-model symbols + traced wires, IR with confirmed/proposed connections, review panel, SKETCH rules, CIM RDF/XML, migration 0004. Accuracy on real drawings not yet measured |
| 8. Hardening | Partly done: API keys, rate limiting, security headers, request ids, structured logs, agent evals, browser e2e. Not done: RBAC/JWT, OpenTelemetry, chat threads and memories in PostgreSQL |
| CIM grid model and BDGD import | Done (2026-12-26, ADR 0017, [guide](../gridwright-etl/docs/bdgd.md)): hierarchy by CIM levels, substations, HV and LV network, poles, loads and curves; `gridwright-etl` (ADR 0018) with one pipeline for every source |
| 3D view | Done (2026-12-28, ADR 0019 and 0020, flow 29): scenes of feeders, low voltage, high-voltage lines and the substation on real ground, study colours, planned feeders, clearance check. Photographed places as Gaussian splats under the model, placed with matched points ([guide](../gridwright-3d/docs/captures.md)) |
| Gridwright Study | Done (2026-12-13, flow 27): OpenDSS studies and what-if scenarios through the engineer specialist and the built-in planner |
| Voice control V1 | Done and verified (2026-12-20, ADR 0014, flow 28): Gridwright Voice service, `gridwright.voice`, screen context on every message, frontend voice feature; review fixes F1–F10 (confidence gate, status `error`, stop flush, strict feeder resolver). |
| Voice agent V4 | V4.1 gateway, V4.2 app control, V4.3 drawing by voice, V4.4 questions, dependent steps and a look at the screen, V4.5 the camera and V4.6 a spoken conversation done (2026-12-28, ADR 0016, [voice-agent.md](voice-agent.md) with what was measured and what was not yet). Not started: spoken replies |

## Known limitations

- Chat threads and long-term memories are stored in JSON files even when PostgreSQL is configured.
- The hashing embedder is lexical; set `GRIDWRIGHT_EMBEDDING_MODEL` to an OpenAI-compatible embedding model
  for semantic retrieval.
- Public OSM services are rate-limited; point `GRIDWRIGHT_NOMINATIM_URL` and `GRIDWRIGHT_OSRM_URL` at self-hosted
  instances for production.
- Speech recognition runs on the CPU here (no NVIDIA GPU): with the default `small` model the user waits about 3 s
  after each command; `GRIDWRIGHT_VOICE_MODEL=base` halves that (measured, [voice-control.md §8](voice-control.md)).
  Accuracy on real voices, Hindi and Hinglish is not yet measured (synthetic speech only).

## Hand-drawn SLD import

```
upload (PNG/JPEG/WebP/PDF) ─▶ preprocess (OpenCV) ─▶ symbols + text (vision model) ─┐
                                                └▶ wires, junctions, crossings (skeleton graph) ─┤
                                                         fusion ─▶ IR (terminals, nodes, connection status)
     review panel ◀─ sketch rules + feeder rules ◀─ interpret (deterministic) ◀─ library matching
          │ corrections (typed, stored) ─▶ new IR revision
          └ approve ─▶ feeder (edit-command history, validation run) ─▶ CIM view / RDF/XML
```

Details: [docs/sld-sketch-import.md](sld-sketch-import.md), [ADR 0010](adr/0010-hand-drawn-sld-import.md).
