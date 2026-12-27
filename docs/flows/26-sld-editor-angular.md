# SLD editor library (`frontend/projects/ngx-sldeditor`, npm `ngx-sldeditor`)

> Part of the [flow docs](README.md). Last verified against the code: 2026-11-12.

## 1. What it does

`frontend/projects/ngx-sldeditor` is the SLD editor library inside the app's Angular workspace (moved there from
the standalone `sld-editor/` trial workspace on 2026-11-12; that folder and its demo app are gone). The app
consumes it from source through the tsconfig path `ngx-sldeditor` → `projects/ngx-sldeditor/src/public-api.ts`;
it is also an ng-packagr library project (`npm run sld:build`) that can be packed as the npm package
**`ngx-sldeditor`**. It provides the editor (`<sld-editor>`) and the read-only viewer (`<sld-viewer>`) for
single-line diagrams: a port of the React library [NovaShang/sldeditor](https://github.com/NovaShang/sldeditor)
v0.33.1 with the same data model (`DiagramFile`), store, tools, rules, symbol library (118 symbols) and exports
(SVG/PNG/DXF/JSON); only the design is new. English only by default.

How the app uses it: [24](24-sld-diagram.md) (Schematic view, equipment properties, sketch review).

Additions for the platform (documented in the library's `docs/` and CHANGELOG):

- `ref?` on elements, buses, junctions and wires; `equipment?` on elements; `meta.gridplan?`; copies drop `ref`;
- inspector slot `<ng-template sldInspectorSection let-element>`; `features.symbolParams`,
  `features.diagramTypeSwitch`, `paletteNote`;
- `[underlay]` image on the editor and the viewer; viewer `[highlightIds]` and `(wireClick)`;
- a two-pin symbol dropped onto a wire is inserted into it (`core/canvas/drop-on-wire.ts`);
- minimum zoom 2 %; no auto-layout pass when everything is placed; spatial-hash wire-crossing gaps (3 000-element
  document: compile 21 ms, drag commit 27 ms);
- `scripts/export-symbols.mjs` writes the shared catalogue `docs/nahb-schema/sld-symbols.json`;
- `SldEditorApi.picture(px?)`: what the canvas shows now, drawn as an export is, with what is selected in a blue box
  (`core/canvas/view-picture.ts`), for the voice agent's look at the diagram ([28](28-voice-control.md) step 26a).

Library docs: `frontend/projects/ngx-sldeditor/README.md`, `docs/` (getting-started, configuration, api,
data-model, architecture, porting-guide).

## 2. Entry points

| Trigger | Where | Calls |
|---|---|---|
| `<sld-editor [diagram] [config]>` | `ui/editor/sld-editor.component.ts` | merges config → `configureEditorPersistence` → `rehydrateEditorStore` → seeds `useEditorStore` → `installKeyboardShortcuts`, focus guards → `(ready)` |
| `<sld-viewer [diagram] [tags]>` | `ui/viewer/sld-viewer.component.ts` | private `createEditorStore()` via `SLD_EDITOR_STORE`, `resolveBindings` → `SLD_RUNTIME` |
| Pointer on canvas | `ui/canvas/canvas.component.ts` | `createViewport`, `attachTools` (core tools), `installHoverHighlight`, context menu |
| Programmatic | `useEditorStore.getState().*`, `SldEditorApi` | store actions (`dispatch`, `addElement`, `connectWire`, `undo` …) |

## 3. Sequence

```mermaid
sequenceDiagram
  participant Host as Host app
  participant Ed as sld-editor
  participant St as useEditorStore (zustand/vanilla)
  participant Cv as sld-canvas + core tools
  participant L as SVG layers (signals)
  Host->>Ed: [diagram], [config]
  Ed->>St: rehydrate (localStorage key) / setDiagram
  St->>St: compile(diagram) → internal
  St-->>L: select() signals → render ole-* DOM
  Cv->>St: pointer events → tool → action (dispatch)
  St-->>L: new diagram/internal → re-render
  St-->>Host: (diagramChange)
```

## 4. Steps

1. **Config**: `ui/config.ts` `mergeConfig(DEFAULT_CONFIG, provideSldEditor input, [config])` →
   `SldEditorContext.config` (features, tools, persistence, theme target, locales, tokens).
2. **Store**: `core/store/store.ts` — the original store on `createStore` with `persist`
   (`skipHydration`, key from config). `dispatch` snapshots `past`, recompiles, clears `future`.
3. **Canvas**: `canvas.component.ts` installs the viewport (transform written straight to the DOM),
   the active tool's native listeners and hover highlight; layers under `ui/canvas/layers/` render
   the exact DOM of the original (`data-element-id`, `data-terminal-id`, `data-node-id`, …) that the
   tools hit-test.
4. **Chrome**: header, tool rail, left panel (library/outline), inspector (properties/sheet/health),
   view controls, status bar — each hidden by its `features` flag.
5. **Viewer**: throttled (100 ms) `TagSource` subscription → `resolveBindings` → layers add
   `data-alarm`/`data-quality`; `sld-runtime-overlay-layer` draws values and badges.

## 5. Data contract

`DiagramFile` (`version`, `meta`, `elements`, `buses`, `junctions`, `wires`, `layout`,
`annotations`, `sheets`, `customKinds`, `tags`, `bindings`) — `frontend/projects/ngx-sldeditor/docs/data-model.md`.
Not the platform's `sld.schema.json` ([24](24-sld-diagram.md)); no converter between them exists yet.

## 6. Settings

`SldEditorConfig`: `features.*` (21 switches), `tools`, `title`, `persistence.{enabled,key}`,
`themeTarget`, `theme`, `locale`, `locales`, `libraryCategories`, `hiddenKinds`, `tokens`.

Language: English only by default (`locale: 'en'`, `locales: ['en']`, `localeSwitcher: false`;
`core/i18n/index.ts` starts in `en` regardless of browser or stored choice). The other
translation tables are kept and can be re-enabled through `locales` + `features.localeSwitcher`.

## 7. Tests

| Suite | Command (in `frontend/`) | Result 2026-11-12 |
|---|---|---|
| Original's core tests + platform additions | `npm run sld:test:core` | 53 files, 750 passed |
| Angular specs (`src/spec`) | `npm run sld:test:ui` | 4 files, 18 passed |
| AOT strict type check | `npm run sld:check` | clean |
| Symbol catalogue up to date | `npm run symbols:check` | 118 symbols |
| Library build | `npm run sld:build` | built |

The demo app and its Playwright suite were dropped with the move; the app's browser tests
(`backend/tests/e2e/test_ui.py`) cover the editor inside the app.

## 8. Known limits

- One `<sld-editor>` per page (singleton store, as in the original); any number of viewers.
- On Node 26 the Angular CLI does not exit after build/test; `frontend/scripts/ng-run.mjs` wraps it (all npm
  scripts use it).
- Used by the app for the Schematic view since 2026-11-12 ([24](24-sld-diagram.md)); the platform document is
  the library's own `DiagramFile` plus `ref`/`equipment`/`meta.gridplan`.

## 9. Change history

| Date | Change |
|---|---|
| 2026-12-27 | `SldEditorApi.picture(px?)` (`core/canvas/view-picture.ts`, `drawRegion` in `export-image.ts`) for the voice agent |
| 2026-11-12 | Moved into `frontend/projects/ngx-sldeditor` (consumed from source), `sld-editor/` and the demo removed; platform additions listed in §1 (refs, inspector slot, underlay, drop-on-wire, 2 % zoom, performance, symbol export) |
| 2026-11-12 | English-only UI by default; language picker hidden; demo samples translated to English; `panelboard.desc` English text added. |
| 2026-11-10 | Created: Angular port of sldeditor 0.33.1 as `ngx-sldeditor` 0.1.0 (library, demo, docs, tests). |
| 2026-11-13 | UI restored to the original sldeditor layout at the user's request (floating top bar, bottom toolbar, view toolbar, Outline, library popover, floating right panel; original Tailwind classes compiled by the Tailwind v4 CLI and scoped under `.ole-root`; `--ole-*-inset` host insets; `[sldTopBar]` slot); docked chrome and `--sld-*` tokens removed; side-by-side screenshots match the original | `src/lib/ui/**`, `styles/`, `scripts/build-styles.mjs`, `docs/` |
| 2026-11-13 | Host docking: `features.floatingPanels` (false keeps the properties panel and library popover off the canvas), `docked` input on `SldRightPanel` / `SldLibraryPopover`, `SldEditorComponent.injector`; exports `SldRightPanel`, `SldLibraryPopover`, `SldToolbarButton`, `popoverItemClass`, `SldUpwardPopover` | `src/lib/ui/**`, `public-api.ts` |
| 2026-11-14 | Labels write the state a symbol's picture does not show: `N/O` under an open switching device, `BLOWN` under a blown fuse (`stateMark` in `element-labels.ts`; canvas, SVG/PNG/DXF export, every label mode that shows labels). Four export identity snapshots updated | `projects/ngx-sldeditor/src/lib/core/lib/element-labels.ts`, `tests/core/lib/__snapshots__/` |
| 2026-11-14 | PNG export carries the diagram: `exportPng` (Blob, canvas scale capped at 16,000 px) and `downloadPng({diagram})` embed the `DiagramFile` in an `iTXt` chunk `gridplan.sld` (zlib, `png-embed.ts`: `embedDiagramInPng`, `readDiagramFromPng`); the Export menu and `SldEditorApi.downloadPng` / new `exportPng` use it | `projects/ngx-sldeditor/src/lib/core/lib/{png-embed,export-image}.ts`, `ui/chrome/export-menu.ts`, `ui/editor/sld-editor.component.ts`, `public-api.ts`, `tests/core/lib/png-embed.test.ts` |
| 2026-11-15 | Schematic toolbar: the library's Export menu and the app's `.nahb` menu merged into one Export menu (SVG, PNG 2×, DXF of the drawing via `SldEditorApi.download*`, file named `<feeder>-sld.<ext>`; Network file (.nahb); Import a .nahb file). `<sld-export-menu>` is no longer used by the app; test ids `sld-export`, `export-svg|png|dxf|nahb`, `import-nahb` | `frontend/src/app/features/sld/sld-view.component.ts` |
| 2026-12-13 | Palette kinds pv / battery / genset are network devices (pv, bess, generator); categories renewable and storage |
