# Architecture

```
projects/ngx-sldeditor/
├── src/lib/core/        framework-agnostic code, ported verbatim from the React original
│   ├── model/           DiagramFile types, sheets, bindings, wire numbers, diagram types
│   ├── compiler/        compile(), union-find connectivity, auto-layout, auto-route
│   ├── element-library/ 118 symbol JSON files + generated index (entries.generated.ts)
│   ├── store/           zustand/vanilla editor store (all actions, undo/redo, persistence)
│   ├── canvas/          tools (select, wire, place, busbar, …), hit-test, viewport,
│   │                    shortcuts, hover highlight, drop-on-bus, fit-to-content
│   ├── health/          drawing health checks
│   ├── lib/             SVG/PNG/DXF export, file I/O, colours, labels, conductors, custom kinds
│   ├── runtime/         tag sources, binding resolution
│   ├── i18n/            UI strings (English by default) + symbol-library strings
│   └── hooks/           small zustand stores (panels, notice, onboarding, host actions, theme)
├── src/lib/ui/          Angular
│   ├── editor/          <sld-editor>, SldEditorContext
│   ├── viewer/          <sld-viewer>
│   ├── canvas/          <sld-canvas> + one component per SVG layer (layers/)
│   ├── chrome/          top bar (brand, File/Export menus), floating toolbar (+ tool hint),
│   │                    view toolbar, contextual toolbars, onboarding — the original's floating chrome
│   ├── panels/          left panel (outline), right panel (properties, sheet), library popover,
│   │                    health popover
│   ├── shared/          icon directive, tooltip, upward popover, cn/buttonVariants, context menu,
│   │                    [sldSvgContent]
│   ├── store/           zustand → signals bridge, DI tokens
│   ├── i18n/            SldI18n service
│   └── config.ts        SldEditorConfig, provideSldEditor()
├── src/spec/            Angular component specs (ng test)
├── tests/core/          the original's test suite, run against core/ (vitest)
├── styles/              tailwind.css (Tailwind v4 input, scoped under .ole-root) + src/10-canvas.css,
│                        src/30-host.css → sldeditor.css (npm run sld:styles)
├── scripts/             symbol index, styles bundle, QElectroTech symbol builder, symbol export
└── third_party/         QElectroTech elements the symbol builder reads

The library is a project of the Gridwright workspace (`frontend/`); the app consumes it from
source and is its demo. `frontend/scripts/ng-run.mjs` wraps the Angular CLI (see Build).
```

## Data flow

```
DiagramFile ──setDiagram/dispatch──▶ useEditorStore (zustand/vanilla)
                                        │  diagram, internal = compile(diagram),
                                        │  selection, activeTool, past/future …
              ┌─────────────────────────┼──────────────────────────────┐
              ▼                         ▼                              ▼
   core tools (pointer events    select()/fromStore() signals     localStorage (persist,
   on .ole-canvas-root, read     → Angular layers & chrome        skipHydration; key from
   getState(), call actions)       re-render (OnPush, zoneless)   config.persistence)
```

1. **One source of truth.** Every change goes through store actions; `dispatch(mutator)` snapshots
   the old document for undo, applies the change and recompiles. This is the original's code,
   unchanged.
2. **Tools are DOM-level.** `attachTools(host, viewport, store)` installs the active tool's native
   pointer listeners on the canvas root and swaps them when `activeTool` changes. Tools hit-test
   through `data-*` attributes on the SVG (`data-element-id`, `data-terminal-id`, `data-node-id`,
   `data-wire-id`, …), so the Angular layers render exactly the original DOM.
3. **The viewport bypasses change detection.** Pan/zoom writes the `<g class="ole-viewport">`
   transform and `--canvas-scale` directly (`createViewport`). Only the zoom readout subscribes.
4. **Rendering is signal-driven.** Each layer reads slices with `select()`; a `computed()` builds
   a view model; `@for … track id` keeps DOM nodes stable, and `[sldSvgContent]` only rewrites
   symbol markup when the markup string changes (so a click never lands on a detached node).
