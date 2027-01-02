# 3D view (Gridwright 3D)

> Part of the [flow docs](README.md). Last verified against the code: 2026-12-28.

## 1. What it does

The button **3D** beside Map and Schematic shows the ticked feeders as they stand in the street: poles at their height on
real ground, conductors with their sag, transformers and switches on their poles, the substation yard and the
high-voltage towers. A click opens the same properties as on the map, a study colours the conductors like the map, and
**Assumptions** lists every value that is not in the data.

**Clearances** measures how far the conductors are from the ground, streets and buildings when they are hottest, and
says what would help where they are too close. The assistant can do the same.

**Captures** shows real places under the model as they were photographed (Gaussian splats). How they are made is in the
[guide](../../gridwright-3d/docs/captures.md).

The geometry is made by the separate service [`gridwright-3d/`](../../gridwright-3d/README.md) (port 8097). Without it there is no 3D
button and everything else works. Why the view is built this way: [ADR 0019](../adr/0019-3d-view-own-layer-in-maplibre.md); captures:
[ADR 0020](../adr/0020-captures-as-gaussian-splats.md).

## 2. Entry points

| Trigger | Where | Calls |
|---|---|---|
| Button "3D" (shown when `GET /api/v1/meta` says `scenes: true`) | [map-view.component.ts](../../frontend/src/app/features/map/map-view.component.ts) | `WorkspaceStore.setView('geo', null, true)` |
| Buttons "Clearances", "Assumptions" and "Captures" in the 3D view | same | `togglePanel()` |
| "Show … in 3D" in the chat | tool `change_view` with `view: "3d"` ([tools.py](../../backend/src/gridwright/agents/tools.py)) | UI action `focus_feeder` |
| "Check the clearances of …", `/clearances [feeder]` | tool `check_clearances` | UI actions `focus_feeder`, `show_clearances` |
| Card button "See in 3D", `/overlay <study> [name] 3d` | tool `show_study_overlay` with `view: "3d"` | UI action `show_overlay` |
| `POST /api/v1/scenes` and the other routes of [scenes.py](../../backend/src/gridwright/api/v1/scenes.py) | any client | the service |
| `/api/v1/captures` and its routes in [captures.py](../../backend/src/gridwright/api/v1/captures.py) | any client | the service |
| `gridwright demo-network` | [demo.py](../../backend/src/gridwright/demo.py) | writes the made-up network for the example capture |
| `gridwright-3d serve \| build \| parts \| capture` | [cli.py](../../gridwright-3d/src/gridwright_3d/cli.py) | the service without the app |

## 3. Flow at a glance

```mermaid
sequenceDiagram
    participant U as User
    participant V as SceneViewComponent
    participant A as Backend /api/v1/scenes
    participant D as Store
    participant S as gridwright-3d
    participant W as its build process
    U->>V: button 3D
    V->>A: GET /terrain, POST /scenes {feeders}
    A->>D: revision(), library()
    A->>S: GET /v1/scenes?key=hash of these
    alt the scene exists
        S-->>A: status done
    else new or changed data
        A->>D: surroundings(feeders)
        A->>S: POST /v1/scenes (networks, grid, equipment)
        S->>W: build
        S-->>A: status building, previous scene
        A-->>V: shows the previous scene, asks again
        W-->>S: tiles, element list, conductors
    end
    A-->>V: status done
    V->>A: tileset.json, parts.bin, t/*.glb (what is in view)
    V-->>U: 3D view
    U->>V: click on a transformer
    V->>V: pick, then WorkspaceStore.selected
    V-->>U: the app's properties panel
    U->>V: Clearances
    V->>A: GET /scenes/{id}/clearances
    A->>S: the same, online = not geo_offline
    S-->>V: findings by rule
```

## 4. Step-by-step walkthrough

### 4.1 Opening

1. `WorkspaceStore.setView('geo', …, true)` ([workspace.store.ts](../../frontend/src/app/core/workspace.store.ts)) sets the
   signal `threeD`. The view stays `geo`: ticks, open feeder, selection and study are shared with the 2D map. The drawing tool is put
   away, as nothing can be drawn or placed in 3D.
2. `MapViewComponent` hides its map and loads `<app-scene-view>` as a separate script
   ([scene-view.component.ts](../../frontend/src/app/features/scene3d/scene-view.component.ts)). It gets the place the 2D map shows,
   and commands for the map (`mapCommands`) go to it from now on.
3. `ngAfterViewInit()` loads MapLibre and `GET /terrain`, decides where to look (`start()`) and makes a map of its own with
   the style of [scene-map.ts](../../frontend/src/app/features/scene3d/scene-map.ts): ground, relief, buildings, buried cables, markers.
   It looks at the place the app was asked to go to, else at the selected device, else at the street on the 2D map, else at
   the nearest line.
