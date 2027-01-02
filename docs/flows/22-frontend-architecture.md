# Frontend architecture

> Part of the [flow docs](README.md). Last verified against the code: 2026-10-19.

## 1. What it does

The frontend is one Angular 21 single-page app: a MapLibre map on the left and the assistant chat on the right.
Planners see existing feeders on the map, switch to a schematic (single-line diagram) view, draw and edit networks
in the SLD editor, and talk to the agents in the chat. The agents drive the map through UI actions (focus a
feeder, show a route, show findings). The app is standalone-component based, zoneless, and keeps its state in
signals held by two root services, `WorkspaceStore` (map and workspace) and `ChatService` (chat). It has no router.
FastAPI serves the built app, so the backend and UI run on one port. This doc covers the whole app; the
per-feature docs go deeper: [05](05-map-overview-and-feeder-loading.md) (map), [06](06-network-editing-and-undo.md)
(editing), [07](07-equipment-library-and-picker.md) (equipment picker), [12](12-chat-turn-end-to-end.md) (chat turn),
[13](13-approvals-threads-and-attachments.md) (threads, photos, approvals), [16](16-generative-ui-openui.md)
(generative UI) and [21](21-sld-sketch-import.md) (sketch review). Voice control (Gridwright Voice: spoken commands,
dictation, and the screen context sent with every chat message) is section 4.8 here; its contracts are in
[docs/voice-control.md](../voice-control.md). Related ADRs:
[0006](../adr/0006-openui-generative-ui.md), [0008](../adr/0008-openui-chat-interface-and-photos.md),
[0010](../adr/0010-hand-drawn-sld-import.md), 0014 (voice control).

## 2. Entry points