5. **Viewer isolation.** `<sld-viewer>` provides `SLD_EDITOR_STORE` (a private
   `createEditorStore()`) and `SLD_RUNTIME` (resolved bindings) to its subtree; the same layer
   components render it.

## Why keep zustand

The store (≈2,100 lines), the tools and the exporters are the behaviour users depend on. Keeping
them byte-for-byte (on `zustand/vanilla`, which has no React dependency) means 700+ of the
original's tests run unchanged against the port, and future upstream fixes can be copied across
file by file. Angular only adds a thin bridge (`fromStore`/`select`) that turns store slices into
signals.

## Differences from the React original

| Area | React `sldeditor` | `ngx-sldeditor` |
|---|---|---|
| Layout | floating glass toolbars over a full-bleed canvas | the same (same DOM and classes); the demo's top bar is part of the editor (`features.header`) |
| Styling | Tailwind 4, tokens like `--background` | the same Tailwind classes, compiled at build time by the Tailwind CLI and scoped under `.ole-root` (no global preflight) |
| Symbol discovery | Vite `import.meta.glob` | generated `entries.generated.ts` (`npm run build:symbols`) |
| Persistence key | hard-coded `ole-editor` | configurable (`persistence.key`, default `ole-editor`), can be disabled |
| Dark class | always on `<html>` | `<html>` by default, or editor root only (`themeTarget: 'root'`) |
| Chrome toggles | none | every panel/tool/behaviour switchable (`features`, `tools`) |
| Host callbacks | props | callback inputs + outputs |
| Host insets | `--ole-*-inset` on top bar, toolbar, panels | also on the view toolbar and the library popover |
| Top bar content | demo only | `<sld-editor>` re-projects `[sldTopBar]` host content into it |

Behavioural differences that come from the framework are listed in the porting notes of each
component (event ordering of handle listeners, editor text initialisation); none changes what a
gesture does to the document.

## Large documents

Rendered feeders reach thousands of devices. They carry an explicit placement for every device, bus
and junction and a `path` for every wire, so:

- `compile()` skips auto-layout entirely when everything is placed (the port's one change to
  `auto-layout.ts`), and draws stored wire paths instead of routing;
- the wire layer computes crossing gaps with a spatial hash in a computed of its own, so a selection
  or hover change never recomputes geometry;
- a drag previews by writing DOM transforms and commits one `moveElements` on pointer-up.

Measured on a 3000-element / 3000-wire synthetic feeder (`tests/core/perf`, Node 26): compile
~21 ms, `setDiagram` ~19 ms, one drag commit ~27 ms, crossing gaps ~1.6 ms.

## Testing

| Suite | Command | What |
|---|---|---|
| Core | `npm run sld:test:core` | The original's 46 non-React test files (+ ported helper tests): compiler, layout, store, exports (SVG/DXF identity snapshots), health, bindings, symbol library drift. |
| UI | `npm run sld:test:ui` | Angular component specs (`src/spec`): layers, editor config switches, viewer bindings. |
| Type check | `npm run sld:check` | AOT strict-template compile of the whole library. |
| Performance | `npm run sld:test:core` (`tests/core/perf`) | 3000-element synthetic feeder (`largeDiagram()`): compile, load, drag commit and crossing-gap timings, printed; ceilings catch an accidental O(n²). |
| E2E | — | The demo and its Playwright suite were dropped with the move; Gridwright's browser suite drives the editor through the app. |

All commands run from `frontend/`.

## Build

- `npm run sld:build` → `dist/ngx-sldeditor` (Angular Package Format, partial compilation, works
  with Angular 21 and 22).
- `cd dist/ngx-sldeditor && npm pack` → `ngx-sldeditor-<version>.tgz`.
- `scripts/ng-run.mjs` wraps the Angular CLI: on Node 26 (not yet supported by Angular 21) the CLI
  finishes but does not exit, so the wrapper exits once the build or test summary is printed.
