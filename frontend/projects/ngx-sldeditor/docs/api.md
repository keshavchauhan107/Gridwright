# API reference

Everything exported from `ngx-sldeditor`. The canonical list is
[`projects/ngx-sldeditor/src/public-api.ts`](../projects/ngx-sldeditor/src/public-api.ts); it mirrors
the React original's `src/index.ts`, with the React components replaced by Angular ones.

| React `sldeditor` | `ngx-sldeditor` |
|---|---|
| `<OneLineEditor>` | `<sld-editor>` — `SldEditorComponent` |
| `<OneLineViewer>` | `<sld-viewer>` — `SldViewerComponent` |
| `<FileMenu>`, `<ExportMenu>` | `<sld-file-menu>`, `<sld-export-menu>` |
| `useEditorStore(sel)` hook | `useEditorStore` (zustand vanilla store) + `fromStore()` / `select()` signals |
| `useLocale(sel)` | `useLocale` store, `SldI18n` service |
| props `onCreateComponent`, `onExportSheet` | inputs `[onCreateComponent]`, `[onExportSheet]` |
| prop `onHealthEvent` | output `(healthEvent)` |
| `onReady(api)` | output `(ready)` |

---

## `<sld-editor>`

The full editor, in the original's floating layout: canvas, top bar, floating toolbar + tool hint,
view toolbar, library popover, Outline, right panel, keyboard
shortcuts, context menu.

```html
<sld-editor
  [diagram]="seed"
  [config]="{ features: { onboarding: false } }"
  theme="dark"
  locale="en"
  [onCreateComponent]="openAgent"
  (diagramChange)="save($event)"
  (selectionChange)="selected = $event"
  (ready)="api = $event"
/>
```

### Inputs

| Input | Type | Default | Notes |
|---|---|---|---|
| `diagram` | `DiagramFile` | — | Seeded only when the store is empty, so a remount never clobbers work in progress. In `readOnly` it always wins. |
| `readOnly` | `boolean` | `false` | Pan/zoom only, no editing chrome, nothing written to storage. |
| `locale` | `Locale` | — | Force the UI language. |
| `theme` | `'light' \| 'dark'` | — | Force the colour mode. |
| `config` | `SldEditorConfigInput` | — | Merged over `provideSldEditor(...)`. See [configuration.md](./configuration.md). |
| `underlay` | `Underlay \| null` | — | Image drawn in world coordinates below the diagram. |
| `onCreateComponent` | `() => void` | `null` | When set, the palette shows "Create component" (e.g. open your AI symbol agent). |
| `onExportSheet` | `(sheetId: string) => void` | `null` | When set, the sheet inspector shows "Export this sheet". |

### Outputs

| Output | Payload | When |
|---|---|---|
| `diagramChange` | `DiagramFile` | Every document change: edits, undo/redo, load. |
| `selectionChange` | `ElementId[]` | Selected elements changed. |
| `healthEvent` | `HealthEvent` (`{ type: 'open' \| 'dismiss' \| 'restore' \| 'fix', issueId, code }`) | User interacted with a health check. |
| `ready` | `SldEditorApi` | Once, after the first render. |

### `SldEditorApi`

| Member | Description |
|---|---|
| `store` | The zustand store (`useEditorStore`). |
| `getDiagram()` / `setDiagram(d, { fit? })` | Read / replace the document (fits the view unless `fit: false`). |
| `getSelection()` / `setSelection(ids)` | Element selection. |
| `undo()` / `redo()` | History. |
| `fit()` | Fit the drawing into the view. |
| `exportSvg()` / `exportDxf()` | Export to a string. |
| `downloadSvg(name?)` / `downloadPng(name?, scale?)` / `downloadDxf(name?)` | Download a file. |
| `picture(px?)` | A promise of an HTML canvas with what is on screen now: no toolbars, what is selected in a box, the longer side `px` (1280). |

### Content

