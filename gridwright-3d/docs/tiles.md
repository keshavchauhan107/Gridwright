# The scene as 3D Tiles

A scene is a tree of [3D Tiles 1.1](https://docs.ogc.org/cs/22-025r4/22-025r4.html): `tileset.json`, one glTF 2.0 file (GLB)
per tile, and one file with the shapes all tiles share. Any viewer of 3D Tiles can show it. This page describes what a
viewer needs beyond the standard; the app's own reader is
[`frontend/src/app/features/scene3d/engine`](../../frontend/src/app/features/scene3d/engine).

```
tileset.json
parts.bin                 the shapes, once each
t/16-{x}-{y}.glb          coarse tile
t/17-{x}-{y}.glb          fine tile
```

## Two levels

| | Coarse | Fine |
|---|---|---|
| Area | A Web Mercator tile of zoom 16, about 600 m | A quarter of it, zoom 17 |
| Poles | Upright lines | Shapes in full detail |
| Devices | Simple boxes | Shapes in full detail |
| Conductors | Lines that follow the sag to 30 cm; of low-voltage wires above each other, only one | Lines that follow the sag to 1.5 cm |
| Insulators, spacers, leads | – | Shapes and lines |
| Drawing | One call for shapes, one for lines | One call per kind of shape, one for lines |

Fine tiles replace a coarse one (`refine: REPLACE`). Its geometric error is 3.5 m, so a viewer with usual settings (16 pixels)
does that at about 250 m from the camera. What hangs on a pole belongs to the pole's tile. A span belongs to the tile of its
first pole and can reach out of it; bounding volumes include all of it.

## Coordinates

A coarse tile and its fine ones share one flat frame: metres, east and north from the middle of the coarse tile, and up
from the mean height of its ground. So numbers stay small enough for 32 bits. Inside the files, glTF's y is up.

- `transform` of the coarse tile puts the frame on the ellipsoid, for viewers of a globe.
- `extras.origin` = `[longitude, latitude, height]` gives the same place for viewers of a flat map.
- Heights are metres above the geoid (EGM2008), as in the elevation tiles of the service. A viewer that shows ellipsoidal
  terrain has to add the height of the geoid.

## Shapes

`parts.bin` holds all corners and then all indices of every shape the scene uses: for each corner the position (3 × 32-bit
float), the normal (3 signed bytes, `KHR_mesh_quantization`) and a colour (4 bytes). Every GLB of the fine level refers to it
as its second buffer (`../parts.bin`) and describes only the shapes it needs.

One node draws a shape at all its places in the tile (`EXT_mesh_gpu_instancing`): `TRANSLATION`, `ROTATION` (a turn around the
vertical, 4 × 16 bits normalised) and `_FEATURE_ID_0`.

## Lines

Conductors, leads and distant poles are one mesh of mode `LINES`: every two corners are one segment. A viewer that knows
no more draws thin dark lines. The attribute `_WIRE` (4 unsigned bytes) tells the rest:

| Byte | Meaning |
|---|---|
| 0 | Radius in tenths of a millimetre; of a distant pole in steps of 2 mm |
| 1 | Phase: 1 = A, 2 = B, 3 = C, 4 = neutral, 0 = none or several |
| 2 | Surface: 0 = aluminium, 1 = covered, 2 = steel, 3 = copper, 4 = concrete, 5 = wood |
| 3 | Bits: 1 = lead at a pole, 2 = low voltage, 4 = pole seen from far |

## Elements

Every shape and every line belongs to an element of the network. Its number within the tile is `_FEATURE_ID_0`, on instances
through `EXT_instance_features`, on meshes through `EXT_mesh_features`. The tile's property table (`EXT_structural_metadata`)
gives for each number:

| Property | Type | |
|---|---|---|
| `id` | string | The platform's id. Devices: `type:id`. A pole that is assumed: `longitude,latitude` |
| `kind` | enumeration | `section`, `device`, `lv_segment`, `structure`, `support`, `hv_segment`, `power_transformer`, `substation_equipment` |
| `feeder` | string | Code of the feeder; empty for what belongs to none, such as poles and high voltage. A tile in which nothing belongs to a feeder leaves the property out |

A viewer colours, selects and picks by these numbers. `GET /v1/scenes/{id}/elements/{kind}/{id}` tells more about an element
([api.md](api.md#one-element)).

## Checked with

The Khronos glTF Validator and the 3D Tiles Validator report no errors. The scenes were also opened in CesiumJS.
