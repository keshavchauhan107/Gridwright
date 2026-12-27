# Equipment library and picker

> Part of the [flow docs](README.md). Last verified against the code: 2026-10-19.

## 1. What it does

Every device on a feeder references a library record by `equipment_id` (cable type, transformer rating, fuse, switch
and so on). The library comes from the utility's CYME equipment database (`EQP.mdb`) and from CIM exports, and keeps
each item's key ratings as typed fields (`rated_kv`, `phases`, `rated_current_a`, `rated_kva`), the rest of its
electrical parameters in `params`, and the untouched source record in `raw`. The backend searches it, recommends the
smallest adequate item (with a bonus for the utility's typical choice), and resolves it for the properties panel.
The frontend fetches each catalogue type once and offers it in a searchable **equipment picker** used by the network
tools and the device properties panel. Related: ADR 0001 (CYME-compatible model), rules EQP-001..004 check that
devices reference valid, non-placeholder equipment ([11](11-validation-and-rulebook.md)).

## 2. Entry points

| Trigger | Where | Calls |
|---|---|---|
| Opening a tool group in the network tools rail | [network-tools.component.ts:93](../../frontend/src/app/features/map/network-tools.component.ts#L93) `toggle()` → `load(tool)` | `EquipmentCatalogue.load(type)` → `GET /api/v1/equipment?type=&limit=500` |
| Properties panel shows a device / type swap | [device-properties.component.ts:100](../../frontend/src/app/features/map/device-properties.component.ts#L100) (effect), `setType()` | `EquipmentCatalogue.load(type)` |
| Choosing an item in the picker | [equipment-picker.component.ts:225](../../frontend/src/app/features/map/equipment-picker.component.ts#L225) `choose()` | `valueChange` → `store.setEquipment()` or `patch({equipment_id})` |
| App start | `GET /api/v1/meta` → [system.py:68](../../backend/src/gridwright/api/v1/system.py#L68) | `typical_equipment` = `EquipmentService.typical` |
| REST list/search | `GET /api/v1/equipment?type=&q=&kv=&phases=&placeholders=&limit=&offset=` → [equipment.py:18](../../backend/src/gridwright/api/v1/equipment.py#L18) | `EquipmentService.search()` |
| REST stats | `GET /api/v1/equipment/stats` → [equipment.py:34](../../backend/src/gridwright/api/v1/equipment.py#L34) | `EquipmentService.stats()` |
| REST recommend | `GET /api/v1/equipment/recommend?type=&load_kva=&kv=&phases=` → [equipment.py:39](../../backend/src/gridwright/api/v1/equipment.py#L39) | `EquipmentService.recommend()` |
| REST one item | `GET /api/v1/equipment/{type}/{equipment_id:path}` → [equipment.py:50](../../backend/src/gridwright/api/v1/equipment.py#L50) | `EquipmentService.get()` |
| Device detail (properties panel) | `GET /api/v1/feeders/{code}/devices/{type}/{id}` → [feeders.py:140](../../backend/src/gridwright/api/v1/feeders.py#L140) | `EquipmentService.get()` ([06](06-network-editing-and-undo.md)) |
| Agent tools | `search_equipment`, `recommend_equipment` in [tools.py:864](../../backend/src/gridwright/agents/tools.py#L864) | `EquipmentService.search()` / `.recommend()` ([14](14-agent-tools-and-specialists.md)) |
| Import | bootstrap, `POST /api/v1/nahb/import`, CLI `import-cyme` / `import-cim` | `store.save_equipment()` ([18](18-import-cyme-and-cim.md)) |

## 3. Flow at a glance

```mermaid
sequenceDiagram
    participant NT as NetworkTools / DeviceProperties
    participant EC as EquipmentCatalogue (signal cache)
    participant API as ApiService
    participant R as api/v1/equipment.py
    participant ES as EquipmentService
    participant ST as Store.library()
    participant DB as equipment table / .nahb
    participant EP as EquipmentPicker

    NT->>EC: load('cable')
    alt not loaded and no pending request
        EC->>API: equipment('cable')
        API->>R: GET /equipment?type=cable&limit=500
        R->>ES: search(CABLE, None, limit=500)
        ES->>ST: library()
        ST->>DB: list_equipment(limit=100000) once, then cached
        ES-->>R: filtered, sorted list (no placeholders)
        R-->>API: Equipment[] (raw excluded)
        API-->>EC: items['cable'] = list
    end
    NT->>EP: [items]=options(tool) [value]=equipmentFor(tool)
    EP->>EP: search / kV + phase chips / group by kV
    EP-->>NT: valueChange(id)
    NT->>NT: store.setEquipment(tool, id) (localStorage) / patch draft
```

## 4. Step-by-step walkthrough

### 4.1 Domain model

1. [`Equipment`](../../backend/src/gridwright/domain/equipment.py#L23): `type`
   ([`EquipmentType`](../../backend/src/gridwright/domain/enums.py#L149): cable, cable_conductor, cable_insulation,
   cable_concentric_neutral, overhead_line, overhead_line_unbalanced, conductor, spacing, transformer, fuse, breaker,
   switch, recloser, sectionalizer, source, shunt_capacitor, regulator, other), `id` (1-128 chars), `description`,
   `rated_kv` (LL, or LN for single phase), `phases` (1-3), `rated_current_a`, `rated_kva`,
   `params: dict[str, float|int|str|bool]`, `raw`, `source` (default `cyme`). Key = `(type, id)`.
2. [`is_placeholder`](../../backend/src/gridwright/domain/equipment.py#L42): ids `DEFAULT`, `NA`, `XMER`, empty, or
   containing a `0/0` voltage segment. Placeholders are hidden from searches by default and flagged by rule EQP-002.
3. [`primary_full_load_current_a()`](../../backend/src/gridwright/domain/equipment.py#L46): transformer primary current
   from `rated_kva` and `params["primary_kv"]` (`kVA/kV` single phase, `kVA/(√3·kV)` three phase); used by fuse sizing
   rules.
4. [`EquipmentLibrary`](../../backend/src/gridwright/domain/equipment.py#L58): `items` plus a private `(type, id)` index
   built in `model_post_init`; `add()` replaces an existing key; `get()`, `of_type()`, `subset()` (used when pruning a
   `.nahb` file to the equipment a feeder uses).
5. Device → catalogue mapping: [`EquipmentType.for_device()`](../../backend/src/gridwright/domain/enums.py#L172)
   (`_DEVICE_TO_EQUIPMENT`; `spot_load` has no catalogue).

### 4.2 How the library gets into the store

- First start with an empty library: [`ensure_seed_data()`](../../backend/src/gridwright/services/bootstrap.py#L17)
  imports `EQP.mdb` (+ `NET.mdb`) from `training data/` when `GRIDWRIGHT_AUTO_IMPORT_CYME` is on;
  `ensure_cim_reference()` imports the CIM reference feeders with their equipment. Both call
  `store.save_equipment(library)`.
- Manual: `.nahb` import (`POST /api/v1/nahb/import`) and the CLI `import-cyme` / `import-cim` commands. Mapping CYME tables to typed fields and `params`
  is described in [18-import-cyme-and-cim.md](18-import-cyme-and-cim.md); file packaging in
  [19-nahb-files-and-cim-export.md](19-nahb-files-and-cim-export.md).
- Store implementations:
  - `MemoryStore.save_equipment` ([memory.py:149](../../backend/src/gridwright/store/memory.py#L149)) merges item by
    item with `EquipmentLibrary.add()` and autosaves; `library()` returns the live object.
  - `PostgresStore.save_equipment` ([postgres.py:96](../../backend/src/gridwright/store/postgres.py#L96)) upserts
    rows with [`repo.upsert_equipment`](../../backend/src/gridwright/db/repository.py#L75) (`ON CONFLICT (type, id) DO
    UPDATE`) and drops its cache; `library()` ([postgres.py:90](../../backend/src/gridwright/store/postgres.py#L90))
    loads all rows once ([`list_equipment(limit=100_000)`](../../backend/src/gridwright/db/repository.py#L111)) and keeps
    the `EquipmentLibrary` in memory for the life of the process.
- Typical equipment: [`build_services()`](../../backend/src/gridwright/services/container.py#L89) reads the design
  profile's `typical` map (role → equipment id, e.g. `trunk_cable_3p`, `dt_1p`, `dt_fuse`) and passes it to
  `EquipmentService` and the builder; with a database, `Services.apply_profile()` replaces it with the stored profile
  at startup ([17](17-knowledge-graph-rag-and-memory.md)). The profile is learned by the CLI `profile` command
  ([20](20-cli-and-mcp-server.md)).

### 4.3 Search: `EquipmentService.search()`

[`search(type_, query, *, kv, phases, min_current_a, min_kva, include_placeholders=False, limit=50, offset=0)`](../../backend/src/gridwright/services/equipment_service.py#L27)
filters the in-memory library in Python (it does not use the SQL `list_equipment` filters):

1. Type must match when given.
2. Placeholders are skipped unless `include_placeholders`.
3. `query` is upper-cased with spaces removed and must be a substring of the id (also space-stripped). The
   description is not searched.
4. `kv`: items whose `rated_kv` differs by more than 15 % are dropped (items without `rated_kv` pass).
5. `phases`: must equal when both are known.
6. `min_current_a`, `min_kva`: lower bounds (unknown counts as 0).
7. Sort by `(type, rated_kva or 0, rated_current_a or 0, id)`, then slice `[offset : offset + limit]`.

The REST route caps `limit` at 500 (default 100), `q` at 64 chars, `phases` 1-3, and excludes `raw` from every item
(`response_model_exclude={"__all__": {"raw"}}`). `get(type, id)` is a direct index lookup; the `{equipment_id:path}`
converter allows ids with `/` such as `1P_6.35/0.24KV_25KVA`.

### 4.4 Recommendation: `EquipmentService.recommend()`

[`recommend(type_, *, load_kva=None, kv=11.0, phases=None, limit=3)`](../../backend/src/gridwright/services/equipment_service.py#L65):

1. Candidates: `search(type_, kv=kv, phases=phases, limit=1000)`; for transformers the kV filter is skipped (their
   `rated_kv` is not the 11 kV line voltage).
2. Needed current for non-transformers: three phase `load_kva / (√3·kV)`, otherwise `load_kva / (kV/√3)`.
3. Transformers: drop items with `rated_kva < load_kva`; margin = `rated_kva / load_kva`; reason
   `"630 kVA for 400 kVA load (63 % loaded)"`. Others: drop items below the needed current; margin =
   `rated_current_a / needed_a`; reason `"400 A for 21 A"`.
4. Score = `1 / max(margin, 1)` (closer fit scores higher) + 0.5 when the id is one of the typical ids (reason gets
   `"; utility's typical choice"`).
5. Sorted by score, best `limit` returned as [`Recommendation`](../../backend/src/gridwright/services/equipment_service.py#L15)
   (`equipment`, `reason`, `score`).

The agent tools wrap these: `search_equipment` returns at most 15 items as `{id, kv, phases, amps, kva}`;
`recommend_equipment` returns `{id, reason}` for the top 3 (always at 11 kV). See
[14-agent-tools-and-specialists.md](14-agent-tools-and-specialists.md).

### 4.5 Frontend catalogue cache

[`EquipmentCatalogue`](../../frontend/src/app/core/equipment-catalogue.ts#L10) (root service):

- `items` signal: `Record<type, Equipment[]>`. [`load(type)`](../../frontend/src/app/core/equipment-catalogue.ts#L27)
  returns the cached list, or shares one pending request per type, calling
  [`ApiService.equipment(type)`](../../frontend/src/app/core/api.service.ts#L135) (`limit=500`). A failed request
  stores an empty list, which counts as loaded (no retry until the page reloads).
- `list(type)` reads the cache; `loaded(type)` tests presence.
- `typical`: a `computed` set of `meta.typical_equipment` values, used for the "Typical" badge.
- [`ratings(e)`](../../frontend/src/app/core/equipment-catalogue.ts#L45) formats chips: `"630 kVA"`, `"400 A"`,
  `"11 kV"`, `"3P"`.

### 4.6 Defaults per network tool

- [`WorkspaceStore.equipmentFor(tool)`](../../frontend/src/app/core/workspace.store.ts#L460): the planner's saved
  choice for the tool id (`equipmentChoice` signal, initialised from `localStorage["gridplan.equipment"]`), else
  `meta.typical_equipment[tool.equipmentRole]`.
- [`setEquipment(tool, id, persist = true)`](../../frontend/src/app/core/workspace.store.ts#L464) updates the signal
  and, when `persist`, `localStorage`.
- [`NetworkToolsComponent.load(tool)`](../../frontend/src/app/features/map/network-tools.component.ts#L105): after a
  catalogue type loads, every tool of that type without a default gets one pre-selected (not persisted): the item
  named in [`FALLBACK`](../../frontend/src/app/features/map/network-tools.component.ts#L15) (`overhead`:
  `3P_11KV_DOG_AL`, `dt3p`: `3P_11/0.415KV_400KVA`) or the first item.
- [`options(tool)`](../../frontend/src/app/features/map/network-tools.component.ts#L100): the catalogue list, filtered
  by `tool.phases` when set (items with unknown phases stay).
- The chosen id becomes `equipment_id` in the `add_device` command the tool emits ([06](06-network-editing-and-undo.md)).

### 4.7 The picker component

[`EquipmentPickerComponent`](../../frontend/src/app/features/map/equipment-picker.component.ts#L120) is a combobox:

- Inputs: `items`, `value` (selected id), `placeholder`, `disabled`; output `valueChange(id)`.
- Trigger button: the selected item's id with rating chips and a "Typical" chip; an unknown id shows "not in
  library"; an empty list shows "Loading library...".
- [`show()`](../../frontend/src/app/features/map/equipment-picker.component.ts#L196) resets the query and filters,
  positions the floating list with [`place()`](../../frontend/src/app/features/map/equipment-picker.component.ts#L214)
  (`position: fixed`, at least 360 px wide, opens upward when there is less than 300 px below and more room above,
  max height 440 px), highlights the current value and focuses the search box.
- Filtering ([`groups`](../../frontend/src/app/features/map/equipment-picker.component.ts#L146)): the query is split
  into words, and every word must occur in `"<id> <description> <ratings>"` (case-insensitive), so "630 kva" or
  "11 kv 3p" work. kV and phase chips (shown when the list has more than one value) filter exactly; "All" clears both.
  Matches are sorted by [`compare`](../../frontend/src/app/features/map/equipment-picker.component.ts#L270)
  (`rated_kva ?? rated_current_a`, then natural id order) and grouped by `rated_kv` ascending, "Unrated voltage" last.
- Keyboard ([`onKey()`](../../frontend/src/app/features/map/equipment-picker.component.ts#L231)): arrows move
  (wrapping), Enter chooses, Esc closes and stops propagation so the map tool stays active. Pointer-down outside,
  window resize or scrolling outside the list closes it. The footer shows "N of M items".

### 4.8 In the properties panel

[`DevicePropertiesComponent`](../../frontend/src/app/features/map/device-properties.component.ts#L46) computes
`equipmentType` (the backend's `equipment_type` for the current type, else the drafted type; none for spot loads),
loads that catalogue, passes `options()` to the picker and shows the resolved item's ratings, description, the first
6 `params` (or all), its `source`, "was <old id>" after a change, and "Not in library" when the backend reported
`equipment_missing`. With no equipment it warns that EQP rules will flag the device.

## 5. Data contracts

`GET /api/v1/equipment?type=transformer&limit=500` (TS [`Equipment`](../../frontend/src/app/core/models.ts)):

```json
[
  {"type": "transformer", "id": "1P_6.35/0.24KV_25KVA", "description": null, "rated_kv": 6.35, "phases": 1,
   "rated_current_a": null, "rated_kva": 25.0, "params": {"primary_kv": 6.35, "secondary_kv": 0.24, "z1_pct": 4.0},
   "source": "cyme"},
  {"type": "transformer", "id": "3P_11/0.415KV_630KVA", "rated_kv": 11.0, "phases": 3, "rated_kva": 630.0, "...": "..."}
]
```

`GET /api/v1/equipment/recommend?type=transformer&load_kva=400`:

```json
[{"equipment": {"type": "transformer", "id": "3P_11/0.415KV_630KVA", "rated_kva": 630.0, "...": "..."},
  "reason": "630 kVA for 400 kVA load (63 % loaded)", "score": 0.635}]
```

`GET /api/v1/equipment/stats` → `{"total": 1234, "by_type": {"cable": 210, "transformer": 48, ...}, "typical": {"trunk_cable_3p": "11KV_3P_300_AL_XLPE", ...}}`

`GET /api/v1/meta` (excerpt) → `{"typical_equipment": {"trunk_cable_3p": "11KV_3P_300_AL_XLPE", "tap_cable_1p": "6.35KV_1P_1C X 95 SQ.MM", "rmu_switch": "11KV_3P_400A", "dt_1p": "1P_6.35/0.24KV_25KVA", ...}}`

The `params` keys shown above are illustrative; real keys depend on the importer and equipment type.

DB table `equipment` ([models.py:209](../../backend/src/gridwright/db/models.py#L209)): primary key `(type, id)`,
`description`, `rated_kv`, `phases`, `rated_current_a`, `rated_kva`, `params` JSON, `raw` JSON, `source`,
timestamps; index `ix_equipment_type_kv (type, rated_kv)`.

## 6. State, persistence and side effects

- Backend: the library is read-only on every request path except imports. `PostgresStore` caches the whole library
  per process (invalidated by `save_equipment` in that process only); `MemoryStore` serves it from the workspace.
- Frontend: `EquipmentCatalogue.items` (per type, per page load), `WorkspaceStore.equipmentChoice` (persisted in
  `localStorage` key `gridplan.equipment` when the planner picks; pre-selected fallbacks are not persisted), picker
  local signals (`open`, `query`, `kv`, `phase`, `active`, `pos`).

## 7. Errors, edge cases and fallbacks

- Unknown item: `GET /equipment/{type}/{id}` → `NotFoundError` 404; bad `type` enum → 422.
- A device whose `equipment_id` is not in the library: `equipment_missing: true` in device detail, "Not in library"
  badge; rules EQP-001/002 report it.
- Lists are capped: the picker shows at most 500 items per type (REST cap); agents see 15 search results.
- `recommend()` without `load_kva` for transformers formats `rated_kva` with `:.0f`; a transformer whose `rated_kva`
  is `None` would raise `TypeError` (HTTP 500). With `load_kva` such items are filtered out first.
- Typical ids that are not in the library still show in tool rows (as text) and in the picker trigger as "not in
  library".
- After an import in another process, a running `PostgresStore` keeps serving its cached library until restart.

## 8. Configuration

| Setting / constant | Default | Effect |
|---|---|---|
| `GRIDWRIGHT_AUTO_IMPORT_CYME` | `true` | Import `EQP.mdb`/`NET.mdb` into an empty store at start |
| `GRIDWRIGHT_AUTO_IMPORT_CIM` | `true` | Import CIM reference feeders and their equipment once |
| `GRIDWRIGHT_TRAINING_DATA_DIR` | `<repo>/training data` | Where the importers look |
| `GRIDWRIGHT_KNOWLEDGE_DIR` | `<repo>/knowledge` | `design_profile.json` with the `typical` map |
| `GRIDWRIGHT_DATABASE_URL` | unset | Library in the `equipment` table vs the workspace file |
| `PLACEHOLDER_IDS` | `DEFAULT`, `NA`, `XMER`, `""` | Hidden items ([equipment.py:17](../../backend/src/gridwright/domain/equipment.py#L17)) |
| `FALLBACK` | overhead, dt3p | Tool defaults when no typical item exists |
| `ApiService.equipment` limit | 500 | Items fetched per catalogue type |

## 9. Tests

- [test_domain.py](../../backend/tests/unit/test_domain.py) `TestEquipment`: placeholders, full-load current,
  library index.
- [test_services.py](../../backend/tests/unit/test_services.py) `TestEquipment.test_search_and_recommend`.
- [test_api.py](../../backend/tests/unit/test_api.py) `test_equipment` (placeholder hidden, `raw` excluded, ids with
  `/`, 404, recommend) and the device-detail assertions in `test_feeder_lifecycle`.
- [tests/e2e/test_ui.py](../../backend/tests/e2e/test_ui.py) `test_device_properties_and_equipment_picker` (browser).
- Run: `cd backend && uv run pytest tests/unit/test_domain.py tests/unit/test_services.py -k equipment`.

## 10. How to extend or change this flow

- **New equipment type**: add it to `EquipmentType` and, if a device uses it, to `_DEVICE_TO_EQUIPMENT`; map it in the
  importers ([18](18-import-cyme-and-cim.md)) and the CIM mapping ([19](19-nahb-files-and-cim-export.md)); give the
  tool an `equipmentType` in `TOOL_GROUPS`.
- **New typed rating**: add the field to `Equipment`, the `equipment` table (migration), `upsert_equipment` /
  `_equipment` in the repository, the TS `Equipment` interface, `ratings()` and the picker's filters if needed.
- **Search by description on the backend**: extend the `q` test in `EquipmentService.search` (the picker already
  searches descriptions client-side).
- **New tool default role**: add the role to the design profile `typical` map and set `equipmentRole` on the tool.
- Then update this doc's diagram and steps, its change history, the change log in [README.md](README.md) and
  `prompt.md`.

## 11. Change history

| Date | Change | Files |
|---|---|---|
| 2026-10-17 | Searchable equipment picker replaces plain dropdowns in the network tools and the properties panel; shared `EquipmentCatalogue` cache | `equipment-picker.component.*`, `core/equipment-catalogue.ts`, `network-tools.component.ts`, `device-properties.component.*` |
| 2026-10-19 | Flow documented | — |
| 2026-10-29 | The open picker scrolls only its own list to the highlighted option and focuses the search box without scrolling: `scrollIntoView` also scrolled the properties sheet around it, and that outside scroll closed the picker as it opened (intermittent) | `equipment-picker.component.ts` |
