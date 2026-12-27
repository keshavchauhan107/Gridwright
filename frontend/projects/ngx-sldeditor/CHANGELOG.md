# Changelog

## Unreleased

- Host docking: `features.floatingPanels: false` keeps the properties panel and the library popover off the canvas;
  hosts render `SldRightPanel` / `SldLibraryPopover` with `[docked]="true"` using `SldEditorComponent.injector`.
  Also exported for host toolbars: `SldToolbarButton`, `SldUpwardPopover`, `popoverItemClass`.
- `SldEditorApi.picture(px?)`: what the canvas shows now as an HTML canvas, without toolbars and with what is selected
  in a box (for an AI model that is asked about the drawing).
- `[sldToolbarEnd]` slot at the end of the bottom toolbar; `<sld-export-menu placement="above">`; the bottom-row fit
  honours the host insets.

### UI restored to the original sldeditor layout

The redesigned docked chrome (header, left tool rail, docked library / outline panel, docked inspector,
status bar) is gone. The editor looks and behaves like the original React sldeditor again: the canvas
fills the editor and the chrome floats over it, with the original's DOM, Tailwind class strings, lucide
icons, tooltips, upward popovers, responsive tiers and bottom-row fit.

- Components (all under `src/lib/ui`): `chrome/top-bar` (the demo's DemoTopBar: brand `title`, File,
  Export, language, theme), `chrome/floating-toolbar` (FloatingToolbar + tool-hint pill),
  `chrome/view-toolbar` (ViewToolbar, `SldViewMenuButton`), `panels/left-panel` (Outline tab + panel),
  `panels/right-panel` (RightPanel → PropertyPanel / SheetInspector), `panels/library-popover`
  (LibraryPopover, opens with the Place tool), `panels/health-panel` (HealthMenuBtn / HealthControls),
  plus the contextual / annotation-edit toolbars, context menu, onboarding card and hover label.
- Removed: `chrome/header`, `chrome/tool-rail`, `chrome/status-bar`, `chrome/view-controls`,
  `panels/inspector`, `panels/library-panel`, `panels/outline-panel`, `panels/property/property-styles`,
  `styles/src/00-tokens.css` (the `--sld-*` tokens) and `styles/src/20-chrome.css` (the `sld-*` kit).
- CSS: `styles/tailwind.css` (the original's token block + `@theme inline`) is compiled by the Tailwind
  v4 CLI (`@tailwindcss/cli`, build-time devDependency of `frontend/`) and every selector is scoped
  under `.ole-root`, like the original's library build — no global preflight. `npm run sld:styles`
  writes `styles/sldeditor.css` = scoped Tailwind + `10-canvas.css` + `30-host.css`.
- Tokens are the original's names on `.ole-root` (`--primary` #0891b2, `--background`, `--muted-foreground`,
  `--border`, `--radius`, `--canvas-bg`, `--selection`, …); `config.tokens` takes those names.
- The host-inset contract is honoured: `--ole-top-inset` / `--ole-right-inset` / `--ole-bottom-inset` /
  `--ole-left-inset` on any ancestor move the floating bars (the view toolbar and library popover now
  also read them, which the original's did not).
- Feature flags now hide the matching original part: `header` → top bar, `toolRail` → floating toolbar,
  `statusBar` → tool-hint pill, `undoRedo` → its undo/redo buttons, `library` → library popover,
  `outline` → Outline tab, `inspector` → right panel, `viewControls` → view toolbar, `health` → checks
  button + popover (and canvas markers), `grid` → grid off and its button hidden. `config.title`
  defaults to `''` (the original has no brand).
- New: `<sld-editor>` re-projects `[sldTopBar]` content into the top bar (host document controls).
- The inspector slot renders in the right panel's element properties, just before the parameters form
  (wrapper `[data-sld-host-section]`).

- Minimum zoom lowered from 10% to 2% (zoom steps 2%, 5%, 10%, …) so that "fit" can show a whole
  utility feeder: a radial feeder with 60+ transformers is laid out over 10 000 units wide.

### Moved into the Gridwright workspace

- The library now lives in `frontend/projects/ngx-sldeditor` and is consumed by the app from source
  (tsconfig path `ngx-sldeditor` → `projects/ngx-sldeditor/src/public-api.ts`). The standalone
  `sld-editor/` workspace, its demo app and the demo e2e suite are gone; the app is the consumer.
  Every check runs from `frontend/` (see docs/architecture.md, *Testing*).
- `scripts/*.mjs` resolve paths relative to the library folder; `ng-run.mjs` moved to
  `frontend/scripts/`.
- Library sources compile under the app's `noPropertyAccessFromIndexSignature` (bracket access for
  `params` / `data` / stored-panel fields; no behaviour change).