| Trigger | Where | Calls |
|---|---|---|
| Browser opens `http://127.0.0.1:8010/` (any non-API path) | `spa()` inside [main.py:100](../../backend/src/gridwright/main.py#L100) `_mount_frontend` | returns the file from `GRIDWRIGHT_STATIC_DIR` or `index.html` |
| `index.html` loads the bundle | [main.ts:5](../../frontend/src/main.ts#L5) | `bootstrapApplication(App, appConfig)` |
| Shell created | [app.ts:41](../../frontend/src/app/app.ts#L41) `App.ngOnInit` | `WorkspaceStore.init()` |
| Chat panel created | [chat-panel.component.ts:114](../../frontend/src/app/features/chat/chat-panel.component.ts#L114) `ngOnInit` | `ChatService.restore()` |
| Map view rendered | [map-view.component.ts:189](../../frontend/src/app/features/map/map-view.component.ts#L189) `ngAfterViewInit` | lazy `import('maplibre-gl')`, `new Map(...)` |
| Mic button, Command / Dictate toggle (composer) | [composer.component.ts](../../frontend/src/app/features/chat/composer/composer.component.ts) | `VoiceService.toggle()` / `setMode()`; the first use loads `VoiceController` (lazy), which streams to `WS /api/v1/voice/stream` (Gridwright Voice) or uses Web Speech + `POST /api/v1/voice/route` (section 4.8) |
| Build (after every UI change) | `cd frontend && npx ng build` | writes `frontend/dist/gridwright/browser` |
| Live-reload development (optional) | `npx ng serve` (port 4200) | proxies `/api` and `/health` to port 8010 ([proxy.conf.json](../../frontend/proxy.conf.json)) |
| Unit tests | `npx ng test --watch=false` | Vitest via `@angular/build:unit-test` over `src/**/*.spec.ts` |
| Generative-UI prompt regeneration | `npm run genui:prompt` | [scripts/genui-prompt.mts](../../frontend/scripts/genui-prompt.mts) writes the backend prompt and spec |

## 3. Flow at a glance

Start-up of the app:

```mermaid
sequenceDiagram
  participant B as Browser
  participant F as FastAPI spa()
  participant M as main.ts
  participant App as App (app.ts)
  participant WS as WorkspaceStore
  participant CS as ChatService
  participant API as ApiService
  participant BE as /api/v1

  B->>F: GET /
  F-->>B: index.html (+ hashed JS/CSS)
  B->>M: run bundle
  M->>App: bootstrapApplication(App, appConfig)
  App->>WS: init()
  WS->>API: meta()
  API->>BE: GET /meta
  BE-->>WS: Meta → meta signal
  WS->>API: tree()
  API->>BE: GET /hierarchy/tree
  BE-->>WS: TreeNode[] → tree signal
  WS->>API: overview()
  API->>BE: GET /feeders/overview/geojson (ETag)
  BE-->>WS: FeatureCollection → overview signal
  App->>CS: (ChatPanel.ngOnInit) restore()
  CS->>API: thread(id from localStorage)
  API->>BE: GET /chat/threads/{id}
  BE-->>CS: Thread → messages, pending signals
  CS->>WS: focusFeeder(last focus_feeder action)
  Note over App: templates read signals; MapView effects push GeoJSON into MapLibre sources
```

Component tree, and the root services each component injects (solid arrows: child component; dotted arrows:
injected service):

```mermaid
flowchart LR
  App[App<br/>app.ts]
  App --> MapView[MapViewComponent]
  App --> ChatPanel[ChatPanelComponent]
  App --> SketchReview[SketchReviewComponent]
  App --> SketchUpload[SketchUploadComponent]

  MapView --> Layers[LayersPanelComponent]
  MapView --> Findings[FindingsPanelComponent]
  MapView --> Props[DevicePropertiesComponent]
  MapView -->|"@defer"| Scene[SceneViewComponent]
  Scene --> ScenePanel[ScenePanelComponent]
  ScenePanel --> Clearances[SceneClearancesComponent]
  Tools --> Picker1[EquipmentPickerComponent]
  Props --> Picker2[EquipmentPickerComponent]

  ChatPanel --> Header[ThreadHeaderComponent]
  ChatPanel --> Sidebar[ChatSidebarComponent]
  Sidebar --> ThreadList[ThreadListComponent]
  ChatPanel --> Welcome[WelcomeScreenComponent]
  ChatPanel --> UserMsg[UserMessageComponent]
  ChatPanel --> AsstMsg[AssistantMessageComponent]
  AsstMsg -->|"@defer"| GenUi[GenUiMessageComponent<br/>openui-renderer + gridLibrary]
  ChatPanel --> Approval[ApprovalCardComponent]
  ChatPanel --> Loading[MessageLoadingComponent]
  ChatPanel --> Composer[ComposerComponent]
  Composer -->|"@defer"| VoiceHelp[VoiceHelpComponent]

  WS[(WorkspaceStore)]
  CS[(ChatService)]
  EC[(EquipmentCatalogue)]
  API[(ApiService)]
  SA[(SceneApi)]
  VS[(VoiceService)]
  VC[(VoiceController<br/>lazy chunk)]

  App -.-> WS
  MapView -.-> WS & API
  Scene -.-> WS & SA
  ScenePanel & Clearances -.-> SA
  Layers -.-> WS
  Findings -.-> WS
  Tools -.-> WS & EC
  Props -.-> WS & EC & API
  Picker1 -.-> EC
  Picker2 -.-> EC
  ChatPanel -.-> CS & WS
  ThreadList -.-> CS
  Composer -.-> API & CS & VS
  VS -.->|"import() on first use"| VC
  VC -.-> WS & CS
  VoiceHelp -.-> VS
  SketchReview -.-> WS & API
  SketchUpload -.-> WS & API
  CS -.-> API & WS
  EC -.-> API & WS
  WS -.-> API
```

Presentational components (`ThreadHeader`, `WelcomeScreen`, `UserMessage`, `AssistantMessage`, `ApprovalCard`,
`MessageLoading`, `ChatSidebar`, `GenUiMessage`, the `ui/` helpers) inject nothing: they take `input()`s and emit
`output()`s that `ChatPanelComponent` routes to `ChatService`.

## 4. Step-by-step walkthrough

### 4.1 Serving the app

1. `npx ng build` (production configuration by default, `outputHashing: "all"`) compiles `src/main.ts` with
   `@angular/build:application` and writes `frontend/dist/gridwright/browser/` ([angular.json](../../frontend/angular.json)).
   Global styles are `maplibre-gl.css`, [styles.css](../../frontend/src/styles.css),
   [genui.css](../../frontend/src/app/features/genui/genui.css) and
   the SLD editor's `projects/ngx-sldeditor/styles/sldeditor.css` (built by `npm run sld:styles`, which `npm run
   build` runs first). The editor library (`ngx-sldeditor`, a library project in the same workspace, imported from
   source through the tsconfig path) is loaded only through `@defer` blocks (`map-view` → `app-sld-view`, the
   sketch review's `<sld-viewer>`), so it is a lazy chunk (~1.3 MB raw / 221 kB transferred; initial bundle
   688 kB). Run the CLI through `node scripts/ng-run.mjs` (all npm scripts do): on Node 26 the Angular CLI does not
   exit by itself. Budgets: initial bundle warns at 700 kB and fails at
   800 kB; a component stylesheet warns at 8 kB and fails at 16 kB. One import is enough to pull a lazy chunk into the
   initial bundle: code that loads at startup takes constants from `genui/chat-program.ts`, never from `chat-library.ts`
   or `schema.ts`, and zod is imported as `import * as z from 'zod'` (`{ z }` bundles every error-message language).
   A `@defer` block that the user waits for has an `@error` block that says so. Angular does not try a failed block
   again, so the message asks for a reload.
2. At startup `create_app()` calls `_mount_frontend(app, settings.static_dir)`
   ([main.py:96](../../backend/src/gridwright/main.py#L96)). If `index.html` is missing, nothing is mounted (API only).
   Otherwise a catch-all `GET /{path:path}` route (registered after every API router, so API routes win) serves:
   - the requested file when it exists inside `static_dir` (path traversal is refused by the `root in candidate.parents` check);
   - `index.html` for any other path (single-page fallback);
   - a 503 "The app is being rebuilt" page with `Retry-After: 5` when `index.html` disappears while `ng build`
     rewrites the folder ([main.py:113](../../backend/src/gridwright/main.py#L113)).
3. The user runs no dev server: the backend serves the build. **Every UI change needs `npx ng build`**, then a
   browser reload. `ng serve` with [proxy.conf.json](../../frontend/proxy.conf.json) is available for live reload
   (CORS default `GRIDWRIGHT_CORS_ORIGINS=["http://localhost:4200"]` exists for this).

### 4.2 Bootstrapping

1. [main.ts:5](../../frontend/src/main.ts#L5) `bootstrapApplication(App, appConfig)`.
2. [app.config.ts:5](../../frontend/src/app/app.config.ts#L5) provides only `provideBrowserGlobalErrorListeners()` and
   `provideHttpClient(withFetch())`. There is no `provideZoneChangeDetection`, and zone.js is not in the
   polyfills, so change detection is zoneless (Angular 21 default): views refresh when a signal they read changes,
   on template events, and on `markForCheck`. No router is provided.
3. [app.ts:9](../../frontend/src/app/app.ts#L9) `App` (`app-root`, OnPush) lays out a CSS grid: map column
   `minmax(0, 1fr)` and a chat column of 470 px (380 px under 1100 px viewport width). The map column stacks
   `<app-map-view>` (absolutely positioned to fill it), and conditionally `<app-sketch-review>` when
   `store.sketchJob()` is set, `<app-sketch-upload>` when `store.sketchUploadOpen()` is true and `<app-camera>` while the camera
   is on. A review needs 890 px: where the column has less, the left panel folds until it is closed. A toast at the
   bottom shows `store.toast()` with tone classes `info` / `error` / `success`.
4. `App.ngOnInit` calls `WorkspaceStore.init()` ([workspace.store.ts:54](../../frontend/src/app/core/workspace.store.ts#L54)):
   `GET /api/v1/meta` → `meta` signal (on failure the toast says the API cannot be reached), then
   `refreshTree()` → `GET /hierarchy/tree` → `tree`, then `loadOverview()` → `GET /feeders/overview/geojson` →
   `overview` (`overviewLoading` is true meanwhile). The server sends an ETag; the browser revalidates and gets a
   304 while no feeder changed ([feeders.py:54](../../backend/src/gridwright/api/v1/feeders.py#L54)).
5. `ChatPanelComponent.ngOnInit` calls `ChatService.restore()` ([chat.service.ts:35](../../frontend/src/app/core/chat.service.ts#L35)):
   with a thread id saved under `localStorage['gridplan.thread']` it loads the thread, sets `messages` and `pending`,
   and re-focuses the feeder named by the latest `focus_feeder` action. If loading fails it starts a new chat.
6. `MapViewComponent.ngAfterViewInit` ([map-view.component.ts:189](../../frontend/src/app/features/map/map-view.component.ts#L189))
   imports `maplibre-gl` lazily (its own chunk), creates the map outside Angular (`NgZone.runOutsideAngular`) on a world view
   (it frames the first network data once it arrives), and re-enters (`zone.run`) for `style.load`, `move`, `mousemove`, `click` and `contextmenu`. `NgZone`
   still exists in a zoneless app; here `run` just executes the callback, and the signal writes inside schedule
   change detection.

### 4.3 The core layer (`src/app/core/`)

| File | Role | Key members |
|---|---|---|
| [api.service.ts](../../frontend/src/app/core/api.service.ts) | Thin typed client. Every API call of the app goes through it; no component injects `HttpClient`. `API = '/api/v1'`, relative, so the same build works behind `ng serve` and FastAPI. | `meta`, `tree`, `createHierarchy`, `geojson`, `overview`, `commands`, `undo`, `validate`, `equipment`, `device`, `searchPlaces`, `threads`, `thread`, `deleteThread`, `uploadAttachment`, `decide`, `sketchCatalogue`, `uploadSketch`, `sketch`, `correctSketch`, `approveSketch`, `rejectSketch`, `reprocessSketch`, `streamMessage` |
| [workspace.store.ts](../../frontend/src/app/core/workspace.store.ts) | Signals store shared by toolbar, map, tools and chat. Owns feeder loading, edits, undo, validation, toast, and execution of agent UI actions. | signals in section 6; `init`, `refreshTree`, `loadOverview`, `focusFeeder`, `setView`, `reloadActive`, `canShow`, `setSelected`, `toggleFeeder`, `fitFeeders`, `syncMapDetails`, `toggleChat`, `selectTool`, `equipmentFor`, `setEquipment`, `applyCommands`, `undo`, `validateActive`, `applyActions`, `zoom`, `openPanel`, `closePanel`, `clearSelection`, `notify`; `mapCommands` (`Subject<MapCommand>`: `fit`, `fly`, `highlight`, `zoom`, `clear_selection`); `mapViewport` (camera reader set by the map view) |
| [chat.service.ts](../../frontend/src/app/core/chat.service.ts) | Chat state and SSE event handling. Every message carries the screen context (`buildScreenContext(store)`, section 4.8) as `context`. | `send(text, attachments, {model})` (a voice decision's `model` overrides the composer's choice for that message only), `stop`, `decide`, `handleUiAction`, `restore`, `open`, `newChat`, `loadThreads`, `deleteThread`; exported `labelFor()`, `agentLabel()` |
| [models.ts](../../frontend/src/app/core/models.ts) | TypeScript interfaces mirroring the API's Pydantic models (section 5). Hand-written; not generated. | `TreeNode`, `Meta`, `FeatureCollection`, `Finding`, `ChatMessage`, `ChatEvent`, `UiAction`, `UiPanel`, `ScreenContext`, `VoiceDecision`, `Equipment`, `DeviceDetail`, `Sketch*` |
| [symbols.ts](../../frontend/src/app/core/symbols.ts) | IEC-style SVG symbols (48×48, `currentColor`), the 19 drawing tools in 6 groups, and the map icon per device type. | `SYMBOLS`, `TOOL_GROUPS`, `TOOLS`, `ToolDef`, `ToolBehaviour`, `DEVICE_ICONS` |
| [equipment-catalogue.ts](../../frontend/src/app/core/equipment-catalogue.ts) | Equipment lists per catalogue type, fetched once (`GET /equipment?type=…&limit=500`) and shared by the tools rail and properties panel; concurrent requests for a type share one promise. | `load`, `list`, `loaded`, `typical` (ids in `meta.typical_equipment`), `ratings()` |
| [image.ts](../../frontend/src/app/core/image.ts) | Prepares chat photos before upload. | `IMAGE_TYPES`, `MAX_IMAGE_BYTES` (5 MB), `MAX_PHOTOS` (4), `prepareImage()` (longest side ≤ 2000 px, JPEG 0.88 unless PNG; GIF untouched), `uploadName()` |

`streamMessage()` ([api.service.ts:146](../../frontend/src/app/core/api.service.ts#L146)) is the one call that does not
use `HttpClient`: it `fetch`es `POST /chat/threads/{id|new}/messages` with `Accept: text/event-stream` and an
`AbortSignal`, reads the body stream, splits on blank lines, joins the `data: ` lines of each block and passes the
parsed JSON to `onEvent`. A non-2xx response throws `Chat request failed (<status>)`.

### 4.4 Feature areas (`src/app/features/`)

**map/** — [05](05-map-overview-and-feeder-loading.md), [06](06-network-editing-and-undo.md), [07](07-equipment-library-and-picker.md)

- `MapViewComponent` owns the MapLibre instance. Six `effect()`s in its constructor
  ([map-view.component.ts:156](../../frontend/src/app/features/map/map-view.component.ts#L156)) push store state into
  GeoJSON sources: `activeGeojson` → `gridplan-active`; `overview` and the substations (geo view only) →
  `gridplan-overview`, `gridplan-substations`; `route` → `gridplan-route`; `mapSelection` → layer filters; `mapDetails` → `gridplan-others`;
  the selection → `gridplan-selection`. The map style no longer changes with the view. Each reads the
  private `styleReady` signal so it re-runs after a style reload. It also subscribes to `store.mapCommands`
  (`fit`, `fly`, `highlight`). Template: place search (`GET /geo/search`), Map/Schematic toggle, zoom, tool column
  (reset north, locate, sketch import, layers, settings), status bar, and the docked children. In the Schematic view
  it renders `<app-sld-view>` over the map area and hides the map (class `behind`), its zoom buttons and compass.
- `LayersPanelComponent` (Network Hierarchy): feeders grouped Map + SLD / Map only / SLD only, each with the
  hierarchy tree; tri-state checkboxes call `store.setSelected(view, codes, on)` for the current view (a view that
  cannot draw a feeder disables it); clicking a feeder calls `store.focusFeeder()` ([25](25-network-hierarchy-view-selection.md)).
- `FindingsPanelComponent`: lists `store.findings()`.
- `DevicePropertiesComponent`: for `store.selected()` loads `GET /feeders/{code}/devices/{type}/{id}`, stages edits,
  and applies them as one command batch through `store.applyCommands()`.
- `EquipmentPickerComponent`: searchable list from `EquipmentCatalogue`.
- `map-styles.ts`: basemaps and `PHASE_COLORS` (`SCHEMATIC_STYLE` and `SCHEMATIC_SCALE` remain but the app no
  longer draws the schematic with MapLibre).

**scene3d/** — [29](29-3d-view.md)

- `SceneViewComponent` (`app-scene-view`): the 3D view on a MapLibre map of its own, in front of the 2D map while
  `store.threeD()` is on. It answers the same `store.mapCommands` and uses the same selection, ticks and study overlay, and hands
  its camera back (`look`) when it closes. `engine/` draws the scene and works without Angular.
- `ScenePanelComponent`, `SceneClearancesComponent`: what is shown, what is assumed, the clicked element, the clearance check.

**sld/** — [24](24-sld-diagram.md)

- `SldViewComponent` (`app-sld-view`): the Schematic view on `ngx-sldeditor` — the active feeder in
  `<sld-editor>`, other ticked feeders in `<sld-viewer>` panes; loads `GET /feeders/{code}/sld`, autosaves
  (`PUT /sld`, 700 ms debounce, revision check; network-changing saves replace the document and call
  `store.networkChanged`), toolbar (feeder, save state, Undo, Auto layout), selection ↔ `store.selected` by `ref`.
  See [24](24-sld-diagram.md).
- `SldEquipmentPropertiesComponent`: the editor's inspector slot — equipment picker, nameplate and settings of the
  selected device.
- `sld-document.ts`: kind ↔ device-type tables, ref helpers, palette, save outcomes (pure, spec-tested).

**properties/** — `PropertyFormComponent` (`app-property-form`): read-only Nameplate list and editable Settings
form, shared by the SLD inspector and the map's device sheet ([24](24-sld-diagram.md) §4.7).

**chat/** — [12](12-chat-turn-end-to-end.md), [13](13-approvals-threads-and-attachments.md)

- `ChatPanelComponent` follows OpenUI's AgentInterface layout: `ThreadHeader`, a drawer with `ChatSidebar` →
  `ThreadList`, a scroll area with `WelcomeScreen` (six starters that prefill the composer) or the messages
  (`UserMessage`, `AssistantMessage`), `ApprovalCard`s for `chat.pending()`, `MessageLoading` while
  `chat.streaming()` (status, todos, live steps), and the `Composer`. A `MutationObserver` keeps the view pinned to
  the bottom while the user is there, including generative UI that renders after its lazy chunk loads. Photos can be
  dropped anywhere on the panel.
- `ComposerComponent` uploads each photo immediately (`ApiService.uploadAttachment`) and emits
  `{ text, attachments }`. Its mic button and Command / Dictate toggle drive `VoiceService` (section 4.8);
  `composer/voice-input.ts` (`VoiceInput`, Web Speech) is now the browser engine, loaded with the voice controller.
- `AssistantMessageComponent` renders markdown via `MarkdownPipe` (`marked`, bound with `[innerHTML]` so Angular
  sanitises it), then the generative UI in a `@defer (on immediate)` block, then the "What I did" step timeline,
  then follow-up suggestions on the latest answer.

**camera/** — [28](28-voice-control.md) steps 26b and 26c, [voice-agent.md §11](../voice-agent.md)

- `CameraComponent` (`app-camera`, `@defer` in `App`): there while `store.camera()` is `starting` or `on`; it owns the `MediaStream` and
  stops it when it goes. While the camera shows something it is `store.lens` (`picture(until?)`, `sent(image)`, `read(drawing)`) for the
  voice controller and the action `read_sketch`. A photo for the chat goes to the composer (`VoiceComposer.addFiles`).
- `camera-capture.ts`: the sharpest of a few frames, the clip as one numbered picture, the camera's problems in words. No Angular.

**voice/** — section 4.8, [docs/voice-control.md](../voice-control.md)

- `screen-context.ts`: `buildScreenContext(store)` → `ScreenContext` (view, active feeder and name, selection ≤ 50,
  selected device, open panels, map camera, SLD state, tool, overlay, last study). Empty values are dropped; `false`
  and `0` stay. Used by `ChatService.send`, the voice route and stream, and `?uiHook=1` `state().screen`.
- `VoiceService` (root, in the initial bundle): what the composer binds to — `mode` (`command` | `dictate`,
  `localStorage['gridplan.voiceMode']`), `engine` (`gridwright-voice` | `browser`, from `GET /voice/status`),
  `engineLabel`, `connecting`, `listening`, `partial`, `recognised`, `helpOpen`; `toggle`, `start`, `stop`,
  `setMode`, `attach(composer)`. It loads `VoiceController` with `import()` the first time the mic is used.
- `VoiceController` (root, lazy chunk `voice-controller`, 11.4 kB): the two engines, the context updates of a stream
  and the decision targets (store, chat, composer). `voice-decision.ts` `applyDecision(decision, mode, target)` is
  the pure dispatcher (spec-tested with fakes); a `none` decision with `say` only shows an info toast.
- `live-draft.ts` (`LiveDraft`, in the controller chunk): dictate-mode live writing — the draft is the typed text +
  settled phrases awaiting their `/voice/route` decision + words in progress; interim words / Gridwright Voice partials are
  replaced on each update, a decision replaces or removes its words, the user's edits win, and a send forgets the
  live state (section 4.8 step 5).
- `gridwright-voice-session.ts` + `audio-capture.ts` + `pcm.ts` (lazy chunk `gridwright-voice-session`): WebSocket session,
  microphone → AudioWorklet (Blob URL; ScriptProcessor only without AudioWorklet) → `Pcm16Downsampler` (16 kHz
  PCM16LE, box filter, chunk-invariant) → binary frames.
- `screen-picture.ts` (in the controller chunk, V4.4): `screenPicture(store)`, what the map or the diagram shows as a JPEG
  data URL, when a decision asks for one (`look`). The views offer their picture in `WorkspaceStore.pictures`: the map with
  `map/map-picture.ts`, the diagram with the library's `SldEditorApi.picture()` ([28](28-voice-control.md) step 26a).
- `VoiceHelpComponent` (`@defer`): "What can I say?" from `GET /voice/commands`, grouped by command id prefix.

**genui/** — [16](16-generative-ui-openui.md)

- `schema.ts` holds framework-free zod schemas of the 11 components; `library.ts` implements them as Angular
  components and exports `gridLibrary`; `GenUiMessageComponent` renders each program with `<openui-renderer>`.
  Because it is used only inside `@defer`, OpenUI and zod load in a lazy chunk. Clicks become `ActionEvent`s:
  `ChatService.handleUiAction()` focuses a feeder, opens a URL, or sends the button's text as a new chat turn.

**sketch/** — [21](21-sld-sketch-import.md)

- `SketchUploadComponent` uploads a PNG/JPEG/WebP/PDF with optional substation, feeder name and voltage, then sets
  `store.sketchJob` to the new job id. `SketchReviewComponent` polls `GET /sketches/{id}` every 700 ms while the
  drawing is read, shows the drawing and the interpreted SLD side by side (two `PanZoom` instances), applies
  corrections, and approves (`refreshTree()` + `focusFeeder()`) or rejects. An agent can open it with the
  `open_sketch` UI action.

### 4.5 The data-flow pattern

Every feature follows the same shape:

```
component (event)  →  store / service method  →  ApiService  →  HTTP /api/v1/...
                                                       ↓
template re-renders  ←  signal.set()/update()  ←  firstValueFrom(observable) / SSE callback
```

- Components hold only view state (`panel`, `searchOpen`, drafts) in local signals; shared state lives in
  `WorkspaceStore` or `ChatService`.
- Services convert `Observable`s to promises with `firstValueFrom` and write signals; there are no long-lived
  RxJS subscriptions except `mapCommands`, an imperative channel from the store to MapLibre.
- Derived state uses `computed()`: `feeders`, `substations`, `visibleLayerCount`, `activeFeederNode` in the store;
  `title`, `lastAssistant` in the chat panel; `typical` in the catalogue.
- Imperative libraries (MapLibre) are fed from `effect()`s.
- Writes that change a feeder (`applyCommands`, `undo`) call `reloadActive()`, which re-fetches the active
  feeder's GeoJSON bypassing the cache, and then show a toast.

### 4.6 Feeder loading and the GeoJSON cache

[`focusFeeder(code, view?, fit = true, fresh = false)`](../../frontend/src/app/core/workspace.store.ts#L210):

1. Sets `view` if given; a feeder whose `mode` is `schematic` switches to the schematic view when no view is given.
   In the schematic view it only sets the active feeder, clears `activeGeojson` and (with `fresh`) bumps
   `sldVersion`; `SldViewComponent` loads the SLD document. Steps 2–5 are the map view.
2. Clears `selected` when the feeder changes, and clears `activeGeojson` at once when the feeder or the view changes
   (geo and schematic coordinates live in different spaces).
3. Looks up `geojsonCache` (key `code|view`, at most 8 entries, least-recently-used evicted); otherwise
   `GET /feeders/{code}/geojson?view=…&nodes=true`. The cache keeps the request itself, so a feeder that several ask for at
   the same time is loaded once (`feederMap()`). The devices of the other ticked feeders are loaded four at a time.
4. A request counter (`focusRequest`) discards a response when a later click or view switch has started another
   load.
5. Sets `activeGeojson`, emits `{kind: 'fit', bbox}` on `mapCommands`, and toasts when the feeder has no map
   coordinates or no sections.

`refreshTree()` and `applyActions()` (when it receives an action that is not view-only) clear the cache, since the
agent may have edited feeders. The view-only actions `set_view`, `zoom`, `open_panel`, `close_panel`,
`clear_selection` and `clear_route` (`VIEW_ONLY_ACTIONS`) leave the cache, `sldVersion` and the map details alone, so
a spoken "zoom in" does not reload the diagram.

### 4.7 Agent → UI actions

The backend attaches `UiAction`s to chat events and messages. `ChatService.onEvent()`
([chat.service.ts:148](../../frontend/src/app/core/chat.service.ts#L148)) passes `action` events and each final
message's `actions` to [`WorkspaceStore.applyActions()`](../../frontend/src/app/core/workspace.store.ts#L545):

| `UiAction.type` | Effect in the store |
|---|---|
| `refresh_hierarchy` | `refreshTree()` (tree + overview) |
| `focus_feeder` | `focusFeeder(feeder, view)` |
| `fly_to` | `mapCommands.next({kind: 'fly', lonlat, zoom})` |
| `show_route` | `route.set(coordinates)` (drawn in the geo view) |
| `show_findings` | `findings.set(findings)` |
| `download` | `window.open(url, '_blank')` (e.g. a `.nahb` export) |
| `open_sketch` | `sketchJob.set(sketch)` (opens the review panel) |
| `set_view` | `setView(view)` (Schematic opens the active feeder's SLD; `3d` the 3D view) |
| `show_clearances` | the 3D view with the clearance check open: `mapCommands.next({kind: 'clearances'})` |
| `zoom` | `zoom('in' \| 'out' \| 'fit' \| n)`: `mapCommands.next({kind: 'zoom', step: ±1})` or `{level: n}`; the map view zooms MapLibre, the SLD view zooms its diagram (step 1.4×, a number is a percentage there); `fit` frames the selected device, else the active feeder, else the ticked feeders (Schematic: `sldFocus`) |
| `open_panel` | `openPanel(panel)`: `chat` → `chatCollapsed` false; `drawer` → `drawerCollapsed` false; `hierarchy` / `layers` → `openDrawer('hierarchy')` (the Network tab is the layers panel); `properties` → `openDrawer('properties')` (toast when nothing is selected); `search` → `searchOpen`; `findings` → `findingsMinimised` false (toast when there are none); `map_toolbar` → `toolbarCollapsed` false (the toolbar at the bottom of both views, out of its "Tools" tab); `help` → `voiceHelpOpen`; `camera` → `camera` `starting`, which brings the panel (toast when there is none) |
| `close_panel` | `closePanel(panel)`: the reverse; `findings` clears them (as the panel's ×); `properties` collapses the drawer when it shows Properties; `all` closes the drawer, search, findings, toolbar, the help, the camera and the SLD strip but not the assistant (the mic lives there) |
| `read_sketch` | `cameraOn()`, then the camera panel's `read({name, substation, voltage_kv})`: photo → sketch import → review; a toast when the camera is off |
| `clear_selection` | `selected` null, `sldSelected` empty, `mapCommands.next({kind: 'clear_selection'})` (map highlight cleared, SLD editor selection emptied), drawer back to Network |
| `clear_route` | `route.set(null)` |

The same actions come from voice decisions (`kind: "ui"`), and `?uiHook=1` `gridplanUi.apply()` accepts them all.

### 4.8 Voice and the screen context

Every chat message and every voice utterance carries a structured snapshot of the screen (`ScreenContext`, built
from store signals by `buildScreenContext`), so the agents and the voice router resolve "this feeder", "it" or "the
selected breaker" ([voice-control.md §2, §4](../voice-control.md)). The decision that comes back is carried out the
same way whichever engine heard the words:

```mermaid
sequenceDiagram
  participant U as User
  participant C as Composer
  participant V as VoiceService
  participant VC as VoiceController (lazy)
  participant GV as GridVoiceSession (lazy)
  participant BE as /api/v1/voice
  participant S as WorkspaceStore / ChatService

  U->>C: mic button
  C->>V: toggle() → start()
  V->>VC: import('./voice-controller'), start()
  alt engine gridwright-voice (GET /voice/status)
    VC->>GV: open(): WS /voice/stream, {type:start, context, thread_id}
    BE-->>GV: ready
    GV->>GV: getUserMedia → AudioWorklet → Pcm16Downsampler
    loop while listening
      GV->>BE: binary PCM16LE 16 kHz frames
      VC->>BE: {type:context} (screen changed, 400 ms debounce)
      BE-->>VC: partial {text} → composer voice line
      BE-->>VC: final {text, decision}
    end
  else engine browser (Web Speech)
    U->>VC: settled phrase (VoiceInput segment)
    VC->>BE: POST /voice/route {text, context, thread_id}
    BE-->>VC: VoiceDecision
  end
  VC->>S: applyDecision: ui → applyActions + toast; chat → send(chat_text, {model}); control → stop / cancel / approve / mode / new chat / help; dictate → draft
```

1. **Engine.** `VoiceService` asks `GET /voice/status` once at start-up; `engine: "gridwright-voice"` (and `reachable` not
   false) with `getUserMedia` available selects Gridwright Voice, anything else (including a 404) the browser engine. The
   mic tooltip and the voice line name it ("Gridwright Voice (local speech service)" or "Browser speech"). When Gridwright Voice
   is configured but was down, the next start asks again. When the status carries `error` (the service is reachable
   but not usable), an info toast explains before browser speech starts: `loading` → "Gridwright Voice is loading the
   speech model; using browser speech for now", `unauthorised` → "Gridwright Voice rejected the app's API key; using
   browser speech", `busy` → "Gridwright Voice is busy with other sessions; using browser speech", another code → "Grid
   Voice is not available (<code>); using browser speech", a message → "<message>; using browser speech".
2. **Gridwright Voice.** `GridVoiceSession.open()` waits for `ready` (20 s; an `error` or close before it means the engine
   is unavailable and the browser engine starts instead; a server `error` event goes through the toast mapping
   above, a timeout or a refused connection keeps the generic "Gridwright Voice is not available; using browser speech"),
   then starts the microphone. An effect on the screen-context signals sends `{type: "context"}` (debounced 400 ms,
   only when it changed). `stop` closes the microphone at once and sends `{type: "stop"}`; the socket stays open
   until the server closes it (`STOP_WAIT_MS` 30 s), every `final` arriving meanwhile is still carried out, the voice
   line shows "Finishing…" and the mic button its wait style; no `context` is sent after `stop`; pressing the mic
   again gives the remaining finals up; at the cap an error toast says "The last words were not recognised in time".
   Close code 1013 or `engine_unavailable` while listening switches to the browser engine.
3. **Browser.** `VoiceInput` (continuous Web Speech) behaves like Gridwright Voice in both modes: every settled phrase goes
   to `POST /voice/route {text, context, thread_id}` and the decision is applied as below; in command mode nothing is
   typed; in dictate mode only the controls `dictate_off` and `stop` act and every other decision's transcript is
   typed into the draft. If the route fails (older server) the text is typed (dictate) or sent to the assistant as a
   tier-3 chat decision (command). The catalogue decides what "stop dictation" means (no local regex), and a mode
   change no longer restarts the recogniser.
4. **Decision** (`applyDecision`, [voice-decision.ts](../../frontend/src/app/features/voice/voice-decision.ts)):
   `ui` → toast `say`, then `store.applyActions(actions)`; `chat` → `ChatService.send(chat_text || text, [], {model})`
   (not while a turn runs: an info toast says to say "cancel"); `control` → `stop` (stop listening), `cancel`
   (`ChatService.stop()`, aborting the running turn), `confirm` / `reject` (`ChatService.decide` on the oldest
   pending approval), `dictate_on` / `dictate_off` (mode), `new_chat` (`ChatService.newChat()`), `help` (opens the
   help popover); `dictate` → `slots.text` or the transcript into the draft; `none` → ignored, unless it carries a
   `say` (the router's low-confidence "Did you say ...?"), which shows as an info toast and nothing else, in both
   modes. In dictate mode everything else is typed except `dictate_off` and `stop`.
5. **Live writing in dictate mode** ([live-draft.ts](../../frontend/src/app/features/voice/live-draft.ts) `LiveDraft`,
   the 2026-11-13 rule): the draft is what was typed + the settled phrases still awaiting their `/voice/route`
   decision + the words in progress; the user's own edits win. Browser engine: interim words appear after the typed
   text and are replaced on each update; a settled phrase stays while it is routed; `dictate_off` / `stop` act and
   their words are removed; any other decision leaves the settled text (a `dictate` decision such as "type hello"
   replaces "type hello" with "hello"); a failed route still types; words still in progress when listening stops
   stay as text. Gridwright Voice: `partial` events are written the same way per utterance id and the `final` replaces
   them (typed) or removes them (a control, or a low-confidence `none`). **On a send** (`VoiceService.messageSent()`
   from the composer) the draft as shown goes out, the live state is forgotten, listening stops (Gridwright Voice
   `{type: "reset"}` then `{type: "stop"}`; browser speech aborted) and later finals are dropped with their words;
   a decision that would type within `STALE_AFTER_SEND_MS` (1.5 s) of the send is dropped too. Controls still act.
   Command mode shows the words in progress only in the voice line.
6. **Composer.** While listening a line above the text box shows the live partial text in command mode (or
   "Listening — …"), the engine and a "?" for the help; after a command it shows "✓ <say>" for 2.6 s; after `stop`
   it shows "Finishing…" until the server has closed. Sending a message ends dictation; command mode keeps
   listening. Microphone and engine errors use the error toast (`store.notify(..., 'error')`).
## 5. Data contracts

[models.ts](../../frontend/src/app/core/models.ts) mirrors the API by hand:

| TS interface | Backend source | Notes |
|---|---|---|
| `TreeNode` | `HierarchyService.tree()` ([hierarchy_service.py:179](../../backend/src/gridwright/services/hierarchy_service.py#L179)) | `level`, `code`, `name`, `children`, optional `mode`, `status`, `location` |
| `Meta` | `meta()` ([system.py:67](../../backend/src/gridwright/api/v1/system.py#L67)) | the backend also returns `nahb_format_version` and `llm.providers`, which the TS type omits |
| `FeatureCollection`, `GeoFeature` | `feeder_to_geojson()`, `overview_collection()` in `services/geojson.py` | `bbox` is null when nothing is drawable; `properties.view` tells which view it is |
| `Finding` | `Finding` ([rules/base.py:31](../../backend/src/gridwright/rules/base.py#L31)) | `rule_id`, `severity`, `title`, `message`, `feeder_code`, `element_ids`, `suggestion` |
| `ChatMessage`, `PendingAction`, `Thread` | [agents/threads.py:27](../../backend/src/gridwright/agents/threads.py#L27) | `ChatMessage.ui` holds OpenUI Lang programs; `steps`, `actions`, `suggestions` |
| `Attachment` | [agents/attachments.py:38](../../backend/src/gridwright/agents/attachments.py#L38) | `url` serves the image |
| `Place` | `Place` ([geo/osm.py:31](../../backend/src/gridwright/geo/osm.py#L31)) | `lonlat`, `kind`, `source` |
| `Equipment`, `DeviceDetail`, `NetworkDevice`, `CustomerLoad` | `domain/equipment.py`, `domain/network.py`, `device_detail()` in [feeders.py:141](../../backend/src/gridwright/api/v1/feeders.py#L141) | |
| `SketchJob`, `SketchView`, `SketchIR`, `SketchLive`, … | `sketch/store.py`, `sketch/service.py`, `sketch/ir.py`, `sketch/live.py` | see [21](21-sld-sketch-import.md) |
| `ScreenContext` | `gridwright.voice.context.ScreenContext` | the chat message `context` and every voice route / stream; all fields optional, `selection` ≤ 50, empty values dropped ([voice-control.md §4](../voice-control.md)) |
| `VoiceDecision` | `POST /voice/route`, `POST /voice/look`, `final.decision` on `WS /voice/stream` | `kind` ui / chat / control / dictate / none, `actions`, `chat_text`, `model`, `control`, `say`, `slots`, `ask`, `question`, `is_answer`, `look` ([§6](../voice-control.md)) |
| `VoiceStatus` (in `voice.service.ts`) | `GET /voice/status` | the UI reads `engine` and `reachable` (and `language` for the stream's `start`); other fields are ignored |
| `VoiceCommandHelp` (in `voice-help.component.ts`) | `GET /voice/commands` | `{commands: [{id, kind, examples, say}]}` or a bare list; entries without examples are skipped |

SSE events of a chat turn (`ChatEvent.type`): `thread`, `status`, `plan`, `tool`, `progress`, `action`, `approval`,
`message`, `error`, `done`. `ChatService` handles all but `done`; the stream simply ends after it. Example block on
the wire:

```
data: {"type": "tool", "agent": "supervisor", "tool": "validate_feeder", "status": "running", "title": "Validating RVSD-11KV-013272 against the planning rules"}

```

Browser storage (per viewer, best effort, wrapped in try/catch):

| Key | Written by | Value |
|---|---|---|
| `gridplan.thread` | `ChatService.setThread()` | id of the open chat thread |
| `gridplan.equipment` | `WorkspaceStore.setEquipment()` | `{toolId: equipmentId}` choices of the tools rail |
| `gridplan.voiceMode` | `VoiceService.setMode()` | `command` (default) or `dictate` |

## 6. State, persistence and side effects

`WorkspaceStore` signals ([workspace.store.ts:23](../../frontend/src/app/core/workspace.store.ts#L23)):

| Signal | Meaning |
|---|---|
| `meta` | `/meta` response (typical equipment, enums, LLM status) |
| `tree` | hierarchy tree; `feeders`, `substations` are computed from it |
| `view` | `'geo'` or `'schematic'` |
| `threeD` | the map is shown in 3D: same view (`geo`), feeders and selection |
| `activeFeeder`, `activeGeojson` | the focused feeder and its FeatureCollection (map view) |
| `sldVersion` | bumped after edits, undo and agent actions; the SLD view reloads |
| `overview`, `overviewLoading` | thin lines of every georeferenced feeder |
| `mapSelection`, `sldSelection`, `selection` | feeders ticked for the map / the SLD view in the Network Hierarchy (`localStorage['gridplan.selection.v1']`); `selection` is the current view's |
| `mapDetails` | devices and sections of the other ticked map feeders (≤ 20) |
| `chatCollapsed` | chat hidden to the right (`localStorage['gridplan.chatCollapsed']`) |
| `sldFocus` (`Subject`) | feeder the SLD canvas should zoom to |
| `findings` | validation findings shown in the findings panel and on the map |
| `route` | route polyline sent by the agent |
| `activeTool`, `equipmentChoice` | drawing tool and per-tool equipment |
| `selected` | device whose properties panel is open |
| `sketchJob`, `sketchUploadOpen` | sketch review / upload overlays |
| `loading`, `toast` | feeder loading flag; current toast (auto-cleared after 4.5 s) |
| `camera` | `off`, `starting`, `on`; `null` when this computer has none or the server does not allow it |
| `voiceHelpOpen` | the "What can I say?" list is open (`VoiceService.helpOpen` is the same signal) |
| `searchOpen`, `findingsMinimised` | the map search box is open; the findings panel is folded (both settable by `open_panel` / `close_panel`) |
| `sldSelected` | what is selected in the SLD editor as network refs (`type`, `id`; ≤ 50), published by `SldViewComponent.onSelection` for the screen context |
| `lastStudyId` | the last Gridwright Study whose overlay was drawn (screen context `last_study_id`) |
| `mapMoves` | bumped on MapLibre `moveend`; the screen context depends on it because the camera itself (`mapViewport()`) is read imperatively |

`ChatService` signals: `threadId`, `messages`, `streaming`, `status`, `liveSteps`, `todos`, `pending`, `threads`,
`threadsLoading`, `opening`.

`VoiceService` signals: `mode`, `status`, `engine`, `engineLabel`, `supported`, `connecting`, `listening`, `partial`,
`recognised`, `reply` (the voice agent's answer, in a card above the composer), `looking`, `helpOpen` (section 4.8).

The frontend persists nothing on the server by itself; every durable change is an API call. In-memory caches:
`geojsonCache` (8 entries) in the store and the equipment lists in `EquipmentCatalogue` (for the page's lifetime).

## 7. Errors, edge cases and fallbacks

- API unreachable at startup: toast "Cannot reach the Gridwright API. Is the backend running?".
- HTTP errors: the backend returns RFC 9457 problem details ([02](02-http-request-pipeline.md)); the store shows
  `err.error.detail` in an error toast (`applyCommands`, `undo`), the chat appends it as an assistant message
  (`decide`).
- Chat stream failure: `ChatService.send()` appends "Sorry, the request failed: …" unless the user pressed Stop
  (`AbortError`). `send()` ignores input while `streaming()` is true.
- Rebuild in progress: FastAPI answers 503 with a "reload in a few seconds" page.
- API keys: when `GRIDWRIGHT_API_KEYS` is set, `/api/*` requires an `X-API-Key` header or `api_key` query parameter
  ([security.py](../../backend/src/gridwright/api/security.py)). `ApiService` sends neither, so the bundled UI only works
  with authentication disabled (the default).
- Tools without an active feeder: `selectTool()` toasts "Select or create a feeder first …" (except the substation tool).
- Stale responses: `focusFeeder()` drops responses superseded by a later request.
- Local storage unavailable (private mode): reads and writes are wrapped in try/catch; the app still works.
- Photos: the composer rejects non-image types and more than 4 photos per message; `prepareImage()` falls back to the
  original file if it cannot decode it, leaving the server to report the error.
- Voice: a blocked or missing microphone gives the same error toast wording as browser dictation (no fallback, the
  other engine needs the microphone too). Gridwright Voice unreachable, closing with 1013 or sending `engine_unavailable`:
  info toast "Gridwright Voice is not available; using browser speech" and Web Speech takes over; when `/voice/status`
  says why (`error`: `loading`, `unauthorised`, `busy`), the toast says so (section 4.8 step 1). The last words
  after `stop` not flushed within 30 s: error toast "The last words were not recognised in time". A low-confidence
  transcript: info toast "Did you say ...?", nothing done. No voice endpoints (404): the browser engine, and unrouted
  phrases go to the assistant (typed in dictate mode). No Web Speech (Firefox) and no Gridwright Voice: "Voice input is not
  available in this browser". `getUserMedia` and AudioWorklet need a secure context (https or localhost); over plain
  http on another host the mic is unavailable. A chat decision while a turn runs is not sent.

## 8. Configuration

| Setting / constant | Default | Effect |
|---|---|---|
| `GRIDWRIGHT_STATIC_DIR` ([config.py:102](../../backend/src/gridwright/config.py#L102)) | `frontend/dist/gridwright/browser` | folder FastAPI serves the app from; no `index.html` = API only |
| `GRIDWRIGHT_PORT` | `8010` | port of API + UI; `proxy.conf.json` targets it |
| `GRIDWRIGHT_CORS_ORIGINS` | `["http://localhost:4200"]` | allows `ng serve` on port 4200 to call the API directly |
| `GRIDWRIGHT_API_KEYS` | empty (auth off) | see section 7 |
| `API` in `api.service.ts` | `/api/v1` | base path of every call |
| `MAX_IMAGE_BYTES`, `MAX_PHOTOS`, `MAX_SIDE` in `image.ts` | 5 MB, 4, 2000 px | photo limits and downscaling |
| `SAVE_DELAY_MS` in `sld-view.component.ts` | 700 ms | SLD autosave debounce |
| `DIAGRAM_ZOOM_STEP` in `sld-view.component.ts` | 1.4 | one spoken zoom step in the Schematic view |
| `SELECTION_CAP` in `screen-context.ts` | 50 | selected items sent in the screen context |
| `RECOGNISED_MS` (`voice.service.ts`), `CONTEXT_DEBOUNCE_MS` (`voice-controller.ts`) | 2600 ms, 400 ms | how long "✓ command" shows; screen-context updates to a stream |
| `SETTLE_MS`, `IDLE_MS` (`camera.component.ts`), `CAMERA_WAIT_MS` (`workspace.store.ts`) | 5 s, 180 s, 20 s | time to hold something up to a camera that has just come on; it goes off when unused; how long one may take to start |
| `REPLY_MS` (`voice.service.ts`), `PICTURE_WAIT_MS` (`screen-picture.ts`), `SETTLE_MS` (`map-picture.ts`) | 60 s, 6 s, 2.5 s | how long an answer stays; how long a picture of the screen is waited for; how long of that the map gets to come to rest |
| `FRAME` (`audio-capture.ts`), `readyTimeoutMs`, `STOP_WAIT_MS`, `MAX_BUFFERED` (`gridwright-voice-session.ts`) | 2048 samples (~43 ms at 48 kHz), 20 s, 30 s, 1 MiB | capture frame, wait for `ready`, wait for the server's close (and the last `final`) after stop, unsent audio beyond which frames are dropped |
| `STALE_AFTER_SEND_MS` (voice) | 1.5 s | a dictated decision this soon after a message was sent is dropped (the words began before the send) |
| `proxy.conf.json` `/api` `ws: true` | on | `ng serve` also proxies the voice WebSocket |
| geojson cache size, toast duration | 8 entries, 4500 ms | in `workspace.store.ts` |
| Chat column width | 470 px (380 px below 1100 px) | in `app.ts` styles |
| Theme tokens in `styles.css` | `--brand #1a8754`, `--line`, `--muted`, `--text`, `--danger`, `--surface-2`, `--brand-soft`, `--brand-line`, `--brand-ink` | light theme only (`color-scheme: light`); components use the variables |
| `.npmrc` `legacy-peer-deps=true` | on | lets `npm ci` install `@openuidev/angular-lang` 0.4 (peer Angular ^22.1) on Angular 21 |
| `OPENUI_TELEMETRY_DISABLED=1` | set in CI | disables OpenUI install telemetry |

## 9. Tests

| Test | Covers | Run |
|---|---|---|
| [core/symbols.spec.ts](../../frontend/src/app/core/symbols.spec.ts) | 6 tool groups, 19 tools with unique ids, every tool and device icon has a symbol, device/line tools name a device type and equipment catalogue, `flatten()` walks the tree depth-first | `cd frontend && npx ng test --watch=false` |
| [features/sketch/pan-zoom.spec.ts](../../frontend/src/app/features/sketch/pan-zoom.spec.ts) | `PanZoom` reset to the home box; drag pans, a short drag counts as a click | same |
| [core/workspace.store.spec.ts](../../frontend/src/app/core/workspace.store.spec.ts) | the voice UI actions in `applyActions`: `set_view` without a data reload (an agent action still reloads), `zoom` steps / levels / fit (selected device, active feeder, Schematic `sldFocus`), `open_panel` / `close_panel` for every panel and `all`, findings, `clear_selection`, `clear_route`, `fly_to` keeps its numeric zoom | same |
| [features/voice/screen-context.spec.ts](../../frontend/src/app/features/voice/screen-context.spec.ts) | empty values dropped (false and 0 kept), feeder, selection, overlay and rounded map camera, selection capped at 50 without duplicates, SLD state, feeder code / name caps, `dropEmpty` | same |
| [features/voice/voice-decision.spec.ts](../../frontend/src/app/features/voice/voice-decision.spec.ts) | `applyDecision` with a fake target: ui, chat (model override, busy turn), every control, dictate, dictate mode, none (ignored; with `say` an info toast in both modes); `chatFallback`; `groupCommands`, `parseCommands` (help) | same |
| [features/map/map-toolbar.spec.ts](../../frontend/src/app/features/map/map-toolbar.spec.ts) | the toolbar as shown: folded into its "Tools" tab and unfolded by `close_panel` / `open_panel` and by a click | same |
| [features/camera/camera.component.spec.ts](../../frontend/src/app/features/camera/camera.component.spec.ts), [camera-capture.spec.ts](../../frontend/src/app/features/camera/camera-capture.spec.ts) | the stream's life, the countdown, stills, clips, the photo for the import and the chat, what was sent, off when unused | same |
| voice service / controller / live-draft specs (`features/voice/`) | status `error` → toast mapping, the stop wait (`STOP_WAIT_MS`, finals applied, cap toast), browser speech routed in both modes, `LiveDraft` (interim words, settled phrases while routed, decisions replacing or removing their words, user edits win), `messageSent()` and stale finals in dictate mode (104 frontend specs in 16 files after the 2026-12-20 fixes) | same |
| [features/voice/pcm.spec.ts](../../frontend/src/app/features/voice/pcm.spec.ts) | float → PCM16 clipping, 48 kHz → 16 kHz averaging, 16 kHz passthrough, output length at 44.1 / 48 kHz, chunked = whole, speech-band level kept, invalid rates, little-endian bytes | same |
| [backend/tests/e2e/test_ui.py](../../backend/tests/e2e/test_ui.py) | real backend + built app in Chrome (Playwright): toolbar, map and chat; hand-drawn SLD review; device properties and equipment picker | `cd frontend && npx ng build`, then `cd ../backend && uv run pytest -m e2e` (skipped without Playwright, Chrome or the build) |
| `npx ng build` | type checks with strict templates and enforces budgets | CI frontend job |

Unit tests use Vitest (`vitest/globals` types, jsdom) through the `@angular/build:unit-test` builder.

## 10. How to extend or change this flow

**Add a backend call used by the UI**
1. Add the route in `backend/src/gridwright/api/v1/` ([02](02-http-request-pipeline.md)).
2. Add or extend the interface in `core/models.ts`.
3. Add a typed method to `ApiService`.
4. Call it from a store/service method (shared state) or the component (local state); write the result to a signal.

**Add shared state**: a `signal()` on `WorkspaceStore` (map/workspace) or `ChatService` (chat), derived values as
`computed()`, MapLibre side effects as an `effect()` in `MapViewComponent`.

**Add a new agent-driven UI action**
1. Emit it from the backend tool (`agents/tools.py`, [14](14-agent-tools-and-specialists.md)).
2. Add the type and fields to `UiAction` in `models.ts` (keep the `type` union on one line: the backend's
   `gridwright.voice.actions.UI_ACTION_TYPES` is checked against it).
3. Handle it in `WorkspaceStore.applyActions()`; if it only changes what is shown, add it to `VIEW_ONLY_ACTIONS`.
4. A spoken form goes in the voice catalogue (`backend/src/gridwright/voice/catalogue.yaml`).

**Add a component**: a standalone, `OnPush` component under `features/<area>/`, `inject()` the store/service it
needs, import it in its parent's `imports`. Keep styles under the 8 kB component budget.

**Add a generative-UI component**: see [16](16-generative-ui-openui.md) (`schema.ts`, `library.ts`, `npm run genui:prompt`).

**Add a drawing tool or device symbol**: `SYMBOLS`, `TOOL_GROUPS`, `DEVICE_ICONS` in `core/symbols.ts`, map handling
in `MapViewComponent.onClick`, and update the counts in `symbols.spec.ts` ([06](06-network-editing-and-undo.md)).

Always: run `npx ng build` (the backend serves `dist/`) and `npx ng test --watch=false`; update this doc's diagrams and
steps, its Change history, the [README](README.md) change log.

## 11. Change history

| Date | Change | Files |
|---|---|---|
| 2027-01-02 | Initial bundle 1.29 MB → 688 kB: zod and OpenUI load with the first answer that needs them, drawing import and review are lazy, the budget fails at 800 kB. Messages when the map tools, the import or the review cannot be loaded | `app.ts`, `features/genui/*`, `features/chat/thread/assistant-message.component.ts`, `features/map/map-view.component.ts`, `features/sketch/sketch-review.component.css`, `angular.json` |
| 2026-12-27 | Voice agent V4.5 ([28](28-voice-control.md) §11): the camera panel, its button in the composer, signals `camera` and `voiceHelpOpen`, UI action `read_sketch`, panels `camera` and `help` | `features/camera/*`, `features/voice/*`, `core/workspace.store.ts`, `core/models.ts`, `app.ts`, `features/chat/composer/composer.component.ts` |
| 2026-12-27 | 3D view: `features/scene3d/` (lazy chunk), signal `threeD`, UI action `show_clearances`, view `3d` in `focus_feeder`, `set_view` and `show_overlay`, map commands `look` and `clearances`; feeder maps are requested once and four at a time | `features/scene3d/*`, `features/map/map-view.component.ts`, `core/workspace.store.ts`, `core/models.ts` |
| 2026-12-27 | `open_panel` / `close_panel` `map_toolbar` fold the toolbar that is on screen (`toolbarCollapsed`), in both views; `mapToolbarOpen`, which no component read, is gone. "What can I say?" gives every command of a section its turn (`groupCommands`) | core/workspace.store.ts, features/voice/screen-context.ts, features/voice/voice-help.component.ts |
| 2026-12-27 | Voice agent V4.4 ([28](28-voice-control.md) §11): the answer card, "Looking at the screen…", pictures of the map and the diagram. The tooltip of a control that was pressed stays away until the pointer has left it, and a tooltip opens on focus only for the keyboard (`tooltips.spec.ts`) | features/voice, features/map/map-picture.ts, features/sld/sld-view.component.ts, features/chat/composer, core/tooltips.ts, core/workspace.store.ts |
| 2026-12-20 | Voice review fixes ([28](28-voice-control.md) §11): a `none` decision with `say` (the router's low-confidence "Did you say ...?") shows an info toast and does nothing else, in both modes; `/voice/status` `error` and a server `error` before `ready` explain the fallback ("loading the speech model", "rejected the app's API key", "busy with other sessions", else the code or message); `stop` closes the mic at once and waits for the server's close (`STOP_WAIT_MS` 30 s, was 6 s) applying every final meanwhile, "Finishing…" in the voice line, error toast at the cap; browser speech routed through `/voice/route` in both modes (dictate: only `dictate_off` / `stop` act, the rest typed; local "stop dictation" regex removed; a mode change no longer restarts the recogniser); live writing in dictate mode restored with `live-draft.ts` (`LiveDraft`: typed text + settled phrases awaiting their decision + words in progress, user edits win; Gridwright Voice partials per utterance id); `messageSent()` sends the draft as shown, forgets the live state, stops listening (Gridwright Voice `reset` + `stop`) and drops later finals; `STALE_AFTER_SEND_MS` 1.5 s; `VoiceDecision.low_confidence`, `VoiceStatus.error`; 104 specs in 16 files; initial bundle 1,232 kB with lazy voice chunks (voice-controller 11.4 kB incl. `LiveDraft`, gridwright-voice-session 6.2 kB, voice-help 5.0 kB) | frontend/src/app/features/voice/* (new live-draft.ts), core/models.ts, features/chat/composer/composer.component.ts |
| 2026-12-20 | Voice control, frontend (Gridwright Voice, [voice-control.md](../voice-control.md)): `features/voice/` — `buildScreenContext` sent as `context` with every chat message (replaces `{active_feeder, view}`) and every utterance, also in `?uiHook=1` `state().screen`; `VoiceService` (initial bundle: mode, engine, state) + lazy `VoiceController` (Gridwright Voice stream over `WS /api/v1/voice/stream` or Web Speech + `POST /voice/route`; decisions ui / chat / control / dictate / none via `applyDecision`); lazy `gridwright-voice-session` chunk (AudioWorklet from a Blob URL, ScriptProcessor fallback, 16 kHz PCM16LE `Pcm16Downsampler`); "What can I say?" popover (`@defer`). Composer: mic = voice in Command mode, Command / Dictate toggle, voice line (partial text, ✓ recognised command, engine, ?), tooltips name the engine. UI actions `set_view`, `zoom`, `open_panel`, `close_panel`, `clear_selection`, `clear_route` (view-only: no data reload); `MapCommand` `zoom` / `clear_selection` handled by the map and SLD views; store signals `findingsMinimised`, `sldSelected`, `lastStudyId`, `mapMoves`, `mapViewport`; `ChatService.send(..., {model})`; dev proxy `ws: true` | frontend/src/app/features/voice/*, core/{models,workspace.store,chat.service,api.service}.ts, core/workspace.store.spec.ts, features/chat/composer/{composer.component.ts,.css,voice-input.ts}, features/chat/ui/icon.component.ts, features/map/{map-view,findings-panel}.component.ts, features/sld/sld-view.component.ts, app.ts, proxy.conf.json |
| 2026-12-17 | Everything in the chat renders through OpenUI: new browser-built components `Message`, `Text`, `Steps`, `FollowUps`, `Meta`, `Todos`, `Activity` (`genui/chat-library.ts`, `CHAT_SCHEMAS` in `schema.ts`, kept out of the LLM prompt); `genui/chat-program.ts` writes each message's programs (steps + text, the server's cards, planner note + footer + follow-ups) and the running turn's (activity, plan, live steps). Steps look like Claude Code: status mark, type tag (Lookup, Study, Rules, Edit, Specialist...), one-line title, summary; a click opens IN (arguments) / OUT (result, "N more lines" past 6); errors start open; more than 6 steps start collapsed. A specialist's steps sit under its delegation step (live: by order; stored: `steps` on the delegation step, backend `runtime.py`) | frontend/src/app/features/genui/{chat-library,chat-program,schema,library}.ts, genui.css, features/chat/thread/{assistant-message,message-loading}.component.ts, core/models.ts, core/chat.service.ts, backend/src/gridwright/agents/runtime.py |
| 2026-12-13 | Chat box "/" menu: commands grouped by category, arrows / Enter / Tab / Escape, usage hint while typing the arguments; placeholder mentions / | features/chat/composer/composer.component.ts/.css, core/api.service.ts (`chatCommands`) |
| 2026-12-13 | Overlay labels coordination, arc flash, voltage dip, losses per year, island; map icons and labels for pv, bess, generator devices (DEVICE_ICONS) | features/map/map-view.component.ts, core/symbols.ts, features/map/device-properties.component.ts, features/map/map-stacking.ts |
| 2026-12-13 | Study overlay labels `thd` (Distortion (THD)) and `interruptions` | features/map/map-view.component.ts |
| 2026-12-12 | Overlaps fixed: the study legend starts right of the left edge tabs (44px); with findings shown it stops at 60 % of the map height - 108px and the findings panel never rises above 60 % - 36px, so the two share the left column; the findings panel rises above the open bottom toolbar (`section.lifted`, back down when the toolbar is folded) | features/map/map-view.component.css, features/map/findings-panel.component.ts |
| 2026-12-12 | Study legend shows the result table (`study-table`, rows fly to and outline their element); overlays switch at a level they exist at; many-of-a-kind marker labels only from zoom 16 | core/models.ts (`StudyTable`), core/workspace.store.ts (`studyTable`, `showStudyRow`), features/map/map-view.component.ts/.css |
| 2026-12-12 | Gridwright Study overlays: UI actions `show_overlay` / `clear_overlay` (`WorkspaceStore.showStudyOverlay`), source `gridplan-study` and layers `gridplan-study-sections/-points/-markers/-labels`, legend with overlay and load-level chips (`data-testid=study-legend`), study violations in the findings panel, `?uiHook=1` exposes `window.gridplanUi` | core/models.ts, core/api.service.ts, core/workspace.store.ts, features/map/map-view.component.ts/.css, app.ts |
| 2026-10-12 | Generative UI in assistant answers with OpenUI (ADR 0006) | `features/genui/*`, `scripts/genui-prompt.mts` |
| 2026-10-14 | Chat restructured along OpenUI's AgentInterface; photo attachments (ADR 0008) | `features/chat/**`, `core/image.ts` |
| 2026-10-15 | Hand-drawn SLD upload and review panels (ADR 0010) | `features/sketch/*`, `WorkspaceStore.sketchJob` |
| 2026-10-19 | Flow documented | — |
| 2026-10-28 | Schematic view = SLD document on a JointJS canvas (`features/sld/`, lazy chunk, `sld.css`), `WorkspaceStore.sldVersion`, map hidden and map controls not rendered in the schematic view; sketch review pane on the same canvas | `features/sld/*`, `map-view.component.*`, `workspace.store.ts`, `api.service.ts`, `models.ts`, `angular.json`, `features/sketch/*` |
| 2026-10-29 | Network Hierarchy panel with per-view selections; several feeders on the map and the SLD canvas; chat collapses to the right (`App` grid `.full`, `.chat-tab`, thread-header button); equipment picker scrolls only its own list ([25](25-network-hierarchy-view-selection.md)) | `layers-panel.component.ts`, `workspace.store.ts`, `map-view.component.ts`, `features/sld/*`, `app.ts`, `thread-header.component.ts`, `equipment-picker.component.ts` |
| 2026-11-12 | JointJS replaced by `ngx-sldeditor` (library project `projects/ngx-sldeditor`, path alias, lazy via `@defer`); editor + viewer panes; `features/properties/` shared form; `store.networkChanged` / `networkVersion` / `propertiesSheet`; `scripts/ng-run.mjs`; `@joint/core` and `sld.css` removed ([24](24-sld-diagram.md), [26](26-sld-editor-angular.md)) | `angular.json`, `tsconfig*.json`, `package.json`, `features/sld/*`, `features/properties/*`, `features/map/*`, `features/sketch/*`, `core/*` |
| 2026-11-13 | Network hierarchy docked as a collapsible left panel in `App` (grid column 320 px, `store.hierarchyCollapsed`, `localStorage['gridplan.hierarchyCollapsed']`, left `.edge-tab`); both edge tabs vertically centred so they no longer overlap the tool column or the editor's bars; network tools rail removed, Undo/Validate in the map's control column | `app.ts`, `core/workspace.store.ts`, `features/map/map-view.component.ts`, `features/map/layers-panel.component.ts` |
| 2026-11-13 | Left drawer `app-side-drawer` (tabs Hierarchy / Properties; drag-resizable 280 px–60 % of the window, `gridplan.drawerWidth`; collapses to an edge tab) replaces the floating device sheet; a map selection opens it on Properties; SLD editor without top bar: Export/Undo/Auto layout in its bottom toolbar (`sldToolbarEnd` slot), feeder and save state in the footer (`store.sldStatus`); map network tools back as `app-map-toolbar` (SLD-toolbar style, opened from a bottom "Tools" chip; Undo there); Map settings: OpenStreetMap raster default, Satellite, basemap brightness, symbol size, nodes, scale bar, rotate/tilt (persisted `gridplan.mapSettings`); hierarchy chevrons as SVG | `features/shell/side-drawer.component.ts`, `features/map/{map-toolbar,map-settings,map-stacking}.ts`, `map-view.component.*`, `layers-panel.component.ts`, `features/sld/sld-view.component.ts`, `app.ts`, `core/workspace.store.ts` |
| 2026-11-13 | Left drawer tabs Network / Library / Properties: in the Schematic view the editor's library and properties panels are docked there (`features.floatingPanels: false`; `SldLibraryPopover` / `SldRightPanel` with `docked`, rendered by `app-editor-panel` with the editor's injector, `@defer`); the Place tool and an SLD selection open those tabs; collapsed drawer shows two chips (Network, Properties); map toolbar rebuilt from the editor's `SldToolbarButton` / `SldUpwardPopover` (deferred; hint pill above it); map tools end when leaving the map | `features/shell/{side-drawer,editor-panel}.component.ts`, `features/map/map-toolbar.component.ts`, `features/sld/sld-view.component.ts`, `app.ts`, `core/workspace.store.ts`, `frontend/projects/ngx-sldeditor/src/lib/ui/{panels/right-panel,panels/library-popover,editor/sld-editor.component,config}.ts`, `public-api.ts` |
| 2026-11-13 | Map toolbars = the SLD's: bottom bar always shown (Select V, Pan H, Busbar B, Junction J, Place P, Wire W, Export, Undo; hint pill) mapped to map tools (`store.mapPan`, `store.mapPlacing`), Place opens the map Library (`app-map-library`) in the drawer; bottom-right view bar (zoom −/level/+, fit feeder, labels, checks) replaces the zoom buttons; tool column moved to the top, compass smaller; Tools chip removed | `features/map/{map-toolbar,map-view-toolbar,map-library}.component.ts`, `map-view.component.*`, `features/shell/side-drawer.component.ts`, `core/workspace.store.ts` |
| 2026-11-13 | Map Library = the SLD editor's library panel (`SldLibraryPopover` docked over a private editor store, same categories/symbols/search as the Schematic view, `@defer`), limited to symbols with a map tool (`MAP_TOOL_OF_KIND`); picking one arms that map tool; line types (Wire tool) and the armed tool's equipment below it | `features/map/map-library.component.ts`, `features/shell/side-drawer.component.ts` |
| 2026-11-13 | Map Library identical to the Schematic one (same `EDITOR_CONFIG`, all 40 entries); symbols without a map device report "drawing only"; line-type and equipment sections removed (Wire draws a 3-phase cable; equipment from the tool's default, changeable in Properties) | `features/map/map-library.component.ts` |
| 2026-11-13 | Validation findings: clicking one highlights what it names — on the map a severity-coloured glow on lines and a ring around the drawn device symbol (follows device drops), zoom up to 19; in the Schematic view the items are selected and framed (`findingRefs`: conductors map to their section); the clicked finding stays marked | `features/map/findings-panel.component.ts`, `map-view.component.ts`, `features/sld/sld-view.component.ts`, `core/workspace.store.ts` |
| 2026-11-13 | Several SLD feeders: one open in the editor, the others as feeder chips at the top (click opens, × unticks) instead of viewer panes; left-edge chips: Network always, Library while placing, Properties while something is selected; map bottom bar centred left of the view bar, icons only when narrow; app-wide styled tooltips for every `title` (`core/tooltips.ts`, `.app-tip` in styles.css; `[data-tip-pos=left]` opens them to the left) | `features/sld/sld-view.component.ts`, `app.ts`, `features/map/map-toolbar.component.ts`, `core/tooltips.ts`, `styles.css`, `core/workspace.store.ts` |
| 2026-11-13 | Re-centre button in the tool column (map: active feeder / ticked feeders / default city view, north up; SLD: fit the open diagram via `sldFocus`); bottom toolbar of both views folds into a "Tools" chip (`store.toolbarCollapsed`, persisted; SLD via editor `toolRail`/`statusBar` features); drawer tabs Library / Properties only while placing / selecting (`store.placingNow` / `selectingNow`, shared with the edge chips); footer stays on one line (names shorten with an ellipsis) | `map-view.component.*`, `map-toolbar.component.ts`, `sld-view.component.ts`, `side-drawer.component.ts`, `app.ts`, `core/workspace.store.ts` |
| 2026-11-13 | Several SLD feeders: the top row of chips replaced by one "SLDs · N" chip at the left edge (below the search) opening a strip of small read-only previews (`<sld-viewer>` thumbnails) one after another; click a preview to open it in the editor, × unticks it. Chat: model picker, live dictation, checkpoints before the answer, follow-ups; the Assistant edge tab shows a spinner while working and a badge for an unread answer | `features/sld/sld-view.component.ts`, `features/chat/*`, `app.ts`, `core/chat.service.ts` |
| 2026-11-13 | SLD strip previews are light stand-in pictures (an SVG busbar with 2–5 drops varied by the feeder code) instead of rendered `<sld-viewer>` diagrams, and only the feeder open in the editor is fetched (`load([editing])`); others load when opened | `features/sld/sld-view.component.ts` |
| 2026-11-13 | Map-only controls hidden in the Schematic view: Reset rotation and tilt, Go to my location, Map settings (and its panel); the tool column there keeps Re-centre, Import an SLD and Validate | `features/map/map-view.component.ts` |
| 2026-11-13 | Left-edge chips (Network, Library, Properties, and "SLDs · N" in the Schematic view, now in `app.ts` with `store.sldStripOpen`) sit at the top of the left edge below the search instead of the middle; the folded "Tools" chip is centred on the view (map and Schematic), moving left only as far as needed to clear the zoom bar when the view is narrow | `app.ts`, `core/workspace.store.ts`, `features/sld/sld-view.component.ts`, `features/map/map-toolbar.component.ts` |
| 2026-11-15 | Export menus: map toolbar Export = Map image, GeoJSON, Network file (.nahb), Import a .nahb file; Schematic toolbar gets a `.nahb` menu (export, import). Exports cover the open feeder, else every ticked feeder of the view (`store.exportFeeders`); GeoJSON of several feeders is one FeatureCollection (before: the item was disabled with no open feeder but looked enabled). Import accepts `.nahb` only, asks before replacing existing feeders (`overwrite=true`), refreshes the hierarchy (`store.importNahbFile`) | `features/map/map-toolbar.component.ts`, `features/sld/sld-view.component.ts`, `core/workspace.store.ts`, `core/api.service.ts` |
| 2026-11-15 | Schematic toolbar: the library's Export menu and the app's `.nahb` menu merged into one Export menu (SVG, PNG 2×, DXF of the drawing via `SldEditorApi.download*`, file named `<feeder>-sld.<ext>`; Network file (.nahb); Import a .nahb file). `<sld-export-menu>` is no longer used by the app; test ids `sld-export`, `export-svg|png|dxf|nahb`, `import-nahb` | `frontend/src/app/features/sld/sld-view.component.ts` |
| 2026-11-15 | Search box no longer overlaps the left edge chips: `WorkspaceStore.searchOpen` (was local to the map view) moves `.edge-chips` down (`below-search`, top 116px) while the search is open, and `.top-left` is above the chips (z-index 32) so the results list covers them | `core/workspace.store.ts`, `app.ts`, `features/map/map-view.component.{ts,css}` |
| 2026-12-07 | Model menu: a **Built-in** group with "Built-in planner" (badge BP, rule-based, no AI model); the fallback note on an answer shows only when the planner stood in for a failed model | `features/chat/composer/model-menu.component.ts`, `features/chat/thread/assistant-message.component.ts`, `features/chat/composer/agent-graph.component.ts` |
| 2026-11-15 | Map toolbar centred on the whole map (was centred in the room left of the view bar): host grid `minmax(0,1fr) auto minmax(336px,1fr)`, so it only moves left when the map is too narrow to clear the view bar | `features/map/map-toolbar.component.ts` |
