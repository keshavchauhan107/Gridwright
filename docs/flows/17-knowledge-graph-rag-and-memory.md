# Knowledge, Graph RAG and long-term memory

> Part of the [flow docs](README.md). Last verified against the code: 2026-10-19.

## 1. What it does

The knowledge service gives the agents grounded facts. It turns the rule book, the IEC CIM ontology, the equipment
library, the learned design practice, every existing feeder ("archetypes"), the substations and the agent skills into
text **chunks**, embeds them, and links them in a **knowledge graph**. A query runs a hybrid retrieval: vector top-k,
then one hop of graph expansion, then a re-rank with diversity caps. The same service stores **long-term memories**
(user preferences, design decisions) and turns an existing feeder into a design-spec template ("make a feeder like
RIVERSIDE-6").

A separate, offline part learns the **design profile** (size envelopes, typical equipment, construction patterns) from
`NET.mdb`. The profile sets default rule limits and typical equipment, and it feeds the `practice:*` chunks.

Related ADRs: [0007](../adr/0007-database-system-of-record-and-cim.md) (database as system of record, `real[]`
embeddings without pgvector, CIM as the ontology that seeds the graph) and
[0009](../adr/0009-rulebook-as-data-and-cim-reference-feeders.md) (rules carry rationale and CIM references, so they
become chunks and `governs` edges).

## 2. Entry points

| Trigger | Where | Calls |
|---|---|---|
| Startup warm-up (background task) | [extensions.py:83](../../backend/src/gridwright/services/extensions.py#L83) `warm` | `store.overview()` then `knowledge.build()` |
| Chat turn changed a feeder | [agents/service.py:190](../../backend/src/gridwright/agents/service.py#L190) | background `_refresh_knowledge` → `knowledge.build()` |
| Every chat turn (context) | [agents/service.py:115](../../backend/src/gridwright/agents/service.py#L115) `_prepare` | `knowledge.recall(text)` (top 3 memories, score ≥ 0.15) |
| Agent tool `search_knowledge` | [tools.py:898](../../backend/src/gridwright/agents/tools.py#L898) | `knowledge.search(query, k=5, kinds)` |
| Agent tool `similar_feeders` | [tools.py:918](../../backend/src/gridwright/agents/tools.py#L918) | `knowledge.similar_feeders(description)` |
| Agent tool `remember` / `recall` | [tools.py:935](../../backend/src/gridwright/agents/tools.py#L935), [tools.py:945](../../backend/src/gridwright/agents/tools.py#L945) | `knowledge.remember(fact, thread_id, feeder)` / `knowledge.recall(query)` |
| Agent tool `create_feeder` with `like_feeder` | [tools.py:617](../../backend/src/gridwright/agents/tools.py#L617) | `knowledge.spec_like(code, ...)` |
| `GET /api/v1/knowledge/search?q=&k=&kind=` | [geo.py:66](../../backend/src/gridwright/api/v1/geo.py#L66) | `knowledge.search(q, k, kinds={kind})` |
| `POST /api/v1/knowledge/rebuild` | [geo.py:76](../../backend/src/gridwright/api/v1/geo.py#L76) | `knowledge.build()` |
| `GET /api/v1/knowledge/graph/{node}?depth=1..2` | [geo.py:81](../../backend/src/gridwright/api/v1/geo.py#L81) | `ensure_built()` then `neighbourhood(node, depth)` |
| `gridwright profile --eqp --net [--out|--db]` | [cli.py:207](../../backend/src/gridwright/cli.py#L207) | `import_cyme` → `build_design_profile` → JSON file or `kb_document` |
| First start with a database | [database.py:48](../../backend/src/gridwright/services/database.py#L48) `load_database_profile` | `get_document("design_profile")`, else `learn_profile` and `put_document` |
| MCP server | [mcp_server.py:53](../../backend/src/gridwright/mcp_server.py#L53) | its own `KnowledgeService(services)` (hashing embedder, no persistence) |

The frontend has no direct knowledge UI. Knowledge reaches the user through chat answers (see
[12-chat-turn-end-to-end.md](12-chat-turn-end-to-end.md)).

## 3. Flow at a glance

```mermaid
sequenceDiagram
    autonumber
    participant T as Trigger (warm-up / chat / REST)
    participant K as KnowledgeService
    participant S as Services (hierarchy, store, rulebook)
    participant C as corpus / cim_corpus
    participant E as Embedder (Hashing or OpenAI-compatible)
    participant R as KnowledgeRepository
    participant DB as PostgreSQL (kb_*, memory_item)

    T->>K: build()
    K->>S: hierarchy.get(), store.library(), rulebook.catalogue(params)
    K->>C: rule_chunks, practice_chunks(profile), hierarchy_chunks
    loop every feeder in the hierarchy
        K->>S: store.get_network(code)
        K->>C: feeder_chunk(net, library, ...)
    end
    K->>C: equipment_chunks(library, usage), cim_chunks(rules), skill_chunks(skills_dir)
    K->>R: load_vectors() + load_memories() (memories once per process)
    R->>DB: SELECT kb_chunk (id, content_hash, embedder, embedding), memory_item
    K->>E: embed(texts of chunks whose hash or embedder changed)
    K->>K: _build_graph(chunks, hierarchy, cim_edges(rules))
    K->>R: save_corpus(chunks, vectors, nodes, edges)
    R->>DB: DELETE kb_edge, kb_node, kb_chunk; INSERT in batches of 500

    T->>K: search(query, k, kinds)
    K->>E: embed([query])
    K->>K: cosine vs every vector (x kind weight), top 2k
    K->>K: expand 1 hop from top k seeds (skip hubs, degree > 25)
    K->>K: re-rank: cosine + 0.1 x seed score (not for cim/rule)
    K->>K: diversity caps (graph hits, per kind)
    K-->>T: list[Hit]
```

## 4. Step-by-step walkthrough

### 4.1 Construction (which embedder, which repository)

1. **[`attach_extensions`](../../backend/src/gridwright/services/extensions.py#L42)** runs in the lifespan after the
   profile is loaded (see [01-startup-and-configuration.md](01-startup-and-configuration.md)).
   - **[`_embedder`](../../backend/src/gridwright/services/extensions.py#L31)** returns an
     `OpenAICompatibleEmbedder(base_url, model, api_key)` only when `GRIDWRIGHT_EMBEDDING_MODEL` is set **and** at least
     one OpenRouter key exists. The base URL is `GRIDWRIGHT_EMBEDDING_BASE_URL` or `GRIDWRIGHT_OPENROUTER_BASE_URL`; the
     key is the first OpenRouter key. Otherwise it returns `HashingEmbedder()`.
   - With a database (`postgres_store(services)` is not `None`), the service gets a
     `PostgresKnowledgeRepository(store.sessions)`. Without one it gets a `FileKnowledgeRepository` for
     `<workspace dir>/memories.json` (via the `memory_path` argument).
   - The service is stored as `services.extras["knowledge"]`, and the `ChatService` receives it.
2. **[`KnowledgeService.__init__`](../../backend/src/gridwright/knowledge/service.py#L71)** keeps three in-memory
   structures: `chunks: dict[id, Chunk]`, `vectors: dict[id, list[float]]` and `graph: networkx.Graph`. An
   `asyncio.Lock` serialises builds. `skills_dir` defaults to `gridwright/agents/skills`. `built_at` is `None` until the
   first build.

### 4.2 Embedders

| Embedder | Name stored with each vector | How it works |
|---|---|---|
| [`HashingEmbedder`](../../backend/src/gridwright/knowledge/embedding.py#L61) | `hashing-v1-512` | Feature hashing into 512 dimensions: each token (`w:` weight 1.0), its character trigrams with `#` padding (`c:` weight 0.3), and token bigrams (`b:` weight 0.5). Each feature is hashed with BLAKE2b (8 bytes); the low bits pick the slot, bit 63 picks the sign. The vector is L2-normalised. Deterministic, offline, no dependencies. |
| [`OpenAICompatibleEmbedder`](../../backend/src/gridwright/knowledge/embedding.py#L87) | `openai-compatible:<model>` | `POST {base_url}/embeddings` with `{"model", "input"}` in batches of 64, `Authorization: Bearer <key>`, 30 s timeout. Results are sorted by `index` and L2-normalised. `dim` is nominally 1536 but is not checked. |

[`tokens`](../../backend/src/gridwright/knowledge/embedding.py#L42) lower-cases the text, extracts `[a-z0-9]+(\.[0-9]+)?`
tokens and appends synonyms from [`_SYNONYMS`](../../backend/src/gridwright/knowledge/embedding.py#L19) (`dt` →
`transformer`, `rmu` → `switch`, `hvds` → `single phase transformer`, `ug` → `underground`, and so on). This is
why "DT" and "transformer" match with the hashing embedder. Because vectors are normalised,
[`cosine`](../../backend/src/gridwright/knowledge/embedding.py#L57) is a plain dot product.

### 4.3 Building the index: `KnowledgeService.build()`

[`build`](../../backend/src/gridwright/knowledge/service.py#L107) takes the lock, then:

1. **Reads the sources**: `services.hierarchy.get()`, `services.store.library()` and
   `services.rulebook.catalogue(services.networks.params)`, the *effective* rule book with the operator's overrides
   (see [11-validation-and-rulebook.md](11-validation-and-rulebook.md)).
2. **Makes the chunks** ([corpus.py](../../backend/src/gridwright/knowledge/corpus.py)). Every
   [`Chunk`](../../backend/src/gridwright/knowledge/corpus.py#L24) has `id`, `kind`, `title`, `text`, `refs` (graph
   node ids it links to) and `metadata`.

   | Kind | Producer | Id | Text | `refs` |
   |---|---|---|---|---|
   | `rule` | [`rule_chunks`](../../backend/src/gridwright/knowledge/corpus.py#L78) | `rule:<id>` | id, severity, category, title, description, rationale, evidence, parameters, CIM classes, sources; "disabled" note | `rule:<id>`, `category:<c>`, `etype:<t>` per equipment type, the rule's `cim:*` references |
   | `practice` | [`practice_chunks`](../../backend/src/gridwright/knowledge/corpus.py#L133) | `practice:typical`, `:envelope`, `:patterns`, `:protection`, `:construction` | from `services.profile` (typical equipment, envelope median/p90/max, top 10 section patterns, top 8 fuse/transformer pairs) plus a fixed text on how an 11 kV feeder is built | `equipment_id:<id>` (typical), `etype:*` |
   | `substation` | [`hierarchy_chunks`](../../backend/src/gridwright/knowledge/corpus.py#L256) | `substation:<code>` | name, aliases, location, sub-region, first 30 feeders | `substation:<code>`, `sub_region:<code>` |
   | `feeder` | [`feeder_chunk`](../../backend/src/gridwright/knowledge/corpus.py#L222) | `feeder:<code>` | style (HVDS single-phase when more than half the DTs are 1-phase, else three-phase DT), DT count, installed and connected kVA, 3-phase and 1-phase km, switches, open points, top 6 equipment | `feeder:<code>`, `substation:<code>`, `equipment:<type>:<id>` for every equipment used |
   | `equipment` | [`equipment_chunks`](../../backend/src/gridwright/knowledge/corpus.py#L112) | `equipment:<type>:<id>` | ratings and key params, plus "Used N times in existing networks" | `equipment:<type>:<id>`, `etype:<type>` |
   | `cim` | [`cim_chunks`](../../backend/src/gridwright/knowledge/cim_corpus.py#L33) | `cim:<Class>` | class, standard, package, description, inheritance chain, all attributes, associations, enumeration literals, platform concepts that map to it, governing rules | `cim:<Class>`, parent, association targets, `etype:`/`level:`/`concept:` refs, `rule:<id>` |
   | `skill` | [`skill_chunks`](../../backend/src/gridwright/knowledge/corpus.py#L278) | `skill:<folder>` | first 4000 characters of `agents/skills/*/SKILL.md` | — |
   | `memory` | [`remember`](../../backend/src/gridwright/knowledge/service.py#L348) | `memory:<12 hex>` | the remembered fact | `feeder:<code>` when given |

   Feeders are loaded one by one with `store.get_network(code)`. A feeder that raises is logged
   (`feeder skipped in knowledge corpus`) and skipped; a feeder with no sections is skipped. While looping, the
   service counts `"<type>:<equipment_id>"` usage (spot loads excluded) for the equipment chunks. Only
   [`USEFUL_TYPES`](../../backend/src/gridwright/knowledge/corpus.py#L97) that are not placeholders become equipment
   chunks.
3. **Loads stored vectors**: `repository.load_vectors()` (Postgres: every `kb_chunk` row's hash, embedder and
   embedding; file repository: `{}`) merged with
   [`_load_memories`](../../backend/src/gridwright/knowledge/service.py#L95). `_load_memories` reads memories only once
   per process (`_memories_loaded`) and puts them into `self.chunks`; memory chunks already in `self.chunks` are then
   appended to the corpus, so memories survive rebuilds.
4. **Embeds what changed**. The text that is embedded is
   [`_embed_text`](../../backend/src/gridwright/knowledge/service.py#L52): `"<title>. <title>. <text[:1500]>"` (the title
   twice to weight it). [`_content_hash`](../../backend/src/gridwright/knowledge/service.py#L56) is its SHA-256. A stored
   vector is reused when its `embedder` equals the current `embedder_name` and either the chunk is a memory or the
   hash matches. All other chunks go to one `embedder.embed([...])` call.
5. **Swaps the in-memory index**: `self.chunks` and `self.vectors` are replaced.
6. **Builds the graph** with [`_build_graph`](../../backend/src/gridwright/knowledge/service.py#L181)
   (an undirected `networkx.Graph`):
   - every chunk is a node (`kind` attribute); every ref adds a `mentions` edge chunk → ref;
   - an `equipment:<type>:<id>` ref also adds `instance_of` → `etype:<type>`;
   - an `equipment_id:<id>` ref (from `practice:typical`) adds `same_as` edges to every equipment chunk with that id;
   - hierarchy edges: `substation:* -part_of-> sub_region:*`, `sub_region:* -part_of-> region:*`;
   - typed CIM edges from [`cim_edges`](../../backend/src/gridwright/knowledge/cim_corpus.py#L83): `subclass_of`
     (class → parent), `association` (with role and multiplicity), `maps_to` (`etype:cable` → `cim:ACLineSegment`,
     `level:feeder` → `cim:Feeder`, from [`CONCEPTS`](../../backend/src/gridwright/cim/mapping.py#L79)) and `governs`
     (`rule:CIM-003` → `cim:ACLineSegment`).
   Typed edges are added last, so on a pair that already had a `mentions` edge the typed relation wins (a simple
   graph keeps one edge per pair).
7. **Persists**: [`save_corpus`](../../backend/src/gridwright/knowledge/repository.py#L146) receives the chunks,
   `StoredVector`s, `GraphNode`s (id, kind, title when the node is a chunk) and `GraphEdge`s. The Postgres version
   deletes `kb_edge`, `kb_node` and `kb_chunk` and inserts everything again in one transaction, in batches of 500
   (`BATCH`). Memory chunks are not written to `kb_chunk`. Duplicate edges are removed by `(src, dst, relation)`.
   The file repository persists nothing here.
8. Sets `built_at` and logs `knowledge built` with chunk, embedded, node and edge counts. Returns the chunk count.

[`ensure_built`](../../backend/src/gridwright/knowledge/service.py#L206) calls `build(if_missing=True)` only when `built_at` is `None`.
`search`, `remember` and the graph route call it, so the first query after startup waits for the build if the
warm-up has not finished. `if_missing` re-checks `built_at` after taking the lock: a caller that queued behind the
warm-up uses its result instead of building the corpus a second time (on the Azure database one build takes about
3 minutes).

### 4.4 When the index is rebuilt

| When | How | Notes |
|---|---|---|
| Startup | `warm()` task in [extensions.py:83](../../backend/src/gridwright/services/extensions.py#L83) | Runs after the overview warm-up. Failures are logged (`knowledge warm-up failed`); the app keeps running. |
| After a chat turn that changed feeders | [agents/service.py:190](../../backend/src/gridwright/agents/service.py#L190) → `_refresh_knowledge` (line 197) | `ctx.changed_feeders` is filled by `create_feeder`, `edit_feeder`, `set_switch`, `undo_last_change` and `auto_fix` ([tools.py:669](../../backend/src/gridwright/agents/tools.py#L669), 713, 752, 761, 844). The task runs in the background; errors are logged. |
| On demand | `POST /api/v1/knowledge/rebuild` | Returns `{"chunks": n}`. |
| First use | `ensure_built()` | If nothing built yet. |

Edits made through the REST editing routes, `.nahb` imports and sketch commits do **not** trigger a rebuild; the
next chat edit, a restart or `POST /knowledge/rebuild` picks them up.

### 4.5 Hybrid retrieval: `search(query, k=6, kinds=None, graph_expand=True)`

[`search`](../../backend/src/gridwright/knowledge/service.py#L212):

1. `ensure_built()`, then embeds the query.
2. **Vector scoring**: cosine against every stored vector (filtered by `kinds` when given). In a mixed search
   (`kinds is None`) the score is multiplied by [`KIND_WEIGHT`](../../backend/src/gridwright/knowledge/service.py#L48)
   (`cim` = 0.85, others 1.0), so CIM definitions support but do not outrank network data. The top `2k` become
   `via="vector"` hits.
3. **Graph expansion** (when `graph_expand`): for each of the top `k` seeds that is a graph node, the candidates are
   - every neighbour that is itself a chunk (for example a CIM class and the rules that govern it), and
   - the neighbours of every neighbour whose degree is at most [`HUB_DEGREE`](../../backend/src/gridwright/knowledge/service.py#L47)
     = 25. Hubs such as `etype:transformer` (linked to every transformer chunk) are not expanded through.
   Each candidate that has a vector and passes the `kinds` filter is scored
   `cosine × weight + bonus`, where `bonus = GRAPH_BONUS (0.1) × max(seed score, 0)` except for
   [`SCHEMA_KINDS`](../../backend/src/gridwright/knowledge/service.py#L49) (`cim`, `rule`), which get no bonus. A graph hit
   replaces an existing hit only when its score is higher; it is marked `via="graph"`.
4. **Diversity caps**: hits are sorted by score and picked until `k`:
   - at most `max(1, k // 2)` graph hits;
   - at most `max(2, k // 2 + 1)` hits per kind when the search spans several kinds (`kinds` is `None` or has more than
     one entry); with a single kind the cap is `k`.
5. Returns `list[Hit]` ([`Hit`](../../backend/src/gridwright/knowledge/service.py#L60): `id`, `kind`, `title`, `text`,
   `score` rounded to 4 decimals, `via`, `metadata`).

Specialised entry points:

- [`similar_feeders(query, k=3)`](../../backend/src/gridwright/knowledge/service.py#L292) = `search(kinds={"feeder"}, graph_expand=False)`.
- [`neighbourhood(node, depth)`](../../backend/src/gridwright/knowledge/service.py#L281): breadth-first reach up to
  `depth`, grouped by node kind (or id prefix). Returns `{}` for an unknown node.

### 4.6 Feeder archetype → design spec: `spec_like`

[`spec_like(feeder_code, substation_code, name, target_load_kva)`](../../backend/src/gridwright/knowledge/service.py#L295)
loads the network and library and derives a `FeederDesignSpec`:

- `dt_strategy`: `HVDS_1P` when 1-phase DTs are at least as many as 3-phase DTs, else `THREE_PHASE`;
- `dt_count` = number of DTs, clamped to 1..600; `rmu_count` = switches ÷ 2, clamped to 1..30;
- `trunk_equipment` = most used non-placeholder 3-phase cable; `trunk_length_m` = total length of those cables,
  clamped to 500..30,000 m;
- `dt_equipment` = most used non-placeholder transformer.

`create_feeder` dumps this spec, overlays substation, name and mode, then lets any argument the LLM set explicitly win
(see [08-feeder-design-and-builder.md](08-feeder-design-and-builder.md)).

### 4.7 Long-term memory

- **[`remember(text, scope="user", thread_id, feeder)`](../../backend/src/gridwright/knowledge/service.py#L348)**:
  `ensure_built()`, creates chunk `memory:<uuid4 hex[:12]>` (kind `memory`, title `"<scope> memory"`, metadata
  `scope`, `thread_id`, `feeder`, `at`), embeds the **raw text** (not `_embed_text`), adds it to `chunks`, `vectors`
  and a `mentions` edge to `feeder:<code>`, then calls `repository.add_memory`. Returns the id.
  - Postgres ([repository.py:220](../../backend/src/gridwright/knowledge/repository.py#L220)): one `memory_item` row with
    `embedder` and `embedding`.
  - File ([repository.py:110](../../backend/src/gridwright/knowledge/repository.py#L110)): appends the chunk (without
    vector) to `memories.json` and rewrites the whole file in a worker thread. The vector is recomputed at the next
    process's first build.
- **[`recall(query, k=3, min_score=0.15)`](../../backend/src/gridwright/knowledge/service.py#L375)** = `search(kinds={"memory"},
  graph_expand=False)` filtered by score.
- **Chat use**: `ChatService._prepare` calls `recall(user text)` every turn and adds "Relevant long-term memories" to
  the context; errors are swallowed. The `remember` tool stores what the LLM decides is durable, with the thread id.

### 4.8 Design profile (`knowledge/profile.py`)

[`build_design_profile(networks, library, source)`](../../backend/src/gridwright/knowledge/profile.py#L79) is pure
computation:

1. [`feeder_metrics`](../../backend/src/gridwright/knowledge/profile.py#L52) per feeder: sections, transformers,
   installed kVA (from library ratings), connected kVA, 3-phase and 1-phase conductor length (phase count from the
   conductor's equipment), switches, open points, breakers.
2. `envelope`: for every metric, [`_quantiles`](../../backend/src/gridwright/knowledge/profile.py#L24) (min, p10, median,
   p90, max, mean) across feeders.
3. Counters: equipment usage per device type (top 15), section device patterns (`"fuse@from + transformer@to"`, top
   20 with share), phase usage per device type, fuse/transformer pairs on the same section (top 15), devices on the
   head sections, consumer classes with kVA quantiles.
4. `typical` from [`_typical_choices`](../../backend/src/gridwright/knowledge/profile.py#L192): the most used
   non-placeholder equipment per role (`trunk_cable_3p` needs ≥ 300 A, `feeder_breaker` ≥ 1000 A, `dt_1p`, `dt_3p`,
   `dt_fuse`, `rmu_switch`, ...).
5. `practice` from [`learn_practice`](../../backend/src/gridwright/knowledge/profile.py#L146): how the utility builds (nominal kV,
   frequency, overhead or underground, single- or three-phase transformers, fuse rating over transformer current,
   power factor). A key without evidence is left out; fuse sizing needs at least 30 pairs.
6. Returns a dict with `profile_version` 2, `source`, `feeders`, the sections above, `locations` (CYME location codes)
   and `per_feeder`.

How the profile reaches the running app:

- **No database**: [`build_services`](../../backend/src/gridwright/services/container.py#L89) reads
  `GRIDWRIGHT_KNOWLEDGE_DIR/design_profile.json` with [`load_profile`](../../backend/src/gridwright/services/container.py#L23).
- **Database**: [`load_database_profile`](../../backend/src/gridwright/services/database.py#L48) reads the
  `kb_document` row `design_profile`. If missing, [`learn_profile`](../../backend/src/gridwright/services/database.py#L35)
  builds it from every non-empty network in the store (source `"training data (database)"`); if that is empty it falls
  back to the JSON file. `gridwright-etl run --db --replace` stores a new one with the new network. The result is stored and applied.
- [`Services.apply_profile`](../../backend/src/gridwright/services/container.py#L69) rebuilds `NetworkService` with
  [`params_from_profile`](../../backend/src/gridwright/services/container.py#L33) (`max_transformers`,
  `max_installed_kva`, `max_conductor_length_3p_m` from the envelope maxima) and `typical`, and `EquipmentService`
  with `typical`.
- The knowledge build reads `services.profile` for the `practice:*` chunks.

## 5. Data contracts

`GET /api/v1/knowledge/search?q=fuse%20for%20a%2025%20kVA%20DT&k=4`:

```json
[
  {"id": "rule:PROT-003", "kind": "rule", "title": "PROT-003 Fuse sized for its transformers",
   "text": "Rule PROT-003 (warning, protection): ...", "score": 0.4123, "via": "vector",
   "metadata": {"severity": "warning", "enabled": true}},
  {"id": "practice:protection", "kind": "practice", "title": "Transformer protection practice",
   "text": "Fuse and transformer pairs used together: ...", "score": 0.3311, "via": "vector", "metadata": {}},
  {"id": "equipment:fuse:11KV_3P_10A", "kind": "equipment", "title": "11KV_3P_10A",
   "text": "fuse 11KV_3P_10A, 11 kV, 3-phase, rated 10 A. Used 6549 times in existing networks.",
   "score": 0.2950, "via": "graph", "metadata": {"type": "fuse", "id": "11KV_3P_10A", "used": 6549}}
]
```

`GET /api/v1/knowledge/graph/substation:RVSD?depth=1` → `{"node": "substation:RVSD", "neighbours": {"feeder":
["feeder:RVSD-11KV-013272", ...], "sub_region": ["sub_region:HILLTOP"]}}`
(scores and lists shortened; the substation chunk id equals its graph node id).

Tool results: `search_knowledge` → `{"results": [{id, kind, title, text[:600], score}]}`; `similar_feeders` →
`{"feeders": [{feeder, title, text[:400]}]}`; `remember` → `{"remembered": "memory:ab12cd34ef56"}`; `recall` →
`{"memories": ["..."]}`.

In-process types: [`Chunk`](../../backend/src/gridwright/knowledge/corpus.py#L24),
[`Hit`](../../backend/src/gridwright/knowledge/service.py#L60),
[`StoredVector`](../../backend/src/gridwright/knowledge/repository.py#L29) (`content_hash`, `embedder`, `vector`),
[`GraphNode`](../../backend/src/gridwright/knowledge/repository.py#L36),
[`GraphEdge`](../../backend/src/gridwright/knowledge/repository.py#L44),
[`Memory`](../../backend/src/gridwright/knowledge/repository.py#L52),
[`KnowledgeRepository`](../../backend/src/gridwright/knowledge/repository.py#L57) protocol.

Database tables ([db/models.py](../../backend/src/gridwright/db/models.py#L459), created by migration `0001_initial`):

| Table | Columns | Written by | Read by |
|---|---|---|---|
| `kb_chunk` | `id` PK, `kind`, `title`, `text`, `refs` JSON, `metadata` JSONB, `content_hash`, `embedder`, `embedding real[]`, `updated_at` | `save_corpus` (delete all + insert) | `load_vectors` |
| `kb_node` | `id` PK, `kind`, `label`, `properties` | `save_corpus` | nothing in the app (inspection and SQL only) |
| `kb_edge` | `src`, `dst`, `relation` (PK together), `properties`; index on `dst` | `save_corpus` | nothing in the app |
| `memory_item` | `id` PK, `scope`, `thread_id`, `feeder_code`, `text`, `embedder`, `embedding real[]`, `created_at` | `add_memory`, `gridwright db import-files` | `load_memories` |
| `kb_document` | `key` PK, `content` JSON, timestamps | `put_document` (upsert) | `get_document` (`design_profile`) |

The in-memory graph is rebuilt from the chunks on every build; `kb_node` and `kb_edge` are a persisted copy, not a
source.

## 6. State, persistence and side effects

| State | Where | Lifetime |
|---|---|---|
| Chunks, vectors, graph | `KnowledgeService` attributes | Process; replaced on every `build()` |
| Embeddings | `kb_chunk.embedding` (database mode) | Reused while hash and embedder name match. Without a database every start re-embeds everything (cheap with the hashing embedder). |
| Memories | `memory_item` or `backend/var/memories.json` | Durable |
| Design profile | `kb_document.design_profile` or `knowledge/design_profile.json` | Durable. With a database it is learned once and never refreshed automatically; use `gridwright profile --db` or delete the row. |

Side effects of `build()`: in database mode it rewrites three tables on every build (about a thousand chunks), so a
chat edit causes one background rewrite.

## 7. Errors, edge cases and fallbacks

- No knowledge service in `services.extras` → `DependencyUnavailableError` → HTTP 503 on the `/knowledge` routes.
- Query validation: `q` 2–300 characters, `k` 1–20, `depth` 1–2 → 422 otherwise.
- An unknown `kind` simply returns no hits; an unknown graph node returns `"neighbours": {}`.
- The embeddings API raising (`httpx.HTTPStatusError`) propagates: during warm-up it is logged, in a tool call it
  becomes a tool error, in `_prepare` the recall is skipped.
- Changing `GRIDWRIGHT_EMBEDDING_MODEL` changes `embedder_name`, so all chunks and stored memories are re-embedded at the
  next build. Memories re-embedded this way are not written back to `memory_item` (memories are excluded from
  `save_corpus`), so they are re-embedded on each later process start too.
- Memories imported by `gridwright db import-files` have an empty vector and are embedded on the next build.
- With the hashing embedder, scores are lexical: paraphrases without shared tokens or synonyms score low.
- `recall` drops hits below 0.15; `search` itself has no threshold.

## 8. Configuration

| Setting | Default | Effect |
|---|---|---|
| `GRIDWRIGHT_EMBEDDING_MODEL` | unset | With an OpenRouter key: use `OpenAICompatibleEmbedder`. Unset: `HashingEmbedder` (512-d). |
| `GRIDWRIGHT_EMBEDDING_BASE_URL` | unset | Embeddings endpoint; falls back to `GRIDWRIGHT_OPENROUTER_BASE_URL`. |
| `GRIDWRIGHT_OPENROUTER_API_KEYS` / `_FILE` | empty | The first key authorises embedding calls. |
| `GRIDWRIGHT_DATABASE_URL` | unset | Selects `PostgresKnowledgeRepository` (persisted index, memories, profile) vs `FileKnowledgeRepository`. |
| `GRIDWRIGHT_WORKSPACE_FILE` | `backend/var/workspace.nahb` | `memories.json` lives next to it without a database. |
| `GRIDWRIGHT_KNOWLEDGE_DIR` | `<repo>/knowledge` | Location of `design_profile.json`. |

Code constants in [service.py](../../backend/src/gridwright/knowledge/service.py#L46): `GRAPH_BONUS` 0.1, `HUB_DEGREE` 25,
`KIND_WEIGHT` `{"cim": 0.85}`, `SCHEMA_KINDS` `{cim, rule}`; `BATCH` 500 in repository.py; `recall` `k=3`,
`min_score=0.15`; `search_knowledge` uses `k=5`.

## 9. Tests

| Test | Covers |
|---|---|
| `tests/unit/test_agents.py::TestKnowledge::test_search_memory_and_archetype` | rule retrieval, mixed search, remember/recall, memories surviving rebuilds, `memories.json` persistence, `spec_like` |
| `tests/unit/test_agents.py::test_geo_and_knowledge_api` | `/knowledge/search`, `/rebuild`, `/graph/{node}` |
| `tests/unit/test_cim.py::test_cim_in_the_knowledge_graph` | CIM chunks and `governs` / `subclass_of` / `maps_to` edges, CIM retrieval |
| `tests/unit/test_profile.py` | `feeder_metrics`, `build_design_profile` on the fixture network |
| `tests/integration/test_postgres.py::test_knowledge_graph_in_database` | `kb_chunk`/`kb_edge` persistence, embedding reuse (zero calls on rebuild), memories in `memory_item` (needs `GRIDWRIGHT_TEST_DATABASE_URL`) |
| `tests/integration/test_real_mdb.py::test_profile_learns_practice` | profile from the real `NET.mdb` (needs the Access ODBC driver) |

```bash
cd backend
uv run pytest tests/unit/test_agents.py -k "Knowledge or knowledge" tests/unit/test_cim.py tests/unit/test_profile.py
uv run pytest tests/integration/test_postgres.py -k knowledge   # with GRIDWRIGHT_TEST_DATABASE_URL set
```

## 10. How to extend or change this flow

- **Add a new chunk kind**: write a producer in `knowledge/corpus.py` (give it meaningful `refs`), call it in
  `KnowledgeService.build`, add the kind to the `Literal` in `KnowledgeArgs` ([tools.py:890](../../backend/src/gridwright/agents/tools.py#L890))
  and to the `Chunk.kind` comment, and decide whether it belongs in `KIND_WEIGHT` or `SCHEMA_KINDS`.
- **Add a typed relation**: return more `GraphEdge`s from `cim_edges` (or a new function) and pass them to
  `_build_graph`. Remember that `nx.Graph` keeps one edge per node pair.
- **Change the hashing features**: bump `HashingEmbedder.name` (`hashing-v1-512`) so stored vectors are not reused.
- **Use pgvector later**: replace `load_vectors` + in-process cosine with a SQL nearest-neighbour query; keep the
  `Embedder` protocol.
- **Re-learn the profile**: `uv run gridwright profile --eqp ... --net ... [--db]`; without `--db` also commit
  `knowledge/design_profile.json`.
- Update this doc (diagram, steps, constants), its change history, the change log in [README.md](README.md) and
  `prompt.md` (sections 8 and 10.5).

## 11. Change history

| Date | Change | Files |
|---|---|---|
| 2026-10-11 | Design profile extracted from `NET.mdb` (Phase 0) | `knowledge/profile.py`, `knowledge/design_profile.json` |
| 2026-10-12 | Knowledge base, graph and memories persisted in PostgreSQL; CIM classes and typed edges added to the graph (ADR 0007) | `knowledge/repository.py`, `knowledge/cim_corpus.py` |
| 2026-10-14 | Rules from the rule book (rationale, evidence, sources) become chunks (ADR 0009) | `knowledge/corpus.py` |
| 2026-10-19 | Flow documented | — |
| 2026-12-07 | `ensure_built` no longer rebuilds after waiting for the warm-up (`build(if_missing=True)`); the first chat after a start had waited for two full builds (~5.5 min) | `knowledge/service.py`, `tests/unit/test_agents.py` |
| 2026-12-26 | Design profile v2 with `practice`; chunks and graph use `region:*` and `sub_region:*`; the CIM corpus covers the grid classes | `knowledge/profile.py`, `knowledge/corpus.py`, `knowledge/service.py`, `cim/ontology.py` |