`<ng-template sldInspectorSection let-element>` (directive `SldInspectorSection`): a host section in the
element properties of the floating right panel, see
[configuration.md](./configuration.md#host-section-in-the-inspector).

Elements with the `sldTopBar` attribute are re-projected into the top-left bar, after the brand and
File / Export (see [configuration.md](./configuration.md#host-content-in-the-top-bar)).

One `<sld-editor>` per page: like the React original, the editor works on the `useEditorStore`
singleton (that is what tools, shortcuts and persistence use). Use `<sld-viewer>` for any number of
additional read-only diagrams.

---

## `<sld-viewer>`

Read-only runtime viewer: the editor's canvas layers over a **private** store, plus live data.

```html
<sld-viewer
  [diagram]="diagram"
  [tags]="tagSource"
  [selectedIds]="selected"
  [hoveredId]="hovered"
  theme="dark"
  (elementClick)="open($event.id)"
  (elementHover)="hovered = $event"
  (backgroundClick)="selected = []"
  (ready)="viewer = $event"
/>
```

| Input | Type | Notes |
|---|---|---|
| `diagram` | `DiagramFile` | Required. Re-renders and refits when the reference changes. |
| `tags` | `TagSource` | Live data; bindings resolve against it, re-resolved at most every 100 ms. |
| `selectedIds` | `string[]` | Controlled selection. Omit to let `api.select()` drive it. |
| `hoveredId` | `string \| null` | Controlled hover. `undefined` = follow the pointer. |
| `theme` | `'light' \| 'dark'` | Sets `dark` on the viewer's own root only. |
| `fit` | `boolean` | Fit on mount, diagram change and resize. Default `true`. |
| `underlay` | `Underlay \| null` | Image drawn in world coordinates below the diagram. |
| `highlightIds` | `string[]` | Ids (elements, buses, junctions, wires) marked with `.ole-highlight` (`--ole-highlight`), independent of the selection. |

| Output | Payload |
|---|---|
| `elementClick` | `{ id, event }` — device, bus, junction or label clicked |
| `elementHover` | `string \| null` |
| `wireClick` | `{ id, event }` — a wire clicked (no device, bus or junction under the pointer) |
| `backgroundClick` | — |
| `ready` | `SldViewerApi` — `fit()`, `focus(id)`, `select(ids)` |

### Binding rendering

| Prop | Rendering |
|---|---|
| `alarm` | `warn` / `alarm` / `fault` colour the symbol and its wires (`--ole-alarm-*`); `fault` blinks (not under reduced motion). |
| `value` | Readout at the symbol's bottom-right, with the declared tag's `unit`. |
| `badge` | Pill at the top-right, alarm-coloured when alarmed. |
| `visible` | `false` hides the symbol and its label (wires stay). |
| `label.text` | Replaces the label block. |
| quality `bad` / `stale` | Greyed + `?`; `bad` samples are not applied. |

### Data binding helpers

```ts
interface TagSource {
  get(path: string): TagValue | undefined;
  subscribe(paths: string[], onChange: (changes: Record<string, TagValue>) => void): () => void;
}
```

- `createStaticTagSource(initial?)` — in-memory implementation with `set(path, v)` / `setMany(values)`.
- `toTagValue(v)` — normalise a primitive or `TagValue`.
- `resolveBindings(diagram, tags)` — pure; `Record<targetId, ResolvedElementProps>`.
- `bindingsOf(diagram, target)`, `upsertBinding(diagram, binding)`, `removeBindings(diagram, target, prop?)`.

---

## Configuration

`provideSldEditor(config)`, `SLD_EDITOR_CONFIG`, `DEFAULT_CONFIG`, `DEFAULT_FEATURES`, `ALL_TOOLS`,
`mergeConfig()`, types `SldEditorConfig`, `SldEditorConfigInput`, `SldEditorFeatures`, and
`SldEditorContext` (the per-editor service chrome components read). See
[configuration.md](./configuration.md).

## Store and signals

```ts
import { useEditorStore, fromStore, select, injectEditorStore } from 'ngx-sldeditor';

useEditorStore.getState().addElement('breaker', [100, 200]);
useEditorStore.getState().setDiagram(next);
const off = useEditorStore.subscribe((s, prev) => { /* … */ });

// In an injection context:
const count = fromStore(useEditorStore, (s) => s.diagram.elements.length); // Signal<number>
const selection = select((s) => s.selection);   // reads the canvas's store (editor or viewer)
```

- `useEditorStore` — the editor's store: `diagram`, compiled `internal`, selection channels,
  active tool, clipboard, `past`/`future`, and every action (`dispatch`, `undo`, `redo`,
  `addElement`, `addBus`, `addJunction`, `connectWire`, `moveElements`, `rotateSelection`,
  `mirrorSelection`, `deleteSelection`, `copySelection`, `pasteClipboard`, `autoArrangeAll`,
  `addSheet`, `updateSheet`, …). Same API as the React original.
- `createEditorStore()` — a private, non-persisted store (what the viewer uses).
- `configureEditorPersistence({ enabled, key })`, `rehydrateEditorStore()` — persistence control
  (normally done for you by `<sld-editor>` from the config).
- `SLD_EDITOR_STORE`, `SLD_RUNTIME` — DI tokens the canvas layers read; provide your own to render
  layers over another store.
- `fromStore(store, selector, equal?)`, `select(selector, equal?)`, `injectEditorStore()`,
  `injectRuntime()`, `shallowEqual`.

## Compiler and library

- `compile(diagram)` → `InternalModel` (elements, buses, junctions, terminals, nodes, wire routes,
  diagnostics).
- `LIBRARY`, `getLibraryEntry(id)`, `mergeCustomKinds`, `isCustomKind`, `CUSTOM_KIND_PREFIX`.
- `emptyInternalModel`, `resolvePlacement`, `transformPoint`, `transformOrientation`, `orientationVec`.
- Custom symbols: `validateCustomKind`, `sanitizeSymbolSvg`, `ALLOWED_ELEMENTS`, `ALLOWED_ATTRS`.

## IDs

`newElementId(diagram)`, `newBusId`, `newJunctionId`, `newAnnotationId`, `wireIdFromEnds(a, b)`
(deterministic content hash), `newCircuitTag`, `circuitTagCode`, `newPlacedElement`.

## Exports and files

- `buildExportSvg(model, opts?)`, `downloadSvg(model, name?, opts?)`, `downloadPng(model, name?, opts?)`
- `buildExportDxf(model, opts?)`, `downloadDxf(model, name?, opts?)`, type `DxfExportOptions`
- `sheetExportRegion`, `sheetMinStroke`, `sheetExportOptions` — export one drawing sheet
- `openDiagram()`, `saveDiagram(diagram, session, { saveAs? })`, type `FileSession` — JSON file I/O
  (File System Access API when available)

`model` is the compiled model: `useEditorStore.getState().internal` or `compile(diagram)`.

## Health checks

`checkHealth(diagram, model)` → `HealthReport` (`issues`, load summary). Also `parseRatio`,
`sameVoltageLevel`, types `HealthCode`, `HealthIssue`, `HealthReport`, `HealthSeverity`,
`LoadSummary`.

## Viewport

`fitToContent()`, `fitToContentSoon()` (waits for the DOM), `fitToWorldRect(rect)`,
`getViewportApi()` (`screenToSvg`, `getViewport`, `setViewport`, `subscribe`).

## i18n and theme

- `useLocale` store (`getState().setLocale('de')`), `translate(locale, key, params)`, `SldI18n`
  service (`t()`, `lib()`, `locale` signal), type `Locale`.
- `applyTheme(theme, root?)`, `getInitialTheme()`, `setThemeTarget('document' | 'root')`, type `Theme`.

## Model helpers

Sheets (`PAPER_MM`, `sheetRect`, `fitScale`, `sheetAroundBox`, `formatSheetScale`, …), diagram
types (`DIAGRAM_TYPES`, `diagramTypeOf`, `isCircuitDiagram`, `entryFitsDiagramType`), circuit
wiring (`pinLabelOf`, `numberWiresByPotential`, `isWireNumber`, `CONDUCTOR_PRESETS`,
`RAIL_PRESETS`, `applyConductor`, `applyRailPreset`, …), ink colours (`COLOR_ORDER`,
`NAMED_COLORS`, `inkClass`, `exportInk`, `dxfColor`), `annotationKind`, `isTextAnnotation`, and
every data-model type (`DiagramFile`, `Element`, `Bus`, `Junction`, `Wire`, `Placement`,
`Annotation` variants, `Sheet`, `Tag`, `Binding`, `LibraryEntry`, …). See
[data-model.md](./data-model.md).

## Standalone widgets

`<sld-file-menu>` and `<sld-export-menu>` work outside the editor (for your own toolbar). Place them
inside an element with class `ole-root` so they pick up the design tokens.
