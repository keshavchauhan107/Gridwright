# Configuration and theming

`ngx-sldeditor` is configured in three layers, later ones winning:

1. **Defaults** (`DEFAULT_CONFIG`) — reproduce the full editor of the React original.
2. **App-wide**: `provideSldEditor({...})` in `bootstrapApplication` / route providers.
3. **Per instance**: `<sld-editor [config]="{...}">`, plus the `locale`, `theme` and `readOnly`
   inputs.

Configuration is merged key by key: `features`, `persistence` and `tokens` merge one level deep,
so `{ features: { onboarding: false } }` switches off only the onboarding card.

```ts
import { provideSldEditor } from 'ngx-sldeditor';

bootstrapApplication(App, {
  providers: [
    provideSldEditor({
      title: 'Grid SLD',
      features: { onboarding: false, sheets: false },
      tools: ['select', 'pan', 'wire', 'busbar', 'junction', 'place', 'text'],
      persistence: { key: 'grid-sld-draft' },
      libraryCategories: ['busbar', 'switching', 'transformer', 'protection', 'load', 'source'],
      hiddenKinds: ['plc', 'thermocouple'],
      themeTarget: 'root',
      tokens: { '--sld-accent': '#0d9488', '--sld-radius': '8px' },
    }),
  ],
});
```

## `SldEditorConfig`

