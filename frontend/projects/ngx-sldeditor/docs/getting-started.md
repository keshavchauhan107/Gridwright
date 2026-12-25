# Getting started

Install, mount the editor, save your first diagram. Angular 21 or 22, no backend.

## Install

```bash
npm install ngx-sldeditor
```

Peer dependencies: `@angular/core` and `@angular/common` 21 or 22. Runtime dependencies
(`zustand`, `lucide`, `tslib`) install automatically.

### Stylesheet

The library ships one stylesheet. Add it to the `styles` of your app in `angular.json`:

```jsonc
"styles": ["node_modules/ngx-sldeditor/styles/sldeditor.css", "src/styles.css"]
```

or import it from a global stylesheet:

```css
@import 'ngx-sldeditor/styles/sldeditor.css';
```

Every selector is scoped under `.ole-root` (the editor's root element), so it does not collide
with your own CSS or design system.

## Minimal example

```ts
import { Component } from '@angular/core';
import { SldEditorComponent } from 'ngx-sldeditor';

@Component({
  selector: 'app-root',
  imports: [SldEditorComponent],
  template: `<sld-editor />`,
  styles: [':host { display: block; height: 100vh; }'],
})
export class App {}
```

The editor fills its parent, so the parent needs a height. The document, active tool and
palette selection persist to `localStorage`, so a reload does not lose work (see
`persistence` in [configuration.md](./configuration.md)).

## Seeding a diagram

```ts
import { type DiagramFile } from 'ngx-sldeditor';

seed: DiagramFile = {
  version: '1',
  meta: { title: 'My substation' },
  elements: [
    { id: 'QF1', kind: 'breaker', name: '101' },
    { id: 'L1', kind: 'load', name: 'Feeder 1' },
  ],
  wires: [{ id: 'w1', ends: ['QF1.t2', 'L1.t_top'] }],
};
```

```html
<sld-editor [diagram]="seed" />
```

`diagram` is used only when the store is empty, so a remount never clobbers the user's work.
To replace the document later (loading from your server, an AI edit…), use the API:

```ts
<sld-editor (ready)="api = $event" />

this.api.setDiagram(next);          // replaces and fits the view
```

or the store directly:

```ts
import { useEditorStore, fitToContentSoon } from 'ngx-sldeditor';

useEditorStore.getState().setDiagram(next);
fitToContentSoon();
```

## Saving changes

```html
<sld-editor (diagramChange)="save($event)" />
```

`diagramChange` fires after every edit, undo, redo and load. Or subscribe to the store:

```ts
useEditorStore.subscribe((s, prev) => {
  if (s.diagram !== prev.diagram) this.save(s.diagram);
});
```

## Theme and language

```html
<sld-editor theme="dark" locale="de" />
```

Omit them to follow the user's stored choice, then the OS / browser. Both are also config
options (`provideSldEditor({ theme, locale })`). The top bar offers a theme toggle and a language
picker unless switched off.

## Exports

The top bar's Export menu covers SVG, PNG and DXF. From code:

```ts
api.downloadSvg();               // or downloadPng('plan.png', 3), downloadDxf()
const svg = api.exportSvg();     // string

// or the primitives, on the compiled model:
import { buildExportSvg, useEditorStore } from 'ngx-sldeditor';
const xml = buildExportSvg(useEditorStore.getState().internal, { title: 'Plan' });
```

## Read-only viewer

```ts
import { SldViewerComponent, createStaticTagSource } from 'ngx-sldeditor';

tags = createStaticTagSource({ 'QF1/health': 'critical', 'QF1/I': 128.4 });
```

```html
<sld-viewer [diagram]="diagram" [tags]="tags"
            (elementClick)="select($event.id)" (ready)="viewer = $event" />
```

Several viewers can share a page with an editor: each has a private store and never touches the
editor's persisted draft. See [api.md](./api.md#sld-viewer) for bindings and the `TagSource`
contract.

## Working on the library

The library is a project of Gridwright's Angular workspace (`frontend/`); the app uses
it from source and is its live demo. From `frontend/`:

```bash
npm install
npm run sld:test     # core suite (vitest) + Angular component specs
npm run sld:check    # AOT strict-template type check
npm run sld:build    # dist/ngx-sldeditor (the npm package)
```

To use a local build in another app without publishing:

```bash
npm run sld:build && (cd dist/ngx-sldeditor && npm pack)
cd ../my-app && npm install <path>/frontend/dist/ngx-sldeditor/ngx-sldeditor-0.1.0.tgz
```

## Next

- [Configuration and theming](./configuration.md)
- [API reference](./api.md)
- [Data model](./data-model.md)
- [Architecture](./architecture.md) and the [porting guide](./porting-guide.md)
