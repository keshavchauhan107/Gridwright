# ADR 0020: captures are Gaussian splats in 3D Tiles, drawn by our own layer below the model

Status: accepted (2026-12-28). Carries out phase 5 of the [plan for Gridwright 3D](../gridwright-3d-plan.md).

## Context
Planners want to see what the network's data does not have: trees, façades, access. Gaussian splats show a place from every
side and are made from ordinary photos. ADR 0019 left open whether the layer in MapLibre can draw them or whether this needs
CesiumJS, and the plan expected a computer with an NVIDIA graphics card for making them.

A splat file is not ready to be shown: its axes and its size are arbitrary, half of it is dirt around the place, an outdoor
scene has four million splats, and the project's computer (Intel UHD graphics) can draw about one million at rest.

## Decision
- **The layer draws them itself**, in WebGL 2 and without a new library: `CaptureLayer` beside `SceneLayer`. The splats go
  into a picture of their own, which is laid over the ground, and the model is drawn on top. So the picture can be small while the
  camera moves, and is made only once when it rests. A worker sorts them.
- **The format is 3D Tiles with `KHR_gaussian_splatting`**, as in the plan. Coarse tiles hold merged splats, weighted by how
  much light of each one reaches the eye.
- **The service does everything that needs numbers**: upright, edge, ground, tiles, place and its errors. The browser only
  says what was clicked.
- **Only the colour that is the same from all sides is kept**, as the mean over views from above. Files are several times
  smaller, and coarse tiles can be merged correctly. Moving reflections are lost.
- **A place is judged by the other points.** For each point, the app shows how far it is from where the others would put the
  capture. The usual error of a fit looks too good with four or five points.
- **The ground of a capture becomes part of the elevation model.** Otherwise poles would float above or sink into the
  photographed street, as the elevation model is some metres off near trees and houses.
- **`capture make` runs COLMAP and Brush**, which the user installs. Brush trains on graphics cards of any make, so no
  NVIDIA card is needed. The place comes from the GPS of the photos by an own fit that ignores positions that are far off.
- **The demonstration is fetched, not shipped**: 73 MB, CC BY 4.0, with its hash in `assets/demo-capture.yaml`. The network
  for it is made by a command, because `.nahb` files are sealed with the key of each installation.

### Measured
On the project's computer (Intel i5-10310U, Intel UHD graphics, 1366 × 768), 2026-12-27 and -28, with 4.1 million splats:

| | |
|---|---|
| Import | 110 s by command, 167 s while the app is used |
| Time per picture while the camera moves | 25 to 39 ms; the picture is made smaller until it is fast enough |
| Tiles | 219 MB, of which a view loads up to 120 tiles |
| Up direction found | within 0.45° in copies of the capture that were turned anyhow |
| Place from five points clicked in the app | each within 0.11 m of where the other four put it (goal: 0.3 m) |

The reference points were measured in photos of the same survey from which the capture was not made.

## Alternatives considered
- **CesiumJS** draws splats with level of detail, but would be a second map engine (ADR 0019).
- **Spark, or the splat plugin of 3DTilesRendererJS**, need three.js, and a bridge from it to MapLibre 5.
- **`gsplat` / Nerfstudio** for training: good and Apache-2.0, but they need CUDA. Their results can be added as PLY.
- **Photo mesh instead of splats** (OpenDroneMap): better for measuring, worse for poles, trees and wires, and AGPL as a
  separate program. Nothing here stands in its way.
- **Placing by GPS alone**: consumer drones are metres off.

## Consequences
- About 1,150 more lines of own code in the viewer's engine. The parts without a graphics card are unit-tested; the drawing itself
  was checked in the running app, not by automatic tests.
- `CAPTURE_FORMAT` has to be raised when the same file gives other tiles, and captures then have to be added again.
- Captures are the first data that the service keeps for good. They are not in the app's database or backups.
- Whether people and number plates are blurred, and whether the owner agreed, is up to whoever adds a capture
  ([guide](../../gridwright-3d/docs/captures.md#before-you-take-photos)).
