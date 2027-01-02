# Persistence: store port and database

> Part of the [flow docs](README.md). Last verified against the code: 2026-12-26.

## 1. What it does

Services never talk to a database directly. They depend on the `Store` protocol, a port with two adapters:

- **`MemoryStore`** keeps the hierarchy, networks, equipment library and edit log in memory. It autosaves them to a
  `.nahb` workspace file (`backend/var/workspace.nahb`) with coalesced, atomic writes. Use it for laptops and tests,
  where there is no PostgreSQL.
- **`PostgresStore`** maps the same calls onto SQLAlchemy 2 async + asyncpg tables in one PostgreSQL schema
  (`GRIDWRIGHT_DATABASE_SCHEMA`). With `GRIDWRIGHT_DATABASE_URL` set, this is the system of record. Companion adapters
  keep chats, photos, sketches, the rule book, validation runs, the LLM call log and the knowledge graph in the same
  schema.

The schema needs no extensions. Coordinates are `lon`/`lat` float columns, and embeddings are `real[]`. A user with
rights only inside its own schema can run it. Alembic migrations `0001`…`0008` create the schema and run on startup.
Reads are designed for a **remote** database at about 0.5 s per round trip: a feeder or the whole hierarchy loads in
**one statement** via JSON aggregation, and the map overview is set-based and cached by a fingerprint.

ADRs: [0005 store port](../adr/0005-store-port.md) and
[0007 database as system of record, no extensions](../adr/0007-database-system-of-record-and-cim.md).

## 2. Entry points

