# ngx-sldeditor

In-browser **Angular** editor and viewer for electrical **single-line diagrams** (SLD / one-line
diagrams). Pure front end: no backend, no cloud.

`ngx-sldeditor` is an Angular port of the React library
[sldeditor](https://github.com/NovaShang/sldeditor) (v0.33.1): **the same data model, the same
editing rules, the same store and tools, the same symbol library, the same exports and the same
look**: the original's floating layout (top-left bar, bottom tool bar with the tool hint, bottom-right
view controls, Outline tab, floating properties panel, library popover), its Tailwind classes and
its light / dark tokens. The CSS is compiled at build time and scoped under `.ole-root`, so it never
resets or restyles the host page.

## What's in the box

- **117 built-in symbols** (IEC, with ANSI variants where they exist): breaker, disconnector,
  transformers (2W/3W/auto/grounding), busbar, CT/PT, generator, motors, PV, inverter, EV charger,
  battery, meters, relays, contactors, push-buttons, PLC, UPS…
- **Terminal-level wiring**: wires connect pins, not bounding boxes. Auto-snap and orthogonal
  routing.
- **Busbars and junctions as first-class nodes**: stretchable busbars with any number of taps.
- **Explicit topology**: connectivity nodes are computed from wires (union-find) and exposed via
  `compile()` for your own analyses.
- **Two drawing types**: single-line diagrams and IEC circuit diagrams (multi-line main circuit,
  control circuit, pin designations, wire numbers by potential).
- Undo/redo, multi-select, copy/paste, rotate/mirror, symbol scale, alignment, snap, grid,
  zoom/pan, touch (pinch, long-press).
- Free annotations: text, rectangle, ellipse, line/arrow, table.
- **Drawing sheets**: paper frames (A4–A0…) with a shared title block.
- **Health checks**: unconnected terminals, voltage mismatches, overloads… with markers on the
  canvas and a checks panel.
- **Read-only runtime viewer** (`<sld-viewer>`) with live data binding (alarm colours, values,
  badges, visibility, label text) from any `TagSource` you implement.
- **Local-first persistence**: JSON open/save (File System Access API when available), SVG / PNG /
  DXF export, document cached in `localStorage`.
- **English UI** by default; the original's other 10 translations can be switched back on in the config.
- **Fully configurable**: every panel, toolbar, tool and behaviour can be switched off; every
  colour and radius is a CSS custom property; `--ole-*-inset` keeps the floating bars clear of the
  host's own floating controls.

## Where it lives

This copy is part of Gridwright: `frontend/projects/ngx-sldeditor`. The app imports it
from source (`"paths": { "ngx-sldeditor": ["./projects/ngx-sldeditor/src/public-api.ts"] }` in
`frontend/tsconfig.json`, stylesheet `projects/ngx-sldeditor/styles/sldeditor.css` in
`angular.json`). Checks, from `frontend/`:

| Command | What |
|---|---|
| `npm run sld:test:core` | Core suite (vitest, node): the original's tests + port and host-extension tests |
| `npm run sld:test:ui` | Angular component specs of the library |
| `npm run sld:check` | AOT strict-template type check of the library |
| `npm run sld:symbols` / `npm run sld:styles` | Regenerate the symbol index / the stylesheet |
| `npm run symbols:export` / `npm run symbols:check` | Write / verify `docs/nahb-schema/sld-symbols.json` |
| `npm run sld:build` | Angular Package Format build to `dist/ngx-sldeditor` (to publish it) |

## Install

```bash
npm install ngx-sldeditor
```

Peer dependencies: `@angular/core` and `@angular/common` 21 or 22. The library is zoneless-ready
(it works with or without zone.js).

Add the stylesheet once, in `angular.json`:

```jsonc
"styles": [
  "node_modules/ngx-sldeditor/styles/sldeditor.css",
  "src/styles.css"
]
```

or from a global stylesheet: `@import 'ngx-sldeditor/styles/sldeditor.css';`

Every selector in it is scoped under `.ole-root`, so it does not leak into your app.

## Usage

```ts
import { Component } from '@angular/core';
import { SldEditorComponent, type DiagramFile } from 'ngx-sldeditor';

@Component({
  selector: 'app-root',
  imports: [SldEditorComponent],
  template: `<sld-editor [diagram]="seed" (diagramChange)="save($event)" />`,
  styles: [':host { display: block; height: 100vh; }'],
})
export class App {
  seed: DiagramFile = { version: '1', elements: [] };
  save(d: DiagramFile) { /* … */ }
}
```

`<sld-editor>` fills its parent; give the parent a height.

### Read-only viewer with live data

```ts
import { SldViewerComponent, createStaticTagSource } from 'ngx-sldeditor';

tags = createStaticTagSource({ 'QF1/health': 'critical', 'QF1/I': 128.4 });
```

```html
<sld-viewer [diagram]="diagram" [tags]="tags" (elementClick)="open($event.id)" />
```

## Configuration

App-wide, with `provideSldEditor()`:

```ts
bootstrapApplication(App, {
  providers: [
    provideSldEditor({
      title: 'Substation designer',
      features: { onboarding: false, exportMenu: false },
      tools: ['select', 'pan', 'wire', 'busbar', 'place'],
      persistence: { key: 'my-app-sld' },
      themeTarget: 'root',
      tokens: { '--primary': '#0ea5e9' },
    }),
  ],
});
```

or per instance with `<sld-editor [config]="{ … }">`. Every option is listed in
`docs/configuration.md` of the source repository.

### Inputs and outputs of `<sld-editor>`

| Input | Type | Notes |
|---|---|---|
| `diagram` | `DiagramFile` | Initial document; seeded only if the store is empty (unless `readOnly`). |
| `readOnly` | `boolean` | View-only: pan/zoom, no editing chrome, nothing persisted. |
| `locale` | `Locale` | Force the UI language. |
| `theme` | `'light' \| 'dark'` | Force the colour mode. |
| `config` | `SldEditorConfigInput` | Per-instance configuration. |
| `onCreateComponent` | `() => void` | Shows a "Create component" button in the palette. |
| `onExportSheet` | `(sheetId) => void` | Shows "Export this sheet" in the sheet inspector. |

| Output | Payload |
|---|---|
| `diagramChange` | `DiagramFile` after every edit / undo / load |
| `selectionChange` | `ElementId[]` |
| `healthEvent` | `HealthEvent` (open / dismiss / restore / fix) |
| `ready` | `SldEditorApi` — `getDiagram`, `setDiagram`, `undo`, `redo`, `fit`, `exportSvg`, `downloadPng`, … |

## Programmatic access

The editor state is the same zustand store as the React original, created with
`zustand/vanilla`:

```ts
import { useEditorStore, fitToContentSoon, fromStore } from 'ngx-sldeditor';

useEditorStore.getState().setDiagram(next);
fitToContentSoon();
useEditorStore.subscribe((s, prev) => { if (s.diagram !== prev.diagram) save(s.diagram); });

// inside an Angular injection context: a signal over the store
const elementCount = fromStore(useEditorStore, (s) => s.diagram.elements.length);
```

Also exported: `compile`, `LIBRARY`, `checkHealth`, `buildExportSvg`, `downloadPng`,
`buildExportDxf`, id allocators (`newElementId`, `wireIdFromEnds`…), binding helpers
(`resolveBindings`, `upsertBinding`…), sheet geometry, ink colours, conductor presets and every
data-model type.

## License

MIT. This package is a port of [sldeditor](https://github.com/NovaShang/sldeditor) © NovaShang
(MIT). Symbol artwork derives from QElectroTech; see `THIRD_PARTY_NOTICES.md`.
