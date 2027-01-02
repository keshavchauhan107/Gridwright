# Single-line diagram (SLD document 2.0, edited in ngx-sldeditor)

> Part of the [flow docs](README.md). Last verified against the code: 2026-11-12.
> Contract: [`docs/sld-document.md`](../sld-document.md). Decision: [ADR 0012](../adr/0012-sld-editor-document-and-equipment-properties.md)
> (supersedes the document model of [ADR 0011](../adr/0011-sld-diagram-document.md)).

## 1. What it does

Each feeder has a single-line diagram: a `DiagramFile`, the JSON document of the SLD editor
([`ngx-sldeditor`](26-sld-editor-angular.md)) with three platform extensions — `meta.gridplan` (feeder, revision,
source, optional underlay), `ref` on drawn items (the network object they stand for) and `equipment` on elements
(the library key). The network (`FeederNetwork`) stays the electrical truth; the diagram is **rendered** from it and
**edits in the editor are mapped back to network commands** on save:

- moving, rotating, re-routing, colours, annotations, sheets → stored in the diagram only;
- renaming, opening/closing, deleting a symbol, dropping a breaker onto a line, drawing a new branch, placing a load
  on a node → network commands through `NetworkService.apply` (audit, undo and validation as for any edit).

Symbols carry no properties of their own: the inspector shows the device's **equipment-library** properties —
**nameplate** values read-only, **settings** (e.g. transformer taps) editable — see
[the properties section](#47-equipment-properties).

Symbols the network has no device type for (CT, PT, arrester, earth, meters, relays) are **drawing-only**: kept
in the diagram, transparent to the network. All symbol geometry comes from one catalogue,
[`docs/nahb-schema/sld-symbols.json`](../nahb-schema/sld-symbols.json) (118 symbols, generated from the editor's
library; vendored by the backend and gridwright-vision under drift tests).

## 2. Entry points

| Trigger | Where | Calls |
|---|---|---|
| Schematic view / a ticked SLD feeder | [`sld-view.component.ts`](../../frontend/src/app/features/sld/sld-view.component.ts) | `GET /api/v1/feeders/{code}/sld` |
| An edit in the editor (debounced 700 ms) | `SldViewComponent.flush` | `PUT /api/v1/feeders/{code}/sld` `{diagram, base_revision}` |
| "Auto layout" | `sld-view` toolbar | `POST /api/v1/feeders/{code}/sld/layout` |
| Selecting a device symbol | [`sld-equipment-properties.component.ts`](../../frontend/src/app/features/sld/sld-equipment-properties.component.ts) (inspector slot) | `GET /feeders/{code}/devices/{type}/{id}` → `properties`; edits `POST /feeders/{code}/commands` `update_device {settings}` |
| Sketch review | `features/sketch/sketch-review.component.*` | `<sld-viewer>` with the proposal's `sld` and its `meta.gridplan.underlay` |
| CIM export | `GET /feeders/{code}/cim.xml` | `SldService.get` → `node_anchors()` → DiagramObjectPoints |
| `.nahb` import/export | `api/v1/files.py`, `formats/nahb` | `diagrams/<feeder>.sld.json` (1.2.0) |

## 3. Flow at a glance

```mermaid
sequenceDiagram
  participant U as Planner
  participant V as app-sld-view (sld-editor)
  participant A as API /feeders/{code}/sld
  participant S as SldService
  participant R as sld.render
  participant P as sld.sync.plan
  participant N as NetworkService
  U->>V: tick feeder / open Schematic
  V->>A: GET
  A->>S: get(code)
  S->>R: render(net, stored, library)
  R-->>S: DiagramFile (refs, equipment, params)
  S-->>V: {feeder_code, revision, diagram}
  U->>V: drag / rename / drop breaker on a line
  V->>A: PUT {diagram, base_revision}
  A->>S: save
  S->>P: plan(net, edited)
  P-->>S: commands, target, summary, notes
  S->>N: apply(commands)  (audit, undo, validation)
  S->>R: render(new net, annotate(edited))
  S-->>V: {revision, diagram, network_changed, summary, notes}
  V-->>U: toast summary; editor takes the returned document if the network changed
```

## 4. Step-by-step walkthrough

### 4.1 The document ([document.py](../../backend/src/gridwright/sld/document.py))

Pydantic models of the editor's format with `extra="allow"` (unknown base-format fields round-trip) and the
extensions (`GridplanMeta`, `ref`, `EquipmentRef`). Helpers: symbol catalogue loader (`symbols.json`, vendored),
`transform`/`terminal_point` (same maths as the editor's `transformPoint`: scale → mirror → rotate → translate),
kind ↔ device-type tables (`KIND_TYPE`, contract §2), `safe_id`/`IdAllocator`, `wire_id` (the editor's FNV-1a
`wireIdFromEnds`, cross-checked against the JS implementation), `parse_ref`, `node_anchors`, `reference_errors`.
Placements are symbol hotspots; pins land on the 10-unit grid.

### 4.2 Rendering ([render.py](../../backend/src/gridwright/sld/render.py), [layout.py](../../backend/src/gridwright/sld/layout.py), [content.py](../../backend/src/gridwright/sld/content.py))

- `render(net, stored, library)`:
  - nothing stored, or source `auto` → `auto_layout` (breadth first from the head, a branching node is a busbar,
    sections as vertical strings, loads hanging below, loops across, islands to the right; orthogonal `path` on every
    wire; parallel sections through an extra pass-through junction), keeping the stored drawing layer;
  - a placed diagram → `refresh` (names, state, equipment, rendered `params` written again); returned as is when
    `plan` finds nothing to do, else `rebuild`: what still exists keeps its placement and looks, new items go beside
    their nearest placed neighbour, items of deleted objects go, wire paths survive when both ends are unchanged,
    drawing-only elements, symbols not wired yet, annotations, sheets, tags and custom kinds are kept.
- `content.py`: which devices are drawn and the fields rendered from the library (`In`, `Icu`, transformer `S` MVA
  and `ratio`, capacitor `Q`, load `P`/`cosphi`…).
- `from_legacy` converts a 1.0 `SldDiagram` (DB row without `document`, `.nahb` 1.1 entry): `auto`/`sketch` →
  laid out again; `user`/`migrated` → every pin kept where it was (centre → hotspot).

### 4.3 Saving: diagram → network ([sync.py](../../backend/src/gridwright/sld/sync.py))

`plan(net, diagram)` → `SyncPlan(commands, target, summary, notes, refs)`:

1. union-find over wire ends; buses/junctions with `ref node:X` name their set (two named sets never merge);
   drawing-only two-pin symbols and un-ref'd two-way junctions are pass-through;
2. anchors (named nodes, ≥ 3 attachments, chain ends) and chains of series symbols between them;
3. chains are matched to sections by their devices' / wires' refs, else by end nodes, else new sections; one-pin
   symbols on a node become stub sections; a string of new symbols touching nothing is **not added** (note);
4. the target network carries over everything the drawing does not show (positions, conductors, loads, settings);
5. `diff` → commands; `describe` → the summary lines. `annotate` writes the refs of new items onto the drawing.

Invariant: `plan(net, render(net))` has no commands — tested on all 63 NET.mdb feeders.
Errors that make a drawing unmappable raise `DiagramMappingError` (422, `details.problems`).

### 4.4 Service ([sld_service.py](../../backend/src/gridwright/services/sld_service.py))

- `get`: a stored diagram over a drawing (sketch source or underlay) is replaced by the automatic layout; otherwise
  `render` and store when it changed (revision + 1).
- `save`: feeder check, `base_revision` (409 with `details.revision`), `plan`, `NetworkService.apply` when there are
  commands, `render(new net, annotate(edited))`, revision + 1, source `user`, no underlay.
- `relayout`: automatic layout, drawing layer kept.

### 4.5 Persistence

- Table `sld_diagram.document` (JSONB, the whole `DiagramFile`, migration **0007**); the 1.0 part columns are
  nullable and read only to convert a row without `document` (one statement per load/save). `coordinate_system`
  `SLD-GRID` grid 10.
- Memory store: `.nahb` workspace file. `.nahb` 1.2.0: `diagrams/<feeder>.sld.json`, `manifest.diagram_format =
  "gridplan.sld/2"`; 1.1 entries are converted on read; the import/export routes and `file_migration` carry
  diagrams.

### 4.6 The view ([features/sld](../../frontend/src/app/features/sld/))

- `app-sld-view` (lazy, `@defer` in `map-view`): the active feeder in `<sld-editor>` (persistence off, light
  theme, English, palette limited to mapped and network-relevant drawing kinds, `symbolParams` and the diagram-type
  switch off), every other ticked feeder in a read-only `<sld-viewer>` pane on the right; clicking a pane header
  makes that feeder active. The editor uses the original sldeditor's floating layout; `--ole-top-inset: 58px` and `--ole-right-inset: 56px` keep its bars clear of the map view's floating controls, and the app's toolbar (feeder, save state, Undo, Auto layout) sits in the editor's top bar (`[sldTopBar]`).
- Load: `GET` per ticked feeder; the editor document is replaced only when there are no unsaved edits.
- Save: debounced `PUT`. Network unchanged → editor keeps its document and history. Network changed → the
  returned document replaces the editor's (viewport and selection kept by `ref`), `store.networkChanged(code)`
  refreshes the map data without an SLD reload loop, the summary is shown. 409 → reload. 422 → messages panel, the
  drawing stays.
- Selection ↔ `store.selected` by `ref`; `sldFocus` fits. Undo: drawing history first, then network undo.
- Pure helpers in [`sld-document.ts`](../../frontend/src/app/features/sld/sld-document.ts) (kind tables, refs,
  palette, save outcomes).

### 4.7 Equipment properties

- Registry [`domain/properties.py`](../../backend/src/gridwright/domain/properties.py): per equipment type, ordered
  `PropertyDef`s, group `nameplate` (source: a library field or `params.*`) or `setting` (default, min/max, options).
  Published as [`equipment-properties.json`](../nahb-schema/equipment-properties.json) and `GET /equipment/properties`.
- Device detail adds `properties: [{…PropertyDef, value, editable, is_default}]`.
- `update_device.settings` merges into `Device.attributes["settings"]` (`null` resets to the default); unknown keys,
  nameplate keys, wrong types and out-of-range values are refused (422); undo restores them.
- UI: [`app-property-form`](../../frontend/src/app/features/properties/property-form.component.ts) — Nameplate list
  ("from the equipment library", locked) and Settings form with units, ranges and Reset; used in the editor's
  inspector slot and in the map's device sheet.

## 5. Data contracts

```jsonc
// GET /feeders/{code}/sld, POST .../sld/layout
{ "feeder_code": "F1", "revision": 7, "diagram": { "version": "1", "meta": { "gridplan": { … } }, "elements": [ … ] } }
// PUT /feeders/{code}/sld
{ "diagram": DiagramFile, "base_revision": 7 }
// → 200
{ "feeder_code": "F1", "revision": 8, "diagram": DiagramFile, "network_changed": true, "commands": 1,
  "summary": ["Added breaker F1:QF1 on section HTC-36468"], "notes": [], "record_id": 42, "findings": { … } }
// device detail: properties
{ "key": "tap_position", "label": "Tap position", "group": "setting", "type": "integer", "default": 0,
  "minimum": null, "maximum": null, "value": -1, "editable": true, "is_default": false }
// command
{ "op": "update_device", "type": "transformer", "id": "DT-10768", "settings": { "tap_position": -1 } }
```

Element / bus / junction / wire shapes: contract §3. TypeScript: `SldDocument`, `SldView`, `SldSaveResult`,
`PropertyDef`, `DeviceProperty` in [`core/models.ts`](../../frontend/src/app/core/models.ts).

## 6. State, persistence and side effects

- Every read may store (reconciliation) and bump the revision; every save bumps it.
- A save that changes the network writes an audit record and an undo entry, runs validation, and refreshes the
  map's geojson cache (`networkVersion`) without reloading the SLD.
- Settings live on the device (`attributes.settings`), so they travel in `.nahb` and CIM-less exports with the
  network.

## 7. Errors, edge cases and fallbacks

| Case | Behaviour |
|---|---|
| Stale `base_revision` | 409; the view reloads and says so |
| Drawing cannot be mapped (pins on one node, ring of symbols to itself, broken refs) | 422 with `details.problems`; the drawing stays in the editor |
| New symbol not wired | not added; note "not connected to the network: added once wired"; kept on the drawing |
| Second source / removing the source | note; the network keeps its source |
| Edits during a network-changing save | discarded with a message (the returned document replaces the editor's) |
| Legacy diagram (1.0) | converted on first read |
| Wire click | selects nothing in the network (no conductor id on wires) |
| Very wide feeders | minimum zoom 2 % so "fit" shows the whole feeder |

## 8. Configuration

| Constant | Value | Where |
|---|---|---|
| `GRID` | 10 diagram units (pins on the grid) | `sld/document.py` |
| `COLUMN` | 160 | `sld/layout.py` |
| `SAVE_DELAY_MS` | 700 | `sld-view.component.ts` |
| Editor config | persistence off, theme light, `themeTarget 'root'`, features off: file menu, header undo/redo, theme toggle, onboarding, sheets, `symbolParams`, `diagramTypeSwitch` | `sld-view.component.ts` |
| Minimum zoom | 2 % | `ngx-sldeditor` `viewport.ts`, `fit-to-content.ts`, `chrome-logic.ts` |

## 9. Tests

- Backend [`tests/unit/test_sld.py`](../../backend/tests/unit/test_sld.py) (48): catalogue and schema drift; render
  (refs, params, pins on grid, orthogonal paths, kinds/states, loops, islands, parallel sections, stability, drawing
  layer kept, unknown fields round-trip, user placements surviving edits); sync (invariant on synthetic, CIM
  fixtures and the 63 real feeders — marker `mdb`; one test per kind of edit; equipment changes; 422 cases; unwired
  symbols wait on the drawing); legacy conversion; sketch geometry; service (409, network edits, undo, over a
  drawing); API; `.nahb` carrying diagrams. [`test_properties.py`](../../backend/tests/unit/test_properties.py).
  `test_nahb_format.py`, `test_sketch_api.py`, `integration/test_postgres.py` (10, incl. legacy-row conversion and
  migration 0007).
- Browser [`tests/e2e/test_ui.py`](../../backend/tests/e2e/test_ui.py) (4): sketch review over the drawing,
  properties from the SLD inspector and the sheet, hierarchy panes.
- Frontend: `npm test` (app, 30 — `sld-document.spec.ts`, `property-form.spec.ts`), library suites (see
  [26](26-sld-editor-angular.md)).

Verified 2026-11-12 on a DB-less server with the 63 training feeders: load, select → nameplate (12 rows) and
settings (4) of a transformer, tap −1 saved, nameplate edit and tap 99 refused (422), drag saved without network
change, stale save 409, rename and open from the drawing (network changed, undo restores), breaker dropped on a
cable line added on that section.

## 10. How to extend or change this flow

- **Map a new symbol kind to a device type**: `KIND_TYPE` in `sld/document.py`, `sld-document.ts` tables, the
  palette list, and contract §2; add a sync test.
- **New property**: add a `PropertyDef` in `domain/properties.py`, run `gridwright schemas`; the form renders it.
- **New symbol**: add the JSON in the editor library, `npm run symbols:export` in `frontend/`, copy to
  `backend/src/gridwright/sld/symbols.json` and `gridwright-vision/src/gridwright_vision/schema/sld-symbols.json` (drift tests fail
  until you do).
- **Drop the legacy part columns** of `sld_diagram` once every row has a `document` (new migration).

## 11. Change history

| Date | Change | Files |
|---|---|---|
| 2026-12-30 | Wrap the unified toolbar within the editor and keep Export, Undo and Auto layout accessible as labelled icons on narrow diagrams. | `floating-toolbar.ts`, `sld-view.component.ts` |
| 2026-10-28 | SLD document separate from the network (`SldDiagram` 1.0), automatic layout, reconciliation, drawn geometry, service and API, migration 0006, `.nahb` 1.1.0, JointJS canvas | `backend/src/gridwright/sld/`, `services/sld_service.py`, `frontend/src/app/features/sld/` |
| 2026-10-29 | Several feeders on one canvas; linear rendering ([25](25-network-hierarchy-view-selection.md)) | `features/sld/*` |
| 2026-11-02 | SLD view always a clean SLD; drawing only in the sketch review | `services/sld_service.py`, `sketch/service.py` |
| 2026-11-12 | **SLD document 2.0** (ADR 0012): the editor's `DiagramFile` with `ref`/`equipment`/`meta.gridplan`; `render` / `sync.plan` (edits become network commands); shared symbol catalogue; equipment property registry (nameplate vs settings, `update_device.settings`); migration 0007 (`document` column, grid 10, legacy rows converted on read); `.nahb` 1.2.0 with diagrams in the file routes; JointJS replaced by `ngx-sldeditor` (editor + viewer panes, inspector slot, drop-on-wire, 2 % zoom); `model.py`, `reconcile.py`, `info.py`, `sld-canvas*`, `sld-symbols.ts`, `sld.css` removed | `backend/src/gridwright/sld/*`, `domain/properties.py`, `domain/commands.py`, `services/sld_service.py`, `api/v1/{feeders,equipment,sld,files}.py`, `db/`, `formats/nahb/`, `frontend/src/app/features/{sld,properties}/`, `frontend/projects/ngx-sldeditor/` |
| 2026-11-13 | Editor shown in the original sldeditor floating layout; app toolbar in the editor's top bar; insets instead of padding | `features/sld/sld-view.component.ts`, `frontend/projects/ngx-sldeditor/src/lib/ui/**` |
| 2026-11-15 | Auto layout (`relayout`, `rebuild(keep=False)`) drops the stored drawing's un-referenced busbars and junctions instead of keeping them where the network used to be (a drawing imported by gridwright-vision has many: only one anchor per node carries the node ref), which left stranded wire pieces and bars; drawing-only symbols are still kept, and a re-render that keeps positions (`keep=True`) is unchanged | `backend/src/gridwright/sld/render.py`, `tests/unit/test_sketch_exact.py` |
| 2026-12-13 | Symbols pv, battery, genset map to device types pv, bess, generator (no longer drawing-only) | sld/document.py, sld/layout.py, sld/content.py |