| Trigger | Where | Calls |
|---|---|---|
| App startup | [container.py:83](../../backend/src/gridwright/services/container.py#L83) `build_services` | `MemoryStore(workspace_file)` or `PostgresStore(create_engine(...), session_factory(...))` |
| App startup (DB) | [database.py:25](../../backend/src/gridwright/services/database.py#L25) `prepare_database` | `db.session.migrate` → Alembic `upgrade head` |
| Every service read/write | `services.store.*` (e.g. [network_service.py:77](../../backend/src/gridwright/services/network_service.py#L77) `apply`) | `get_network`, `save_network`, `append_commands`, … |
| `gridwright db upgrade` | [cli.py:253](../../backend/src/gridwright/cli.py#L253) | `migrate(engine, schema)` |
| `gridwright db status` | [cli.py:270](../../backend/src/gridwright/cli.py#L270) | row count of every table in the schema |
| `gridwright db import-files [--var DIR]` | [cli.py:303](../../backend/src/gridwright/cli.py#L303) | [`import_workspace_files`](../../backend/src/gridwright/services/file_migration.py#L26) |
| `gridwright import-cyme --db` | [cli.py:31](../../backend/src/gridwright/cli.py#L31) | `import_service.persist_import` (one transaction + `import_job` row) |
| `gridwright-etl run PATH --db [--replace]` | [cli.py:56](../../gridwright-etl/src/gridwright_etl/cli.py#L56) | `import_service.persist_document` (one transaction; `--replace` clears the old networks first) |
| `GET /api/v1/grid…` | [grid.py](../../backend/src/gridwright/api/v1/grid.py) | `Store.grid(substation=, feeder=)`, `Store.save_grid` (`.nahb` import) → [`db/grid_repository.py`](../../backend/src/gridwright/db/grid_repository.py) |
| `alembic …` (manual) | [backend/alembic.ini](../../backend/alembic.ini) → [migrations/env.py](../../backend/src/gridwright/db/migrations/env.py) | builds an engine from `Settings` |

## 3. Flow at a glance

Saving and loading one feeder through each adapter:

```mermaid
sequenceDiagram
    autonumber
    participant NS as NetworkService.apply
    participant MS as MemoryStore
    participant F as workspace.nahb
    participant PS as PostgresStore
    participant R as db.repository
    participant PG as PostgreSQL (schema)

    NS->>MS: get_network(code)
    MS-->>NS: deep copy of FeederNetwork
    NS->>MS: save_network(new_net) [lock]
    MS->>MS: _networks[code] = copy, _save() → dirty
    MS-)F: _delayed_flush (0.5 s) → nahb_bytes → tmp + os.replace
    NS->>MS: append_commands(record) → id = last + 1

    NS->>PS: get_network(code)
    PS->>R: load_network(session, code)
    R->>PG: 1 SELECT (feeder + 4 json_agg subqueries)
    PG-->>R: head, source, nodes[], sections[], devices[], loads[]
    R-->>PS: FeederNetwork
    NS->>PS: save_network(new_net)
    PS->>R: transaction: replace_network
    R->>PG: SELECT feeder · DELETE loads/devices/sections/nodes · UPDATE feeder(version+1) · INSERT ... (chunks of 5000)
    PG-->>PS: COMMIT
    NS->>PS: append_commands(record)
    PS->>PG: transaction: INSERT edit_command RETURNING id
```

## 4. Step-by-step walkthrough

### 4.1 The port: `store/base.py`

[`Store`](../../backend/src/gridwright/store/base.py#L35) is a `typing.Protocol`. Adapters do not inherit from it; they
match it structurally.

| Method | Contract |
|---|---|
| `hierarchy() -> Hierarchy` | all four levels (regions … feeders) |
| `save_entity(entity)` | upsert one `Region \| SubRegion \| Substation \| Feeder` |
| `delete_entity(kind, code)` | delete one entity. Raises `NotFoundError` if absent. |
| `get_network(code) -> FeederNetwork` | full feeder content. Raises `NotFoundError` if the feeder does not exist. |
| `save_network(net)` | replace the feeder's full content (the feeder entity must exist) |
| `get_diagram(code) -> SldDiagram \| None` / `save_diagram(diagram)` | the feeder's single-line diagram document ([24](24-sld-diagram.md)); `None` until first stored |
| `node_index() -> {feeder: {node ids}}` | used by cross-feeder validation (ties) |
| `overview() -> (etag \| None, GeoJSON)` | sections and sources of every georeferenced feeder (map context layer) |
| `revision() -> str` | changes with every change of a network, the grid or the library; the same value means the same data, also after a restart. 3D scenes are found by it ([29](29-3d-view.md)) |
| `surroundings(feeders) -> (networks, GridModel)` | some feeders with what stands around them: low voltage, poles, substations, passing high-voltage lines; for reading only |
| `sharing_poles(code) -> [feeder code]` | the other feeders with lines on poles of this one |
| `library() -> EquipmentLibrary` / `save_equipment(library)` | equipment catalogue (upsert/merge) |
| `append_commands(record) -> CommandRecord` | append to the edit log. The store assigns `id`. |
| `history(code, limit)` | edit log of a feeder, newest first |
| `mark_undone(id)` | flag a record as undone |
| `close()` | flush or dispose |

[`CommandRecord`](../../backend/src/gridwright/store/base.py#L23) has the fields `id`, `feeder_code`, `thread_id`,
`actor`, `summary`, `commands`, `inverse`, `created_at` and `undone`.
[`hierarchy_entities(h)`](../../backend/src/gridwright/store/base.py#L18) lists entities parents first. Importers use it
so that foreign keys are satisfied.

Other stores follow the same pattern: a protocol with a file adapter and a Postgres adapter, chosen in
[`attach_extensions`](../../backend/src/gridwright/services/extensions.py#L42).

| Concern | File adapter | Postgres adapter |
|---|---|---|
| Threads | `FileThreadStore` | [`PostgresThreadStore`](../../backend/src/gridwright/store/postgres_threads.py#L76) |
| Attachments | `FileAttachmentStore` | [`PostgresAttachmentStore`](../../backend/src/gridwright/store/postgres_attachments.py#L20) |
| Sketches | `FileSketchStore` | [`PostgresSketchStore`](../../backend/src/gridwright/store/postgres_sketches.py#L21) |
| Rule book | in-memory repository | [`PostgresRulebookRepository`](../../backend/src/gridwright/store/postgres_rules.py#L80) |
| Validation runs | in-memory repository | [`PostgresValidationRunRepository`](../../backend/src/gridwright/store/postgres_rules.py#L215) |
| LLM call log | none | [`PostgresLlmCallLog`](../../backend/src/gridwright/store/postgres_rules.py#L283) |
| Knowledge | `memories.json` | [`PostgresKnowledgeRepository`](../../backend/src/gridwright/knowledge/repository.py#L131) |

### 4.2 `MemoryStore` (workspace mode)

[`MemoryStore(workspace, document)`](../../backend/src/gridwright/store/memory.py#L34):

1. **Load.** When no `document` is given and the workspace file exists, `read_nahb(workspace, keyring=...)` decrypts
   the sealed file with the store's `keyring` (`NahbKeyring.from_settings(settings)` from `build_services`; ADR 0013;
   a plain ZIP or missing key raises `FileFormatError` and stops startup) and parses the ZIP
   container. See [19-nahb-files-and-cim-export.md](19-nahb-files-and-cim-export.md) and
   [nahb-format.md](../nahb-format.md). The store then keeps:
   - `_hierarchy`
   - `_networks: dict[feeder_code, FeederNetwork]`
   - `_library`
   - `_history`, the edit log, restored from `provenance["history"]`
2. **Reads.**
   - `hierarchy()` and `get_network()` return **deep copies**, so callers can mutate freely.
   - `library()` returns the live `EquipmentLibrary`, not a copy.
   - `overview()` keeps the collection until the workspace revision changes, and returns the revision as the ETag. It
     keeps each feeder's features with the network object they came from. A save stores a new object, so only the
     saved feeders are converted again. It gives other requests a turn between feeders. A thread was slower for
     everyone: it competes with the event loop for the interpreter.
   - `history()` filters `_history` newest first.
3. **Writes.** Every mutator takes `self._lock` (an `asyncio.Lock`), changes the dicts and calls
   [`_save()`](../../backend/src/gridwright/store/memory.py#L62).
   - `save_entity` sorts the level list by code. For a new `Feeder` it also creates an empty
     `FeederNetwork(head_node_id="")`.
   - `delete_entity` of a feeder also drops its network.
   - `save_network` raises `NotFoundError` if the feeder is not in the hierarchy.
   - `save_equipment` merges items with `library.add`.
   - `append_commands` assigns `id = last id + 1`.
   - `mark_undone` sets `undone=True` on the record.
4. **Coalesced autosave.** `_save()` only marks the store dirty and starts one `_delayed_flush` task if none is
   running. The task sleeps `save_delay_s = 0.5` s and then calls
   [`flush()`](../../backend/src/gridwright/store/memory.py#L65). `flush()`:
   - Builds a `NahbDocument` with all networks, the full library (`prune_equipment=False`) and the **last 500**
     history records. It does this under the lock, unless the lock is already held.
   - Serialises and seals it with `nahb_bytes(..., keyring=self.keyring)`.
   - Writes it off the event loop (`asyncio.to_thread`) to `workspace.tmp`, then calls `os.replace` onto the real
     path. The replace is atomic, so a crash never leaves a half-written workspace.

   A burst of edits therefore produces one file write.
5. **Close.** `close()` cancels the pending delayed flush and flushes immediately (see shutdown in
   [01 §4.5](01-startup-and-configuration.md)).

There are no transactions in workspace mode. Each method is atomic with respect to the lock, and durability is
"within about 0.5 s".

### 4.3 `PostgresStore` (database mode)

[`PostgresStore(engine, sessions)`](../../backend/src/gridwright/store/postgres.py#L43) holds the `AsyncEngine`, an
`async_sessionmaker` and two process-local caches: `_library` and `_overview`. Every method opens its own session:

| Method | Session | SQL (via `db/repository.py`) |
|---|---|---|
| [`hierarchy`](../../backend/src/gridwright/store/postgres.py#L52) | read | `load_hierarchy`: **1 statement** |
| [`save_entity`](../../backend/src/gridwright/store/postgres.py#L56) | `transaction` | `upsert_hierarchy` with a one-entity `Hierarchy`: `INSERT … ON CONFLICT (code) DO UPDATE` |
| [`delete_entity`](../../backend/src/gridwright/store/postgres.py#L60) | `transaction` | `DELETE … WHERE code=`. `rowcount == 0` raises `NotFoundError`. FK `ON DELETE CASCADE` removes a feeder's nodes, sections, devices, loads and SLD diagram. |
| [`get_network`](../../backend/src/gridwright/store/postgres.py#L67) | read | `load_network`: **1 statement** |
| [`save_network`](../../backend/src/gridwright/store/postgres.py#L71) | `transaction` | `replace_network` (§4.4) |
| [`get_diagram`](../../backend/src/gridwright/store/postgres.py#L75) / [`save_diagram`](../../backend/src/gridwright/store/postgres.py#L79) | read / `transaction` | [`load_diagram`](../../backend/src/gridwright/db/repository.py#L604) (`session.get`), [`save_diagram`](../../backend/src/gridwright/db/repository.py#L626) (`INSERT … ON CONFLICT (feeder_code) DO UPDATE`) |
| [`node_index`](../../backend/src/gridwright/store/postgres.py#L83) | read | `SELECT feeder_code, id FROM node` |
| [`overview`](../../backend/src/gridwright/store/postgres.py#L103) | read, under `_overview_lock` | `network_fingerprint` (1 statement). `load_overview` runs only when the fingerprint changed. |
| [`library`](../../backend/src/gridwright/store/postgres.py#L127) | read once | `list_equipment(limit=100_000)`, cached in `_library` |
| [`save_equipment`](../../backend/src/gridwright/store/postgres.py#L133) | `transaction` | `upsert_equipment` (chunks of 5000), then `_library = None` |
| [`append_commands`](../../backend/src/gridwright/store/postgres.py#L138) | `transaction` | `INSERT edit_command` with `command={summary, commands}` and `inverse={commands}`. `flush` returns the `id`. |
| [`history`](../../backend/src/gridwright/store/postgres.py#L151) | read | `SELECT … WHERE feeder_code= ORDER BY id DESC LIMIT n`, which uses `ix_edit_command_feeder_id` |
| [`mark_undone`](../../backend/src/gridwright/store/postgres.py#L176) | `transaction` | `UPDATE edit_command SET command = command ‖ {"undone": true}` |
| `close` | — | `engine.dispose()` |

`undone` is not a column. It is stored inside the `command` JSONB.

### 4.4 `db/repository.py`: conversions and the single-statement reads

[`db/repository.py`](../../backend/src/gridwright/db/repository.py) converts between Pydantic domain models and rows.
Services never see ORM objects.

**Writes (bulk Core statements)**

- [`_upsert(session, model, rows, keys)`](../../backend/src/gridwright/db/repository.py#L55) issues
  `INSERT … VALUES (…) ON CONFLICT (keys) DO UPDATE SET <non-key cols> = excluded.*` in chunks of
  `CHUNK = 5000` rows. With no non-key columns it issues `DO NOTHING`.
- [`_insert`](../../backend/src/gridwright/db/repository.py#L69) runs an executemany `INSERT` per 5000-row chunk.
- [`upsert_equipment`](../../backend/src/gridwright/db/repository.py#L75) upserts on the key `(type, id)`.
- [`upsert_hierarchy`](../../backend/src/gridwright/db/repository.py#L127) upserts level by level, parents first. A
  substation's `location` becomes `lon`/`lat`.
- [`replace_network(session, net)`](../../backend/src/gridwright/db/repository.py#L261) replaces a feeder's content
  wholesale:
  1. `session.get(FeederRow, code)`. Raises `NotFoundError` if the row is missing.
  2. `DELETE` the `customer_load`, `device`, `section` and `node` rows of the feeder, children first.
  3. Set `feeder.head_node_id` and `feeder.source` (JSONB), and **increment `feeder.version`**. The ORM flush also
     bumps `updated_at`. Both feed the overview fingerprint.
  4. Bulk-insert nodes (`lonlat` → `lon`/`lat`; SLD positions are not on nodes, see `sld_diagram`), sections (`vertices`
     JSONB), devices (`attributes` JSONB) and loads.

  The caller's transaction makes the whole replace atomic. Readers see either the old feeder or the new one.

**Reads (one round trip each)**

- [`rows_json(session, columns, order_by, *where)`](../../backend/src/gridwright/db/dialect.py) builds a scalar
  subquery:
  `SELECT coalesce(json_agg(json_build_array(cols…) ORDER BY …), '[]'::json) FROM t WHERE …`. It returns all
  matching rows as one JSON array of arrays (SQLite: `json_group_array`). `from_json()` decodes the value when the driver
  returns a string. The records of the grid are read the same way (`db/grid_repository.py`).
- [`load_hierarchy`](../../backend/src/gridwright/db/repository.py#L178) runs **one `SELECT` with four `rows_json`
  subqueries**, one per level, and rebuilds `Region`/`SubRegion`/`Substation`/`Feeder`.
- [`load_network(session, code)`](../../backend/src/gridwright/db/repository.py#L369) runs **one `SELECT`** from
  `feeder WHERE code = :code`. It returns `head_node_id`, `source` and four `rows_json` subqueries: nodes (by id),
  sections (by id), devices (by type, id) and customer loads (by device, customer). No row means `NotFoundError`.
  The tuples are mapped back to `Node`, `Section`, `Device` and `CustomerLoad`, and enums are re-validated.
- [`network_fingerprint`](../../backend/src/gridwright/db/repository.py#L483) computes
  `md5(string_agg(concat_ws(':', code, version, mode, updated_at), ',' ORDER BY code))` over `feeder`. The value
  changes when a feeder is added, removed or edited, or when its mode changes. Saving equipment or the grid raises the
  version of every feeder (`mark_feeders_changed`), so the value stands for all data: it is the store's `revision()`.
- [`load_overview`](../../backend/src/gridwright/db/repository.py#L512) builds the overview set-based:
  - **Sections:** one join `section ⋈ feeder ⋈ node a (from) ⋈ node b (to)` for non-schematic feeders with
    coordinates on both ends. An `EXISTS` subquery on open switching devices (served by the partial index
    `ix_device_open_switch`) marks a section as open.
  - **Sources:** one join `feeder ⋈ node` on `source->>'node_id'`.
  - **Count:** one `count(*)` of feeders.

  The result is a GeoJSON `FeatureCollection` with `section:<id>` LineStrings (with `vertices`) and `source:<id>`
  Points. `PostgresStore.overview` caches it as `(fingerprint, collection)`, and the route sends the fingerprint as
  the `ETag`. See [05-map-overview-and-feeder-loading.md](05-map-overview-and-feeder-loading.md).
- [`list_equipment`](../../backend/src/gridwright/db/repository.py#L111) runs `SELECT … ORDER BY type, id` with an
  optional type filter and an `ILIKE` on the id.

### 4.5 `db/session.py`: engine, sessions, transactions

- [`async_url`](../../backend/src/gridwright/db/session.py#L22) rewrites `postgres://` and `postgresql://` to
  `postgresql+asyncpg://`.
- [`create_engine(settings)`](../../backend/src/gridwright/db/session.py#L51) calls `create_async_engine` with:
  - `pool_size=GRIDWRIGHT_DB_POOL_SIZE`. `max_overflow` is SQLAlchemy's default.
  - `pool_pre_ping=GRIDWRIGHT_DB_POOL_PRE_PING` (default **off**). A ping costs one extra round trip per checkout, about
    0.5–0.8 s to a remote cloud database.
  - `pool_recycle=GRIDWRIGHT_DB_POOL_RECYCLE_S` (default 300 s). Old connections are replaced instead of pinged, which
    avoids server-side idle timeouts.
  - `echo=GRIDWRIGHT_DB_ECHO`.
  - `execution_options={"schema_translate_map": {"gridplan": settings.database_schema}}`. Models are declared in
    the placeholder schema `gridplan` ([models.py:37](../../backend/src/gridwright/db/models.py#L37)), and every
    statement is rewritten to the configured schema.

  It raises `DependencyUnavailableError` when no URL is set.
- [`session_factory(engine)`](../../backend/src/gridwright/db/session.py#L68) returns an
  `async_sessionmaker(expire_on_commit=False)`. Objects stay readable after commit, e.g. the `id` returned by
  `append_commands`.
- [`transaction(factory)`](../../backend/src/gridwright/db/session.py#L73) is `async with factory() as session,
  session.begin()`. It commits on normal exit and rolls back on exception. Read methods use a plain
  `async with self.sessions()`, whose implicit transaction is rolled back on close.
- [`ping`](../../backend/src/gridwright/db/session.py#L78) runs `SELECT 1`, used by `/ready`.

**Transaction boundaries are per store call, not per service operation.** For example:

- `NetworkService.apply` does `save_network` (transaction 1), then `append_commands` (transaction 2), then
  validation recording (transaction 3, `validation_run` + findings).
- `create_feeder` does `save_entity`, `save_network` and `append_commands` in three transactions.
- `HierarchyService.delete(cascade=True)` deletes entity by entity.

A failure between the calls leaves the earlier ones committed.

### 4.6 Migrations: Alembic

- [`migrate(engine, schema)`](../../backend/src/gridwright/db/session.py#L148) opens `engine.begin()` and calls
  `conn.run_sync(upgrade_schema, schema)`.
  [`upgrade_schema`](../../backend/src/gridwright/db/session.py#L107) does three things:
  1. Runs [`ensure_schema`](../../backend/src/gridwright/db/session.py#L88), which issues `CREATE SCHEMA` only if
     `information_schema.schemata` lacks it. An existing schema needs no database-level rights.
  2. Builds an Alembic `Config` in code, with `script_location` = `db/migrations` and `attributes["connection"]` /
     `attributes["schema"]` set.
  3. Calls `command.upgrade(cfg, "head")`.

  All of this runs in one transaction. PostgreSQL DDL is transactional, so a failed migration rolls back.
- [`migrations/env.py`](../../backend/src/gridwright/db/migrations/env.py) has three entry points:
  - With `config.attributes["connection"]` (the app path) it runs on that connection.
  - Offline (`alembic upgrade --sql`) it emits SQL for the settings URL.
  - Otherwise (the `alembic` CLI) it builds an engine from `get_settings()` and ensures the schema.

  In every case `version_table_schema` is the target schema, so `alembic_version` lives inside it, and
  `include_object` ignores reflected tables of other schemas.
- [`alembic.ini`](../../backend/alembic.ini) holds only `script_location = src/gridwright/db/migrations`,
  `prepend_sys_path = src` and logging. There is no URL in it; the URL comes from `GRIDWRIGHT_DATABASE_URL`.
- Each migration reads the schema from `op.get_context().version_table_schema`:

| Revision | Date | Adds |
|---|---|---|
| [`0001_initial`](../../backend/src/gridwright/db/migrations/versions/0001_initial.py) | 2026-10-12 | everything without extensions: hierarchy (`circle`, `division`, `sub_division`, `substation`, `feeder`), network (`node`, `section`, `device`, `customer_load`), `equipment`, `import_job`, `edit_command`, chat (`chat_thread`, `chat_message`), knowledge (`kb_chunk`, `kb_node`, `kb_edge`, `kb_document`, `memory_item`) |
| [`0002_chat_attachments`](../../backend/src/gridwright/db/migrations/versions/0002_chat_attachments.py) | 2026-10-14 | `chat_message.attachments` JSONB (default `[]`) and table `chat_attachment` (image bytes, FK to thread with cascade) |
| [`0003_rulebook_validation_llm`](../../backend/src/gridwright/db/migrations/versions/0003_rulebook_validation_llm.py) | 2026-10-14 | `rulebook`, `rule_definition`, `rule_change`, `validation_run`, `validation_finding`, `llm_call`. The rows come from startup sync, not from the migration. |
| [`0004_sketch_import`](../../backend/src/gridwright/db/migrations/versions/0004_sketch_import.py) | 2026-10-15 | `sketch_job`, `sketch_file`, `sketch_revision`, `sketch_correction` |
| [`0005_network_read_indexes`](../../backend/src/gridwright/db/migrations/versions/0005_network_read_indexes.py) | 2026-10-17 | partial index `ix_device_open_switch (feeder_code, section_id) WHERE state='open'` and `ix_edit_command_feeder_id (feeder_code, id)` |
| [`0006_sld_diagram`](../../backend/src/gridwright/db/migrations/versions/0006_sld_diagram.py) | 2026-10-28 | `coordinate_system`, `sld_diagram`, `feeder.map_crs`; drops `node.schematic_x/y` |
| [`0007_sld_document`](../../backend/src/gridwright/db/migrations/versions/0007_sld_document.py) | 2026-11-12 | diagrams become SLD documents 2.0 |
| [`0008_cim_hierarchy_grid`](../../backend/src/gridwright/db/migrations/versions/0008_cim_hierarchy_grid.py) | 2026-12-25 | `circle` → `region`, `division` → `sub_region` (rows kept), `sub_division` folded into its division; the grid tables `structure`, `power_transformer`, `substation_equipment`, `hv_line`, `hv_segment`, `lv_segment`, `lv_load`, `load_profile`; new columns `node.structure_id`, `feeder.power_transformer_id`, `customer_load.customers` and `.energy_kwh_year` |

`tests/integration/test_postgres.py::test_migrations_match_the_models` asserts that the Alembic head equals the ORM
models (no drift).

### 4.7 Moving a workspace into the database: `gridwright db import-files`

[`import_workspace_files(settings, var_dir=None)`](../../backend/src/gridwright/services/file_migration.py#L26):

1. `create_engine` + `migrate`.
2. If `<var>/workspace.nahb` exists, it calls `read_nahb`. Then, in **one transaction**, it runs `upsert_equipment`,
   `upsert_hierarchy` and `replace_network` for every network.
3. If `<var>/threads.json` exists, it saves each `Thread` through `PostgresThreadStore.save(touch=False)`, which keeps
   the original timestamps.
4. If `<var>/memories.json` exists, it adds each memory chunk that is not already present through
   `PostgresKnowledgeRepository.add_memory`. Embeddings are recomputed on the next knowledge build.
5. It returns `{"feeders", "equipment", "threads", "memories"}` counts.

Rows with the same keys are overwritten. The files are left in place. **Not copied:** the edit history stored in the
workspace provenance, `attachments/` and `sketches/`.

## 5. Data contracts

### 5.1 Tables (`db/models.py`)

All tables live in the configured schema. "TS" means `created_at` + `updated_at` (`TimestampMixin`).

| Table | Purpose | Key columns |
|---|---|---|
| `region` / `sub_region` | upper hierarchy levels | PK `code`; `name`, `aliases text[]`; parent FK `region_code` (`ON UPDATE CASCADE`); TS |
| `substation` | grid substation | PK `code`; `sub_region_code` FK; `voltage_primary_kv`, `voltage_secondary_kv`, `lon`, `lat`, `source_equipment_ids text[]`, `capacity_mva`; TS |
| `coordinate_system` | coordinate systems positions are stored in (migration 0006) | PK `id`; `kind` (`geographic`/`diagram`, check), `name`, `units`, `axis_order`, `y_axis`, `epsg`, `grid`, `definition` JSONB. Seeded: `EPSG:4326` (map) and `SLD-GRID` (diagram units, y down, grid 20) |
| `feeder` | feeder entity + network header | PK `code`; `substation_code` FK; `voltage_kv`, `power_transformer_id`, `mode` (geo/schematic), `status` (draft/approved/imported), `head_node_id`, `source` JSONB, **`version`** (+1 per save), `map_crs` FK → `coordinate_system` (default `EPSG:4326`: the system of `node.lon/lat` and `section.vertices`); TS |
| `node` | network node | PK (`feeder_code`, `id`); `lon`, `lat` (map, `feeder.map_crs`), `label`, `structure_id`; FK feeder `ON DELETE CASCADE`; `ix_node_id`. `schematic_x`/`schematic_y` were dropped in 0006 |
| `section` | edge between two nodes | PK (`feeder_code`, `id`); `from_node`, `to_node` (composite FKs to `node`), `phase`, `vertices` JSONB; `ix_section_from`, `ix_section_to` |
| `device` | device on a section | PK (`feeder_code`, `type`, `id`); `section_id` (FK to section), `location`, `equipment_id`, `phase`, `state`, `length_m`, `normal_feeding_node`, `label`, `attributes` JSONB; `ix_device_section`, `ix_device_equipment`, partial `ix_device_open_switch` |
| `sld_diagram` | single-line diagram of a feeder ([24](24-sld-diagram.md)) | PK/FK `feeder_code` (`ON DELETE/UPDATE CASCADE`); `coordinate_system_id` FK (default `SLD-GRID`), `format_version`, `source` (auto/sketch/vision/user/migrated), `revision`, `elements`, `buses`, `junctions`, `wires` JSONB arrays, `underlay` JSONB, `updated_by`, `updated_at` |
| `customer_load` | spot load per customer **per phase** | PK (`feeder_code`, `device_id`, `customer_id`, `phase`); `consumer_class`, `kva`, `power_factor_pct`, `load_year`, `customers`, `energy_kwh_year` |
| `structure` | pole, tower or other support ([data model](../data-model.md#the-grid-around-the-feeders)) | PK `id`; `kind`, `lon`, `lat`, `ground_elevation_m`, `height_m`, `material`, `shape`, `strength_dan`, `attributes` JSONB; `ix_structure_lon_lat` |
| `power_transformer`, `substation_equipment` | equipment inside a substation | PK `id`; `substation_code` FK (`ON DELETE CASCADE`), indexed; ratings, nodes, `lon`, `lat` |
| `hv_line` / `hv_segment` | high-voltage lines and their spans | PK `id`; `hv_segment.line_id` FK (cascade), indexed; `path` JSONB, `from_structure`, `to_structure` |
| `lv_segment` / `lv_load` | low-voltage spans and load totals | `feeder_code` FK (cascade); `ix_lv_segment_feeder_transformer`; load PK (`feeder_code`, `transformer_id`, `node`, `consumer_class`, `phase`) |
| `load_profile` | daily curve of a consumer class or feeder | PK (`owner_kind`, `owner`, `day_type`); `values` JSONB |
| `equipment` | library record | PK (`type`, `id`); `description`, `rated_kv`, `phases`, `rated_current_a`, `rated_kva`, `params` JSONB, `raw` JSONB, `source`; `ix_equipment_type_kv`; TS |
| `import_job` | audit of `import-cyme --db` and `gridwright-etl run --db` | PK uuid `id`; `source`, `status`, `started_at`, `finished_at`, `counts`, `report` JSONB |
| `edit_command` | edit log / undo | PK bigserial `id`; `feeder_code`, `thread_id`, `actor`, `command` JSONB (`summary`, `commands`, `undone`), `inverse` JSONB, `created_at`; `ix_edit_command_feeder_id`. No FK, so it outlives deleted feeders. |
| `chat_thread` | conversation | PK `id`; `title`, `created_at`, `updated_at` (indexed), `summary`, `summarised_until`, `entities` JSONB, `pending` JSONB |
| `chat_message` | message in a thread | PK (`thread_id`, `seq`); `id`, `role`, `content`, `agent`, `steps`, `actions`, `suggestions`, `ui`, `attachments` JSONB |
| `chat_attachment` | uploaded photo | PK `id`; `thread_id` (null until sent), `name`, `media_type`, `size`, `data bytea` |
| `kb_chunk` | RAG chunk + embedding | PK `id`; `kind`, `title`, `text`, `refs`, `metadata`, `content_hash`, `embedder`, `embedding real[]` |
| `kb_node` / `kb_edge` | knowledge graph | node PK `id`, `kind`, `label`, `properties`; edge PK (`src`, `dst`, `relation`), `ix_kb_edge_dst` |
| `memory_item` | agent long-term memory | PK `id`; `scope`, `thread_id`, `feeder_code`, `text`, `embedder`, `embedding real[]` |
| `kb_document` | named JSON documents | PK `key` (e.g. `design_profile`); `content` JSONB; TS |
| `rulebook` | synced rule-book header | PK `id`; `version`, `title`, `parameters`, `content_hash`, `synced_at` |
| `rule_definition` | effective rule | PK `id`; `rulebook_id`, `category`, built-in text fields, `cim_classes`, `default_severity`, `severity` (check constraint), `enabled`, `param_overrides`, `revision`, `retired_at` |
| `rule_change` | rule audit trail | PK bigserial; `rule_id`, `actor`, `change` JSONB |
| `validation_run` | one validation | PK uuid; `feeder_code` (no FK), `trigger`, `actor`, `thread_id`, `rulebook_version`, `passed`, `counts`, `rules_run`; `ix_validation_run_feeder_created` |
| `validation_finding` | finding of a run | PK (`run_id`, `seq`); `rule_id`, `severity`, `title`, `message`, `element_ids`, `suggestion`, `fix` JSONB |
| `llm_call` | LLM usage log | PK bigserial; `model`, `purpose`, token counts, `latency_ms`, `status`, `error` |
| `sketch_job` / `sketch_file` / `sketch_revision` / `sketch_correction` | hand-drawn SLD import | see [21-sld-sketch-import.md](21-sld-sketch-import.md) |

### 5.2 Domain ↔ row mapping (one feeder)

```text
FeederNetwork(feeder_code, head_node_id, source: Source?, nodes[], sections[], devices[], loads[])
  ├─ feeder.head_node_id, feeder.source (JSONB), feeder.version
  ├─ Node(id, lonlat?, label)                             → node(lon, lat, label)          (map: feeder.map_crs = EPSG:4326)
  ├─ Section(id, from_node, to_node, phase, vertices[])   → section(..., vertices JSONB [[lon,lat],...])
  ├─ Device(id, type, section_id, location, equipment_id, phase?, state, length_m, normal_feeding_node, label, attributes)
  │                                                       → device(...)
  └─ CustomerLoad(device_id, customer_id, consumer_class, kva, power_factor_pct, phase, load_year) → customer_load(...)
```

What `load_network` returns per subquery, shortened:

```json
[["RVSD-11KV-000001-N1", 77.2555, 28.7123, null, null, "Head"], ["...", 77.256, 28.713, 120.0, 40.0, null]]
```

## 6. State, persistence and side effects

| State | Workspace mode | Database mode |
|---|---|---|
| Networks, hierarchy, equipment | `MemoryStore` dicts → `workspace.nahb` | network and hierarchy tables |
| Edit log | `_history`, persisted as the last 500 in the workspace provenance | `edit_command` (unbounded) |
| Equipment cache | the library object itself | `PostgresStore._library`, invalidated by `save_equipment` in **this process only** |
| Overview cache | none (rebuilt per call, no ETag) | `PostgresStore._overview` keyed by fingerprint |
| Validation runs, rule book | in memory (lost on restart) | `validation_run`/`finding`, `rule_*` |

The caches are per process. With several workers, another worker's equipment change is not seen until restart. The
overview is safe because the fingerprint is re-read on every call.

## 7. Errors, edge cases and fallbacks

- `NotFoundError` (404) is raised for an unknown feeder in `get_network`, `save_network` and `replace_network`, and
  for an unknown entity in `delete_entity`.
- Foreign keys. Saving a child whose parent is missing fails:
  - Postgres raises an `IntegrityError`. It is not mapped, so the client gets a 500 problem.
  - `MemoryStore` does not check parents in `save_entity`.
  - `HierarchyService` validates parents before saving, so the API returns a 404/409 instead.
- Deleting a hierarchy entity with children in Postgres is blocked by the FKs, which have no `ON DELETE` on the
  hierarchy levels. `HierarchyService.delete` deletes children first when `cascade=true`, otherwise it raises
  `ConflictError`.
- Network writes are not atomic with the edit log (§4.5).
- Database unreachable: pool checkout fails → 500. `/ready` reports `degraded`. Connections that the server dropped
  are not detected before use, because pre-ping is off. `pool_recycle` keeps connections younger than the typical
  idle timeout, and you can set `GRIDWRIGHT_DB_POOL_PRE_PING=true` if a proxy kills connections sooner.
- The `MemoryStore` autosave delay means up to about 0.5 s of edits can be lost on a hard kill. A normal shutdown
  flushes.
- The workspace keeps only the last 500 edit records, so older undo history is dropped at the next save.

## 8. Configuration

| Setting | Default | Effect |
|---|---|---|
| `GRIDWRIGHT_DATABASE_URL` | unset | selects `PostgresStore`. Accepts `postgres://`, `postgresql://` or `postgresql+asyncpg://`. |
| `GRIDWRIGHT_DATABASE_SCHEMA` | `gridplan` | target of `schema_translate_map`, Alembic version table and `CREATE SCHEMA` |
| `GRIDWRIGHT_DATABASE_AUTO_MIGRATE` | `true` | upgrade to head on startup. Turn it off when migrations are run by `gridwright db upgrade` in deployment. |
| `GRIDWRIGHT_DB_POOL_SIZE` | `10` | pool size |
| `GRIDWRIGHT_DB_POOL_PRE_PING` | `false` | ping per checkout (costs a round trip) |
| `GRIDWRIGHT_DB_POOL_RECYCLE_S` | `300` | max connection age |
| `GRIDWRIGHT_DB_ECHO` | `false` | SQL logging |
| `GRIDWRIGHT_WORKSPACE_FILE` | `backend/var/workspace.nahb` | `MemoryStore` file. `db import-files` reads its folder by default. |
| `GRIDWRIGHT_TEST_DATABASE_URL` / `GRIDWRIGHT_TEST_DATABASE_SCHEMA` | unset / `gridwright_test` | used by the integration tests only (not `Settings` fields). The schema's tables are dropped. |

Constants: `CHUNK = 5000` rows per bulk statement (`repository.py`), 1000 messages per chat upsert, 2000 findings per
insert, and `MemoryStore.save_delay_s = 0.5`.

## 9. Tests

| Test | Covers |
|---|---|
| `tests/unit/test_services.py::test_workspace_persists` | `MemoryStore` save → flush → reload |
| `tests/unit/test_services.py::TestNetworks::test_apply_undo_history` | edit log and undo through the port (memory) |
| `tests/integration/test_postgres.py::test_network_round_trip` | `persist_import` is idempotent. `load_hierarchy`/`load_network` equal the originals, and per-phase customer loads persist. |
| `…::test_overview_is_set_based_and_cached` | SQL overview equals the Python reference. The ETag is stable until an edit, and an open switch marks the section. |
| `…::test_threads_in_database`, `test_chat_photos_in_database`, `test_knowledge_graph_in_database`, `test_rulebook_and_validation_history_in_database`, `test_sketch_import_in_database` | companion Postgres adapters |
| `…::test_app_keeps_everything_in_the_database` | full app in database mode. Nothing is written to `backend/var`. |
| `…::test_migrations_match_the_models` | Alembic head equals the ORM metadata |

```bash
cd backend
uv run pytest tests/unit/test_services.py
GRIDWRIGHT_TEST_DATABASE_URL=postgresql://user:pass@host/db GRIDWRIGHT_TEST_DATABASE_SCHEMA=gridwright_test \
  uv run pytest -m database tests/integration/test_postgres.py
```

## 10. How to extend or change this flow

- **Add a column or table:**
  1. Change `db/models.py`.
  2. Add `versions/000N_<name>.py` with `down_revision` set to the previous head. Use
     `schema = op.get_context().version_table_schema` and pass `schema=schema` to every op.
  3. Update the conversions in `db/repository.py` (both the write dict and the `_rows_json` column list and its
     unpacking).
  4. Update the domain model and, if the field is part of `.nahb`, the format and JSON Schemas (`gridwright schemas`).
  5. Run `test_migrations_match_the_models`.
- **Add a store method:**
  1. Add it to the `Store` protocol.
  2. Implement it in **both** `MemoryStore` (under the lock, followed by `_save()`) and `PostgresStore` (in a
     `transaction` for writes).
  3. Keep reads to one statement where possible, because the database may be remote.
  4. Add a unit test against `MemoryStore` and an integration test against Postgres.
- **Add a new persisted concern** (like threads): define a protocol, a file adapter and a Postgres adapter, choose
  between them in `attach_extensions`, and extend `file_migration.py` if existing workspaces must be carried over.
- **Make a service operation atomic:** add a store method that performs the combined write in one `transaction`.
  `PostgresStore` currently opens one transaction per call.
- Update this doc, its Change history, the README change log, `docs/data-model.md` if tables change, and
  `prompt.md`.

## 11. Change history

| Date | Change | Files |
|---|---|---|
| 2026-10-11 | Store port with `MemoryStore` (.nahb workspace, coalesced atomic writes) and `PostgresStore` (ADR 0005) | `store/base.py`, `store/memory.py`, `store/postgres.py` |
| 2026-10-12 | One schema as system of record, no extensions, Alembic in schema, `db upgrade/status/import-files` (ADR 0007, migration 0001) | `db/*`, `services/file_migration.py`, `cli.py` |
| 2026-10-14 | Chat attachments (0002). Rule book, validation runs and LLM log (0003). | `store/postgres_attachments.py`, `store/postgres_rules.py` |
| 2026-10-15 | Sketch import tables (0004) | `store/postgres_sketches.py` |
| 2026-10-17 | Remote-DB reads: single-statement `load_network`/`load_hierarchy` (JSON aggregation), set-based cached overview with fingerprint ETag, pre-ping off, indexes (0005) | `db/repository.py`, `store/postgres.py`, `db/session.py`, `config.py` |
| 2026-10-19 | Flow documented | — |
| 2026-10-28 | Map and SLD separated: `coordinate_system` table, `feeder.map_crs`, `sld_diagram` table, `node.schematic_x/y` dropped (0006); store port `get_diagram`/`save_diagram`; memory store keeps diagrams in the workspace `.nahb` | `db/models.py`, `db/repository.py`, `db/migrations/versions/0006_sld_diagram.py`, `store/*` |
| 2026-11-15 | Workspace file is a sealed `.nahb` (ADR 0013): `MemoryStore(keyring=)`, `import_workspace_files` opens it with the settings' key ring; convert an old plain workspace with `gridwright nahb seal var/workspace.nahb` | `store/memory.py`, `services/container.py`, `services/file_migration.py` |
| 2026-12-27 | Store port gains `revision`, `surroundings` and `sharing_poles` for the 3D view; `rows_json` moved to `db/dialect.py` and also reads the grid, several times faster than row objects | `store/*`, `db/grid_repository.py`, `db/repository.py`, `db/dialect.py`, `domain/grid.py` |
| 2026-12-26 | CIM hierarchy (`region`, `sub_region`) and the grid tables (migration 0008); store port gains the grid; the workspace `.nahb` keeps it in `grid.json`; `persist_document` and `clear_networks` | `db/models.py`, `db/grid_repository.py`, `store/*`, `services/import_service.py` |
| 2027-01-02 | `MemoryStore.overview()` is cached per feeder and has an ETag | `store/memory.py`, `services/geojson.py` |
