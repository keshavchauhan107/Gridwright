# Hierarchy management

> Part of the [flow docs](README.md). Last verified against the code: 2026-12-26.

## 1. What it does

Every feeder lives in a four-level hierarchy: **region > sub-region > substation > feeder**. These are the levels of
the IEC CIM (`GeographicalRegion` > `SubGeographicalRegion` > `Substation` > `Feeder`), so they fit any utility:
a region is, for example, a distribution company or state, and a sub-region a district or operating area (ADR
[0017](../adr/0017-cim-grid-model-and-bdgd-import.md)). The hierarchy is how planners find things ("feeders of
Riverside grid"), how the Layers panel on the map is organised, and how a new feeder gets its source substation. Elements can be created before their
parent is known: they hang under an `UNASSIGNED` placeholder chain until someone assigns the real parent. Codes are
upper-case, unique per level, and every child references its parent by code (rule HIER-001). The hierarchy is
persisted by the [store port](03-persistence-store-and-database.md) (ADR 0005): in the `.nahb` workspace file or in
PostgreSQL tables `region`, `sub_region`, `substation`, `feeder` (ADR 0007).

The equipment inside and around the substations (power transformers, high-voltage lines, supports, low-voltage
network) is not part of this tree: it is the *grid* that hangs off it, see
[data model](../data-model.md#the-grid-around-the-feeders).

## 2. Entry points

| Trigger | Where | Calls |
|---|---|---|
| App start / `refresh_hierarchy` UI action | [workspace.store.ts:54](../../frontend/src/app/core/workspace.store.ts#L54) `init()` → `refreshTree()` | `GET /api/v1/hierarchy/tree` |
| Layers panel (tree, filter, feeder click, visibility tick) | [layers-panel.component.ts:74](../../frontend/src/app/features/map/layers-panel.component.ts#L74) | `store.focusFeeder()`, `store.toggleFeeder()` (see [05](05-map-overview-and-feeder-loading.md)) |
| "Grid substation" network tool, click on the map | [map-view.component.ts:591](../../frontend/src/app/features/map/map-view.component.ts#L591) `placeSubstation()` | `POST /api/v1/hierarchy/substation` |
| REST: whole snapshot | `GET /api/v1/hierarchy` → [hierarchy.py:17](../../backend/src/gridwright/api/v1/hierarchy.py#L17) | `HierarchyService.get()` |
| REST: nested tree | `GET /api/v1/hierarchy/tree` → [hierarchy.py:22](../../backend/src/gridwright/api/v1/hierarchy.py#L22) | `HierarchyService.tree()` |
| REST: fuzzy search | `GET /api/v1/hierarchy/search?q=&level=&limit=` → [hierarchy.py:27](../../backend/src/gridwright/api/v1/hierarchy.py#L27) | `HierarchyService.search()` |
| REST: create | `POST /api/v1/hierarchy/{level}` → [hierarchy.py:37](../../backend/src/gridwright/api/v1/hierarchy.py#L37) | `HierarchyService.create()` |
| REST: update / move / rename | `PATCH /api/v1/hierarchy/{level}/{code}` → [hierarchy.py:45](../../backend/src/gridwright/api/v1/hierarchy.py#L45) | `HierarchyService.update()` |
| REST: delete (optionally cascading) | `DELETE /api/v1/hierarchy/{level}/{code}?cascade=` → [hierarchy.py:53](../../backend/src/gridwright/api/v1/hierarchy.py#L53) | `HierarchyService.delete()` |
| REST: delete a feeder | `DELETE /api/v1/feeders/{code}` → [feeders.py:225](../../backend/src/gridwright/api/v1/feeders.py#L225) | `HierarchyService.delete(FEEDER, code)` |
| Agent tools | `hierarchy_search`, `hierarchy_overview`, `create_hierarchy_element`, `update_hierarchy_element`, `list_feeders`, `delete_feeder` in [tools.py](../../backend/src/gridwright/agents/tools.py#L230) | see [14-agent-tools-and-specialists.md](14-agent-tools-and-specialists.md) |
| Name resolution | `resolve_feeder` / `resolve_substation` in [tools.py:172](../../backend/src/gridwright/agents/tools.py#L172) (exact code or alias first, then search), the rule planner, the gazetteer [gazetteer.py:38](../../backend/src/gridwright/geo/gazetteer.py#L38) | `HierarchyService.search()` |
| Imports and bootstrap | [bootstrap.py:17](../../backend/src/gridwright/services/bootstrap.py#L17), [18-import-cyme-and-cim.md](18-import-cyme-and-cim.md) | `store.save_entity()` directly (parents first) |

## 3. Flow at a glance

```mermaid
sequenceDiagram
    participant UI as Angular (WorkspaceStore / LayersPanel / MapView)
    participant API as api/v1/hierarchy.py
    participant SVC as HierarchyService
    participant DOM as domain.hierarchy (Pydantic)
    participant ST as Store (MemoryStore | PostgresStore)
    participant DB as .nahb file / PostgreSQL

    UI->>API: GET /hierarchy/tree
    API->>SVC: tree()
    SVC->>ST: hierarchy()
    ST->>DB: load_hierarchy (1 SQL statement) / deep copy in memory
    ST-->>SVC: Hierarchy
    SVC-->>API: list[dict] nested region→feeder
    API-->>UI: TreeNode[] → store.tree signal

    UI->>API: POST /hierarchy/substation {name, location, sub_region_code?}
    API->>SVC: create(SUBSTATION, data)
    SVC->>SVC: ensure_placeholder(SUB_REGION) if no parent
    SVC->>DOM: Substation.model_validate(payload)
    SVC->>ST: hierarchy() (uniqueness + parent check)
    SVC->>ST: save_entity(entity)
    ST->>DB: upsert row / replace in list + autosave
    API-->>UI: 201 entity JSON
    UI->>API: GET /hierarchy/tree (refreshTree)
```

## 4. Step-by-step walkthrough

### 4.1 The domain model

1. [`_Entity`](../../backend/src/gridwright/domain/hierarchy.py#L20) is the frozen base of every level:
   `code` (1-64 chars), `name` (1-200 chars), `aliases: tuple[str, ...]`. `extra="forbid"`, so unknown fields in a
   create payload fail validation.
2. Each level adds its parent code: [`SubRegion.region_code`](../../backend/src/gridwright/domain/hierarchy.py#L32),
   [`Substation.sub_region_code`](../../backend/src/gridwright/domain/hierarchy.py#L36) (plus `voltage_primary_kv`,
   `voltage_secondary_kv`, `location: LonLat | None`, `source_equipment_ids`, `capacity_mva`) and
   [`Feeder.substation_code`](../../backend/src/gridwright/domain/hierarchy.py#L45) (plus `voltage_kv`,
   `power_transformer_id` (the substation transformer that feeds it, when known), `mode: NetworkMode` (`geo` |
   `schematic`), `status: DesignStatus` (`draft` | `approved` | `imported`)). The 11 kV defaults in the classes only
   apply to files that leave the voltage out; the service fills the voltage of the utility instead (4.5).
3. [`Hierarchy`](../../backend/src/gridwright/domain/hierarchy.py#L78) is a snapshot with four lists and helpers
   `substation()`, `feeder()`, `feeders_of()` and
   [`integrity_errors()`](../../backend/src/gridwright/domain/hierarchy.py#L102), which reports duplicate codes per level
   and dangling parent references (used by rule HIER-001, see [11](11-validation-and-rulebook.md)).
4. [`UNASSIGNED = "UNASSIGNED"`](../../backend/src/gridwright/domain/hierarchy.py#L17) is the reserved placeholder code.
5. [`upgrade_legacy_hierarchy()`](../../backend/src/gridwright/domain/hierarchy.py#L55) runs before validation and
   converts hierarchies saved with the older level names circle > division > sub-division (`.nahb` up to 1.2):
   circle → region, division → sub-region, and the sub-division is folded into its division. The database is converted
   the same way by migration `0008` ([03](03-persistence-store-and-database.md)).

### 4.2 Service tables

[`hierarchy_service.py`](../../backend/src/gridwright/services/hierarchy_service.py) drives everything from three maps
keyed by `HierarchyLevel` ([enums.py:188](../../backend/src/gridwright/domain/enums.py#L188)):
[`LEVEL_MODEL`](../../backend/src/gridwright/services/hierarchy_service.py#L23) (level → Pydantic class),
[`PARENT_FIELD`](../../backend/src/gridwright/services/hierarchy_service.py#L29) (level → `(parent field, parent level)`
or `None` for regions) and `_ATTR` (level → list attribute on `Hierarchy`). Adding a level means touching all three.

### 4.3 Reading the tree (UI start-up)

1. [`App`](../../frontend/src/app/app.ts) calls `WorkspaceStore.init()`
   ([workspace.store.ts:54](../../frontend/src/app/core/workspace.store.ts#L54)): it loads `GET /meta`, then
   `refreshTree()`.
2. [`refreshTree()`](../../frontend/src/app/core/workspace.store.ts#L152) clears the per-feeder GeoJSON cache, calls
   [`ApiService.tree()`](../../frontend/src/app/core/api.service.ts#L51) and sets the `tree` signal, then reloads the
   map overview (`loadOverview()`, see [05](05-map-overview-and-feeder-loading.md)). Errors are swallowed here; `init`
   already shows a "Cannot reach the API" toast.
3. Backend: [`tree()` route](../../backend/src/gridwright/api/v1/hierarchy.py#L22) →
   [`HierarchyService.tree()`](../../backend/src/gridwright/services/hierarchy_service.py#L187). It loads the snapshot
   with `get()` → `store.hierarchy()`:
   - `MemoryStore.hierarchy()` returns a deep copy ([memory.py:97](../../backend/src/gridwright/store/memory.py#L97)).
   - `PostgresStore.hierarchy()` → [`repo.load_hierarchy`](../../backend/src/gridwright/db/repository.py#L178): one
     statement with four `json_agg` scalar subqueries (`_rows_json`), so the whole hierarchy costs one round trip.
4. `tree()` recursively builds nodes starting from every region. For each node,
   [`children()`](../../backend/src/gridwright/services/hierarchy_service.py#L135) scans the child level for items whose
   parent field equals the node's code. Feeder nodes also carry `mode` and `status`; substation nodes carry
   `location` as `[lon, lat]` when known. Elements whose parent chain does not reach a region are not in the tree.
5. Frontend derived signals: `feeders` and `substations` are `computed` over
   [`flatten(tree)`](../../frontend/src/app/core/workspace.store.ts#L836) (depth-first);
   `activeFeederNode` finds the active feeder's node; `visibleLayerCount` counts visible feeders plus substations for
   the status bar.

### 4.4 Browsing in the Network Hierarchy panel

Since 2026-10-29 the panel is the **Network Hierarchy**: it configures what the map and the SLD view draw. The full
flow is in [25](25-network-hierarchy-view-selection.md); in short:

- `tree()` adds `has_map` / `has_sld` to each feeder ([`feeder_views()`](../../backend/src/gridwright/services/hierarchy_service.py#L203),
  from one grouped `Store.network_extent()` read).
- [`LayersPanelComponent`](../../frontend/src/app/features/map/layers-panel.component.ts#L168) groups feeders into
  *Map + SLD*, *Map only*, *SLD only*, each with the region > … > feeder tree pruned to its feeders, collapsible
  branches with a level tag, an icon and a ticked/total count.
- Tri-state checkboxes tick feeders for the current view (`store.setSelected()`); a group the view cannot draw is
  disabled. A feeder name calls `store.focusFeeder(code)`, which opens it in a view that can draw it. Tags show
  `Map` / `SLD` availability and the status (`draft` orange, `approved` green).
- The filter box keeps a feeder whose name or code contains the text (case-insensitive), and a branch when any
  descendant is visible.

Substations with a location are also drawn as map icons (`substationCollection()` in
[map-view.component.ts:354](../../frontend/src/app/features/map/map-view.component.ts#L354)); clicking one shows a
toast suggesting to ask the assistant for a feeder.

### 4.5 Creating an element

1. Callers: the REST route (body is a free `dict`), the map's substation tool, and the agent tool
   `create_hierarchy_element` ([tools.py:297](../../backend/src/gridwright/agents/tools.py#L297)), which derives a name
   from a place, geocodes a substation location, matches a `source` library item whose id contains the name and
   `11KV`, reuses an existing element on `ConflictError`, and emits `fly_to` + `refresh_hierarchy` UI actions
   (details in [14](14-agent-tools-and-specialists.md)). Feeders are created through the builder instead
   ([08](08-feeder-design-and-builder.md)), although the REST route accepts `level=feeder` too.
2. Map tool: [`placeSubstation()`](../../frontend/src/app/features/map/map-view.component.ts#L951) prompts for a name
   and, optionally, a sub-region code (lists up to 8 known codes, excluding `UNASSIGNED`), posts
   `{name, location: [lon, lat], sub_region_code?}` through
   [`ApiService.createHierarchy()`](../../frontend/src/app/core/api.service.ts#L55), then `refreshTree()` and a
   success toast. On error it shows the problem `detail`.
3. [`HierarchyService.create(level, data, upsert=False)`](../../backend/src/gridwright/services/hierarchy_service.py#L95):
   - If the level has a parent and the parent field is missing or empty, it calls
     [`ensure_placeholder(parent_level)`](../../backend/src/gridwright/services/hierarchy_service.py#L77), which
     recursively creates `UNASSIGNED` at the parent level and all levels above it (names like
     `Unassigned sub-region`) and returns `"UNASSIGNED"`. This happens before validation, so a request that later
     fails can still leave the placeholder chain behind.
   - `code` defaults to [`to_code(name)`](../../backend/src/gridwright/importers/cyme/naming.py#L45)
     (`'Hilltop'` → `HILLTOP`). Both `name` and `code` are stripped and upper-cased.
   - Voltages that the request leaves out come from the utility, not from a fixed 11 kV: a substation gets
     `HierarchyService.nominal_kv` (the feeder voltage of the design profile, see
     [17](17-knowledge-graph-rag-and-memory.md)) as `voltage_secondary_kv`, and a feeder gets the secondary voltage of
     its substation.
   - `LEVEL_MODEL[level].model_validate(payload)`; any Pydantic error becomes `ValidationFailedError` (HTTP 422).
   - Unless `upsert`, an existing code at that level raises `ConflictError` (409).
   - The parent code must exist at the parent level, else `NotFoundError` "Parent ... does not exist" (404).
   - [`store.save_entity(entity)`](../../backend/src/gridwright/store/base.py#L38) persists it:
     - `MemoryStore.save_entity` ([memory.py:100](../../backend/src/gridwright/store/memory.py#L100)) replaces any item
       with the same code, keeps the list sorted by code, creates an empty `FeederNetwork(head_node_id="")` for a new
       feeder, and schedules an autosave.
     - `PostgresStore.save_entity` ([postgres.py:55](../../backend/src/gridwright/store/postgres.py#L55)) calls
       [`repo.upsert_hierarchy`](../../backend/src/gridwright/db/repository.py#L127) with a one-entity `Hierarchy`
       (`INSERT ... ON CONFLICT (code) DO UPDATE`).
4. The route returns `entity.model_dump(mode="json")` with status 201.

### 4.6 Updating, moving and renaming

[`update(level, code, changes)`](../../backend/src/gridwright/services/hierarchy_service.py#L128) finds the current
entity (404 if missing), drops any `code` key (codes are immutable), merges with `model_copy(update=...)`,
re-validates and calls `create(..., upsert=True)`. So the same rules apply: names are upper-cased and a new parent
must exist. Moving a substation from `UNASSIGNED` to a real sub-region is just `PATCH {"sub_region_code": "X"}`.
The agent tool `update_hierarchy_element` ([tools.py:384](../../backend/src/gridwright/agents/tools.py#L384)) resolves
fuzzy codes with `search()` first and can geocode a new substation location.

### 4.7 Deleting

[`delete(level, code, cascade=False)`](../../backend/src/gridwright/services/hierarchy_service.py#L144) checks the
element exists, then walks descendants with a stack. Without `cascade`, any element with children raises
`ConflictError` "has N child element(s); use cascade" (409). With `cascade`, it deletes in reverse discovery order
(children before parents) via `store.delete_entity(model, code)` and returns `["level:code", ...]`.
Deleting a feeder also deletes its network: `MemoryStore` pops it from `_networks`
([memory.py:110](../../backend/src/gridwright/store/memory.py#L110)); in PostgreSQL the `node`, `section`, `device` and
`customer_load` rows (and the low-voltage rows `lv_segment` and `lv_load`) reference `feeder.code` with
`ON DELETE CASCADE`; deleting a substation also removes its `power_transformer` and `substation_equipment` rows. Edit history rows (`edit_command`) are kept.
`DELETE /feeders/{code}` never cascades (a feeder has no children).

### 4.8 Fuzzy search

[`search(query, level=None, limit=10)`](../../backend/src/gridwright/services/hierarchy_service.py#L162) upper-cases
the query, then scores every element of the requested level (or all four) against its code, name and aliases with
[`_similarity`](../../backend/src/gridwright/services/hierarchy_service.py#L230):

| Case | Score |
|---|---|
| exact match | 1.0 |
| query is a substring | 0.75 + 0.25 × len(query)/len(text) |
| otherwise | max(`SequenceMatcher` ratio, 0.4 + 0.5 × word overlap when any word overlaps) |

Hits scoring ≥ 0.45 are returned as [`SearchHit`](../../backend/src/gridwright/services/hierarchy_service.py#L43)
(`level`, `code`, `name`, `score` rounded to 3 places, `parent` code), best first, cut to `limit`.

## 5. Data contracts

`GET /api/v1/hierarchy/tree` (frontend type `TreeNode` in [models.ts](../../frontend/src/app/core/models.ts)):

```json
[
  {"level": "region", "code": "EAST", "name": "EAST", "children": [
    {"level": "sub_region", "code": "EASTGATE", "name": "EASTGATE", "children": [
      {"level": "substation", "code": "RVSD", "name": "RIVERSIDE GRID", "location": [10.29, 50.68], "children": [
        {"level": "feeder", "code": "RVSD-000001", "name": "FEEDER ONE", "mode": "geo", "status": "imported",
         "has_map": true, "has_sld": true, "children": []}
      ]}
    ]}
  ]}
]
```

`POST /api/v1/hierarchy/substation` request and 201 response:

```json
{"name": "Elm Grove Grid", "location": [10.25, 50.71]}
```
```json
{"code": "ELM_GROVE_GRID", "name": "ELM GROVE GRID", "aliases": [], "sub_region_code": "UNASSIGNED",
 "voltage_primary_kv": null, "voltage_secondary_kv": 13.8, "location": [10.25, 50.71],
 "source_equipment_ids": [], "capacity_mva": null}
```

`GET /api/v1/hierarchy/search?q=riverside` → `[{"level": "substation", "code": "RVSD", "name": "RIVERSIDE GRID", "score": 0.82, "parent": "UNASSIGNED"}]`

`DELETE /api/v1/hierarchy/region/EAST?cascade=true` → `{"deleted": ["region:EAST", "sub_region:EASTGATE", ...]}`

Query parameter limits: `q` 1-100 chars, `limit` 1-50, `level` must be a `HierarchyLevel` value (`region`, `sub_region`,
`substation`, `feeder`; else 422).

Database tables (models in [db/models.py:61](../../backend/src/gridwright/db/models.py#L61)): `region(code, name,
aliases)`, `sub_region(+region_code FK)`, `substation(+sub_region_code FK, voltage_primary_kv,
voltage_secondary_kv, lon, lat, source_equipment_ids, capacity_mva)`, `feeder(+substation_code FK, voltage_kv,
power_transformer_id, mode, status, head_node_id, source, version)`. All parent FKs use `ON UPDATE CASCADE`; all have
`created_at`/`updated_at`.

## 6. State, persistence and side effects

- Backend: no cache of the hierarchy; every call reads the store. `MemoryStore` writes are serialised by an
  `asyncio.Lock` and flushed to the `.nahb` workspace 0.5 s after the last change
  ([memory.py:53](../../backend/src/gridwright/store/memory.py#L53)). `PostgresStore` writes in one transaction per call.
- A feeder status/mode change touches `feeder.updated_at`, which changes the overview fingerprint (see
  [05](05-map-overview-and-feeder-loading.md)).
- Frontend signals: `tree`, derived `feeders`, `substations`, `activeFeederNode`, `visibleLayerCount`;
  `hiddenFeeders` (per session, not persisted); Layers panel local `filter` and `collapsed`.
- `refreshTree()` also clears the GeoJSON view cache and reloads the overview.
- The agent's `refresh_hierarchy` action ([workspace.store.ts:211](../../frontend/src/app/core/workspace.store.ts#L211))
  triggers `refreshTree()` after chat tools change the hierarchy.

## 7. Errors, edge cases and fallbacks

| Situation | Error | HTTP |
|---|---|---|
| Unknown element (find/update/delete) | `NotFoundError` "`<level>` 'X' does not exist" | 404 |
| Parent code missing at parent level | `NotFoundError` "Parent ... does not exist" | 404 |
| Duplicate code on create | `ConflictError` | 409 |
| Delete with children and no `cascade` | `ConflictError` "... use cascade" | 409 |
| Invalid payload (unknown field, bad type, empty name) | `ValidationFailedError` | 422 |
| Bad `level` path value / query limits | FastAPI `RequestValidationError` | 422 |

All are rendered as RFC 9457 problem details by
[`install_error_handlers`](../../backend/src/gridwright/api/errors.py#L38) (see [02](02-http-request-pipeline.md)).
Edge cases: an explicit `"code": null` in a create body is not replaced by the derived code (only a missing key is);
`UNASSIGNED` placeholders appear as normal tree branches; an orphan (parent missing, possible after a raw import)
is not reachable in the tree but is reported by `integrity_errors()`. `tree()` is quadratic in the number of elements
(each node scans its child level), which is fine for the few thousand elements of a utility.

## 8. Configuration

| Setting | Default | Effect |
|---|---|---|
| `GRIDWRIGHT_DATABASE_URL` | unset | Unset: hierarchy in the `.nahb` workspace via `MemoryStore`; set: PostgreSQL tables |
| `GRIDWRIGHT_WORKSPACE_FILE` | `backend/var/workspace.nahb` | Workspace file used without a database |
| `GRIDWRIGHT_AUTO_IMPORT_CYME` / `GRIDWRIGHT_AUTO_IMPORT_CIM` | `true` | Seed an empty store's hierarchy from the training data |

A whole utility is loaded with [`gridwright-etl`](../../gridwright-etl/README.md), which fills all four levels.

Frontend: level labels in `LayersPanelComponent.labels`; no other constants.

## 9. Tests

- [test_services.py](../../backend/tests/unit/test_services.py) `TestHierarchy`: create chain and tree, parent must
  exist and codes unique, delete requires cascade, search, update.
- [test_api.py](../../backend/tests/unit/test_api.py) `test_hierarchy_crud`: REST create/patch/tree/search/delete,
  status codes 201/404/409.
- [test_domain.py](../../backend/tests/unit/test_domain.py) `TestHierarchy.test_integrity`.
- [test_utility_defaults.py](../../backend/tests/unit/test_utility_defaults.py): voltages of new substations and feeders,
  network centre.
- [symbols.spec.ts](../../frontend/src/app/core/symbols.spec.ts) "hierarchy flatten".
- Run: `cd backend && uv run pytest tests/unit/test_services.py tests/unit/test_api.py -k hierarchy`;
  frontend `cd frontend && npm test`.

## 10. How to extend or change this flow

- **Add a field to a level** (e.g. substation `owner`): add it to the model in
  [domain/hierarchy.py](../../backend/src/gridwright/domain/hierarchy.py); add the column in
  [db/models.py](../../backend/src/gridwright/db/models.py) plus an Alembic migration; map it in
  `upsert_hierarchy` and `load_hierarchy` ([repository.py](../../backend/src/gridwright/db/repository.py#L120)); check the
  `.nahb` schema ([19](19-nahb-files-and-cim-export.md), `docs/nahb-format.md`); expose it in `tree()` if the UI needs
  it and in `TreeNode` ([models.ts](../../frontend/src/app/core/models.ts)).
- **Change search ranking**: edit `_similarity` and the 0.45 threshold; re-run `test_search` and the agent evals.
- **Add a hierarchy action to the UI** (e.g. rename from Layers): add an `ApiService` method for
  `PATCH /hierarchy/{level}/{code}`, call it from `LayersPanelComponent`, then `store.refreshTree()`.
- Then update this doc's diagram and steps, its change history, the change log in [README.md](README.md) and
  `prompt.md`.

## 11. Change history

| Date | Change | Files |
|---|---|---|
| 2026-10-17 | Hierarchy loads in one SQL statement (`_rows_json` JSON aggregation) for remote databases | `db/repository.py` |
| 2026-10-19 | Flow documented | — |
| 2026-10-29 | Tree feeders carry `has_map` / `has_sld` (`feeder_views`, `Store.network_extent` in one grouped statement); the Layers panel became the Network Hierarchy panel that configures both views ([25](25-network-hierarchy-view-selection.md)) | `services/hierarchy_service.py`, `store/*.py`, `layers-panel.component.ts` |
| 2026-11-13 | A substation created from a place name that is not found gets no location; the chat sends `place_substation` and the map waits for a click to set it (Esc skips); a located or updated location flies the map there | `agents/tools.py`, `core/workspace.store.ts`, `features/map/map-view.component.ts` |
| 2026-12-26 | Levels follow the IEC CIM: region > sub-region > substation > feeder (was circle > division > sub-division > …); older files and databases are converted. New substations and feeders take the utility's own voltage; `HierarchyService.centre()` gives the place search its centre; a feeder knows its substation transformer | `domain/hierarchy.py`, `services/hierarchy_service.py`, `db/models.py`, migration `0008` |