| Option | Type | Default | Meaning |
|---|---|---|---|
| `features` | `Partial<SldEditorFeatures>` | all `true` except `localeSwitcher` | Switch individual pieces of chrome and behaviour on/off (below). |
| `tools` | `ToolId[]` | all 11 tools | Tools offered by the rail, in order. A tool left out is also unreachable by its shortcut (the editor falls back to Select). |
| `title` | `string` | `'SLD Editor'` | Brand text in the header. |
| `persistence.enabled` | `boolean` | `true` | Cache the document in `localStorage` and restore it on load. |
| `persistence.key` | `string` | `'ole-editor'` | The `localStorage` key (the React original's key, so drafts carry over). |
| `themeTarget` | `'document' \| 'root'` | `'document'` | Where the `dark` class goes: `<html>` (like the original) or only the editor root. |
| `theme` | `'light' \| 'dark'` | — | Force the colour mode. Omit to follow the user's stored choice or the OS. |
| `locale` | `Locale` | `'en'` | UI language. The editor is English-only by default. |
| `locales` | `Locale[]` | `['en']` | Languages offered by the header picker (shown only with `features.localeSwitcher` and more than one locale). |
| `libraryCategories` | `string[]` | `[]` (all) | Palette categories to show, in this order. |
| `hiddenKinds` | `string[]` | `[]` | Symbol kinds hidden from the palette (still rendered if a document uses them). |
| `paletteNote` | `string` | — | One line of help shown above the palette (e.g. which symbols become devices in your app). |
| `tokens` | `Record<string,string>` | `{}` | CSS custom properties set on the editor root (see Theming). |

Tool ids: `select`, `pan`, `wire`, `busbar`, `junction`, `place`, `text`, `rect`, `ellipse`,
`line`, `table`.

The UI is English by default and the language picker is hidden. The translation tables of the
original stay in the package (`zh`, `de`, `fr`, `es`, `pt`, `ru`, `ja`, `ar`, `he`, `fa`); to
re-enable them set `locales` to the list you want and `features: { localeSwitcher: true }`.

### `SldEditorFeatures`

Each flag hides the matching part of the original's floating layout.

| Feature | What it controls (original part) |
|---|---|
| `header` | Top-left floating bar (the original demo's `DemoTopBar`): brand (`title`), File, Export, language, theme, and host `[sldTopBar]` content. |
| `fileMenu` | File menu (new / open / save / save as, Ctrl+O/S). |
| `exportMenu` | Export menu (SVG / PNG / DXF). |
| `undoRedo` | Undo / redo buttons on the floating toolbar (and in its phone overflow menu). Keyboard shortcuts still work. |
| `themeToggle` | Light / dark button in the top bar. |
| `localeSwitcher` | Language button in the top bar (needs more than one `locales`). Off by default. |
| `toolRail` | The bottom-centre floating toolbar (`FloatingToolbar`). |
| `library` | The library popover (`LibraryPopover`) that opens with the Place tool. |
| `outline` | The bottom-left Outline tab and panel (`LeftPanel`), and its entry in the phone bar. |
| `inspector` | The floating right panel (`RightPanel` → properties / sheet inspector). |
| `health` | Health checks: canvas markers and the view toolbar's checks button + popover (`HealthPanel`). |
| `viewControls` | The bottom-right view toolbar (`ViewToolbar`: zoom, fit, grid, labels, checks) and the phone bar's View menu. |
| `statusBar` | The tool-hint pill above the floating toolbar (`ToolHint`). Result notices still show. |
| `contextualToolbar` | Floating toolbars over the selection / annotation being edited. |
| `contextMenu` | Right-click and long-press menu on the canvas. |
| `keyboardShortcuts` | Global shortcuts (V, H, W, B, J, P, T, F, O, L, D, G, R, M, Del, Ctrl+Z/Y/A/C/X/V, Esc). |
| `onboarding` | First-run Quick start card. |
| `hoverLabel` | Element name tag on hover. |
| `sheets` | Drawing sheets (paper frames + title block). |
| `annotations` | Free annotation tools (the Draw menu: text, rect, ellipse, line, table). |
| `grid` | Dot grid; `false` turns it off and hides the grid button. |
| `symbolParams` | Built-in symbol parameter form in the element properties. Switch off when your app renders the properties itself (`sldInspectorSection`). |
| `diagramTypeSwitch` | Single-line / circuit diagram choice in the labels / view menu. |

Examples:

```ts
// A minimal embedded editor: canvas + floating toolbar only.
provideSldEditor({
  features: {
    header: false, statusBar: false, inspector: false, outline: false,
    onboarding: false, contextualToolbar: false, viewControls: false,
  },
});

// A view-only page with the editor's chrome look:
<sld-editor [diagram]="d" [readOnly]="true" />
```

## Host section in the inspector

Project an `<ng-template sldInspectorSection>` into `<sld-editor>` to render your own section in the
element's properties in the floating right panel, where the original shows the element's parameters
(after name / label / note / colour / size / state, just before the parameter form; wrapper
`[data-sld-host-section]`). It renders when exactly one element is selected; the selected `Element`
is the implicit context. Your section sits inside `.ole-root`, so it can use the editor's tokens
(`--foreground`, `--muted-foreground`, `--border`, `--primary` …; note `--muted` is a background
colour there):

```html
<sld-editor [config]="{ features: { symbolParams: false } }">
  <ng-template sldInspectorSection let-element>
    <my-equipment-properties [element]="element" />
  </ng-template>
</sld-editor>
```

`element.ref` / `element.equipment` (see data-model.md) tell your section what the symbol stands for.

## Host content in the top bar

Content with the `sldTopBar` attribute is re-projected into the top-left bar, after the brand and the
File / Export menus:

```html
<sld-editor [config]="{ title: 'Single-line diagram' }">
  <div sldTopBar class="my-doc-controls">…</div>
</sld-editor>
```

## Host insets

Like the original, the floating chrome keeps clear of a host's own floating controls through four
custom properties set on any ancestor of the editor (never declared by the library):

| Property | Moves |
|---|---|
| `--ole-top-inset` | top bar, right panel, library popover |
| `--ole-right-inset` | right panel, view toolbar |
| `--ole-bottom-inset` | floating toolbar, Outline tab, view toolbar, right panel's max height |
| `--ole-left-inset` | top bar, Outline tab, library popover |

The canvas keeps the full area. `--ole-right-panel-reserve` (default `4.5rem`) is the room kept
below the right panel.

## Theming

The tokens are the original's, declared on `.ole-root` in `@layer base`, so any unlayered rule of
yours wins. Target the `.ole-root` element itself (a value declared on the element beats one
inherited from a parent):

```css
sld-editor .ole-root {
  --primary: #0d9488;
  --ring: #0d9488;
  --selection: #0d9488;
  --radius: 0.375rem;
}
/* dark-mode values */
.dark sld-editor .ole-root,
sld-editor .ole-root.dark {
  --primary: #2dd4bf;
}
```

or per instance with `config.tokens` (applied as inline custom properties on that editor's root,
in both themes).

| Token | Use |
|---|---|
| `--background`, `--foreground` | Editor background and default text / diagram ink. |
| `--card`, `--popover` (+ `-foreground`) | Glass panels (`.ole-glass` mixes `--card` at 80%) and menus. |
| `--primary`, `--primary-foreground` | Active tool, primary buttons (default `#0891b2`). |
| `--secondary`, `--accent` (+ `-foreground`) | Secondary surfaces, hover. |
| `--muted` | Muted **background**. Muted text is `--muted-foreground`. |
| `--destructive` | Delete actions. |
| `--border`, `--input`, `--ring` | Borders, inputs, focus ring. |
| `--radius` | Corner radius base (`rounded-sm/md/lg/xl` derive from it). |
| `--canvas-bg`, `--canvas-grid`, `--canvas-grid-strong` | Canvas surface and dot grid. |
| `--selection` | Selection, terminals, previews. |
| `--ole-alarm-warn`, `--ole-alarm-alarm`, `--ole-alarm-fault`, `--ole-selection`, `--ole-highlight` | Viewer alarm, selection and highlight colours. Never declared by the library (only `-default` fallbacks are), so they can be set on any ancestor — same contract as the React original. |

Dark mode: the dark values are declared under `.dark .ole-root` / `.ole-root.dark`. With
`themeTarget: 'document'` the editor toggles `dark` on `<html>`, so a host using the same
convention stays in sync. `<sld-viewer [theme]="'dark'">` only affects that viewer.

### Pre-mount theming

```ts
import { applyTheme, getInitialTheme } from 'ngx-sldeditor';
applyTheme(getInitialTheme()); // in main.ts, before bootstrap, to avoid a flash
```

## Symbols

- Built-in symbols: `core/element-library/*.json`. Add one by dropping a JSON file there and
  running `npm run build:symbols` (or regenerate the QElectroTech-derived set with
  `node scripts/build-element-library.mjs`).
- Per document: put `LibraryEntry` objects in `diagram.customKinds` (ids `custom:…`); validate
  them with `validateCustomKind` / `sanitizeSymbolSvg` first.
- Restrict the palette per app with `libraryCategories` and `hiddenKinds`.
