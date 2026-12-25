# Porting guide — React `sldeditor` → Angular `ngx-sldeditor`

This repository is an Angular port of [NovaShang/sldeditor](https://github.com/NovaShang/sldeditor)
(branch `changeset-release/master`, v0.33.1, MIT). **Same data model, same store, same tools,
same rules, same look.** The chrome is the original's too: same DOM, Tailwind class strings,
icons and floating layout. This guide is the contract every ported file follows.

## 1. What is shared and what is rewritten

| Layer | Location | How it was ported |
|---|---|---|
| Data model, compiler, auto-layout, auto-route | `src/lib/core/model`, `core/compiler` | Copied verbatim |
| Store (zustand), undo/redo, every action | `core/store` | Verbatim; `create` → `zustand/vanilla` `createStore` |
| Tools (select, wire, place, busbar, …), hit-testing, drop-on-bus | `core/canvas/**/*.ts` | Verbatim |
| Viewport, tool dispatcher, shortcuts, hover highlight | `core/canvas/viewport.ts`, `tools-attach.ts`, `keyboard-shortcuts.ts`, `hover-highlight.ts` | React hooks → `install…()` functions returning an uninstaller |
| Health checks, exports (SVG/PNG/DXF), file I/O, i18n tables, symbol library | `core/health`, `core/lib`, `core/i18n`, `core/element-library` | Verbatim (library index generated, see `scripts/`) |
| Small zustand stores (`usePanels`, `useNotice`, `useOnboarding`, `useHostActions`, `useLocale`) | `core/hooks`, `core/i18n` | Verbatim on `zustand/vanilla` |
| Canvas SVG layers | `src/lib/ui/canvas/layers/*.ts` | **Rewritten** as Angular components, same DOM |
| Chrome (toolbars, menus, panels) | `src/lib/ui/chrome`, `src/lib/ui/panels` | **Rewritten** as Angular components, same DOM and Tailwind classes |

`core/` is shared, tested code (700 tests from the original suite pass on it). Do not change
behaviour there. If a ported component needs a pure helper that the original defined inside a
`.tsx` file, put it in a `.ts` file next to the component (or in `core/` if it is shared and
pure), and port any original test that covers it.

The original source is checked out at
a local clone of [NovaShang/sldeditor](https://github.com/NovaShang/sldeditor) at v0.33.1
(`src/` = React code, `tests/` = its tests, `docs/` = its docs, mostly in Chinese).

## 2. Rules for a ported component

1. **Behaviour is 1:1.** Same store reads, same store actions, same order of calls, same
   keyboard behaviour, same i18n keys, same conditions for showing things. When the original
   has a comment explaining a subtle choice, keep the comment.
2. **Canvas DOM is 1:1.** SVG layers produce the same elements, the same `class` names
   (`ole-*`) and the same `data-*` attributes as the original, because the tools in `core/`
   hit-test through them (`closest('[data-element-id]')`, `[data-node-id]`, `data-wire-id`,
   `data-annotation-id`, `data-sheet-id`, …) and the canvas CSS (`styles/src/10-canvas.css`,
   copied from the original) styles them.
3. **Chrome DOM is 1:1 too.** Templates carry the original `.tsx` markup with its Tailwind class
   strings copied verbatim (`className` → `class` / `[class]`; `cn(...)` → `cn()` from
   `ui/shared/cn.ts`). Faithfulness to the original is the acceptance criterion (see §6).
4. No React and no new runtime dependencies. Tailwind is build-time only (§6).

## 3. Angular patterns

| React | Angular |
|---|---|
| `useEditorStore((s) => s.x)` / `useCanvasStore(sel)` | `x = select((s) => s.x)` (field initialiser) → signal. Pass `shallowEqual` as 2nd arg for arrays/objects built in the selector |
| `useEditorStore.getState()` in a handler | `private store = injectEditorStore();` then `this.store.getState()` |
| `useRuntime()` | `runtime = injectRuntime()` (signal) |
| other zustand stores (`usePanels(sel)`, `useNotice(sel)`, `useLocale(sel)`) | `fromStore(usePanels, (s) => s.healthOpen)`; imperative: `usePanels.getState()` |
| `useT()` / `t(key, params)` | `i18n = inject(SldI18n)` → `i18n.t('key', params)` (reactive in templates/computed) |
| `useLibT()` | `i18n.lib(key, fallback)` |
| `useState` | `signal()` |
| `useMemo` | `computed()` |
| `useEffect` with DOM listeners | `effect((onCleanup) => …)` or `afterNextRender` + `DestroyRef.onDestroy` |
| `useRef` (DOM) | `viewChild.required<ElementRef<…>>('ref')` |
| `dangerouslySetInnerHTML` (SVG markup) | `[sldSvgContent]="markup"` (`SvgContentDirective`) |
| `lucide-react` `<Undo2 className="size-4"/>` | `import { Undo2 } from 'lucide'` → `<svg [sldIcon]="Undo2" class="size-4"></svg>` (same `<svg class="lucide …">` lucide-react renders; keep icons as class fields) |
| `<Tooltip content={…}>` | `[sldTooltip]="tpl"` (string or `<ng-template>` with the original tooltip markup), `[sldTooltipDisabled]` |
| `<UpwardPopover open onOpenChange trigger>` | `<sld-upward-popover [open] (openChange)>` with the trigger marked `trigger` |
| `<Button variant size className>` | `[class]="buttonVariants('ghost','icon', extra, omit)"` (`omit` drops base classes tailwind-merge replaced) |
| `useEditorTier()` / `useBottomBar()` / `useReportBarWidth` | `ctx.tier()`, `ctx.barMode()`, `ctx.barWidths()`, `[sldReportBarWidth]="'bar'"` |
| Context menu | `inject(SldContextMenu).open(x, y, entries)` |
| `className={cn(...)}` | `[class]="cn(...)"` in a `computed()` — every class must appear literally in the `.ts` so Tailwind sees it |

General: standalone components, `ChangeDetectionStrategy.OnPush`, signal `input()` /
`output()`, built-in control flow (`@if`, `@for (…; track …)`). The app is zoneless: never
rely on zone.js; anything that changes UI must go through a signal.

### SVG layer components

- Selector is an attribute on `<g>`: `selector: 'g[sld-wire-layer]'`. The canvas template
  (`ui/canvas/canvas.component.ts`) already contains `<g sld-wire-layer></g>` in the
  original z-order.
- If the original layer returns `<g className="ole-wire-layer">…</g>`, put that class on the
  host (`host: { class: 'ole-wire-layer' }`) and render the children directly.
- **Prefix every SVG element in the template with `svg:`** (`<svg:g>`, `<svg:path>`,
  `<svg:text>`, `<svg:foreignObject>`). Elements at the top of a component template, or
  directly inside `@if`/`@for`, otherwise get created in the HTML namespace and render
  nothing. Children of an `svg:` element inherit the namespace, but prefix them anyway.
- Bind attributes with `[attr.x]="…"`; `null` removes the attribute (React's `undefined`).
- React camelCase SVG props become the real attribute names: `strokeWidth` → `stroke-width`,
  `strokeDasharray` → `stroke-dasharray`, `vectorEffect` → `vector-effect`, `textAnchor` →
  `text-anchor`, `dominantBaseline` → `dominant-baseline`, `fontSize` → `font-size`,
  `pointerEvents` → `pointer-events`, `strokeLinecap` → `stroke-linecap`, etc.
- Inline `style={{ … }}` → `[style.x]` / `[attr.style]`.
- `<foreignObject>` contents (in-canvas text editors) are HTML: prefix the foreignObject
  with `svg:` and write its children as normal HTML (they need the `xmlns` the original
  sets, if any).
- Compute a view-model array in a `computed()` and `@for` over it with `track` on the id —
  see `ui/canvas/layers/element-layer.ts`, the reference port.
- Layers read the store through `select()` / `injectEditorStore()` only — never import
  `useEditorStore` directly — so `<sld-viewer>` can render them over a private store.

### Chrome components

- Put the original component's root-element classes on the host (`host: { class: '…' }`) or use
  a `contents` host, so the box tree matches the original.
- Read configuration from `ctx = inject(SldEditorContext)`: `ctx.feature('fileMenu')`,
  `ctx.toolEnabled('wire')`, `ctx.config().title`, `ctx.tier()`, `ctx.barMode()` …
- Floating pieces position with the original's calc strings, e.g.
  `bottom: calc(0.75rem + var(--ole-bottom-inset, 0px) + var(--ole-safe-bottom, 0px))`.
- Portalled overlays (tooltips, hover label) sit inside an `.ole-root.ole-portal` wrapper so the
  scoped utilities and tokens reach them.
- No component `styles` for chrome: classes only. Chrome buttons inside `.ole-glass` never take
  focus on mouse press (the focus guard).

## 4. Layout of the editor

The original's EditorShell: the canvas fills the editor and everything floats over it.

```
┌─ .ole-root > div.relative.h-full.w-full.overflow-hidden.bg-background ─────────────┐
│ [sld-top-bar: title · File · Export │ lang · theme]          [sld-right-panel      ] │
│ [sld-library-popover (Place tool)  ]                          [ properties / sheet  ] │
│                                sld-canvas                                           │
│                    (contextual toolbar, onboarding card, hover label)               │
│                       ( tool hint pill )                                            │
│ [Outline]   [V H │ B J P W │ Draw ▾ │ ↶ ↷ │ Layout ▾]   [− 125% + │ fit grid T ✓] │
│ sld-left-panel        sld-floating-toolbar                      sld-view-toolbar    │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

| Original | Port |
|---|---|
| `EditorShell` | `ui/editor/sld-editor.component.ts` (also `OneLineEditor`) |
| `demo/DemoTopBar` (+ `FileMenu`, `ExportMenu`) | `chrome/top-bar.ts` (+ `file-menu.ts`, `export-menu.ts`), brand = `config.title` |
| `FloatingToolbar`, `ToolHint`, notice | `chrome/floating-toolbar.ts` |
| `ViewToolbar`, `ViewMenuButton` | `chrome/view-toolbar.ts` |
| `HealthPanel` (`HealthMenuBtn`, `HealthControls`) | `panels/health-panel.ts` |
| `LeftPanel` (outline) | `panels/left-panel.ts` |
| `LibraryPopover` | `panels/library-popover.ts` (+ `library-groups.ts`) |
| `RightPanel` → `PropertyPanel` / `SheetInspector` | `panels/right-panel.ts` → `property-panel.ts` + `property/*`, `sheet-inspector.ts` |
| `ContextualToolbar`, `AnnotationEditToolbar`, `OnboardingCard`, `ContextMenu` | `chrome/*`, `shared/context-menu.ts` |
| `ui/tooltip`, `ui/upward-popover`, `ui/button` | `shared/tooltip.ts`, `shared/upward-popover.ts`, `shared/cn.ts` |
| `EditorTierProvider`, `BottomBarProvider` | `SldEditorContext.tier/barMode/barWidths/reportBar` + `editor/report-bar-width.directive.ts` |

The tiers and the bottom-row fit are the original's (`core/hooks/editor-tier.ts`,
`core/hooks/bottom-bar.ts`): labels drop first (`tight`), then the Outline tab goes icon-only
(`compact`), then everything folds into one bar (`dense`, phones) and the library becomes a bottom
sheet.

## 5. Verifying a port

- `npm run sld:check` — full AOT type-check of the library including strict template checks
  (≈10 s, writes nothing; safe to run in parallel).
- `npm run sld:test:core` — the original's non-React test suite against `core/`; pure helpers moved
  out of components get their tests in `tests/core/`.
- `npm run sld:test:ui` — Angular component specs in `src/spec/*.spec.ts` (TestBed, jsdom).
- The demo app and its Playwright suite were dropped when the library moved into `frontend/`; the
  app's browser tests cover the editor through Gridwright.
- Run CLI builds through `frontend/scripts/ng-run.mjs` (the npm scripts do): on Node 26 the Angular CLI
  finishes but does not exit.

## 6. Styles and the Tailwind build

- `styles/tailwind.css` — the original `src/styles.css` head: `@import 'tailwindcss' source(none)`,
  `@source '../src/lib/ui'`, the tokens on `.ole-root` (light) and `.dark .ole-root, .ole-root.dark`
  (dark) in `@layer base`, and the `@theme inline` colour / radius mapping.
- `scripts/build-styles.mjs` (`npm run sld:styles`) runs the Tailwind v4 CLI (`@tailwindcss/cli`,
  a devDependency of `frontend/`) on it, then scopes **every selector** under `.ole-root` (what the
  original's library build did with postcss-prefix-selector): `:root`/`:host`/`html`/`body` →
  `.ole-root`, `*` → `.ole-root *`, `.dark x` → `.dark .ole-root x`. Preflight therefore resets
  only the editor, never the host page. The output is followed by `styles/src/10-canvas.css`
  (canvas rules, verbatim from the original) and `styles/src/30-host.css` (host extensions) and
  written to `styles/sldeditor.css`, the one file a host includes.
- Classes are found by scanning `src/lib/ui/**/*.ts`; a class built at runtime must appear as a
  literal somewhere in a `.ts` file. Re-run `npm run sld:styles` after changing templates (the app
  `build` scripts do it).
- Theme: utilities use the original token names (`bg-primary`, `text-muted-foreground`,
  `border-border` …). Note `--muted` is a *background* colour; muted text is `--muted-foreground`.