4. `feeders()` are the ticked feeders and the open one. With more than `MAP_DETAIL_LIMIT` (20) it is only the open one.
5. When the view closes, it hands its camera back (`mapCommands` `look`), and the 2D map goes on from there.

### 4.2 Finding or building the scene

6. `refresh()` calls `SceneApi.open()`: `POST /api/v1/scenes?wait=1`, then `GET /scenes/{id}?wait=10` until it is finished.
7. `SceneClient.open()` ([gridwright_3d_client.py](../../backend/src/gridwright/services/gridwright_3d_client.py)) makes a key from
   `store.revision()`, the sorted feeders and the equipment library, and asks the service for the scene of that key. If it exists,
   no network is read.
8. Otherwise `payload()` reads the feeders and what stands around them in one go: `store.surroundings()` gives their
   low-voltage lines, substations, passing high-voltage lines and all poles (`GridModel.around`,
   [grid.py](../../backend/src/gridwright/domain/grid.py)). **Loads and customers are not sent.** Of the library, only equipment
   that is used goes along.
9. The service checks the request and gives it an id made from its content, the rules and the elevation model. It builds in a process of
   its own ([jobs.py](../../gridwright-3d/src/gridwright_3d/jobs.py)): `build_scene` → `cut` → `store.save`.
   The [README of the service](../../gridwright-3d/README.md#layout) says which module does what.
10. Meanwhile the answer names the last scene of the same feeders (`previous`), and the browser itself remembers the one it
    showed last (`SceneSettings.last`), as the answer to an order takes some seconds. `meanwhile()` shows it with the note "Updating the
    3D view with the latest changes…".
11. An edit, an undo or another tick runs `refresh()` again. The old scene stays on screen until the new one has loaded.

### 4.3 Drawing

12. `SceneLayer` ([scene-layer.ts](../../frontend/src/app/features/scene3d/engine/scene-layer.ts)) is a custom layer of the map,
    written in WebGL 2. In every frame, `choose()` takes the tiles in view: coarse ones far away, detailed ones near, none beyond
    6 km. Missing tiles are loaded nearest first, 8 at a time.
13. The backend passes the files on without unpacking them (`SceneClient.file`). They never change, so the browser keeps them.
14. Buried cables, study values, markers and the route of a proposal are map layers (`groundLines()`), as they lie on the
    ground.

### 4.4 Pointing, clicking, studies

15. `SceneLayer.pick()` draws the elements around the pointer once more with their numbers as colours and reads the number
    back. What the ground or a building hides cannot be hit.
16. `choose()` turns the element into the app's selection: a device or section becomes `store.selected`, so the usual
    properties open. A pole or low-voltage line, which the app has no properties for, opens the panel of the 3D view with
    `GET /scenes/{id}/elements/{kind}/{id}`: its sizes and the rule behind each assumed one.
17. While a study is shown, `studyColours()` ([elements.ts](../../frontend/src/app/features/scene3d/elements.ts)) gives each
    element the colour of the legend, by the same ids as on the map. The colours of the phases are off meanwhile.

### 4.5 Clearance check

18. The panel ([scene-clearances.component.ts](../../frontend/src/app/features/scene3d/scene-clearances.component.ts)) asks for
    the report of the open feeder, or of all shown feeders, and then for 25 findings of a rule at a time.
19. The service ([clearance.py](../../gridwright-3d/src/gridwright_3d/clearance.py)) takes each conductor at its greatest
    sag, compares it with the elevation model and with streets and buildings from OpenStreetMap tiles
    ([surroundings.py](../../gridwright-3d/src/gridwright_3d/surroundings.py)), and keeps the report with the scene.
20. `measure()` flies beside the span and shows a measure from the ground to the conductor (blue) and on to where it should
    be (red).
21. In the chat, `check_clearances` first gets a scene in which all feeders on the same poles are present
    (`SceneClient.around`), because their lines decide how high the asked feeder hangs. It takes the scene on screen if that
    has them all, waits up to 25 s, gives the model the numbers and the two worst places of each rule, shows a card and
    opens the 3D view at the findings.

### 4.6 Captures

22. When the view opens, `Captures.load()` ([captures.ts](../../frontend/src/app/features/scene3d/captures.ts)) reads the list. Only
    if one has its place does `CaptureLayer`
    ([capture-layer.ts](../../frontend/src/app/features/scene3d/engine/capture-layer.ts)) join the map, below the model; it takes
    80 MB on the graphics card.
23. In every frame `choose()` picks the tiles that show most within the number of splats this device can draw: one million while the
    camera rests, 120,000 to a million while it moves, told from the time that frames take. A worker (`splat-tiles.ts`) reads tiles
    and sorts the splats, farthest first.
24. The splats are drawn into a picture of their own, which is laid over the map. While the camera moves it can be smaller than
    the screen; when it rests, it is made once in full size.
25. **Adding** (`Captures.add()`): the browser asks `/captures/room`, sends the file with its progress, and asks for the state
    until the import is done. The backend passes the file on piece by piece and never holds it as a whole.
26. **Placing** (`Captures.place()`, `look()`, `match()`): a click in the photographs asks the worker where the ray meets the
    surface (`meet()`); the next click takes the place of the element under the pointer (`GET /scenes/{id}/elements/…`), or that on the
    map. After every point the service says with `save=false` where the capture would lie and how far each point is off, and the layer
    moves it there. Only "Save this place" stores it.
27. A saved place changes the elevation model. `standOn()` then puts the new ground under the map and orders the scene anew, so
    poles stand on the photographed street. The camera stays.
28. Buildings of the map are left out where a capture shows the real ones (`buildingsFilter()`), and who made the captures is named in
    the corner of the map (`creditsOf()`).

## 5. Data contracts

- Scene request, answers and errors of the service: [`api.md`](../../gridwright-3d/docs/api.md) and
  [`scene-request.schema.json`](../../gridwright-3d/docs/contracts/scene-request.schema.json).
- Tiles: 3D Tiles 1.1 with glTF, [`tiles.md`](../../gridwright-3d/docs/tiles.md).

Routes of the app, all under `/api/v1`:

| Route | Answer |
|---|---|
| `POST /scenes?wait=` with `{"feeders": ["…"]}`, 1 to 50 | State of the scene: `id`, `status`, `bounds`, `counts`, `not_drawn`, `previous` |
| `GET /scenes/{id}?wait=` | The same |
| `GET /scenes/{id}/tileset.json`, `/parts.bin`, `/t/{name}` | Files of the scene |
| `GET /scenes/{id}/elements/{kind}/{id}?feeder=` | Sizes of an element, `derived` rules |
| `GET /scenes/{id}/assumptions[/{rule}]` | Rules that filled gaps, and the elements they were used for |
| `GET /scenes/{id}/clearances?feeder=&rule=&offset=&limit=` | Clearance report |
| `GET /scenes/credits` | Whom to name |
| `GET /terrain`, `/terrain/{z}/{x}/{y}.png` | Elevation tiles; 404 without an elevation model |
| `GET`, `POST /captures`, `GET /captures/room?bytes=` | All captures; add one, its file as the body; whether it would fit |
| `GET`, `PATCH`, `DELETE /captures/{id}`, `PUT /captures/{id}/placement?save=` | One capture: state, name and credit, place |
| `GET /captures/{id}/tileset.json`, `/captures/{id}/t/{name}` | Its files |

UI actions: `focus_feeder`, `set_view` and `show_overlay` take `view: "3d"`; new is
`{"type": "show_clearances", "feeder": "…"}`. Map commands: `look` (camera handed back) and `clearances` (open the panel).

New in the store interface ([base.py](../../backend/src/gridwright/store/base.py)): `revision()`, `surroundings(feeders)`
and `sharing_poles(feeder)`.

## 6. State, persistence and side effects

- The network is never changed.
- Scenes and clearance reports lie in the service's cache (`~/.cache/gridwright-3d`), the 30 opened last. They can be deleted at any
  time.
- `revision()` changes with every edit. Saving equipment or the grid raises the version of all feeders for that
  (`mark_feeders_changed`), so no old scene is shown afterwards.
- Captures lie in the service's folder `~/.gridwright-3d/captures` with their files. This is not a cache, and not in the app's database or
  backups. Every user of the app sees them and can add, place and delete them.
- The browser keeps tiles in its cache. Buildings, low-voltage lines and phase colours stay as chosen until the page is
  reloaded (`SceneSettings`).
- For the clearance check, the service fetches map tiles of the area from the internet and keeps them for 30 days.
  `GRIDWRIGHT_GEO_OFFLINE` switches that off for this app.

## 7. Errors, edge cases and fallbacks

| Case | What happens |
|---|---|
| `GRIDWRIGHT_SCENE_URL` not set | No 3D button; the tools answer that the 3D view is not available |
| Service not running | Note "The 3D service is not reachable at …" with "Try again" |
| No elevation model | Flat ground at height 0; `GET /terrain` answers 404 |
| Building the scene failed | The service's message with "Try again" |
| Too many feeders ticked, none open | Note to open one or tick at most 20 |
| Feeder without coordinates (diagram only) | Not shown in 3D; the ticks of the map decide |
| Service stopped while it was building | The scene is `failed` with `interrupted`; opening it again builds it |
| A tile cannot be loaded | Asked for twice more, then the note |
| Browser without WebGL 2, graphics card reset | A note; Map and back opens the view again |
| Scene not finished within 25 s in the chat | The tool says so and asks to try again in a minute |
| Capture larger than allowed, or the disk is full | Said before the file is sent |
| File without splats, or damaged | The capture is `failed` with the reason; "Remove" takes it off the list |
| Service stopped during an import | `failed` with `interrupted`: add it again |
| Click where the photographs show nothing | A note; click again |
| A point more than 0.3 m from where the others put it | It is marked, and the panel asks whether it is the same thing |
| No map tiles for the clearance check | Only the ground is checked, and the report and card say so |

A clearance finding says where to look, not that something is wrong. What it rests on is described in the
[service's README](../../gridwright-3d/README.md#clearance-check).

## 8. Configuration

| Setting | Default | Meaning |
|---|---|---|
| `GRIDWRIGHT_SCENE_URL` | none | Address of the service, e.g. `http://127.0.0.1:8097`; `start.ps1` sets it |
| `GRIDWRIGHT_SCENE_API_KEY` | none | Its key, if it has one |
| `GRIDWRIGHT_SCENE_TIMEOUT_SECONDS` | `60` | Per call; the clearance check has 300 s |

The service has its own settings ([api.md](../../gridwright-3d/docs/api.md#settings)); the most important is
`GRIDWRIGHT_3D_TERRAIN_DIR`, the folder with the elevation model. `start.ps1` starts the service (`-No3D` leaves it out,
`-ScenePort` moves it).

## 9. Tests

| Tests | What they check |
|---|---|
| `gridwright-3d/tests` | Every rule of construction, sag against the standards' tables, tiles, terrain, clearances, HTTP API, contract; made-up street "Riverside" |
| `gridwright-3d/tests/test_captures.py`, `test_capture_make.py` | File formats, up, ground, edge, tiles, place and errors, HTTP API; the steps from photos with stand-ins for COLMAP and Brush |
| `backend/tests/unit/test_demo.py` | The network for the example capture |
| `backend/tests/unit/test_scenes.py` | What is sent and what is not, keys, passing files on, errors, the assistant's check and which questions start it |
| `backend/tests/integration/test_postgres.py`, `unit/test_grid_model.py` | `surroundings`, `sharing_poles`, `revision` in both stores |
| `frontend/src/app/features/scene3d/**/*.spec.ts` | Reading tiles, camera mathematics, choosing tiles, picking, panels, opening and closing; reading, sorting and pointing at splats, adding and placing captures. **The drawing of the splats has no automatic test** |

```bash
cd gridwright-3d && uv run pytest -q
cd backend && uv run pytest -q tests/unit/test_scenes.py
cd frontend && npx ng test --watch=false --include 'src/app/features/scene3d/**/*.spec.ts'
```

## 10. How to extend or change this flow

- **How something is built** (heights, distances, sag): `gridwright-3d/defaults/construction.yaml`, with its source.
- **A new shape**: a function in `gridwright-3d/src/gridwright_3d/parts/` and an entry in `assets/library.yaml`.
- **More data in a scene**: `model.py` of the service, then `NETWORK_FIELDS` or `GRID_FIELDS` in `gridwright_3d_client.py`.
- **Tile format**: `tiles.py` and `engine/glb.ts` together, then `SCENE_FORMAT` and the browser's test file
  ([README](../../gridwright-3d/README.md#develop)).
- **Tiles of captures**: `captures/tiles.py` and `engine/splat-tiles.ts` together, then `CAPTURE_FORMAT`.
- **How much of a capture is drawn**: `LEVELS` and `AT_REST` in `capture-layer.ts`.
- **A new clearance rule**: `clearances` in `construction.yaml`; for something else than streets and buildings also
  `surroundings.py`.
- **A new map layer in 3D**: `sceneStyle()`. Read the list of MapLibre's traps in
  [ADR 0019](../adr/0019-3d-view-own-layer-in-maplibre.md#what-to-know-about-maplibre-5-when-changing-the-view) first.

## 11. Change history

| Date | Change | Files |
|---|---|---|
| 2026-12-28 | Captures of real places: adding, placing with matched points, drawing under the model; shorter names of the buttons; `demo-network` | `gridwright-3d/src/gridwright_3d/captures/`, `features/scene3d/captures.ts`, `scene-captures.component.ts`, `capture-placing.component.ts`, `engine/capture-layer.ts`, `engine/splat-*.ts`, `api/v1/captures.py`, `demo.py` |
| 2026-12-27 | Created: the service `gridwright-3d`, the 3D view, study colours in 3D, clearance check with suggestions, planned feeders in 3D | `gridwright-3d/`, `frontend/src/app/features/scene3d/`, `api/v1/scenes.py`, `services/gridwright_3d_client.py`, `agents/tools.py` |
