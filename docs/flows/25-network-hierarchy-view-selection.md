# 25 — Network hierarchy: what the map and the SLD draw

How the Network Hierarchy panel decides which feeders the map and the single-line diagram (SLD) view show, how several
feeders are drawn at once in each view, and how the chat collapses to give the views the full screen.

## 1. What it does

The panel shows loading while the hierarchy request is pending. A failed first load offers
Retry. A failed refresh preserves the last successful tree, selection and geometry cache,
and displays the last update time. Only a successful response without feeders shows the empty
state. Refresh uses the current map and SLD selections, dropping unavailable entries.

Hierarchy and overview requests time out after 30 seconds. Each refresh ignores responses from
older requests. Feeder lines and grid lines load independently after the tree succeeds. A map
overview retry requests only the failed layers and leaves the hierarchy in place.

The **Network Hierarchy** panel (the hierarchy button in the map's tool column) is the one place that configures
what is drawn. It lists every feeder twice-grouped:

1. **By where it can be drawn** — *Map + SLD* (georeferenced networks), *Map only* (feeders with no network yet,
   started on the map) and *SLD only* (no map coordinates: hand-drawn imports, CIM imports). Empty groups are hidden.
2. **By the hierarchy** inside each group — region > sub-region > substation > feeder.

The map and the SLD view each keep their **own selection**. "Show on Map | SLD" at the top of the panel says which
view is being configured (and switches the main view). Ticking a level ticks every feeder under it that the view can
draw; its checkbox is a **blue tick** when all feeders below are ticked and a **blue dash** when only some are. A
feeder the current view cannot draw cannot be ticked — its group is greyed with a note — so an SLD-only feeder is
never put on the map; clicking its name opens it on the SLD instead.

- **Map**: only ticked feeders' lines are drawn (the overview layer is filtered by the map selection). The devices of
  up to 20 ticked feeders are loaded as well; with more, they show as lines and a note says so. The *active* feeder
  (the one being edited) is drawn in full on top; clicking a device of another ticked feeder makes that feeder
  active. Ticking a branch zooms the map to it.
- **SLD**: the active feeder's diagram opens in the SLD editor; every other ticked feeder is shown beside it in a
  read-only viewer pane titled with its feeder code. Clicking a pane makes that feeder active (it moves into the
  editor). Edits save per feeder.
- **Docked on the left** (since 2026-11-13): the Network Hierarchy is a panel on the left of the app, like the chat on
  the right; its « button collapses it and a "Hierarchy" tab on the left edge brings it back (state kept in
  `localStorage['gridplan.hierarchyCollapsed']`). It is no longer a popover of the map's tool column.
- **Chat collapse**: the chat header's "Hide the assistant" button collapses the chat to the right; the map/SLD takes
  the full width and an "Assistant" tab on the right edge brings the chat back. Both edge tabs sit at mid-height.

Why: planners asked for one place, the hierarchy, to decide what each view renders, with several feeders at once and
no way to open an SLD-only network on the map (2026-10-29).

## 2. Entry points

| Trigger | Code | Calls |
|---|---|---|
| Hierarchy button in the map's tool column | [map-view.component.ts](../../frontend/src/app/features/map/map-view.component.ts) `togglePanel('layers')` | renders `LayersPanelComponent` |
| Tick / untick a feeder or a level | [layers-panel.component.ts:225](../../frontend/src/app/features/map/layers-panel.component.ts#L225) `tick()` | `store.setSelected(view, codes, on)`, `store.fitFeeders()` |
| Click a feeder name | layers panel `.open` button | `store.focusFeeder(code)` (picks the view that can draw it) |
| "Show on Map / SLD" switch, or the Map/Schematic toggle | `store.setView(view)` | keeps or drops the active feeder |
| Agent `focus_feeder` action | [workspace.store.ts](../../frontend/src/app/core/workspace.store.ts) `applyActions()` | `focusFeeder(feeder, view)` (view enforced) |
| Hierarchy tree with flags | `GET /api/v1/hierarchy/tree` → [hierarchy_service.py:179](../../backend/src/gridwright/services/hierarchy_service.py#L179) `tree()` | `store.network_extent()`, `feeder_views()` |
| Chat collapse / expand | thread header button, `.chat-tab` in [app.ts](../../frontend/src/app/app.ts) | `store.toggleChat()` |

## 3. Flow at a glance

```mermaid
sequenceDiagram
    participant LP as LayersPanel
    participant WS as WorkspaceStore
    participant API as /api/v1
    participant HS as HierarchyService
    participant ST as Store
    participant MV as MapView (MapLibre)
    participant SV as SldView (ngx-sldeditor)

    WS->>API: GET /hierarchy/tree
    API->>HS: tree()
    HS->>ST: hierarchy(), network_extent()
    ST-->>HS: {feeder: (nodes, located)}
    HS-->>WS: tree with has_map / has_sld per feeder
    WS->>WS: restoreSelection() (localStorage or first-visit default)
    LP->>WS: setSelected(view, codes, on)
    alt view = map
        WS->>WS: mapSelection updated, saveSelection()
        WS->>API: GET /feeders/{code}/geojson (≤ 20 ticked feeders, cached)
        WS-->>MV: mapDetails, mapSelection (overview filter)
    else view = SLD
        WS->>WS: sldSelection updated, saveSelection()
        SV->>API: GET /feeders/{code}/sld (only feeders not cached)
        SV->>SV: renderAll(frames) as each arrives, fit when all are in
    end
    SV->>WS: click in another frame → activeFeeder = that feeder
```

## 4. Step-by-step walkthrough

### 4.1 Backend: where can a feeder be drawn

1. [`Store.network_extent()`](../../backend/src/gridwright/store/base.py#L49) returns `{feeder code: (nodes, nodes with
   coordinates)}` for feeders that have nodes. PostgreSQL does it in **one grouped statement**
   ([postgres.py:91](../../backend/src/gridwright/store/postgres.py#L91): `count(*)`, `count(lon)` grouped by
   `feeder_code`) because per-feeder round trips are slow on a remote server; the workspace store counts in memory
   ([memory.py:149](../../backend/src/gridwright/store/memory.py#L149)).
2. [`feeder_views(feeder, nodes, located)`](../../backend/src/gridwright/services/hierarchy_service.py#L203) applies
   the rule:
   - `has_map = mode != schematic and (located > 0 or nodes == 0)` — the overview layer skips schematic-mode
     feeders, and an empty geo-mode feeder is started on the map.
   - `has_sld = mode == schematic or nodes > 0` — any network can be drawn as an SLD (a stored diagram, else the
     automatic layout, [24](24-sld-diagram.md)).
3. [`tree()`](../../backend/src/gridwright/services/hierarchy_service.py#L187) adds `has_map` and `has_sld` to each
   feeder node next to `mode` and `status`.

### 4.2 Store: two selections

All in [workspace.store.ts](../../frontend/src/app/core/workspace.store.ts):

1. Signals `mapSelection` and `sldSelection` (line 33) hold ticked feeder codes; `selection` is the current view's.
2. `refreshTree()` → `restoreSelection()` (line 248) reads `localStorage['gridplan.selection.v1']`
   (`{map: [...], sld: [...]}`), dropping codes that no longer exist or that the view cannot draw. On a first visit
   the map gets every feeder it can draw (the previous behaviour) and the SLD selection is empty.
3. [`canShow(code, view)`](../../frontend/src/app/core/workspace.store.ts#L260) reads `has_map` / `has_sld` (falling
   back to `mode` for servers without the flags; unknown codes — a feeder just created — are allowed).
4. [`setSelected(view, codes, on)`](../../frontend/src/app/core/workspace.store.ts#L267) ticks/unticks only the codes
   the view can draw, saves, clears the active feeder if it was unticked in the current view, and for the map calls
   `syncMapDetails()`. It returns the codes it changed (the panel zooms the map to newly ticked ones with
   `fitFeeders()`, line 179, from the overview lines).
5. [`focusFeeder(code, view?)`](../../frontend/src/app/core/workspace.store.ts#L210) first resolves the view with
   `viewFor()` (line 202): the wanted view if it can draw the feeder, else the other one with a toast ("… has no map
   coordinates; showing its SLD"). It then adds the code to that view's selection (`addToSelection`). In the SLD view
   it sets the active feeder and, when fitting, emits `sldFocus` so the canvas zooms to that frame.
6. [`setView(view)`](../../frontend/src/app/core/workspace.store.ts#L248) drops the active feeder when the new view
   cannot draw it (`clearActive()`); otherwise the active feeder is focused in the new view.
7. [`syncMapDetails()`](../../frontend/src/app/core/workspace.store.ts#L330) loads `GET /feeders/{code}/geojson` for
   every ticked map feeder except the active one when there are at most `MAP_DETAIL_LIMIT` (20, line 396), through
   the same LRU cache as `focusFeeder` (size limit + 8), tags each feature with `feeder` and sets `mapDetails`. A
   request counter drops stale results.

### 4.3 Panel

[`LayersPanelComponent`](../../frontend/src/app/features/map/layers-panel.component.ts#L168):

1. `groups` (line 184) builds one pruned copy of the tree per availability with
   [`prune()`](../../frontend/src/app/features/map/layers-panel.component.ts#L295) and
   [`availability()`](../../frontend/src/app/features/map/layers-panel.component.ts#L288); empty groups are dropped.
2. `codesOf(node)` collects the feeder codes under a node that pass the filter (memoised per filter value in a
   `WeakMap`). `checkOf(codes)` (line 213) gives `none | some | all` against `store.selection()`; the checkbox is a
   `button role=checkbox` with `aria-checked` `false | mixed | true` (blue tick / blue dash).
3. `allows(group, view)`: *Map + SLD* is enabled in both views, *Map only* only on the map, *SLD only* only on the
   SLD; disabled groups grey out and their checkboxes are disabled.
4. `tick(codes, state)` (line 226): untick all when `state === 'all'`, else tick all.

### 4.4 Map

In [map-view.component.ts](../../frontend/src/app/features/map/map-view.component.ts):

1. `shownFilter` (line 160) → `setFilter` on `gridplan-overview-lines` / `-sources`:
   `['in', ['get', 'feeder'], ['literal', mapSelection]]` (was "not in hidden").
2. Source `gridplan-others` ← `store.mapDetails` (line 169), layer `gridplan-others-devices` (from zoom 13, slightly
   transparent). Clicking one focuses its feeder (`focusFeeder(feeder, 'geo', false)`) and selects the device.
3. `showSchematic()` (line 418): with no active feeder and nothing ticked for the SLD, the ticked map feeder nearest the
   map centre that also has an SLD is opened.

### 4.5 SLD view with several feeders (since 2026-11-12)

1. [`SldViewComponent`](../../frontend/src/app/features/sld/sld-view.component.ts) fetches `GET /feeders/{code}/sld`
   for every ticked SLD feeder when the selection or `sldVersion` changes (per-feeder cache, in-flight requests
   de-duplicated).
2. The **active** feeder is shown in the SLD editor (`<sld-editor>`, editable; the editor's store is a singleton,
   so there is one editor per page). Every other ticked feeder is a read-only `<sld-viewer>` pane in a column on the
   right, titled with its feeder code. If the active feeder is not ticked, the first ticked one becomes active.
3. Clicking a viewer pane (or its header) sets `store.activeFeeder`: that feeder moves into the editor, the previous
   one into a pane. Pending edits of the previous feeder are saved first.
4. Edits save per feeder (debounced `PUT /feeders/{code}/sld`, see [24](24-sld-diagram.md)).
5. Rendering: documents carry explicit placements and wire paths, so no layout or routing runs in the browser;
   wire-crossing gaps use a spatial hash (a 3 000-element document compiles in ~21 ms).

### 4.6 Chat collapse

`store.chatCollapsed` (persisted as `gridplan.chatCollapsed`) and `toggleChat()` (line 267). [app.ts](../../frontend/src/app/app.ts)
switches the grid to `minmax(0, 1fr) 0` and hides the chat panel with `visibility: hidden` (kept mounted, so a running
answer and the draft survive); the `.chat-tab` button on the right edge expands it. MapLibre and the SLD editor follow the
container size by themselves.

## 5. Data contracts

Feeder node in `GET /api/v1/hierarchy/tree`:

```json
{ "level": "feeder", "code": "CIM9093-17.28KV-015603", "name": "WILLOW", "children": [],
  "mode": "schematic", "status": "imported", "has_map": false, "has_sld": true }
```

TypeScript: `TreeNode.has_map?`, `TreeNode.has_sld?` ([models.ts](../../frontend/src/app/core/models.ts)).

Browser storage (per origin):

| Key | Value |
|---|---|
| `gridplan.selection.v1` | `{"map": ["RVSD-11KV-000001", …], "sld": ["CIM9093-17.28KV-015603", …]}` |
| `gridplan.chatCollapsed` | `"1"` or `"0"` |

`SldHit` now carries `feeder`; `SldCanvasEvents.changed(feeder)`; `SldCanvas.renderAll(frames)`,
`toDiagram(feeder?)`, `elementFor(ref, feeder?)`, `fitTo(feeder)`, `setActive(feeder)`, `toLocal(point, feeder?)`.
`render(diagram, info)` still draws one diagram without a frame (sketch review).

## 6. State, persistence and side effects

- Selections and the chat state live only in the browser (localStorage); nothing is stored on the server.
- `network_extent()` is one extra read per tree request (one grouped statement on PostgreSQL).
- The SLD view keeps fetched diagrams until `sldVersion` changes (any edit, undo or agent action).

## 7. Errors, edge cases and fallbacks

- Older servers without `has_map`/`has_sld`: the frontend falls back to `mode` (geo → both, schematic → SLD only).
- A feeder created by the agent and not yet in the tree is allowed in both views until the tree refreshes.
- Unticking the active feeder in the current view clears the active feeder (properties panel closes).
- More than 20 ticked map feeders: lines only for all but the active one, with a one-time note.
- A failed diagram fetch shows a toast; the other diagrams still draw.
- Edits that conflict (409) reload that feeder only.

## 8. Configuration

No `GRIDWRIGHT_*` settings. Constants: `MAP_DETAIL_LIMIT = 20` (store), `FRAME_GAP = 160`, `FRAME_PAD = 40` (canvas).

## 9. Tests

- Backend: `tests/unit/test_services.py::TestHierarchy::test_tree_says_where_each_feeder_can_be_drawn`,
  `::test_feeder_views_rule`.
- Frontend unit: `frontend/src/app/features/map/layers-panel.spec.ts` (grouping, pruning).
- Browser e2e: `tests/e2e/test_ui.py::test_network_hierarchy_drives_map_and_sld` (groups, disabled SLD-only group on
  the map, tri-state, SLD-only feeder opens on the SLD, two frames, active frame on click, chat collapse/expand).

Run: `pytest tests/unit/test_services.py -k "tree or feeder_views"`, `npx ng test --watch=false`, and after
`npx ng build`: `pytest tests/e2e/test_ui.py`.

## 10. How to extend or change this flow

- **Change the availability rule**: `feeder_views()` (backend) and `availability()` / `canShow()` fallbacks (frontend).
- **A new availability group**: `GROUPS` and `allows()` in the panel.
- **More/fewer map details**: `MAP_DETAIL_LIMIT`.
- **Pane layout**: the template and styles of `sld-view.component.ts` (editor pane + `.sld-viewer-pane` column).
- **New per-feeder view state**: key it by feeder code in `SldViewComponent`.

## 11. Change history

| Date | Change | Files |
|---|---|---|
| 2026-12-30 | Below 1260 px, switch between the drawing and a single Network or Chat panel. Opening a feeder returns to the drawing. Restore the desktop panel arrangement on resize. | `app.ts`, `workspace.store.ts`, `side-drawer.component.ts`, `layers-panel.component.ts` |
| 2026-12-30 | Distinguish empty, unavailable and stale hierarchy data, preserve valid selections and retry missing map layers. | `workspace.store.ts`, `layers-panel.component.ts`, `layers-panel.spec.ts` |
| 2026-10-29 | Created: Network Hierarchy panel configures the map and SLD views (availability groups, tri-state ticks, per-view selections), several feeders per view, multi-frame SLD canvas with linear-cost rendering, chat collapse | `hierarchy_service.py`, `store/*.py`, `workspace.store.ts`, `layers-panel.component.ts`, `map-view.component.ts`, `sld-canvas.ts`, `sld-view.component.ts`, `app.ts`, `thread-header.component.ts` |
| 2026-11-12 | One canvas with frames replaced by the SLD editor for the active feeder and read-only viewer panes for the other ticked feeders ([24](24-sld-diagram.md)) | `features/sld/sld-view.component.ts` |
| 2026-11-13 | Hierarchy docked as a collapsible left panel (`App` grid column, left edge tab) instead of a tool-column popover; edge tabs centred | `app.ts`, `core/workspace.store.ts`, `features/map/map-view.component.ts`, `layers-panel.component.ts` |
| 2026-11-13 | Hierarchy is a tab of the resizable left drawer (with Properties); SVG disclosure chevrons | `features/shell/side-drawer.component.ts`, `layers-panel.component.ts` |
| 2026-11-13 | Rename a feeder in place (pencil on hover, Enter saves, Esc cancels) via `PATCH /feeders/{code}` `{name}` (`NetworkService.rename`); SLD viewer panes without Fit / Edit buttons (click a pane to edit it) | `layers-panel.component.ts`, `core/api.service.ts`, `core/workspace.store.ts`, `api/v1/feeders.py`, `services/network_service.py`, `features/sld/sld-view.component.ts` |
| 2026-12-26 | Tree levels are region, sub-region, substation, feeder | `features/map/layers-panel.component.ts` |
