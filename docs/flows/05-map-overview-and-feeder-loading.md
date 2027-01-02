# Map overview and feeder loading

> Part of the [flow docs](README.md). Last verified against the code: 2026-12-26.

## 1. What it does

The map shows the whole network as a thin teal context layer (every georeferenced feeder's sections and sources),
plus substation icons and the high-voltage lines that feed the substations. Picking a feeder (Layers panel, a click on an overview line, a search hit or an agent action)
loads that feeder as the **active** layer: phase-coloured sections, device symbols, nodes and its source, fitted to
the screen. The **Schematic** toggle shows the feeder's single-line diagram instead: a separate SLD document in its
own coordinate system, opened in the SLD editor (`ngx-sldeditor`) over the map area; see [24](24-sld-diagram.md). This doc
covers the map side. Reads are built for a remote database: the overview is one set-based query, cached by a feeder
fingerprint and served with an ETag and gzip; recently shown feeder views are cached in the browser. Related ADRs:
0001 (CYME-compatible model), 0005 (store port), 0007 (database as system of record).

## 2. Entry points

| Trigger | Where | Calls |
|---|---|---|
| App start, `refreshTree()` | [workspace.store.ts:74](../../frontend/src/app/core/workspace.store.ts#L74) `loadOverview()` | `GET /api/v1/feeders/overview/geojson` |
| Same, after the overview | `loadOverview()` | `GET /api/v1/grid/overview` → [grid.py:58](../../backend/src/gridwright/api/v1/grid.py#L58) |
| Feeder button in Layers | [layers-panel.component.ts:29](../../frontend/src/app/features/map/layers-panel.component.ts#L29) | `store.focusFeeder(code)` |
| Click on an overview line | [map-view.component.ts:531](../../frontend/src/app/features/map/map-view.component.ts#L531) `showPopup()` | `store.focusFeeder(feeder, 'geo', false)` |
| Map / Schematic toggle | [map-view.component.ts:55](../../frontend/src/app/features/map/map-view.component.ts#L55), [`showSchematic()`](../../frontend/src/app/features/map/map-view.component.ts#L753) | `store.setView(view, fallback)` |
| Place search pick of a `feeder_area` | [map-view.component.ts:449](../../frontend/src/app/features/map/map-view.component.ts#L449) `pick()` | `store.focusFeeder(ref, 'geo')` (search itself: [09](09-geo-routing-and-geocoding.md)) |
| Agent `focus_feeder` / `fly_to` action | [workspace.store.ts:207](../../frontend/src/app/core/workspace.store.ts#L207) `applyActions()` | `focusFeeder()`, `mapCommands.next()` ([12](12-chat-turn-end-to-end.md)) |
| After an edit or undo | `store.reloadActive()` | `focusFeeder(code, view, false, true)` ([06](06-network-editing-and-undo.md)) |
| REST: one feeder as GeoJSON | `GET /api/v1/feeders/{code}/geojson?view=geo\|schematic&nodes=true` → [feeders.py:133](../../backend/src/gridwright/api/v1/feeders.py#L133) | `feeder_to_geojson()` |
| REST: overview | `GET /api/v1/feeders/overview/geojson` → [feeders.py:54](../../backend/src/gridwright/api/v1/feeders.py#L54) | `store.overview()` |
| REST: feeder + summary | `GET /api/v1/feeders/{code}` → [feeders.py:70](../../backend/src/gridwright/api/v1/feeders.py#L70) | `NetworkService.feeder()`, `.get()`, `FeederNetwork.summary()` |
| REST: raw network | `GET /api/v1/feeders/{code}/network` → [feeders.py:87](../../backend/src/gridwright/api/v1/feeders.py#L87) | `FeederNetwork.model_dump()` |
| REST: single-line diagram | `GET /api/v1/feeders/{code}/sld`, `POST …/sld/layout` → [feeders.py:225](../../backend/src/gridwright/api/v1/feeders.py#L225) | `SldService` ([24](24-sld-diagram.md)) |
| REST: change default view mode | `PATCH /api/v1/feeders/{code}` `{"mode": "schematic"}` → [feeders.py:77](../../backend/src/gridwright/api/v1/feeders.py#L77) | `NetworkService.set_mode()` |

## 3. Flow at a glance

```mermaid
sequenceDiagram
    participant LP as LayersPanel / MapView
    participant WS as WorkspaceStore (signals)
    participant API as ApiService (HttpClient)
    participant R as api/v1/feeders.py
    participant ST as Store
    participant DB as PostgreSQL / MemoryStore
    participant GJ as services/geojson.py
    participant LY as sld/layout.py
    participant ML as MapLibre (MapViewComponent effects)

    WS->>API: overview()
    API->>R: GET /feeders/overview/geojson (If-None-Match)
    R->>ST: overview()
    ST->>DB: network_fingerprint() (md5 over feeder code:version:mode:updated_at)
    alt fingerprint changed or first call
        ST->>DB: load_overview() (2 set-based SELECTs)
    end
    R-->>API: 304 (ETag match) or 200 FeatureCollection (gzip)
    API-->>WS: overview.set(fc)
    WS-->>ML: effect → setData('gridplan-overview')

    LP->>WS: focusFeeder(code)
    WS->>WS: geojsonCache.get(code|view)?
    WS->>API: geojson(code, view)
    API->>R: GET /feeders/{code}/geojson?view=
    R->>ST: get_network(code)
    R->>GJ: feeder_to_geojson(net, view)
    GJ->>LY: auto_layout(net) node anchors (schematic preview only)
    R-->>WS: FeatureCollection + bbox
    WS-->>ML: activeGeojson.set → setData('gridplan-active'); mapCommands fit bbox
```

## 4. Step-by-step walkthrough

### 4.1 Map set-up (MapViewComponent)

1. [`ngAfterViewInit()`](../../frontend/src/app/features/map/map-view.component.ts#L379) lazy-imports
   `maplibre-gl`, creates the map outside the Angular zone (world view until the first network data arrives, then framed on it) with
   [`styleFor(view)`](../../frontend/src/app/features/map/map-view.component.ts#L425): a basemap from
   [`BASEMAPS`](../../frontend/src/app/features/map/map-styles.ts#L43) (OpenFreeMap positron/liberty vector styles or
   an OSM raster style) for `geo`, or [`SCHEMATIC_STYLE`](../../frontend/src/app/features/map/map-styles.ts#L52)
   (only a `#fbfcfd` background) for `schematic`. Map events re-enter the zone for `move` (zoom/bearing signals),
   `mousemove`, `click` and `contextmenu` (cancels a tool). The map element exposes `maplibre` for browser tests.
2. On every `style.load`, [`installLayers()`](../../frontend/src/app/features/map/map-view.component.ts#L484):
   tints road lines blue-grey (positron only), rasterises every SVG in [`SYMBOLS`](../../frontend/src/app/core/symbols.ts#L35)
   into `sym-<id>` images ([`loadIcons()`](../../frontend/src/app/features/map/map-view.component.ts#L611)), adds
   empty GeoJSON sources and the layers below, then bumps the `styleReady` signal so all data effects re-run.

   | Source | Layers | Content |
   |---|---|---|
   | `gridplan-hv` | `gridplan-hv-lines` (colour by voltage from `HV_COLOR`, dashed when underground), `gridplan-hv-labels` (`138 kV`, zoom ≥ 11) | high-voltage lines, drawn under everything else |
   | `gridplan-overview` | `gridplan-overview-lines` (teal line), `gridplan-overview-sources` (`sym-grid`) | overview collection, filtered by `hiddenFeeders` |
   | `gridplan-active` | `-casing` (white), `-sections` (colour by `phase` from [`PHASE_COLORS`](../../frontend/src/app/features/map/map-styles.ts#L62), dashed when `open`), `gridplan-cable-symbols` (zoom ≥ 17, cables > 8 m), `-nodes` (zoom ≥ 15), `-devices` (icon by `type` via [`DEVICE_ICONS`](../../frontend/src/app/core/symbols.ts#L114), 55 % opacity when open, labels from zoom 18), `-source` | active feeder |
   | `gridplan-substations` | `gridplan-substations-icons` | substations with a location, from the tree |
   | `gridplan-route` | `gridplan-route` (dashed blue) | route preview from the agent |
   | `gridplan-highlight` | line + `-points` (red glow) | `highlight` map command |
   | `gridplan-selection` | `-line`, `-point` (green ring) | selected device ([06](06-network-editing-and-undo.md)) |
   | `gridplan-draft` | `gridplan-draft` (dashed green) | line being drawn |

   Device, overview-source and substation icons set `icon-allow-overlap` (devices and overview sources also
   `icon-ignore-placement`), and the active source allows overlap too, so network symbols never disappear by
   collision; only text is optional.
3. Signal effects in the [constructor](../../frontend/src/app/features/map/map-view.component.ts#L325) push data into
   sources with [`setData()`](../../frontend/src/app/features/map/map-view.component.ts#L335): `activeGeojson` →
   `gridplan-active`; `overview` and the substation collection only while `view === 'geo'` (else empty); `route`;
   `hiddenFeeders` → `setFilter` on the overview layers; `selected` → selection ring. A separate effect on `view`
   calls `setStyle(..., {diff: false})`, which triggers `style.load` and a full layer reinstall.
4. Map commands arrive on `store.mapCommands` (an RxJS `Subject`) and run in
   [`runCommand()`](../../frontend/src/app/features/map/map-view.component.ts#L375): `fit` (fly to zoom 17 for a
   point bbox, else `fitBounds` with 60 px padding, max zoom 18), `fly`, `highlight` (copies matching active features
   into `gridplan-highlight` and fits them).

### 4.2 Overview: all feeders

1. [`loadOverview()`](../../frontend/src/app/core/workspace.store.ts#L165) sets `overviewLoading` (status bar shows
   "loading network..."), calls [`ApiService.overview()`](../../frontend/src/app/core/api.service.ts#L107) and sets the
   `overview` signal (or `null` on error).
2. Route [`overview()`](../../backend/src/gridwright/api/v1/feeders.py#L54) is declared before `/{code}` so the literal
   path wins. It calls `services.store.overview()` which returns `(etag, collection)`:
   - **PostgresStore** ([postgres.py:48](../../backend/src/gridwright/store/postgres.py#L48)) holds
     `_overview: (fingerprint, collection)` and an `asyncio.Lock`. Each request runs
     [`network_fingerprint()`](../../backend/src/gridwright/db/repository.py#L483): `md5(string_agg(code:version:mode:updated_at ORDER BY code))`
     over `feeder`, one round trip. Only when it differs from the cached one does it run
     [`load_overview()`](../../backend/src/gridwright/db/repository.py#L512):
     - Statement 1: every `section` joined to its `feeder` and to the `node` rows of both ends, where the feeder is
       not in `schematic` mode and both ends have lon/lat, with an `EXISTS` subquery for "has an open switching
       device" (uses the partial index `ix_device_open_switch` from migration 0005). Each row becomes a `LineString`
       `[from, *vertices, to]`.
     - Statement 2: every feeder's `source` JSON joined to the node named by `source->>'node_id'`, as `Point`s.
     - Plus `count(*)` of feeders for `properties.feeders`.
   - **MemoryStore** ([memory.py:137](../../backend/src/gridwright/store/memory.py#L137)) returns the workspace revision as the ETag and the
     collection of the reference implementation [`overview_collection()`](../../backend/src/gridwright/services/geojson.py#L177): `overview_features()` runs
     `feeder_to_geojson(..., include_nodes=False)` and keeps only sections (trimmed to `layer, feeder, id, phase, open`)
     and sources. Cached per feeder: after an edit only the saved feeder is converted again.
3. The route always sends `Cache-Control: no-cache`; with an ETag it sends `ETag: "<md5>"` and answers **304** with
   no body when `If-None-Match` matches. The browser's HTTP cache adds `If-None-Match` automatically, so a page reload
   with no feeder changes downloads nothing.
4. [`GZipMiddleware(minimum_size=2048, compresslevel=5)`](../../backend/src/gridwright/main.py#L85) compresses the
   JSON (about 10× for network GeoJSON).
5. Visibility: only feeders ticked for the map in the Network Hierarchy panel are drawn — the filter is
   `['in', ['get','feeder'], ['literal', mapSelection]]` on the overview lines and sources. The devices of up to 20
   ticked feeders (other than the active one) load into `gridplan-others` / `gridplan-others-devices`
   (`store.syncMapDetails()`); clicking one makes its feeder active. See [25](25-network-hierarchy-view-selection.md).
   The "Lines of ticked feeders" setting toggles the overview layers' `visibility`.
6. **High-voltage lines.** `loadOverview()` then calls `ApiService.gridOverview()` and sets the `gridOverview` signal
   (`null` on an error, so an old server only loses this layer). The route returns the high-voltage lines, power
   transformers and substations of the grid ([`grid_collection()`](../../backend/src/gridwright/services/geojson.py)); the
   map draws the lines. They are context: not in the Network Hierarchy, not editable. The "High-voltage lines" map
   setting hides them.

### 4.3 Loading one feeder: `focusFeeder()`

[`focusFeeder(code, view?, fit = true, fresh = false)`](../../frontend/src/app/core/workspace.store.ts#L210):

1. If `view` is given, set it. If not and the tree says the feeder's `mode` is `schematic`, switch to `schematic`.
2. A different feeder clears `selected` (closes the properties panel).
3. If the feeder or the view changes, `activeGeojson` is set to `null` at once (geo and schematic coordinates live in
   different spaces; stale data would be drawn off-screen and look like an empty canvas). The template then shows
   "Loading the feeder..." / "Drawing the schematic..." while `loading` is true.
4. Cache key `code|view`. `fresh` deletes the entry first (after edits). Each call increments `focusRequest`; a
   response that is no longer the latest is dropped ("a later click or view switch won").
5. Cache hit, or [`ApiService.geojson(code, view)`](../../frontend/src/app/core/api.service.ts#L77) (always
   `nodes=true`). [`remember()`](../../frontend/src/app/core/workspace.store.ts#L429) keeps an LRU of 8 entries.
6. `activeGeojson.set(fc)`; if `fit` and `fc.bbox`, emit `{kind: 'fit', bbox}`. With no bbox: in `geo` a toast
   "`<code>` has no map coordinates; showing schematic" (the view itself is not switched), otherwise "has no sections
   to draw yet". On HTTP failure: "Could not load feeder `<code>`".

Backend: route [`geojson()`](../../backend/src/gridwright/api/v1/feeders.py#L133) →
[`NetworkService.get()`](../../backend/src/gridwright/services/network_service.py#L68) → `store.get_network(code)`:
`MemoryStore` deep-copies the network ([memory.py:122](../../backend/src/gridwright/store/memory.py#L122));
`PostgresStore` runs [`load_network()`](../../backend/src/gridwright/db/repository.py#L369), one statement with four
`json_agg` subqueries (nodes, sections, devices, loads) plus the feeder's `head_node_id` and `source`. Then
[`feeder_to_geojson(net, view, include_nodes)`](../../backend/src/gridwright/services/geojson.py#L67):

1. [`node_coordinates(net, view, diagram)`](../../backend/src/gridwright/services/geojson.py#L58): `geo` uses
   `node.lonlat` (nodes without one are skipped). `schematic` (only previews use it now, e.g. the chat approval card
   via `POST /feeders/preview`) takes each node's busbar/junction position from the given SLD diagram, or from
   [`auto_layout(net)`](../../backend/src/gridwright/sld/layout.py#L311); nothing is written back. Each `(x, y)` maps to [`schematic_lonlat`](../../backend/src/gridwright/services/geojson.py#L54):
   `(x × 0.00002, −y × 0.00002)` degrees (y is negated so rows go down the screen).
2. One `LineString` feature per section whose two end nodes have coordinates. In `geo`, the section's `vertices`
   are inserted between the ends; in `schematic` they are dropped. Properties include
   [`_kind`](../../backend/src/gridwright/services/geojson.py#L49) (most significant device on the section by
   `_KIND_PRIORITY`: breaker > transformer > switch > fuse > recloser > sectionalizer > spot_load > cable >
   overhead_line, else `section`), the conductor's type, equipment and length, all device uids, and `open` (any open
   switching device).
3. One `Point` per non-conductor device: at the `to` end for `location=to`, the `from` end for `from`, the midpoint for
   `body`. Device `phase` falls back to the section phase.
4. One `Point` per node when `include_nodes` (`head: true` for the head node), and one for the source at its node.
5. `bbox` is the min/max over all node coordinates (`null` when none); `properties` merges `feeder`, `view` and
   [`FeederNetwork.summary()`](../../backend/src/gridwright/domain/network.py#L177).

### 4.4 Schematic view = the SLD document

The Schematic view no longer uses MapLibre. Since 2026-10-28 `layout/schematic.py` (tidy tree of node points) and
`NetworkService.relayout()` are gone; each feeder has a stored single-line diagram document
([24](24-sld-diagram.md)) with its own automatic layout (`sld/layout.py`: busbars, devices in series, orthogonal
wires on a 20-unit grid). `POST /feeders/{code}/layout` was replaced by `POST /feeders/{code}/sld/layout`.

### 4.5 Switching Map / Schematic

1. Map button → [`setView('geo')`](../../frontend/src/app/core/workspace.store.ts#L248); an active feeder the map
   cannot draw (SLD only) is dropped. Schematic button → `showSchematic()`: with no active feeder and nothing ticked
   for the SLD it passes `feederInView()` as a fallback: the ticked map feeder with an SLD whose overview feature
   (section vertex or source point) is nearest the map centre by squared degree distance.
2. [`focusFeeder()`](../../frontend/src/app/core/workspace.store.ts#L210) first picks a view that can draw the feeder
   (`viewFor()`, with a toast when it switches) and ticks the feeder for it. In `schematic` it sets the active feeder,
   clears `activeGeojson`, (on `fresh`) bumps `sldVersion` and emits `sldFocus`; it fetches no GeoJSON.
3. `MapViewComponent` renders `<app-sld-view>` over the map area (the map gets class `behind`: hidden, its attribution
   too; the map zoom buttons and compass are not rendered). The SLD component draws every feeder ticked for the SLD
   ([25](25-network-hierarchy-view-selection.md)). The MapLibre style no longer changes with the view. Switching
   back to Map shows the map as it was.

### 4.6 Clicking on the map (no tool active)

[`onClick()`](../../frontend/src/app/features/map/map-view.component.ts#L835) queries rendered features in a 16 px
box over active devices, source, nodes, sections, substation icons and overview lines (first hit wins). Devices and
sections select a device for the properties panel ([06](06-network-editing-and-undo.md)). Otherwise
[`showPopup()`](../../frontend/src/app/features/map/map-view.component.ts#L878): an overview line focuses its feeder
without refitting, a substation shows a toast, a node or source opens a read-only HTML popup of its properties
(escaped).

## 5. Data contracts

`GET /api/v1/feeders/{code}/geojson?view=geo` (shortened; TS type `FeatureCollection`/`GeoFeature` in
[models.ts](../../frontend/src/app/core/models.ts)):

```json
{
  "type": "FeatureCollection",
  "bbox": [77.2861, 28.6789, 77.3012, 28.6923],
  "properties": {"feeder": "RVSD-11KV-000001", "view": "geo", "nodes": 412, "sections": 411,
                 "devices": {"cable": 380, "fuse": 12, "spot_load": 40, "switch": 6, "transformer": 12},
                 "transformers": 12, "open_points": 1, "conductor_length_m": 8123.4,
                 "connected_load_kva": 2150.0, "georeferenced_nodes": 412},
  "features": [
    {"type": "Feature", "id": "section:S12",
     "geometry": {"type": "LineString", "coordinates": [[77.2861, 28.6789], [77.2866, 28.6791], [77.2870, 28.6795]]},
     "properties": {"layer": "section", "feeder": "RVSD-11KV-000001", "id": "S12", "phase": "ABC", "phases": 3,
                    "kind": "switch", "conductor": "cable", "equipment_id": "11KV_3P_300_AL_XLPE", "length_m": 74.2,
                    "devices": ["cable:S12", "switch:SW3"], "open": false}},
    {"type": "Feature", "id": "switch:SW3",
     "geometry": {"type": "Point", "coordinates": [77.2861, 28.6789]},
     "properties": {"layer": "device", "feeder": "RVSD-11KV-000001", "type": "switch", "id": "SW3",
                    "section_id": "S12", "equipment_id": "11KV_3P_400A", "state": "closed", "label": "RMU-1 W2",
                    "phase": "ABC"}},
    {"type": "Feature", "id": "node:N7", "geometry": {"type": "Point", "coordinates": [77.2870, 28.6795]},
     "properties": {"layer": "node", "feeder": "RVSD-11KV-000001", "id": "N7", "label": null, "head": false}},
    {"type": "Feature", "id": "source:SRC1", "geometry": {"type": "Point", "coordinates": [77.2861, 28.6789]},
     "properties": {"layer": "source", "feeder": "RVSD-11KV-000001", "id": "SRC1",
                    "equipment_id": "RIVERSIDE GRID_11KV", "kvll": 11.0, "label": "RIVERSIDE"}}
  ]
}
```

`view=schematic` returns the same shapes with coordinates near `(0, 0)` (e.g. `[0.0008, -0.0024]` for x=40, y=120).

`GET /api/v1/feeders/overview/geojson`: sections carry only `{layer, feeder, id, phase, open}`; sources are as above;
`bbox` is `null`; `properties` is `{"feeders": <count of all feeders>}`. Headers: `ETag: "<md5>"` (PostgreSQL only),
`Cache-Control: no-cache`, `Content-Encoding: gzip` when the client accepts it.

`GET /api/v1/feeders/{code}` → `{"feeder": Feeder, "summary": {...as above}}`.
`GET /api/v1/feeders/{code}/network` → the full [`FeederNetwork`](../../backend/src/gridwright/domain/network.py#L121)
(`feeder_code`, `head_node_id`, `source`, `nodes[]`, `sections[]`, `devices[]`, `loads[]`).

Tables read: `feeder` (code, mode, version, updated_at, head_node_id, source), `node`, `section`, `device`,
`customer_load` (see [03](03-persistence-store-and-database.md)).

## 6. State, persistence and side effects

- Backend: `PostgresStore._overview` (one per process, guarded by `_overview_lock`), invalidated implicitly by the
  fingerprint: `replace_network` bumps `feeder.version`; any feeder row update bumps `updated_at`; adds and deletes
  change the code list. GET routes do not write.
- Frontend `WorkspaceStore` signals: `overview`, `overviewLoading`, `view`, `activeFeeder`, `activeGeojson`,
  `loading`, `hiddenFeeders`, `selected`; private `geojsonCache` (LRU 8, cleared by `refreshTree()` and by any batch
  of agent UI actions) and `focusRequest` counter. `MapViewComponent` local signals: `zoom`, `bearing`, `cursor`,
  `panel`, `labels`, `showOverview`, `basemap` (none persisted).

## 7. Errors, edge cases and fallbacks

- Unknown feeder: `NotFoundError` → 404 problem; UI toast "Could not load feeder X".
- Invalid `view`: 422.
- Geo view of a feeder without coordinates: empty collection, `bbox: null`, info toast; the user can switch to
  Schematic.
- Schematic-mode feeders are excluded from the overview (both implementations).
- A feeder without a head node or with an unknown head: `NetworkGraph` builds an empty tree, every node goes to the
  de-energised band.
- MemoryStore: every save changes the workspace revision, also one that does not show on the map, so the next overview
  request downloads the collection again.
- Race between clicks: only the latest `focusFeeder` call updates `activeGeojson` and `loading`.
- The basemap needs internet access (OpenFreeMap / OSM tiles and glyphs); the SLD canvas needs none.

## 8. Configuration

| Setting / constant | Default | Effect |
|---|---|---|
| `GRIDWRIGHT_DATABASE_URL` | unset | With a database: set-based overview + fingerprint cache + ETag; without: in-memory reference implementation |
| `GRIDWRIGHT_DB_POOL_PRE_PING`, `GRIDWRIGHT_DB_POOL_RECYCLE_S` | `false`, `300` | Round trips per request on a remote DB ([01](01-startup-and-configuration.md)) |
| `SCHEMATIC_SCALE` | `0.00002` | Degrees per diagram unit of the schematic preview GeoJSON ([geojson.py](../../backend/src/gridwright/services/geojson.py)); SLD constants are in [24](24-sld-diagram.md) |
| GZip `minimum_size`, `compresslevel` | 2048 B, 5 | [main.py:85](../../backend/src/gridwright/main.py#L85) |
| `BASEMAPS`, `GLYPHS`, `PHASE_COLORS` | see [map-styles.ts](../../frontend/src/app/features/map/map-styles.ts) | Basemap choices and phase colours |
| View cache size | 8 | [`remember()`](../../frontend/src/app/core/workspace.store.ts#L429) |

## 9. Tests

- [test_geojson.py](../../backend/tests/unit/test_geojson.py): `test_feeder_geojson`,
  `test_schematic_view_lays_out_imported_feeder`.
- [test_graph_commands_layout.py](../../backend/tests/unit/test_graph_commands_layout.py): `TestGraph`
  (tree, loop detection), `TestLayout` (SLD node anchors form a tidy tree).
- [test_api.py](../../backend/tests/unit/test_api.py) `test_feeder_lifecycle`: geo and schematic GeoJSON layers,
  `nodes=false`, `/sld/layout`.
- [test_postgres.py](../../backend/tests/integration/test_postgres.py): store round trips against a real database
  (needs `GRIDWRIGHT_DATABASE_URL`).
- [tests/e2e/test_ui.py](../../backend/tests/e2e/test_ui.py) covers map tools in `test_map_toolbar`, button reachability in `test_toolbar_hit_targets` and responsive panel switching in `test_compact_workspace`.
- Run: `cd backend && uv run pytest tests/unit/test_geojson.py tests/unit/test_graph_commands_layout.py`.

## 10. How to extend or change this flow

- **New feature property on the map** (e.g. section loading %): add it in `feeder_to_geojson`; if the overview needs
  it, add it to both `load_overview` (SQL) and `overview_collection` (reference) so both stores agree; use it in a
  layer paint expression in `installLayers()`.
- **New map layer**: add the source id to the `sources` list and the layer in `installLayers()`, an effect that calls
  `setData()`, and remember `setStyle` wipes layers (everything must be re-added on `style.load`).
- **New device symbol**: SVG in `SYMBOLS`, mapping in `DEVICE_ICONS`, and `_KIND_PRIORITY` if it should win a section's
  kind; `symbols.spec.ts` checks every icon has a symbol.
- **Change the schematic**: see [24](24-sld-diagram.md) (`sld/layout.py`, `features/sld/`).
- **Anything that affects the overview rows**: make sure the fingerprint still changes (bump `feeder.version` or
  touch `updated_at`).
- Then update this doc's diagram and steps, its change history, the change log in [README.md](README.md) and
  `prompt.md`.

## 11. Change history

| Date | Change | Files |
|---|---|---|
| 2027-01-02 | The in-memory store caches the overview per feeder and answers 304. With 48,900 sections: 4.2-4.7 s per request before, 0.7-1.0 s after, about 5 ms on a reload | `store/memory.py`, `services/geojson.py`, `knowledge/service.py` |
| 2026-12-30 | The editing and view bars share a wrapping row. Focus temporarily hides the side panels and restores their previous state on exit. | `map-view.component.ts`, `map-view.component.css`, `map-toolbar.component.ts`, `map-view-toolbar.component.ts`, `workspace.store.ts` |
| 2026-10-17 | Feeder network loads in one statement; overview made set-based, cached by a feeder fingerprint, served with ETag + gzip (211 s → ~2 s on the dev database); migration 0005 adds `ix_device_open_switch` | `db/repository.py`, `store/postgres.py`, `api/v1/feeders.py`, `main.py`, `0005_network_read_indexes.py` |
| 2026-10-17 | Schematic view never empty: nearest feeder to the map centre, loading note, per-view cache of 8 | `map-view.component.ts`, `workspace.store.ts` |
| 2026-10-19 | Flow documented | — |
| 2026-10-28 | Schematic view moved off MapLibre onto the SLD document ([24](24-sld-diagram.md)); `layout/schematic.py` and `POST /layout` removed; schematic GeoJSON only for previews (SLD anchors); map hidden behind the SLD | `services/geojson.py`, `map-view.component.ts`, `workspace.store.ts`, `api/v1/feeders.py` |
| 2026-10-29 | Overview filtered by the map selection (Network Hierarchy) instead of hidden feeders; devices of up to 20 ticked feeders (`gridplan-others`); SLD-only feeders never focused on the map; geojson cache 28 ([25](25-network-hierarchy-view-selection.md)) | `map-view.component.ts`, `workspace.store.ts` |
| 2026-11-13 | Zoom levels: device symbols (active and other ticked feeders, cable markers) from zoom 18, nodes (terminals/junctions) from zoom 22; map max zoom raised to 24, MapLibre's highest (`MAX_ZOOM`, `DEVICE_MIN_ZOOM`, `NODE_MIN_ZOOM`); lines and substations at every zoom | `features/map/map-view.component.ts` |
| 2026-11-13 | Devices within 2 m are spread side by side in screen space (`map-stacking.ts`: `slot` property → `match` offsets), e.g. a transformer and its load; default basemap OpenStreetMap raster; more map settings (brightness, symbol size, nodes, scale bar, rotation) | `features/map/map-stacking.ts`, `map-settings.ts`, `map-styles.ts`, `map-view.component.ts` |
| 2026-11-13 | Devices at one spot drawn as a vertical drop from the line (switchgear on the line, then the transformer, the load at the bottom) joined by a connector (`leader` features, `leader-<n>` images, layers `gridwright-*-leaders`); labels to the right | `features/map/map-stacking.ts`, `map-view.component.ts` |
| 2026-11-13 | Device drops: every device of a stack is drawn from the top device's point (true position kept as `true_lon` / `true_lat`); before, members a few decimetres apart were drawn beside the connector at zoom 22+ | `features/map/map-stacking.ts` |
| 2026-11-13 | Basemap can be hidden: brightness slider goes down to 0 % ("hidden"), and a "None (network only)" basemap draws only the network on a plain background (no tiles loaded) | `features/map/map-styles.ts`, `map-view.component.ts`, `map-settings.ts` |
| 2026-12-13 | Map icons and labels for pv, bess, generator devices; device features carry kw | core/symbols.ts, services/geojson.py |
| 2026-12-27 | Third button "3D" beside Map and Schematic ([29](29-3d-view.md)); the devices of ticked feeders are loaded four at a time, and each feeder only once | `map-view.component.ts`, `core/workspace.store.ts` |
| 2026-12-26 | High-voltage lines under the feeders (`GET /grid/overview`, source `gridplan-hv`, coloured by voltage) with a map setting | `services/geojson.py`, `api/v1/grid.py`, `core/workspace.store.ts`, `map-view.component.ts`, `map-styles.ts`, `map-settings.ts` |
