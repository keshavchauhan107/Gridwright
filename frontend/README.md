# Gridwright — frontend

Angular 21 (zoneless, signals) with MapLibre GL. See [`../README.md`](../README.md) for setup.

```bash
npm ci
npx ng serve gridwright   # http://localhost:4200, proxied to the API on port 8010
npm run build                      # output in dist/gridwright/browser (served by the backend)
npm test                           # app specs (vitest)
npm run typecheck                  # AOT strict-template type check of the app
```

On Node 26 (not supported by Angular 21) `ng build` / `ng test` finish but never exit; the npm
scripts run the CLI through `scripts/ng-run.mjs`, which exits once the result line is printed.

## Single-line diagram editor (`projects/ngx-sldeditor`)

The SLD view (`src/app/features/sld`) and the sketch review use **ngx-sldeditor**, an Angular port of
sldeditor that lives in this workspace as a library project and is imported from source (tsconfig
path `ngx-sldeditor`). It is loaded lazily (`@defer`), so it is not part of the initial bundle. The
document format is [`../docs/sld-document.md`](../docs/sld-document.md); the library's own docs are
in [`projects/ngx-sldeditor/docs`](projects/ngx-sldeditor/docs).

| Command | What |
|---|---|
| `npm run sld:test` | Library core suite (vitest) + library component specs |
| `npm run sld:test:core` / `npm run sld:test:ui` | Either of the two |
| `npm run sld:check` | AOT strict-template type check of the library |
| `npm run sld:symbols` / `npm run sld:styles` | Regenerate the symbol index / the stylesheet (`build` runs `sld:styles`) |
| `npm run symbols:export` / `npm run symbols:check` | Write / verify `../docs/nahb-schema/sld-symbols.json` |
| `npm run sld:build` | Package build to `dist/ngx-sldeditor` |
| `npm run test:all` | Library suites, then the app specs |