- Symbol library: manifest entry for `sectionalizer` (118 symbols), so the drift test passes.

### Host extensions (all optional, a plain sldeditor file is unaffected)

- Data model: optional `ref?: string` on `Element`, `Bus`, `Junction` and `Wire` (what the item
  stands for in the host's model), `equipment?: { type; id } | null` on `Element`, and
  `meta.gridplan?: GridplanMeta` (platform block incl. an `underlay`). Types `GridplanMeta`,
  `Underlay`, `EquipmentRef` exported. Store actions keep them on every edit; copy / cut / paste
  **drop `ref`** on the copies (a pasted item is a new thing) and keep `equipment`; splitting a wire
  (tap) keeps the wire's `ref` on both halves.
- Inspector slot: `<ng-template sldInspectorSection let-element>` projected into `<sld-editor>` is
  rendered in the element inspector for the selected element (directive `SldInspectorSection`).
- `features.symbolParams` (default `true`): hide the built-in symbol parameter form.
- `features.diagramTypeSwitch` (default `true`): hide the single-line / circuit choice in the view
  menu.
- `config.paletteNote`: one line of help above the symbol palette.
- Underlay: `<sld-editor [underlay]>` and `<sld-viewer [underlay]>` draw an image in world
  coordinates below everything (`{ href, width, height, at?, scale?, opacity? }`); layer component
  `SldUnderlayLayer`.
- `<sld-viewer>`: `[highlightIds]` (marks elements, buses, junctions and wires with
  `.ole-highlight`, colour `--ole-highlight`) and `(wireClick)`.

### Performance (rendered feeders: thousands of placed devices, explicit wire paths)

- `autoLayout` returns at once when every device, bus and junction already has a position. The
  overlap sweeps that ran anyway are quadratic; on a 3000-device feeder every edit took well over
  10 s (800 devices: 3.0 s), now compile is ~20 ms.
- Wire crossing gaps: spatial-hash search (`wireCrossingCuts`) instead of all segment pairs, and a
  computed of its own so selection / hover never recomputes it (3000 wires: 1.6 ms instead of
  ~200 ms per repaint).
- Test helper `core/fixtures/large-diagram.ts` (`largeDiagram({ columns, rows })`) and a perf test
  printing the timings.

- English-only UI by default: `locale: 'en'`, `locales: ['en']`, `features.localeSwitcher: false`;
  the language no longer follows the browser or an earlier stored choice. Other translations can be
  re-enabled through the config.
- Demo sample drawings translated to English; English description added for the panelboard symbol.
  The demo's storage key is now `ngx-sldeditor-demo-en`, so drafts of the old Chinese samples are
  not restored.

## 0.1.0 — 2026-11-10

First release: Angular port of `sldeditor` 0.33.1 (React).

- Core ported verbatim: data model, compiler, auto-layout/route, store (on `zustand/vanilla`),
  all tools, hit-testing, health checks, SVG/PNG/DXF export, file I/O, runtime bindings, 117
  symbols, 11 locales. The original's non-React test suite passes (726 tests incl. ported helpers).
- `<sld-editor>`: docked layout (header, tool rail, library/outline panel, inspector, status bar,
  floating view controls and contextual toolbars), light/dark themes on `--sld-*` design tokens.
- `<sld-viewer>`: read-only runtime viewer with private store and live tag bindings.
- `provideSldEditor()` / `[config]`: feature switches for every panel and behaviour, tool list,
  title, persistence key/on-off, theme target, locales, palette categories and hidden kinds, token
  overrides.
- Outputs `diagramChange`, `selectionChange`, `healthEvent`, `ready` (`SldEditorApi`).
- Angular component specs, Playwright e2e suite, demo app.
