# ADR 0019: the 3D view is an own layer in MapLibre, fed with 3D Tiles

Status: accepted (2026-12-27). Carries out the [plan for Gridwright 3D](../gridwright-3d-plan.md), phases 0 to 4.

## Context
The network has what a 3D view needs: places and heights of poles, which pole holds which span, phases, devices
([ADR 0017](0017-cim-grid-model-and-bdgd-import.md)). Something has to turn that into geometry, and something has to draw
it in the browser: 21,000 poles, 83,000 conductors and 120,000 parts for one substation, on office computers without a
strong graphics card, and with the same selection, study colours and camera as the 2D map.

The plan proposed MapLibre with three.js, joined by `maplibre-gl-three`, with CesiumJS as the fallback. The trial changed
that: `maplibre-gl-three` needs MapLibre 6, and the app has 5.24.

## Decision
- **A service makes the scenes.** `gridwright-3d` is a connector like Study ([connectors.md](../connectors.md)): no access to the
  database, no shared code. The backend sends the feeders and the grid around them and passes the results on, so the
  browser talks only to the app.
- **The format is 3D Tiles 1.1 with glTF.** Repeated shapes are instances, and every shape carries the id of its element
  ([tiles.md](../../gridwright-3d/docs/tiles.md)). The viewer can be replaced without touching the service.
- **The viewer is a custom layer in a MapLibre map**, written directly in WebGL 2: about 1,100 lines in
  `frontend/src/app/features/scene3d/engine`, without a new dependency. It draws two things, shapes and conductors, each also
  in a version that draws element numbers for picking. Study colours, selection and pointer are one small texture.
- **The 3D view is a map of its own**, not a mode of the 2D map. It opens at the same place and hands its camera back. The
  2D map keeps its many layers and needs no terrain.
- **A scene is found by what it was made from.** The backend asks with a hash of the store's revision, the feeders and the
  equipment library, so an unchanged network is neither read nor built again. While a new scene is built, the last one of the
  same feeders is shown.
- **What is derived is listed.** Construction rules are data with sources (`defaults/construction.yaml`); each value that
  does not come from the network names its rule. The clearance check uses the same file.

### Measured
The same tiles of 16 feeders on the project's computer (Intel i5-10310U, Intel UHD graphics), 2026-12-26 and -27:

| | Own layer in MapLibre 5.24 | CesiumJS 1.148 |
|---|---|---|
| Time per picture | 17 to 29 ms, most of it MapLibre's ground | 5 to 18 ms |
| Everything in view loaded | 3 to 4 s | 5 to 20 s |
| Element under the pointer | 24 ms | 10 ms, the first time 1.3 s |
| Script to download | 69 KB more, only when 3D is opened | 6.1 MB |

In the finished app at this computer's own screen size (1366 × 768, all feeders of the substation): 11 to 24 ms per picture
with the side panels open, 19 to 33 ms without them. The one place above that is the first flat look over the whole town at
full width, 46 ms while its ground is still being painted. A scene that was built before shows after 0.7 s and is complete
after 2 s. Its first build takes 50 s.

## Alternatives considered
- **MapLibre with three.js.** Without the bridge, three.js only offers what the layer needs least: materials, lights and a
  scene graph. Conductors with a real thickness, picking by number and colours per element would still be own shaders.
- **CesiumJS.** The fastest per picture, and splats and ellipsoidal terrain are built in. But it would be a second map engine:
  base maps, study legends, markers, routes and interactions built and kept twice. It opens the scenes unchanged, so it
  stays the way out.
- **deck.gl.** Its layers do not lie on MapLibre's terrain.
- **Geometry made in the browser.** No service needed, but every client would load 20 MB of network data and repeat
  17 s of work, and construction rules would be code in the viewer.

## Consequences
- The layer is own code, tested with a made-up street that the service's tests write (`engine/fixtures/riverside.json`). A
  change of the tile format needs that file made again; a test says so.
- `followGround()` and `compareLess()` in `scene-map.ts` repair faults of MapLibre 5 through fields that are not public. Check
  them at every MapLibre upgrade; without these fields they do nothing.
- Splats (phase 5) got a layer of their own, with a sorting worker ([ADR 0020](0020-captures-as-gaussian-splats.md)).

### What to know about MapLibre 5 when changing the view
Found by measuring; each point costs a multiple of the frame time or leaves the camera in the wrong place when ignored.

- **Ground layers in one run.** With terrain, MapLibre paints each run of ground layers into textures of its own, one per
  ground tile, and keeps 30 of them. A point or label layer between ground layers starts a new run. With more than 30, all are
  painted again in every frame.
- **Fewer ground tiles towards the horizon:** `setSourceTileLodParams(14, 3)`. It applies only to sources that exist, so it is
  called in `style.load`.
- **Comparing tiles.** To paint the ground, MapLibre compares every tile of every source with every ground tile in each
  picture, and copies the tile before it looks whether the two overlap: 10 ms where much is in view. `compareLess()` shows it
  only those that do.
- **The relief has its own elevation source.** If it shares that of the terrain and is hidden, the ground is painted again
  without end.
- **One GeoJSON source** for all lines and points: every source costs time in every frame.
- **Buildings** (`fill-extrusion`): opaque, so they are drawn in one pass. They stand on the ground at the middle of their
  polygon. Tiles below zoom 14 have no heights, hence `minzoom: 14` at the source.
- **Depth.** Layers after the scene are drawn over it without a depth test. At the start of the scene layer, the depth of
  ground and buildings can be copied (`blitFramebuffer`): picking uses that to skip what is hidden.
- **Flights.** After a flight the camera keeps the height of the ground it started with, until `_elevationFreeze` is taken
  back. Places more than 10 km away are shown at once instead of by a flight, as their elevation is not loaded yet.
- `load` waits for all pictures of the ground, `style.load` does not. `setTerrain(null)` in a running map hangs it.
