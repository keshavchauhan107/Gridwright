# Folder structure

> Part of the [flow docs](README.md). Last verified against the code: 2026-10-19.

An annotated map of the repository: what lives where, which flow doc explains it, how the Python packages
depend on each other, and where new code belongs. Read this first; then follow the links into the feature docs.

Contents:

1. [Top level](#1-top-level)
2. [Backend package `gridwright`](#2-backend-package-gridwright)
3. [Layering rule and dependency direction](#3-layering-rule-and-dependency-direction)
4. [Backend tests](#4-backend-tests)
5. [Frontend](#5-frontend)
6. [Documentation](#6-documentation)
7. [Where do I put new code?](#7-where-do-i-put-new-code)
8. [Feature to files matrix](#8-feature-to-files-matrix)
9. [Change history](#9-change-history)

---

## 1. Top level

```
gridwright/                      repository root (ADR 0004)
├── backend/                     Python 3 service: FastAPI + LangGraph, package `gridwright` (uv project)
│   ├── pyproject.toml           dependencies, `gridwright` console script (gridwright.cli:app), ruff/mypy/pytest config and markers
│   ├── uv.lock                  locked dependency versions (CI runs `uv sync --locked`)
│   ├── alembic.ini              Alembic CLI config; migrations live in src/gridwright/db/migrations
│   ├── README.md                pointer to the root README and docs/architecture.md
│   ├── src/gridwright/            the application package (section 2)
│   ├── tests/                   unit, integration, e2e and eval suites (section 4)
│   ├── var/                     database-less dev workspace (git-ignored *.nahb), see below
│   ├── secrets/                 API key files; git-ignored, never committed or opened by docs
│   └── .env                     local settings (git-ignored); copy from ../.env.example
├── frontend/                    Angular 21 single-page app (zoneless, signals) + MapLibre GL (section 5), and the SLD
│                                editor library projects/ngx-sldeditor (npm `ngx-sldeditor`) [26]
├── gridwright-vision/                  standalone project (own uv env ~/.venvs/gridwright-vision, package `gridwright_vision`, CLI `gridwright_vision`):
│                                SLD image → network.schema.json; no dependency on backend/ [23]
│   ├── src/gridwright_vision/           image, ink (Set-of-Mark marks), recognise (VLM ensemble), wires, topology, verify
│   │                            (critics), build, sld (SLD document over the drawing), view (`gridwright-vision view` HTML),
│   │                            validate, evaluate, synth, cli, api, vlm/ (client, prompts), schema/network.schema.json,
│   │                            schema/sld.schema.json, schema/sld-symbols.json (vendored copies, drift-tested);
│   │                            ACCURACY.md (local accuracy, 2026-11-12)
│   └── tests/                   synthetic end-to-end tests with an oracle model, client and API tests
├── gridwright-study/                  standalone project (own uv env ~/.venvs/gridwright-study, package `gridwright_study`, CLI `gridwright_study`,
│                                port 8095): OpenDSS studies + what-if scenarios + map overlays; no dependency on backend/ [27]
│   ├── src/gridwright_study/           core/ (feeder, export, engine, scenario, netedit, timeseries, violations, overlay, tables);
│   │                            studies/<study_type>/ one folder per study (powerflow, load_growth, der_impact,
│   │                            protection_adequacy, capacitor_placement, hosting_capacity, bess_siting,
│   │                            losses_energy, contingency_n1, voltage_regulation, unbalance) + runner.py;
│   │                            api, mcp_server, cli, jobs, results, digest, catalogue, platform
│   ├── .claude/                 CLAUDE.md, agents (5), commands (5), settings; .mcp.json (gridwright_study, gridwright, playwright)
│   ├── docs/ · prompts/         architecture, contracts (JSON Schemas), studies, mapping, ADRs; engineer/narrator/UI prompts
│   ├── schema/ · defaults/      vendored network/equipment schemas (drift-tested); assumptions.yaml
│   └── tests/ · tools/          39 tests + fixture feeder; export_platform_feeders.py, ui_walkthrough.py
├── gridwright-etl/                    command that reads, checks and loads a utility's network data (own uv env, package
│                                `gridwright_etl`, CLI `gridwright-etl`; ADR 0018). Uses backend/ as a library; the app never
│                                imports it [18]
│   ├── src/gridwright_etl/      cli (sources, inspect, run), pipeline, model (SourceAdapter, Extract), check (consistency,
│   │                            coverage, rule book), load (.nahb, database), gis (VectorSource, TableSource), elevation,
│   │                            naming, selection, settings
│   ├── src/gridwright_etl/sources/   list of adapters; cyme.py, cim.py, nahb.py; bdgd/: importer (616), network (812: trace
│   │                            a feeder, split false loops), grid (435), equipment, fuses, loads, codes
│   └── docs/ · tests/ · tools/  bdgd.md, adding-a-source.md; made-up test network; backend_fixture.py
├── gridwright-voice/                  standalone project (own uv env ~/.venvs/gridwright-voice, package `gridwright_voice`, CLI `gridwright_voice`,
│                                port 8096): speech to text for voice control (Silero VAD + faster-whisper); no language
│                                model and no dependency on backend/ (ADR 0014, docs/voice-control.md) [28]
│   ├── src/gridwright_voice/           api (/health with `auth` + `loaded`, /v1/models, /v1/audio/transcriptions, WS /v1/stream),
│   │                            session (Segmenter, StreamSession), stt (faster-whisper, SttRunner, FakeStt; models
│   │                            loaded cache-first), vad (Silero, energy), audio, events, errors, logging, client,
│   │                            cli, config
│   ├── .claude/                 CLAUDE.md (code map), settings
│   ├── docs/                    architecture, api, models (measured latencies), tech-stack, service-names, roadmap,
│   │                            coding-standards, integration/main-app.md (hand-off to the main app), adr/0001,
│   │                            contracts/ (stream-events.schema.json, transcription.schema.json)
│   ├── tools/                   make_samples.ps1 (synthetic speech), vocabulary.py, smoke_stream.py, ab_bias.py
│   └── tests/                   176 tests (FakeStt, synthetic audio; segmenter, VAD, session, API, contracts with
│                                drift checks, live server) + 4 real-model tests behind GRIDWRIGHT_VOICE_TEST_REAL=1
├── gridwright-relay/                  standalone project (own uv env ~/.venvs/gridwright-relay, package `gridwright_relay`, port 8098):
│                                optional inference router with shared quota pools and queues; off unless started with -Relay [15]
├── CLAUDE.md · AGENTS.md        project rules for Claude Code and Codex; skills and agents in .claude/, .agents/ and .codex/;
│                                MCP servers in .mcp.json
├── gridwright-3d/                     standalone project (own uv env ~/.venvs/gridwright-3d, package `gridwright_3d`, CLI `gridwright-3d`,
│                                port 8097): network → 3D Tiles scenes on real ground, clearance check; no dependency on
│                                backend/ (ADR 0019) [29]
│   ├── src/gridwright_3d/       model (scene request), assemble (network → scene; circuits, supports, rigging,
│   │                            transmission, fittings, yard), parts/ (shapes), tiles + gltf, terrain, clearance +
│   │                            surroundings + reports, store + jobs, api, cli, config; captures/ (photographed places:
│   │                            file formats, upright, ground, tiles, place, photos → splats) (ADR 0020)
│   ├── defaults/ · assets/      construction.yaml (construction rules with sources); library.yaml (shapes, licences)
│   ├── docs/ · tools/           api.md, tiles.md, contracts/scene-request.schema.json; contracts.py writes that schema
│   └── tests/                   285 tests with a made-up street ("Riverside"), no internet; browser_fixture.py writes the
│                                sample tile for the frontend's tests
├── docs/                        architecture, agents, data model, .nahb format, rule book, ADRs, flows (section 6)
│   └── flows/                   this documentation set, one file per feature (start at README.md)
├── knowledge/
│   └── design_profile.json      construction practice learned from NET.mdb (envelopes, typical equipment); regenerated
│                                by `gridwright profile`, never hand-edited (knowledge/profile.py)
├── training data/               source data the app learns from and seeds itself with (git-ignored *.mdb)
│   ├── EQP.mdb                  CYME equipment library (~5 MB, Microsoft Access)
│   ├── NET.mdb                  CYME networks, 63 feeders (~106 MB, Microsoft Access)
│   └── CIM/                     IEC CIM terminal export of 65 reference feeders (~383 MB of CSV):
│                                combined.csv, connectivity.csv, asset_properties.csv, geometry.csv, links.txt
├── README.md                    what Gridwright is, quick start, connectors, where the docs are
├── .env.example                 every GRIDWRIGHT_* variable with comments (copy to backend/.env)
├── .gitignore                   Python caches, node_modules, frontend/dist, .env*, backend/secrets/, *.nahb, *.mdb, *.accdb
└── .github/workflows/ci.yml     CI, one job each: backend (ruff, mypy, pytest -m "not e2e" with coverage), study,
                                 vision, voice, relay, etl, scenes (gridwright-3d), frontend (build, type checks, npm run
                                 test:all) and browser (tests/e2e in Chrome against the frontend job's build)
```

Not shown and not documented: tool caches and build output (`.venv`, `.mypy_cache`, `.ruff_cache`,
`.pytest_cache`, `__pycache__`, `frontend/node_modules`, `frontend/.angular`). `frontend/dist` is build output
too, but it matters at run time: FastAPI serves the app from it (see [22](22-frontend-architecture.md)).

### backend/var: the database-less workspace

Used only when `GRIDWRIGHT_DATABASE_URL` is unset ([03](03-persistence-store-and-database.md)). All paths derive
from `GRIDWRIGHT_WORKSPACE_FILE` (default `backend/var/workspace.nahb`) in
[services/extensions.py:58](../../backend/src/gridwright/services/extensions.py#L58).

| Path | Written by | Content |
|---|---|---|
| `workspace.nahb` | `MemoryStore` autosave | hierarchy, every feeder network, equipment library (a `.nahb` ZIP, [19](19-nahb-files-and-cim-export.md)) |
| `threads.json` | `FileThreadStore` | chat threads, messages, pending approvals ([13](13-approvals-threads-and-attachments.md)) |
| `memories.json` | `FileKnowledgeRepository` | long-term memories ([17](17-knowledge-graph-rag-and-memory.md)); created on first `remember` |
| `attachments/` | `FileAttachmentStore` | uploaded chat photos ([13](13-approvals-threads-and-attachments.md)); created on first upload |
| `sketches/` | `FileSketchStore` | hand-drawn SLD jobs, files, IR revisions ([21](21-sld-sketch-import.md)); created on first upload |
| `server.log` | the developer's own shell redirect | server output; not written by the app itself |

With a database, nothing is read from or written to `backend/var`; `gridwright db import-files` moves an existing
workspace into the database once ([services/file_migration.py](../../backend/src/gridwright/services/file_migration.py)).

### backend/secrets

Holds key files referenced by `GRIDWRIGHT_OPENROUTER_API_KEYS_FILE` / `GRIDWRIGHT_HUGGINGFACE_API_KEYS_FILE` /
`GRIDWRIGHT_GEMINI_API_KEYS_FILE` and the `.nahb` encryption keys `GRIDWRIGHT_NAHB_KEYS_FILE` (`nahb_keys.txt`, written by
`gridwright nahb keygen`, ADR 0013; must be backed up, every `.nahb` file is unreadable without it) (paths relative to
`backend/`). The folder is listed in `.gitignore` (`backend/secrets/`). Do not open, copy or quote it;
refer to the settings by name ([15](15-llm-gateway.md), [01](01-startup-and-configuration.md)).

---

## 2. Backend package `gridwright`

Every module, with what it contains and the flow doc that explains it. `(n)` is the line count. Non-Python data
files shipped inside the package are listed too.

```
backend/src/gridwright/
├── __init__.py (3)              package docstring and __version__
├── main.py (119)                create_app(): FastAPI factory, lifespan (build services → DB prepare → rule-book sync →
│                                seed → profile → CIM reference → extensions), middleware, routers, SPA mount     [01] [02]
├── config.py (195)              Settings (pydantic-settings, every field = GRIDWRIGHT_<NAME>), key-file merging,
│                                get_settings() (cached)                                                           [01]
├── cli.py (611)                 Typer CLI `gridwright`: serve, import-cyme, import-cim, rulebook list/export/sync,
│                                profile, db upgrade/status/import-files, schemas, inspect, mcp, sketch read/eval   [20]
├── mcp_server.py (66)           build_mcp_server(): exposes the agent tools over MCP (stdio or streamable HTTP);
│                                approval-gated tools (deletions) are not exposed                                   [20]
│
├── core/                        cross-cutting primitives, no dependencies on other gridwright packages
│   ├── errors.py (47)           GridPlanError hierarchy: NotFound, Conflict, ValidationFailed, FileFormat,
│   │                            SourceData, DependencyUnavailable (mapped to HTTP problem details)                 [02]
│   └── logging.py (48)          configure_logging(), get_logger(): structlog over stdlib logging                    [01]
│
├── domain/                      pure model, no I/O (Pydantic models + algorithms)
│   ├── enums.py (193)           DeviceType, Phase, DeviceLocation, SwitchState, EquipmentType, NetworkMode,
│   │                            DesignStatus, HierarchyLevel; values mirror CYME 9.0 codes (.cyme_code)       [06] [18]
│   ├── hierarchy.py (133)       Region > SubRegion > Substation > Feeder entities, Hierarchy container  [04]
│   ├── network.py (201)         FeederNetwork: Node, Section, Device, CustomerLoad, Source, SourceImpedance
│   │                            (CYME section/device structure, ADR 0001)                                       [06]
│   ├── grid.py (280)            GridModel around the feeders: Structure, PowerTransformer, SubstationEquipment, HvLine,
│   │                            HvSegment, LvSegment, LvLoad, LoadProfile (ADR 0017)                             [18] [19]
│   ├── equipment.py (88)        Equipment (typed key ratings + params + raw), EquipmentLibrary                     [07]
│   ├── geometry.py (25)         haversine_m(), polyline_length_m() on WGS84 lon/lat                                 [08] [09]
│   ├── graph.py (175)           NetworkGraph: energised radial tree from the head (open switches cut edges),
│   │                            TreeEdge, downstream sets; used by rules, layout, load flow                   [10] [11]
│   └── commands.py (340)        typed edit commands (AddNode … SetHead, Restore), Editor, apply_batch() (atomic,
│                                returns inverses for undo), parse_commands()                                      [06]
│
├── design/                      deterministic feeder construction (ADR 0003: the LLM plans, code builds)
│   ├── spec.py (66)             FeederDesignSpec, Construction, DtStrategy, TieSpec: the design brief                [08]
│   └── builder.py (539)         build_feeder(): spec → complete network as commands; bill_of_quantities(),
│                                next_feeder_code()                                                                  [08]
│
├── analysis/
│   └── loadflow.py (187)        run_load_flow(): unbalanced radial backward/forward sweep, LoadFlowResult              [10]
│
├── sld/                         SLD document 2.0 = the editor's DiagramFile + ref/equipment (ADR 0012)
│   ├── document.py              DiagramFile models, symbol catalogue, transform, kind tables, ids, refs             [24]
│   ├── symbols.json             vendored docs/nahb-schema/sld-symbols.json (drift-tested)                          [24]
│   ├── content.py               drawn devices and the fields rendered from the library (name, state, params)       [24]
│   ├── layout.py                auto_layout(): busbars, device strings, loops, islands; pins on the 10-unit grid    [24]
│   ├── render.py                render()/relayout()/refresh(): network → diagram, reconciliation, 1.0 conversion   [24]
│   ├── sync.py                  plan()/annotate(): diagram edits → network commands                                 [24]
│   └── geometry.py              diagram_from_geometry(): drawn positions and traced routes (sketch import)          [24] [21]
│
├── geo/
│   ├── crs.py (83)              CoordinateTransformer: CYME Lambert Conformal Conic (India) → WGS84                   [18]
│   ├── osm.py (271)             GeoService: Nominatim/Photon geocoding, OSRM routing, Overpass roads; TTL cache,
│   │                            rate spacing, straight-line fallback; Place, Route                                [09]
│   ├── gazetteer.py (67)        make_gazetteer(): offline place lookup from substations/feeders in the store          [09]
│   └── polyline.py (66)         Polyline: measure, interpolate, cut, offset (used to place equipment along a route)    [08]
│
├── rules/                       validation engine; rule logic in code, metadata in the rule book (ADR 0009)
│   ├── base.py (212)            Severity, Finding, RuleParams, RuleContext, Rule, @rule registry, helpers             [11]
│   ├── checks.py (549)          core rules TOPO-, TIE-, PH-, VOLT-, PROT-, EQP-, LOAD-, ENV-, VD-, GEO-, NAME-        [11]
│   ├── cim.py (165)             CIM conformance rules CIM-001..009 over the CIM view of a feeder                      [11]
│   ├── cim_practice.py (316)    rules from the CIM reference feeders: TOPO-007/008, PROT-005/006, EQP-003/004,
│   │                            CAP-001/002, DER-001, CIM-010                                                       [11]
│   ├── engine.py (162)          validate(), validate_hierarchy(), catalogue(), ValidationReport, RuleInfo            [11]
│   ├── rulebook.py (158)        RuleDefinition, Rulebook, parse_rulebook(), builtin_rulebook()                       [11]
│   ├── rulebook.yaml            built-in rule book: titles, severities, statements, parameters, references             [11]
│   ├── rulebook_doc.py (121)    render/replace the generated catalogue section of docs/rulebook.md                    [11]
│   └── repository.py (206)      RulebookRepository / ValidationRunRepository ports + in-memory adapters, merge(),
│                                apply_patch(), RulePatch, RuleChange, ValidationRun                               [11]
│
├── cim/                         IEC CIM (IEC 61970 / 61968) ontology and export
│   ├── ontology.py (712)        CimClass, Association, cim_classes(), is_a(): the CIM subset for distribution networks [19] [17]
│   ├── mapping.py (435)         feeder_to_cim(): CimModel of a feeder (nodes, terminals, AssetInfo, Location, …), mrid() [19]
│   ├── grid.py (367)            grid_to_cim(): substations, HV and LV network, poles and loads as CIM objects         [19]
│   └── export_rdf.py (233)      feeder_to_rdf(): CIM RDF/XML (CIMXML), check_export()                                  [19]
│
├── formats/nahb/                the native `.nahb` file (ADR 0002, ADR 0013, docs/nahb-format.md)
│   ├── __init__.py (57)         public API re-exports, json_schemas() (docs/nahb-schema/*.schema.json)                  [19]
│   ├── models.py (94)           Manifest, EntryInfo, NahbDocument, MIMETYPE (inner), MEDIA_TYPE (download)            [19]
│   ├── crypto.py (182)          sealed container: NahbKeyring, seal()/unseal() (AES-256-GCM, NAHB header)        [19] [03]
│   └── codec.py (307)           write_nahb()/nahb_bytes() (deterministic inner ZIP, then sealed), read_nahb()/
│                                read_manifest() via open_inner() + ReadLimits (zip-bomb, traversal, checksums)     [19] [03]
│
├── importers/
│   ├── cyme/                    CYME (CYMDIST) Access databases
│   │   ├── __init__.py (65)     import_cyme(), import_cyme_sources(), CymeImportResult                                 [18]
│   │   ├── source.py (100)      TableSource port, InMemorySource, AccessOdbcSource (Access ODBC driver)               [18]
│   │   ├── equipment.py (291)   EQP.mdb → EquipmentLibrary (equipment_from_row, import_equipment)                      [18] [07]
│   │   ├── network.py (565)     NET.mdb → hierarchy + FeederNetwork (CymeNetworkImporter)                              [18]
│   │   └── naming.py (63)       feeder-id parsing, substation canonical names, voltage parsing                         [18] [04]
│   ├── report.py (56)           ImportReport, ImportIssue, IssueSeverity: explainable data-quality findings           [18]
│   └── cim/                     IEC CIM terminal export (training data/CIM)
│       ├── __init__.py (16)     import_cim()                                                                          [18]
│       ├── source.py (137)      read_terminals(): CSV rows → TerminalRow, GeoFeature                                   [18]
│       ├── equipment.py (165)   EquipmentCatalogue: per-instance ratings → shared library entries                    [18]
│       └── network.py (493)     build_networks(): terminals → feeders, hierarchy, CimImportResult                       [18]
│
├── knowledge/                   Graph RAG and long-term memory
│   ├── corpus.py (272)          Chunk; rule, equipment, practice, feeder, hierarchy and skill chunks with graph refs    [17]
│   ├── cim_corpus.py (99)       cim_chunks(), cim_edges(): CIM classes as chunks and typed edges                       [17]
│   ├── embedding.py (107)       Embedder, HashingEmbedder (offline), OpenAICompatibleEmbedder                           [17]
│   ├── profile.py (165)         build_design_profile(), feeder_metrics(): learn practice from networks                  [17] [08]
│   ├── repository.py (256)      KnowledgeRepository port, FileKnowledgeRepository (memories only),
│   │                            PostgresKnowledgeRepository (kb_chunk, kb_node, kb_edge, memory_item, kb_document)    [17]
│   └── service.py (373)         KnowledgeService: index, hybrid retrieval (vector top-k + one graph hop),
│                                similar feeders → spec templates, remember/recall                                  [17]
│
├── llm/
│   ├── gateway.py (558)         LLMGateway over OpenRouter then Hugging Face: KeyPool rotation, model roles,
│   │                            fallbacks, streaming, LLM call log hook; ScriptedLLM for tests                       [15]
│   ├── trace.py                 LlmTracer: running calls and the latest ones with their text, tool times (memory)     [15]
│   ├── usage.py                 UsageService: metrics of the calls for the chat's /usage                              [15]
│   └── partial_json.py (85)     ArrayItems, salvage(): read JSON array items while a reply streams                    [15] [21]
│
├── agents/                      the chat agents; they act only through tools
│   ├── service.py (340)         ChatService: one LangGraph run per turn (prepare → route → llm_agent | rule_agent →
│   │                            finalize), streamed as events; approvals                                          [12]
│   ├── runtime.py (127)         AgentRunner: tool-calling loop for the supervisor and specialists, `delegate`        [14]
│   ├── tools.py (1117)          Tool registry (@tool), ToolContext, every agent tool (hierarchy, feeders, edits,
│   │                            validation, load flow, equipment, knowledge, routes, export, sketch import)        [14]
│   ├── prompts.py (134)         system prompts of the supervisor and specialists                                     [14]
│   ├── narrate.py (217)         describe()/summarise()/run_step(): titles, summaries, live progress of tool calls     [12] [14]
│   ├── rules_planner.py (523)   RulePlanner: deterministic offline planner (no LLM keys / LLM down / eval baseline)  [14]
│   ├── study_table.py           rows of a study's results table: routing of questions, answers, card columns        [27]
│   ├── threads.py (134)         Thread, ChatMessage, PendingAction, ThreadStore port, FileThreadStore               [13]
│   ├── attachments.py (120)     Attachment, AttachmentStore port, FileAttachmentStore, validate_image(), data_url()   [13]
│   ├── genui/__init__.py (381)  UiBuilder (tool results → OpenUI Lang cards), system_prompt(), split_fenced()        [16]
│   ├── genui/spec.json          OpenUI component spec, generated by frontend/scripts/genui-prompt.mts               [16]
│   ├── genui/system_prompt.txt  OpenUI Lang prompt, generated by the same script                                     [16]
│   └── skills/<name>/SKILL.md   loadable instructions: create-feeder, extend-feeder, reuse-design, tie-feeders,
│                                size-protection, explain-validation (load_skill tool, knowledge chunks)          [14] [17]
│
├── voice/                       voice control (ADR 0014, docs/voice-control.md) and the voice agent (ADR 0016,
│   │                            docs/voice-agent.md); Gridwright Voice only transcribes
│   ├── context.py               ScreenContext (what is on screen; replaces the chat's UiContext), summary() → the
│   │                            agents' "Screen: {...}" line (≤ 600 chars), parse_context()                    [28] [12]
│   ├── catalogue.yaml           spoken commands: vocabulary, spoken (the hint's sentences), corrections, fillers, noise,
│   │                            commands (patterns, slots, examples, actions / chat / control, say)                  [28]
│   ├── catalogue.py             Command, Catalogue (validated, patterns compiled), prompt() (the hint for Whisper),
│   │                            builtin_catalogue()                                                                  [28]
│   ├── normalise.py             Normaliser: case, punctuation, corrections, noise, edge fillers; units_written()      [28]
│   ├── slots.py                 slot resolvers (feeder, feeder_or_active, overlay, number, view, panel, text, study),
│   │                            FeederIndex (in-memory inverted indexes over codes, names, aliases), parse_number()  [28]
│   ├── router.py                VoiceRouter.route(text, context) → VoiceDecision (Tier 1 catalogue, Tier 3 chat)      [28]
│   ├── models.py                VoiceDecision, RouteRequest, LookRequest, CONTROLS                                    [28]
│   ├── actions.py               UI_ACTION_TYPES (the frontend's UiAction types; drift-tested)                         [28]
│   ├── runtime.py               VoiceRuntime (per app in services.extras["voice"]): feeder index refresh, Gridwright Voice
│   │                            status cache, route(), decide() (one utterance: open question, catalogue, agent)     [28]
│   ├── stream.py                VoiceStreamProxy: browser WS ↔ Gridwright Voice WS, early answer at speech_end, decision
│   │                            on each final                                                                        [28]
│   ├── media.py                 PcmRing (the last 30 s of audio) and the utterance's WAV clip                         [28]
│   ├── agent.py                 VoiceAgent: an LLM's tool calls for one utterance → VoiceDecision (tier 4)             [28]
│   ├── prompt.py                what the model is given: system prompt, screen and words, notes, facts, picture        [28]
│   ├── facts.py                 what is known of an element or a feeder, in words too; made-up figures in an answer    [28]
│   ├── tools.py, toolbox.py     the agent's tool schemas; ToolBox carries calls out: view actions, edits on a draft    [28]
│   ├── early.py                 the answer on the audio held against the transcript, both ways                         [28]
│   ├── selectors.py             "the 630 kVA transformer" → an element of the feeder on screen                        [28]
│   ├── intent.py                Tier 2: the fast model picks a catalogue command (agent off only)                      [28]
│   └── drawing/                 drawing by voice: draft (edits on a copy), picker (equipment), topology, amounts,
│                                wording (the words check the calls), state, answers, edits (apply, undo), errors       [28]
│
├── sketch/                      hand-drawn SLD import (ADR 0010, docs/sld-sketch-import.md); an implicit
│   │                            namespace package (no __init__.py)
│   ├── service.py (705)         SketchService: upload → preprocess → recognise → IR → review → approve; recognise(),
│   │                            prepare_drawing(), SketchView, ApproveResult                                       [21]
│   ├── preprocess.py (259)      validate_upload(), decode_pages() (PDF via pypdfium2), perspective, lighting, deskew  [21]
│   ├── detect.py (538)          SymbolDetector seam, VlmDetector (vision LLM, tiles, streaming), StaticDetector     [21]
│   ├── geometry.py (453)        build_wire_graph(): skeletonised ink → segments, junctions, crossings               [21]
│   ├── fuse.py (772)            fuse(): detections + wires + model links → IR with connection statuses               [21]
│   ├── text.py (83)             parse_ratings(): kVA, kV, sq mm, N/O from handwriting                               [21]
│   ├── equipment.py (222)       enrich(): ratings → read/suggested equipment-library ids                             [21] [07]
│   ├── ir.py (319)              SketchIR: equipment, terminals, connectivity nodes, connections, issues, wires      [21]
│   ├── corrections.py (345)     typed planner corrections (SetSymbol, Connect, MergeNodes, …), apply_corrections()   [21]
│   ├── validate.py (184)        SKETCH-001..006 rules over the IR                                                    [21] [11]
│   ├── interpret.py (386)       interpret(): IR → FeederNetwork commands (pure)                                       [21]
│   ├── live.py (100)            SketchLive, Progress: in-memory reading progress for the review panel and chat       [21]
│   ├── store.py (262)           SketchStore port, FileSketchStore, SketchJob, JobStatus, SketchRevision             [21]
│   ├── catalogue.py (100)       Symbol, Catalogue, builtin_catalogue()                                               [21]
│   ├── symbols.yaml             the symbol catalogue: what each drawn shape means electrically                       [21]
│   ├── evaluate.py (159)        score() recognition against golden files (`gridwright sketch eval`)                    [21]
│   ├── samples.py               fetch_commons_slds(): curated, freely licensed SLDs from Wikimedia Commons into
│   │                            training data/SLD with SOURCES.json licences (`gridwright sketch fetch-samples`)     [20] [21]
│   ├── diagram.py (84)          sketch_diagram(): IR + interpreted network → SLD over the processed image            [21] [24]
│   └── batch.py                 convert_drawing(): unreviewed drawing → <name>.nahb + <name>.ir.json, no DB or
│                                review step (`gridwright sketch convert`)                                       [20] [21]
│
├── services/                    application services and the composition root
│   ├── container.py (105)       Services dataclass, build_services() (store choice), load_profile(),
│   │                            params_from_profile()                                                       [01] [03]
│   ├── extensions.py (94)       attach_extensions(): geo, knowledge, LLM gateway, thread/attachment/sketch
│   │                            stores (file or Postgres), ChatService, SketchService into services.extras         [01]
│   ├── bootstrap.py (90)        ensure_seed_data(), ensure_cim_reference(): first-run import of training data      [01] [18]
│   ├── database.py (62)         prepare_database() (create/upgrade schema), learn/load design profile               [01] [03]
│   ├── hierarchy_service.py (194) HierarchyService: tree, search (fuzzy), create/update/delete             [04]
│   ├── network_service.py (291) NetworkService: apply commands, undo, history, create feeder from spec,
│   │                            validate (records runs), auto-fix, load flow                           [06] [08] [10] [11]
│   ├── sld_service.py (116)     SldService: get (reconcile + store), save (revision check), relayout                  [24]
│   ├── equipment_service.py (108) EquipmentService: list, stats, recommend                                         [07]
│   ├── rulebook_service.py (79) RulebookService: effective rule book, sync, patch, validation history              [11]
│   ├── geojson.py (200)         feeder_to_geojson() (geo, or schematic preview at SLD anchors), overview_collection() [05]
│   ├── import_service.py (42)   persist_import(): CYME import into PostgreSQL in one transaction                    [18]
│   ├── gridwright_study_client.py      GridStudyClient: the Gridwright Study service (studies, what-if, overlays)                [27]
│   ├── study_history.py                 is a stored study still true of the network; runs of a feeder; rerun      [27]
│   ├── gridwright_3d_client.py         SceneClient: scenes, files and clearance reports of Gridwright 3D                        [29]
│   ├── gridwright_voice_client.py      GridVoiceClient: Gridwright Voice health and its WS /v1/stream (websockets), GridVoiceStream [28]
│   └── file_migration.py (61)   import_workspace_files(): backend/var → database, once                              [03]
│
├── store/                       persistence adapters behind one port (ADR 0005, ADR 0007)
│   ├── base.py (62)             Store protocol, CommandRecord, hierarchy_entities()                                   [03]
│   ├── memory.py (172)          MemoryStore: in-memory, autosaves to the .nahb workspace (lock + atomic rename)        [03]
│   ├── postgres.py (151)        PostgresStore: networks, hierarchy, equipment, edit commands in PostgreSQL           [03]
│   ├── postgres_threads.py (153)      PostgresThreadStore: chat_thread + chat_message                                  [13]
│   ├── postgres_attachments.py (59)   PostgresAttachmentStore: chat_attachment                                         [13]
│   ├── postgres_rules.py (307)  PostgresRulebookRepository (sync by content hash), PostgresValidationRunRepository,
│   │                            PostgresLlmCallLog                                                           [11] [15]
│   └── postgres_sketches.py (144)     PostgresSketchStore: sketch_job, sketch_file, sketch_revision, sketch_correction [21]
│
├── db/                          SQLAlchemy and Alembic
│   ├── models.py (818)          ORM rows for every table (RegionRow … SketchCorrectionRow) in placeholder schema
│   │                            `gridplan`, translated to GRIDWRIGHT_DATABASE_SCHEMA; no PostGIS/pgvector needed        [03]
│   ├── repository.py (643)      domain ↔ rows: bulk upserts, load_network(), network_fingerprint(), load_overview()  [03] [05]
│   ├── grid_repository.py (156) grid tables: save_grid(), load_grid() by substation or feeder, load_all()            [03]
│   ├── session.py (89)          create_engine(), session_factory(), transaction(), ping(), upgrade_schema(), migrate() [03]
│   └── migrations/
│       ├── env.py (85)          Alembic environment (app-driven or CLI)                                              [03]
│       ├── script.py.mako       revision template
│       └── versions/            0001_initial · 0002_chat_attachments · 0003_rulebook_validation_llm ·
│                                0004_sketch_import · 0005_network_read_indexes · 0006_sld_diagram ·
│                                0007_sld_document · 0008_cim_hierarchy_grid                                    [03] [24]
│
└── api/                         HTTP layer (thin): parse, call a service, shape the response
    ├── deps.py (27)             get_services(), get_settings_dep(): FastAPI dependencies                               [02]
    ├── errors.py (67)           problem(), install_error_handlers(): RFC 9457 problem details                         [02]
    ├── middleware.py (36)       request_context: request id + access log                                              [02]
    ├── security.py (60)         security_middleware: API key (GRIDWRIGHT_API_KEYS) and per-client RateLimiter           [02]
    └── v1/
        ├── system.py (90)       /health, /ready (no prefix), /api/v1/meta                                                  [02] [01]
        ├── hierarchy.py (57)    /hierarchy: get, tree, search, create, update, delete                                 [04]
        ├── grid.py (61)         /grid: records of a substation or feeder, overview for the map, cim.xml               [05] [19]
        ├── feeders.py (229)     /feeders: create, preview, overview/geojson, geojson, network, device detail,
        │                        commands, undo, history, validate, fix, layout, loadflow, boq, cim, cim.xml, delete
        │                                                                                    [05] [06] [08] [10] [11] [19]
        ├── equipment.py (55)    /equipment: list, stats, recommend, get                                                [07]
        ├── files.py (106)       /files/nahb: validate, import, export                                                  [19]
        ├── rules.py (86)        /rules: rule book, rules, patch rule, changes, validation runs                          [11]
        ├── chat.py (138)        /chat: threads, attachments, SSE messages, approvals, status                           [12] [13]
        ├── geo.py (86)          /geo: search, route, roads; /knowledge: search, rebuild, graph/{node}             [09] [17]
        ├── sketches.py (177)    /sketches: catalogue, upload, from-attachment, job, files, process, corrections,
        │                        approve, reject, cim.xml                                                               [21]
        ├── studies.py           /studies: study result and overlays, proxied to Gridwright Study                             [27]
        ├── captures.py          /captures: photographed places, proxied to Gridwright 3D                              [29]
        ├── scenes.py            /scenes, /terrain: scenes, clearances and elevation tiles, proxied to Gridwright 3D          [29]
        ├── voice.py             /voice: status, commands, route, look, WS stream (proxied to Gridwright Voice)                [28]
        └── extensions_router.py (11)  routers(): chat, geo, knowledge and sketches routers mounted by main.py           [01]
```

Legend: `[NN]` is the flow doc `NN-*.md` in this folder:
[01](01-startup-and-configuration.md) ·
[02](02-http-request-pipeline.md) ·
[03](03-persistence-store-and-database.md) ·
[04](04-hierarchy-management.md) ·
[05](05-map-overview-and-feeder-loading.md) ·
[06](06-network-editing-and-undo.md) ·
[07](07-equipment-library-and-picker.md) ·
[08](08-feeder-design-and-builder.md) ·
[09](09-geo-routing-and-geocoding.md) ·
[10](10-load-flow-analysis.md) ·
[11](11-validation-and-rulebook.md) ·
[12](12-chat-turn-end-to-end.md) ·
[13](13-approvals-threads-and-attachments.md) ·
[14](14-agent-tools-and-specialists.md) ·
[15](15-llm-gateway.md) ·
[16](16-generative-ui-openui.md) ·
[17](17-knowledge-graph-rag-and-memory.md) ·
[18](18-import-cyme-and-cim.md) ·
[19](19-nahb-files-and-cim-export.md) ·
[20](20-cli-and-mcp-server.md) ·
[21](21-sld-sketch-import.md) ·
[22](22-frontend-architecture.md).

---

## 3. Layering rule and dependency direction

The rule (ADR 0003, ADR 0005, docs/architecture.md):

- **`domain/` has no I/O.** It holds Pydantic models and pure algorithms. Its only gridwright import is
  `core.errors` (from `domain/commands.py`). The same is true of the other pure packages: `analysis`, `layout`,
  `cim` and `design` import only `domain`, `core` and (for `design`) `geo.polyline`.
- **`api` → `services` → `domain` / `store`.** Routers are thin: they take `Services` from
  `api.deps.get_services()`, call a service method, and shape the result. Business logic belongs in services.
- **Services depend on the `Store` protocol** ([store/base.py](../../backend/src/gridwright/store/base.py)), never on
  a concrete database. `services/container.py` is the composition root that chooses `MemoryStore` or
  `PostgresStore`.
- **Agents act only through tools.** The supervisor, specialists and the deterministic planner call the functions in
  `agents/tools.py`; tools call services (every network mutation goes through `NetworkService`, so it is
  validated, undoable and audited).
- **Rule logic is code, rule metadata is data.** `rules/` registers checks by id; titles, severities and
  parameters come from `rulebook.yaml` or the database.

Package-level imports, computed from every `import` / `from gridwright… import` in the source (including imports
inside functions):

```mermaid
flowchart TD
  subgraph entry[Entry points]
    main[main.py]
    cli[cli.py]
    mcp[mcp_server.py]
  end
  api[api]
  agents[agents]
  services[services]
  sketch[sketch]
  knowledge[knowledge]
  store[store]
  db[db]
  importers[importers]
  formats[formats]
  rules[rules]
  llm[llm]
  geo[geo]
  design[design]
  analysis[analysis]
  sld[sld]
  cim[cim]
  domain[domain]
  core[core]
  config[config.py]

  main --> api & services & store
  cli --> services & importers & rules & sketch & db & formats & knowledge & llm & mcp
  mcp --> agents & services & knowledge & geo
  api --> services & agents & sketch & knowledge & geo & rules & cim & formats & store & db & design & domain
  agents --> services & knowledge & geo & llm & sketch & design & importers & domain
  services --> store & db & rules & design & analysis & sld & geo & formats & importers & domain
  services -.->|"wiring: extensions.py, file_migration.py"| agents & knowledge & llm & sketch
  sketch --> rules & design & sld & cim & llm & store & domain
  knowledge --> rules & cim & design & db & domain
  store --> db & formats & rules & sld & domain
  importers --> geo & domain
  rules --> cim & domain
  design --> geo & domain
  analysis --> domain
  sld --> domain
  cim --> sld
  formats --> sld
  cim --> domain
  formats --> domain
  db --> domain
  domain --> core
  llm --> config
  geo --> config
```

`core` and `config` are imported by nearly everything; only the most telling edges to them are drawn.

Known back-edges (a lower layer importing a higher one). They are deliberate but worth knowing before you move code:

| Importer | Imports | Why |
|---|---|---|
| `geo/gazetteer.py`, `knowledge/service.py`, `sketch/service.py`, `agents/tools.py`, `agents/service.py` | `services.container.Services` | they receive the whole service container (and read `services.store` etc.) |
| `store/memory.py` (inside a method) | `services.geojson.overview_collection` | `MemoryStore.overview()` builds the map overview from its own networks (the Postgres store reads it with a set-based query instead) |
| `store/postgres_threads.py`, `store/postgres_attachments.py` | `agents.threads`, `agents.attachments` | the Postgres adapters implement ports defined next to the chat models |
| `store/postgres_rules.py`, `store/postgres_sketches.py` | `rules.repository`, `sketch.store` | same pattern: ports live in the feature package, adapters in `store/` |
| `config.py` | `geo.crs.CYME_INDIA_LCC_PROJ` | default value of the CYME coordinate-system setting |

---

## 4. Backend tests

Run from `backend/` with `uv run pytest` (pytest config in `pyproject.toml`: `asyncio_mode = "auto"`,
`pythonpath = ["src"]`, markers `mdb`, `postgres`, `e2e`). CI runs `pytest -m "not e2e"` in the backend job and `tests/e2e` in the browser job,
where `GRIDWRIGHT_E2E_REQUIRED=1` turns a missing Chrome, Playwright or build into a failure.

```
backend/tests/
├── conftest.py                  shared fixtures: cyme_result (synthetic CYME import), library, build/built (a built
│                                feeder), test_settings, seeded_store, services, cim_export
├── fixtures/
│   ├── cyme_tables.py           synthetic CYME database: feeder RVSD-11KV-000001 with RMU, tap, DT, load and an open tie
│   ├── cim_export.py            synthetic CIM terminal export: one 17.28 kV circuit covering every importer mapping
│   └── sketches.py              synthetic hand-drawn SLD images with known symbols and topology (feeder_sketch())
├── unit/                        fast, in-memory, no network or database
│   ├── test_domain.py           enums, equipment, geometry, hierarchy, network models                         [06] [04]
│   ├── test_graph_commands_layout.py  NetworkGraph, edit commands + undo, SLD anchors form a tidy tree         [06] [05]
│   ├── test_geojson.py          feeder GeoJSON (geo and schematic views)                                             [05]
│   ├── test_sld.py              SLD layout, reconcile, drawn geometry, service, API, published schema                [24]
│   ├── test_services.py         HierarchyService, NetworkService, EquipmentService, workspace persistence,
│   │                            params_from_profile                                                     [03] [04] [06] [07]
│   ├── test_api.py              health/meta, hierarchy CRUD, feeder lifecycle, atomic command rejection, equipment,
│   │                            .nahb files, API key and rate limit                                     [02] [04] [06] [19]
│   ├── test_builder_loadflow.py builder, Polyline, load flow, feeder code prefix                                 [08] [10]
│   ├── test_rules.py            rule catalogue, generated feeders are clean, every rule family                        [11]
│   ├── test_rulebook.py         rule book ↔ code consistency, overrides, sync, generated docs/rulebook.md            [11]
│   ├── test_rules_api.py        rule book and validation history over the API                                         [11]
│   ├── test_cim.py              ontology, feeder_to_cim, CIM rules, CIM in the knowledge graph, CIM API             [19] [11]
│   ├── test_cim_practice.py     rules from the CIM reference feeders                                                  [11]
│   ├── test_cim_import.py       CIM terminal-export importer                                                          [18]
│   ├── test_cyme_import.py      CYME equipment and network import                                                     [18]
│   ├── test_crs_and_naming.py   CRS transforms, CYME id parsing                                                       [18]
│   ├── test_nahb_format.py      .nahb round trip, hostile archives, JSON Schemas                                      [19]
│   ├── test_profile.py          design-profile extraction                                                             [17]
│   ├── test_llm_geo.py          LLM gateway (rotation, fallback, key files), geo services and fallbacks          [15] [09]
│   ├── test_agents.py           planner parsing, rule chat, scripted-LLM chat, SSE API, knowledge, MCP server   [12] [14] [17] [20]
│   ├── test_attachments.py      image validation, file store, photo turns, attachment API                             [13]
│   ├── test_genui.py            OpenUI Lang output of UiBuilder and the chat                                          [16]
│   ├── test_usage.py            call tracing, usage metrics, /usage and its API                                       [15]
│   ├── test_live_progress.py    streamed vision replies, sketch reading stages, chat step narration                [21] [12]
│   ├── test_sketch.py           sketch text, geometry, preprocessing, fusion, VLM parsing, matching, rules,
│   │                            corrections, interpretation, CIM export, service, evaluation                        [21]
│   ├── test_sketch_api.py       sketch REST flow and the chat tool                                                    [21]
│   ├── test_voice_catalogue.py  every catalogue example routes to its command; UiAction types match models.ts      [28]
│   ├── test_voice_router.py     normalisation, slot resolvers, fallbacks to the chat, route speed                     [28]
│   ├── test_voice_context.py    ScreenContext validation and summary; the agent sees the Screen: line            [28] [12]
│   ├── test_voice_api.py        /voice/status, /commands, /route, chat context, WS stream proxy with a fake Gridwright Voice [28]
│   ├── test_voice_agent.py, test_voice_early.py, test_voice_intent.py  the voice agent on recorded answers            [28]
│   ├── test_voice_facts.py, test_voice_steps.py  what is told of the network; lookups, answers, pictures              [28]
│   ├── test_voice_camera.py     when the camera goes on; sketches for the import; what follows from a picture         [28]
│   └── test_voice_drawing.py, test_voice_drawing_session.py  drafts and equipment; questions, yes / no, undo          [28]
├── integration/                 need external resources; skipped when absent
│   ├── test_postgres.py         marker `postgres`: everything in a disposable schema (GRIDWRIGHT_TEST_DATABASE_URL,
│   │                            GRIDWRIGHT_TEST_DATABASE_SCHEMA); migrations match models                         [03]
│   ├── test_real_mdb.py         marker `mdb`: import the real EQP.mdb/NET.mdb (Access ODBC driver)                    [18]
│   └── test_real_cim.py         import the real training data/CIM (65 feeders)                                        [18]
├── e2e/
│   ├── measure_ui.py            not a test: startup, selection, redraw and memory of the built app, by network size  [22]
│   └── test_ui.py               marker `e2e`: real backend + built Angular app + Chrome via Playwright (toolbar,
│                                map and chat; hand-drawn SLD review; device properties and equipment picker)        [22]
└── evals/
    ├── test_agent_evals.py      golden prompts (prompt.md 1.1) checked by outcome; deterministic planner in CI,
    │                            LLM agents with GRIDWRIGHT_EVAL_LLM=1 and keys                                       [14]
    ├── test_voice_agent_eval.py, voice_*_set.json  spoken commands against the voice models (live only); their
    │                            reference calls in CI                                                                [28]
    └── pictures.py              nameplates, notes and a traced plan, as a camera sees them                           [28]
```

---

## 5. Frontend

```
frontend/
├── package.json                 Angular 21.2, @openuidev/angular-lang + lang-core 0.4, maplibre-gl 5, marked, zod 4,
│                                vitest + jsdom; scripts: build, test, watch, genui:prompt
├── package-lock.json            locked versions (CI: npm ci)
├── .npmrc                       legacy-peer-deps=true: @openuidev/angular-lang 0.4 declares a peer of Angular ^22.1
│                                but runs on 21; remove after upgrading to Angular 22
├── angular.json                 one project `gridwright`: @angular/build:application, styles =
│                                maplibre-gl.css + src/styles.css + genui.css, budgets (initial 700 kB warn / 800 kB
│                                error), dev-server with proxy.conf.json, test builder @angular/build:unit-test
├── proxy.conf.json              `ng serve` only: /api and /health → http://127.0.0.1:8010
├── tsconfig*.json               strict TypeScript and strict templates; spec config uses vitest/globals
├── public/                      favicon.svg, favicon.ico (copied into the build)
├── scripts/
│   ├── genui-prompt.mts         `npm run genui:prompt`: writes backend/src/gridwright/agents/genui/system_prompt.txt
│   │                            and spec.json from src/app/features/genui/schema.ts                               [16]
│   └── genui-check.mts          parses OpenUI Lang programs against the component library, reports errors        [16]
├── dist/gridwright/browser/   `npx ng build` output, served by FastAPI (GRIDWRIGHT_STATIC_DIR)                [22]
└── src/
    ├── index.html               <app-root>, title, favicons
    ├── main.ts                  bootstrapApplication(App, appConfig)                                                  [22]
    ├── styles.css               global CSS variables (--brand, --line, --muted, …) and body font                      [22]
    └── app/
        ├── app.config.ts        providers: global error listeners, HttpClient with fetch; zoneless by default         [22]
        ├── app.ts               App shell: map column (map, sketch review/upload overlays) + 470 px chat column, toast [22]
        ├── core/                state and API access shared by all features
        │   ├── api.service.ts   ApiService: typed HttpClient calls to /api/v1 + streamMessage() (fetch SSE reader)  [22] [12]
        │   ├── workspace.store.ts  WorkspaceStore: signals for tree, view, active feeder/GeoJSON, overview, findings,
        │   │                    route, tool, selection, sketch job, toast; applyActions() for agent UI actions   [22] [05] [06]
        │   ├── study-state.ts   StudyState: the current study and an earlier one opened over it                       [27]
        │   ├── findings-state.ts FindingsState: the findings list and whose answer may write it                       [11]
        │   ├── geometry-cache.ts GeometryCache: feeders as drawn, per view                                            [05]
        │   ├── chat.service.ts  ChatService: thread/messages/streaming signals, SSE event handling, approvals,
        │   │                    generative-UI actions; labelFor(), agentLabel()                                [12] [13]
        │   ├── workspace.store.spec.ts  the voice UI actions in applyActions (set_view, zoom, panels, selection, route) [28] [22]
        │   ├── models.ts        TS interfaces mirroring the API's Pydantic models (TreeNode, Meta, FeatureCollection,
        │   │                    Finding, ChatMessage, ChatEvent, UiAction, UiPanel, ScreenContext, VoiceDecision,
        │   │                    Equipment, DeviceDetail, Sketch*)                                                  [22] [28]
        │   ├── symbols.ts       IEC-style SVG symbols, TOOL_GROUPS/TOOLS (19 drawing tools), DEVICE_ICONS             [06]
        │   ├── symbols.spec.ts  tool catalogue and symbol coverage tests                                              [06]
        │   ├── equipment-catalogue.ts  EquipmentCatalogue: equipment lists per type, fetched once; ratings()          [07]
        │   └── image.ts         prepareImage(): downscale chat photos before upload; limits                           [13]
        └── features/
            ├── map/             MapLibre map and everything docked on it
            │   ├── map-view.component.ts (+ .css)  map, search, Map/Schematic toggle (hosts app-sld-view), layers [05] [06] [24]
            │   ├── map-styles.ts             basemaps, phase colours (schematic style kept, unused)              [05]
            │   ├── map-picture.ts            what the map shows, for the voice agent                             [28]
            │   ├── layers-panel.component.ts Network Hierarchy (docked left in App): availability groups, tri-state ticks [25]
            │   ├── layers-panel.spec.ts      grouping and pruning tests                                            [25]
            │   ├── findings-panel.component.ts validation findings list                                            [11]
            │   ├── study-legend.component.ts (+ .css, .spec.ts)  study colours, origin, rerun, runs of the feeder   [27]
            │   ├── device-properties.component.ts (+ .html, .css)  properties of the selected device               [06] [07]
            │   └── equipment-picker.component.ts (+ .css)  searchable equipment list                               [07]
            ├── scene3d/         the 3D view (lazy chunk)                                                         [29]
            │   ├── scene-view.component.ts   a MapLibre map of its own: opening, camera, picking, study colours
            │   ├── scene-map.ts              its style; lines and markers on the ground
            │   ├── scene-panel.component.ts, scene-clearances.component.ts  settings, assumptions, element, findings
            │   ├── captures.ts               photographed places: list, adding, placing
            │   ├── scene-captures.component.ts, capture-placing.component.ts  their panel and the placing tool
            │   ├── scene-api.ts, elements.ts, panel-styles.ts  requests; scene elements ↔ the app's devices and texts
            │   └── engine/                   without Angular: scene-layer.ts (WebGL 2 layer), glb.ts, matrix.ts, shaders.ts;
            │                             capture-layer.ts, splat-tiles.ts, splat-work.ts + splat.worker.ts, splat-shaders.ts
            ├── chat/            the assistant panel (OpenUI AgentInterface structure)
            │   ├── chat-panel.component.ts (+ .html, .css)  layout, scrolling, drag-and-drop photos               [12]
            │   ├── composer/composer.component.ts (+ .css)  input, photo upload, mic + Command / Dictate toggle,
            │   │                voice line; voice-input.ts  VoiceInput (Web Speech), the browser speech engine  [12] [13] [28]
            │   ├── sidebar/sidebar.component.ts, thread-list.component.ts  chat history drawer                    [13]
            │   ├── thread/      thread-header, welcome-screen, user-message, assistant-message,
            │   │                message-loading (live steps, todos), approval-card                                [12] [13]
            │   └── ui/          icon.component, dot-matrix-loader.component, markdown.pipe (marked)               [12]
            ├── genui/           OpenUI component library rendered inside assistant messages
            │   ├── schema.ts    zod schemas of Stack, Card, Metrics, Table, Findings, BarChart, Callout, Actions,
            │   │                Button, MapButton, FeederForm + PROMPT_OPTIONS                                     [16]
            │   ├── library.ts   Angular components for each schema, gridLibrary                                    [16]
            │   ├── usage-panel.component.ts    the live panel of /usage                                          [15] [16]
            │   ├── genui-message.component.ts  <openui-renderer> per program (lazy, @defer)                      [16]
            │   └── genui.css    styles of the generative UI                                                         [16]
            ├── sld/             Schematic view on ngx-sldeditor (lazy, @defer)                                      [24]
            │   ├── sld-view.component.ts     editor pane + viewer panes, load, autosave, selection, undo
            │   ├── sld-equipment-properties.component.ts  inspector slot: equipment, nameplate, settings
            │   └── sld-document.ts           kind tables, refs, palette, save outcomes
            ├── properties/      property-form.component.ts: Nameplate (read-only) + Settings form           [24]
            ├── camera/          the camera (lazy, @defer; docs/voice-agent.md §11)                               [28] [21]
            │   ├── camera.component.ts   the panel while it is on: live picture, countdown, photo for the import or the chat
            │   └── camera-capture.ts     the sharpest frame, the last seconds as one numbered picture
            ├── voice/           voice control (Gridwright Voice, ADR 0014, docs/voice-control.md)                    [28]
            │   ├── voice.service.ts      VoiceService (initial bundle): mode, engine from GET /voice/status, state the
            │   │                         composer binds to; loads the controller lazily
            │   ├── voice-controller.ts   VoiceController (lazy chunk): Gridwright Voice stream or Web Speech + POST /voice/route,
            │   │                         context updates (400 ms), decision targets, stale-final rule
            │   ├── voice-decision.ts     applyDecision(decision, mode, target): ui / chat / control / dictate / none
            │   ├── live-draft.ts         LiveDraft: dictate-mode live writing (typed text + settled phrases + words in progress)
            │   ├── gridwright-voice-session.ts, audio-capture.ts, pcm.ts  (lazy chunk) WebSocket session with STOP_WAIT_MS,
            │   │                         AudioWorklet capture, Pcm16Downsampler → 16 kHz PCM16LE
            │   ├── screen-context.ts     buildScreenContext(store) → ScreenContext (view-dependent fields, limits)
            │   ├── screen-picture.ts     screenPicture(store): the map or the diagram as a JPEG, for POST /voice/look
            │   ├── voice-help.component.ts  "What can I say?" popover from GET /voice/commands (@defer)
            │   └── *.spec.ts             voice-decision, screen-context, pcm, live-draft, service / controller specs
            └── sketch/          hand-drawn SLD import UI
                ├── sketch-upload.component.ts  upload dialog (PNG/JPEG/WebP/PDF + substation, name, kV)            [21]
                ├── sketch-review.component.ts (+ .html, .css), sketch-inspector.css  review, corrections, approve  [21]
                ├── pan-zoom.ts  PanZoom: wheel zoom and drag pan of an SVG viewBox                                  [21]
                └── pan-zoom.spec.ts                                                                                   [21]
```

---

## 6. Documentation

```
docs/
├── architecture.md              system overview: layers, request flow, persistence, agents
├── architecture-data-flow.md    Mermaid architecture + data flow: SLD image → gridwright-vision / sketch → store → every consumer
├── agents.md                    the agent family, tools, approvals, context engineering
├── data-model.md                network model and CYME mapping
├── nahb-format.md               the .nahb file format, version 1.1.0
├── nahb-schema/                 JSON Schemas (manifest, hierarchy, network, equipment, sld), generated by `gridwright schemas`
├── rulebook.md                  network creation rule book; the catalogue section is generated (`gridwright rulebook export`)
├── sld-sketch-import.md         build prompt and design of the hand-drawn SLD → CIM network pipeline
├── adr/                         architecture decision records
└── flows/                       end-to-end flow docs (this folder; index in README.md)
```

| ADR | Decision |
|---|---|
| [0001](../adr/0001-cyme-compatible-model.md) | Keep the CYME section/device model (sections between nodes, devices at body or ends, library equipment ids). |
| [0002](../adr/0002-nahb-zip-container.md) | `.nahb` is a versioned ZIP container of JSON documents. |
| [0003](../adr/0003-llm-plans-code-builds.md) | The LLM plans (specs, commands through typed tools); deterministic code builds and validates. |
| [0004](../adr/0004-repository-layout.md) | Repository layout: backend/, frontend/, docs/ at the root; product named Gridwright. |
| [0005](../adr/0005-store-port.md) | A store port with two adapters (in-memory/.nahb and PostgreSQL); storage details superseded by 0007. |
| [0006](../adr/0006-openui-generative-ui.md) | Generative UI in chat answers with OpenUI Lang. |
| [0007](../adr/0007-database-system-of-record-and-cim.md) | One PostgreSQL schema is the system of record (no extensions); IEC CIM is the network ontology. |
| [0008](../adr/0008-openui-chat-interface-and-photos.md) | The whole chat follows OpenUI's AgentInterface structure; users can send photos. |
| [0009](../adr/0009-rulebook-as-data-and-cim-reference-feeders.md) | The rule book is versioned data in the database; CIM reference feeders are training data. |
| [0010](../adr/0010-hand-drawn-sld-import.md) | Hand-drawn SLDs become networks through a reviewed intermediate representation. |
| [0011](../adr/0011-sld-diagram-document.md) | The single-line diagram is its own document and coordinate system, drawn with JointJS. |
| [0012](../adr/0012-sld-editor-document-and-equipment-properties.md) | The SLD is the editor's `DiagramFile` with refs; edits map to network commands; properties from the equipment library. |
| [0013](../adr/0013-sealed-nahb-files.md) | `.nahb` files are sealed with AES-256-GCM under a server key; plain ZIPs are refused. |
| [0014](../adr/0014-voice-control-gridwright-voice.md) | Voice control: a separate speech service (Gridwright Voice) and a deterministic command catalogue in the main app; a structured screen context; mutations through the chat turn. |
| [0017](../adr/0017-cim-grid-model-and-bdgd-import.md) | The hierarchy follows IEC CIM; the grid around the feeders is one model with its own tables. |
| [0018](../adr/0018-gridwright-etl.md) | Imports are a package of their own with one pipeline; the platform is its library. |
| [0019](../adr/0019-3d-view-own-layer-in-maplibre.md) | The 3D view is an own WebGL layer in MapLibre, fed with 3D Tiles by a separate service. |
| [0020](../adr/0020-captures-as-gaussian-splats.md) | Captures of real places are Gaussian splats in 3D Tiles, drawn by an own layer below the model. |

---

## 7. Where do I put new code?

| Kind of change | Put it in | Then also |
|---|---|---|
| New field on a network element, hierarchy entity or equipment | `domain/network.py`, `domain/hierarchy.py` or `domain/equipment.py` | `db/models.py` + a new migration in `db/migrations/versions/`, `db/repository.py`, `formats/nahb` schemas (`gridwright schemas`), `frontend/src/app/core/models.ts` |
| New kind of network edit | a command class in `domain/commands.py` (register in `parse_commands`) | `NetworkService` if it needs orchestration; UI in `features/map/` |
| New device type | `domain/enums.py` (`DeviceType`) | importers, `cim/mapping.py`, `services/geojson.py`, `core/symbols.ts` (`SYMBOLS`, `TOOL_GROUPS`, `DEVICE_ICONS`) |
| Pure algorithm over a feeder | `domain/graph.py`, `analysis/`, `sld/` | keep it free of I/O; call it from a service |
| New validation rule | a `@rule` function in `rules/checks.py` (or `rules/cim.py`, `rules/cim_practice.py`) and its entry in `rules/rulebook.yaml` | `gridwright rulebook export` to regenerate `docs/rulebook.md`; `test_rulebook.py` checks both exist |
| Business operation | a method on a service in `services/` | expose it through a router and/or an agent tool |
| New REST endpoint | the matching router in `api/v1/` (new router: include it in `main.py` or `extensions_router.py`) | `ApiService` method in `frontend/src/app/core/api.service.ts`, types in `models.ts` |
| New persistence concern | a port in the feature package + adapters (`File*`/`InMemory*` there, `Postgres*` in `store/`) | table in `db/models.py` + migration; wire in `services/container.py` or `services/extensions.py` |
| New agent tool | `@tool` function in `agents/tools.py` | title/summary in `agents/narrate.py`, card in `agents/genui/__init__.py` (`UiBuilder.from_tool`), label in `chat.service.ts` `LABELS`, planner support in `rules_planner.py` if offline use matters |
| New agent skill | `agents/skills/<name>/SKILL.md` | indexed as knowledge chunks automatically ([17](17-knowledge-graph-rag-and-memory.md)) |
| New prompt text | `agents/prompts.py` | keep it short; facts come from tools |
| New generative-UI component | `frontend/src/app/features/genui/schema.ts` + `library.ts` | `npm run genui:prompt` to regenerate the backend prompt/spec; `UiBuilder` in `agents/genui/__init__.py` |
| New rule of construction or shape in 3D | `gridwright-3d/defaults/construction.yaml`, `gridwright-3d/src/gridwright_3d/parts/` | [29](29-3d-view.md), section 10 |
| New LLM provider or model role | `llm/gateway.py` | settings in `config.py`, `.env.example` |
| New import source | an adapter in `gridwright-etl/src/gridwright_etl/sources/` | add it to `ADAPTERS`, a page in `gridwright-etl/docs/` ([how](../../gridwright-etl/docs/adding-a-source.md)); only a source that seeds the workspace at the first start belongs in `importers/` |
| New sketch symbol | `sketch/symbols.yaml` | `sketch/interpret.py` mapping, `test_symbol_catalogue_is_consistent` |
| New spoken (voice) command | `voice/catalogue.yaml` (patterns, slots, examples, actions / chat / control) | its examples become tests automatically; a new UI action also goes in `voice/actions.py`, `core/models.ts` `UiAction` and `WorkspaceStore.applyActions` ([28](28-voice-control.md)) |
| New setting | `config.py` (`Settings`, read as `GRIDWRIGHT_<NAME>`) | `.env.example`, the flow doc's Configuration table |
| New CLI command | `cli.py` | [20](20-cli-and-mcp-server.md) |
| New shared UI state | a signal on `WorkspaceStore` (map/workspace) or `ChatService` (chat) | components read it in templates |
| New UI panel or widget | a standalone component under `frontend/src/app/features/<area>/` | rebuild with `npx ng build` (the backend serves `dist/`) |
| Test | `backend/tests/unit/test_<area>.py`; Postgres-only behaviour in `tests/integration/test_postgres.py`; frontend `*.spec.ts` next to the file | fixtures in `tests/fixtures/` or `conftest.py` |
| Architecture decision | `docs/adr/00NN-<title>.md` | link it from the flow doc it affects |
| Any change | — | update the affected flow doc (steps, diagrams, Change history), and the flow README change log |

---

## 8. Feature to files matrix

Paths are relative to `backend/src/gridwright/`, `frontend/src/app/` and `backend/tests/` respectively.

| # | Feature | Main backend files | Frontend files | Tests |
|---|---|---|---|---|
| [01](01-startup-and-configuration.md) | Startup and configuration | `main.py`, `config.py`, `services/container.py`, `services/extensions.py`, `services/bootstrap.py`, `services/database.py`, `core/logging.py` | `main.ts`, `app.config.ts`, `WorkspaceStore.init()` | `unit/test_services.py`, `unit/test_api.py`, `unit/test_llm_geo.py` (key files) |
| [02](02-http-request-pipeline.md) | HTTP request pipeline | `api/middleware.py`, `api/security.py`, `api/errors.py`, `api/deps.py`, `core/errors.py`, `api/v1/system.py` | `core/api.service.ts`, `proxy.conf.json` | `unit/test_api.py` (`test_api_key_and_rate_limit`) |
| [03](03-persistence-store-and-database.md) | Persistence: store and database | `store/base.py`, `store/memory.py`, `store/postgres.py`, `db/*`, `services/file_migration.py`, `formats/nahb/codec.py` | — | `unit/test_services.py`, `integration/test_postgres.py` |
| [04](04-hierarchy-management.md) | Hierarchy management | `domain/hierarchy.py`, `services/hierarchy_service.py`, `api/v1/hierarchy.py`, `importers/cyme/naming.py` | `features/map/layers-panel.component.ts`, `map-view.component.ts` (place substation) | `unit/test_api.py`, `unit/test_services.py`, `unit/test_domain.py` |
| [05](05-map-overview-and-feeder-loading.md) | Map overview and feeder loading | `services/geojson.py`, `db/repository.py` (`load_overview`), `api/v1/feeders.py` | `features/map/map-view.component.ts`, `map-styles.ts`, `layers-panel.component.ts`, `core/workspace.store.ts` | `unit/test_geojson.py`, `unit/test_graph_commands_layout.py`, `integration/test_postgres.py` |
| [06](06-network-editing-and-undo.md) | Network editing and undo | `domain/commands.py`, `services/network_service.py`, `api/v1/feeders.py` (commands, undo, history, devices) | `features/map/network-tools.component.ts`, `device-properties.component.ts`, `map-view.component.ts`, `core/symbols.ts` | `unit/test_graph_commands_layout.py`, `unit/test_api.py`, `core/symbols.spec.ts`, `e2e/test_ui.py` |
| [07](07-equipment-library-and-picker.md) | Equipment library and picker | `domain/equipment.py`, `services/equipment_service.py`, `api/v1/equipment.py` | `core/equipment-catalogue.ts`, `features/map/equipment-picker.component.ts` | `unit/test_services.py`, `unit/test_api.py`, `e2e/test_ui.py` |
| [08](08-feeder-design-and-builder.md) | Feeder design and builder | `design/spec.py`, `design/builder.py`, `geo/polyline.py`, `services/network_service.py` (create, preview), `knowledge/profile.py` | `features/genui/library.ts` (`FeederForm`) | `unit/test_builder_loadflow.py`, `unit/test_rules.py` |
| [09](09-geo-routing-and-geocoding.md) | Geo routing and geocoding | `geo/osm.py`, `geo/gazetteer.py`, `api/v1/geo.py`, `agents/tools.py` (`plan_route`, `find_places`) | `map-view.component.ts` (search), `WorkspaceStore.route` | `unit/test_llm_geo.py`, `unit/test_agents.py` |
| [10](10-load-flow-analysis.md) | Load flow analysis | `analysis/loadflow.py`, `domain/graph.py`, `services/network_service.py` | generative-UI cards (`Metrics`, `BarChart`) | `unit/test_builder_loadflow.py` |
| [11](11-validation-and-rulebook.md) | Validation and rule book | `rules/*`, `services/rulebook_service.py`, `store/postgres_rules.py`, `api/v1/rules.py`, `api/v1/feeders.py` (validate, fix) | `features/map/findings-panel.component.ts`, `WorkspaceStore.validateActive()` | `unit/test_rules.py`, `unit/test_rulebook.py`, `unit/test_rules_api.py`, `unit/test_cim_practice.py` |
| [12](12-chat-turn-end-to-end.md) | Chat turn end to end | `api/v1/chat.py`, `agents/service.py`, `agents/narrate.py` | `core/chat.service.ts`, `core/api.service.ts` (`streamMessage`), `features/chat/**` | `unit/test_agents.py`, `unit/test_live_progress.py`, `evals/test_agent_evals.py` |
| [13](13-approvals-threads-and-attachments.md) | Approvals, threads and attachments | `agents/threads.py`, `agents/attachments.py`, `store/postgres_threads.py`, `store/postgres_attachments.py`, `api/v1/chat.py` | `features/chat/thread/approval-card.component.ts`, `sidebar/*`, `composer/*`, `core/image.ts` | `unit/test_attachments.py`, `unit/test_agents.py`, `integration/test_postgres.py` |
| [14](14-agent-tools-and-specialists.md) | Agent tools and specialists | `agents/tools.py`, `agents/runtime.py`, `agents/prompts.py`, `agents/rules_planner.py`, `agents/skills/*` | `chat.service.ts` (`LABELS`, `agentLabel`), `message-loading.component.ts` | `unit/test_agents.py`, `evals/test_agent_evals.py` |
| [15](15-llm-gateway.md) | LLM gateway | `llm/gateway.py`, `llm/partial_json.py`, `store/postgres_rules.py` (`PostgresLlmCallLog`) | — | `unit/test_llm_geo.py`, `unit/test_live_progress.py` |
| [16](16-generative-ui-openui.md) | Generative UI (OpenUI) | `agents/genui/__init__.py`, `agents/genui/spec.json`, `agents/genui/system_prompt.txt` | `features/genui/*`, `thread/assistant-message.component.ts`, `scripts/genui-*.mts` | `unit/test_genui.py` |
| [17](17-knowledge-graph-rag-and-memory.md) | Knowledge graph, RAG and memory | `knowledge/*`, `api/v1/geo.py` (`knowledge_router`) | — | `unit/test_agents.py` (`TestKnowledge`), `unit/test_profile.py`, `unit/test_cim.py`, `integration/test_postgres.py` |
| [18](18-import-cyme-and-cim.md) | Import CYME, CIM and BDGD | `importers/cyme/*`, `importers/cim/*`, `gridwright-etl/`, `geo/crs.py`, `services/bootstrap.py`, `services/import_service.py` | — | `unit/test_cyme_import.py`, `unit/test_cim_import.py`, `gridwright-etl/tests/`, `integration/test_import_database.py`, `unit/test_crs_and_naming.py`, `integration/test_real_mdb.py`, `integration/test_real_cim.py` |
| [19](19-nahb-files-and-cim-export.md) | .nahb files and CIM export | `formats/nahb/*`, `cim/*`, `api/v1/files.py`, `api/v1/feeders.py` (cim, cim.xml) | `WorkspaceStore.applyActions()` (`download`) | `unit/test_nahb_format.py`, `unit/test_cim.py`, `unit/test_api.py` |
| [20](20-cli-and-mcp-server.md) | CLI and MCP server | `cli.py`, `mcp_server.py` | — | `unit/test_agents.py` (`test_mcp_server`) |
| [21](21-sld-sketch-import.md) | Hand-drawn SLD import | `sketch/*`, `api/v1/sketches.py`, `store/postgres_sketches.py`, `agents/tools.py` (`import_sld_sketch`) | `features/sketch/*` | `unit/test_sketch.py`, `unit/test_sketch_api.py`, `unit/test_live_progress.py`, `e2e/test_ui.py` |
| [22](22-frontend-architecture.md) | Frontend architecture | `main.py` (`_mount_frontend`), `config.py` (`static_dir`) | everything under `frontend/src/` | `core/symbols.spec.ts`, `features/sketch/pan-zoom.spec.ts`, `e2e/test_ui.py` |
| [25](25-network-hierarchy-view-selection.md) | Network hierarchy: what the map and SLD draw | `services/hierarchy_service.py` (`feeder_views`), `store/*` (`network_extent`) | `features/map/layers-panel.component.ts`, `core/workspace.store.ts` (selections), `map-view.component.ts`, `features/sld/*` (multi-frame), `app.ts` (chat collapse) | `unit/test_services.py`, `layers-panel.spec.ts`, `e2e/test_ui.py` |
| [24](24-sld-diagram.md) | Single-line diagram (SLD document) | `sld/*`, `services/sld_service.py`, `sketch/diagram.py`, `db/repository.py` (`load_diagram`, `save_diagram`), `api/v1/feeders.py` (sld) | `features/sld/*`, `map-view.component.ts`, `WorkspaceStore.sldVersion` | `unit/test_sld.py`, `unit/test_nahb_format.py`, `integration/test_postgres.py`, `gridwright-vision/tests/test_sld.py` |
| [27](27-gridwright-study-standalone.md) | Gridwright Study service (OpenDSS studies) | `services/gridwright_study_client.py`, `services/study_history.py`, `api/v1/studies.py`, `agents/tools.py` (study tools), `agents/prompts.py` (`engineer`), `agents/rules_planner.py` (`_study_intent`), `agents/genui/__init__.py` (`_study_result`) | `core/workspace.store.ts` (`showStudyOverlay`), `core/study-state.ts`, `map-view.component.ts` (study layers), `study-legend.component.ts`, `app.ts` (hook) | `unit/test_grid_study.py`, `unit/test_study_history.py`, `gridwright-study/tests/*` |
| [26](26-sld-editor-angular.md) | SLD editor library (ngx-sldeditor) | — | `frontend/projects/ngx-sldeditor/*` | `npm run sld:test:core`, `sld:test:ui`, `sld:check` (in `frontend/`) |
| [28](28-voice-control.md) | Voice control (Gridwright Voice) | `voice/*`, `api/v1/voice.py`, `services/gridwright_voice_client.py`, `api/v1/chat.py` (`MessageIn.context`), `agents/service.py` (`Screen:` line), `agents/runtime.py` (`_entity_context`), `config.py` (`GRIDWRIGHT_VOICE_*`, `GRIDWRIGHT_VOICE_*`) | `features/voice/*` (incl. `live-draft.ts`), `features/chat/composer/` (mic, modes, voice line, `voice-input.ts`), `core/chat.service.ts` (context on every message), `core/workspace.store.ts` (new UI actions), `core/models.ts` (`UiAction`, `ScreenContext`, `VoiceDecision`) | `unit/test_voice_*.py`, `gridwright-voice/tests/*`, `features/voice/*.spec.ts`, `core/workspace.store.spec.ts` |

| [29](29-3d-view.md) | 3D view (Gridwright 3D) | `services/gridwright_3d_client.py`, `api/v1/scenes.py`, `domain/grid.py` (`around`), `store/*` (`revision`, `surroundings`, `sharing_poles`), `agents/tools.py` (`check_clearances`) | `features/scene3d/*`, `map-view.component.ts`, `core/workspace.store.ts` (`threeD`) | `unit/test_scenes.py`, `features/scene3d/**/*.spec.ts`, `gridwright-3d/tests/` |

---

## 9. Change history

| Date | Change | Files |
|---|---|---|
| 2026-12-20 | Voice review fixes: frontend `features/voice/live-draft.ts` (`LiveDraft`, dictate-mode live writing); `core/workspace.store.spec.ts` listed; `gridwright-voice/` tree completed (`errors`, `logging`, `.claude/`, `docs/` incl. `integration/main-app.md`, `tools/`, 176 + 4 tests); ADRs 0013 and 0014 in the table; `features/voice/` tree and the composer's voice role listed | [28](28-voice-control.md), [22](22-frontend-architecture.md) |
| 2026-12-20 | `gridwright-voice/` standalone speech service (port 8096); backend `voice/` package (context, catalogue.yaml + catalogue, normalise, slots, router, models, actions, runtime, stream), `api/v1/voice.py`, `services/gridwright_voice_client.py`, `tests/unit/test_voice_{catalogue,router,context,api}.py`; frontend `features/voice/` | [28](28-voice-control.md) |
| 2026-12-12 | `gridwright-study/` implemented (phase 1); backend `services/gridwright_study_client.py`, `api/v1/studies.py`, `tests/unit/test_grid_study.py` | [27](27-gridwright-study-standalone.md) |
| 2026-11-12 | `sld-editor/` removed; the library moved to `frontend/projects/ngx-sldeditor`; `sld/` rebuilt for SLD document 2.0 (`document`, `content`, `render`, `sync`; `model`, `reconcile`, `info` removed); `domain/properties.py`; `api/v1/sld.py`; migration 0007; `features/properties/`; gridwright-vision `schema/sld-symbols.json`, `ACCURACY.md` | [24](24-sld-diagram.md), [26](26-sld-editor-angular.md), [23](23-gridwright-vision-standalone.md) |
| 2026-11-10 | `sld-editor/` standalone Angular workspace (npm `ngx-sldeditor`) added at the root | [26](26-sld-editor-angular.md) |
| 2026-10-29 | `layers-panel.spec.ts`; flow doc 25 (Network Hierarchy, per-view selections, multi-feeder SLD canvas) | [25](25-network-hierarchy-view-selection.md) |
| 2026-10-28 | `sld/` package (SLD document) replaces `layout/schematic.py`; `services/sld_service.py`, `sketch/diagram.py`, migration 0006, `features/sld/`, `docs/nahb-schema/sld.schema.json`; gridwright-vision `sld.py`, `view.py`, vendored `sld.schema.json` | [24](24-sld-diagram.md), [23](23-gridwright-vision-standalone.md) |
| 2026-10-24 | `gridwright-vision/` standalone project added at the root | [23](23-gridwright-vision-standalone.md) |
| 2026-10-11 | Repository layout decided (backend/, frontend/, docs/ at the root) | ADR 0004 |
| 2026-10-19 | Folder structure documented | — |
| 2026-12-13 | `backend/src/gridwright/domain/der.py` (DER attribute convention and checks); gridwright-study `core/economics.py`, `core/multifeeder.py`, `core/tcc.py`, `core/yearly.py`, `studies/{protection_coordination,arc_flash,motor_starting,yearly_energy,microgrid_island}/` |
| 2026-12-28 | `gridwright_3d/captures/`, `api/v1/captures.py`, `demo.py`, `features/scene3d/` (captures), ADR 0020 ([29](29-3d-view.md)) |
| 2026-12-27 | `gridwright-3d/`, `features/scene3d/`, `api/v1/scenes.py`, `services/gridwright_3d_client.py`, `tests/unit/test_scenes.py`, ADR 0019 ([29](29-3d-view.md)) |
| 2026-12-26 | `gridwright-etl/`, `importers/report.py` (was `importers/cyme/report.py`), `domain/grid.py`, `cim/grid.py`, `db/grid_repository.py`, `api/v1/grid.py`, migration 0008 ([18](18-import-cyme-and-cim.md)) |
| 2026-12-27 | `features/camera/`, `tests/unit/test_voice_camera.py`, `tests/evals/pictures.py` ([28](28-voice-control.md)) |
| 2027-01-02 | `gridwright-relay/`, `services/gridwright_relay_client.py`, `agents/study_capacity.py`; root `CLAUDE.md`, `.claude/`, `.mcp.json` ([15](15-llm-gateway.md)) |
| 2027-01-02 | `services/study_history.py`, `core/study-state.ts`, `core/findings-state.ts`, `core/geometry-cache.ts`, `features/map/study-legend.component.ts`, `tests/fixtures/study_service.py`, `gridwright-study/tests/test_history.py` ([27](27-gridwright-study-standalone.md)) |
| 2027-01-02 | CI jobs for study, vision, voice, relay and the browser tests; `gridwright-study/tests/contract_checks.py` (shared by the contract and motor tests) |
| 2027-01-02 | `agents/study_table.py`, `tests/unit/test_study_table.py`; gridwright-study `core/tables.py`, `studies/sweep.py`, `docs/results-table.md` ([27](27-gridwright-study-standalone.md)) |
