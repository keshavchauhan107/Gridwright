# Gridwright 3D: plan

Status: **all phases are built** (0 to 4 on 2026-12-27, 5 on 2026-12-28). This page is the plan as it was written on
2026-12-25 and is kept for its reasons and sources. What was built is described in the
[service's README](../gridwright-3d/README.md), the [guide to captures](../gridwright-3d/docs/captures.md),
[flow 29](flows/29-3d-view.md), [ADR 0019](adr/0019-3d-view-own-layer-in-maplibre.md) and
[ADR 0020](adr/0020-captures-as-gaussian-splats.md).

What became different:

| Planned | Built | Why |
|---|---|---|
| Splats trained with `gsplat` on an NVIDIA card | With Brush, on any graphics card | Neither the project nor most planners have an NVIDIA card ([ADR 0020](adr/0020-captures-as-gaussian-splats.md)) |
| Splats drawn by Spark or CesiumJS | An own layer in MapLibre, like the scene | There is no three.js in the app |
| MapLibre with three.js | An own WebGL layer in MapLibre, without a new library | The bridge between the two needs MapLibre 6 ([ADR 0019](adr/0019-3d-view-own-layer-in-maplibre.md)) |
| Published models beside own ones | Own shapes only | Real sizes, few triangles, no licences to follow; published ones can still be added |
| The substation's layout is stored with the import | Devices stand where the data has them, the rest is laid out by rules | The source has a place for most devices |
| Building heights per floor | Heights of the map tiles | They are in the tiles already |

Phase 3 on the project's computer: 16 feeders open in 2 s once their scene is built, which takes about a minute the first
time. They stay above 30 frames per second, except for the first flat look over the whole town at full screen width (22).

The plan as written follows. The data it needs is stored since [ADR 0017](adr/0017-cim-grid-model-and-bdgd-import.md); this page
says what the service `gridwright-3d` will do with it, in which order, and which open-source software and models it can use.

## 1. Goal

Show the network as it stands in the street: poles at their real height on real ground, the conductors between them,
transformers, switches and reclosers on their poles, and the substation. A planner looks at the same feeder, the same
elements and the same study results as on the map and the single-line diagram.

- **The data is the scene.** Every pole, span and device in 3D is an element of the platform, with the same id. Nothing
  is drawn by hand, so an edit on the map changes the scene.
- **Assumed is marked as assumed.** The source has heights but no crossarms or sag. What is derived says so in the
  element's details, as studies do with their assumptions.
- **Photo-realism is an extra layer.** A Gaussian splat of a real place can stand behind the model. It never replaces it.

Not in scope: structural pole calculations, building design (BIM), and driving equipment from the scene.

## 2. What the data already has

Measured on the first imported substation (16 feeders, 23,900 structures):

| Needed for 3D | Stored in | Coverage |
|---|---|---|
| Position of every support | `structure` longitude and latitude | all |
| Ground elevation (Copernicus GLO-30) | `structure.ground_elevation_m` | all |
| Height, material, shape of poles | `structure.height_m`, `material`, `shape` | 96 % of 21,068 poles |
| Height of towers | `structure.height_m` | all 1,567 |
| Rated top load | `structure.strength_dan` | 94 % of poles |
| Which support holds each end of a span | `node.structure_id`, `from_structure`, `to_structure` | medium voltage 99.6 %, low voltage 99.9 %, high voltage all |
| Path, phases, conductor type and length | sections, `lv_segment`, `hv_segment`, equipment library | all |
| Transformers: rating, phases, on a pole or in a cabin | devices, equipment library, `mounting` | all |
| Switches, reclosers, fuses with state | devices | all |
| Equipment inside the substation | `substation_equipment`, `power_transformer` | position of the substation only |

The ends of a span lie exactly on their supports, so the scene needs no snapping.

### What has to be derived

| Missing | Rule | Source |
|---|---|---|
| Visible height of a pole | Length minus the part in the ground, `L / 10 + 0.6 m` | Brazilian practice [[1]](#sources) |
| Crossarm, bracket or spacer | From voltage, number of conductors, covered or bare, and the angle of the line | Construction standards of the utility group, e.g. DIS-NOR-013 (covered, with spacers), -016 (bundled), -018 (bare) [[2]](#sources) |
| Height of each circuit on the pole | High voltage above medium above low, with the distances of the same standards | same |
| Sag | Parabola from span, conductor weight and an assumed tension | Weight to be added to the conductors of the equipment library (phase 1) |
| Direction of devices | Along the span they belong to; transformers on the side away from the street | geometry |
| Substation layout | Typical bays in order of the bays in the data, inside the substation's outline | to be stored with the import (phase 3) |
| Buildings | Footprints with an assumed height per floor | OpenStreetMap (ODbL, attribution) |

A structure without a height (833 poles) gets the most common height of its feeder and is marked.

## 3. How it fits the system

```mermaid
flowchart LR
    subgraph app [Gridwright]
        DB[(network, grid, equipment)] --> API[backend: scene request]
        UI[Angular: Map / SLD / 3D]
    end
    API -- "network + grid + equipment (JSON)" --> S[gridwright-3d]
    A[(asset library: glTF + licences)] --> S
    D[(terrain tiles)] --> S
    S -- "3D Tiles (glTF)" --> UI
    C[Photos of a place] -. phase 5 .-> G[splat pipeline, GPU] -. "KHR_gaussian_splatting" .-> UI
    API -- "study results by element id" --> UI
```

`gridwright-3d` works like `gridwright-study`: its own folder, tests, docs and environment; no access to the database;
the backend sends what a scene needs and gets a job back.

| Endpoint (draft) | Purpose |
|---|---|
| `POST /v1/scenes` | Network, grid part and equipment of a feeder or substation → job; the same content gives the same scene from the cache |
| `GET /v1/scenes/{id}/tileset.json` and tiles | 3D Tiles 1.1 with glTF content |
| `GET /v1/scenes/{id}/assumptions` | What was derived, per element |
| `GET /v1/terrain/{z}/{x}/{y}.png` | Elevation tiles from the same model as the structures, so that poles stand on the ground |
| `GET /v1/assets`, `GET /v1/credits` | Library and attributions |
| `POST /v1/captures` | Register a splat of a place (phase 5) |

**Format: 3D Tiles 1.1 with glTF.** It is an open standard, streams a whole city by level of detail, draws repeated parts
(insulators, crossarms) as instances, and carries the platform's ids and values per element
(`EXT_mesh_features`, `EXT_structural_metadata`). It also keeps the viewer replaceable.

### Viewer

| Option | For | Against |
|---|---|---|
| **A. MapLibre + three.js**, joined by `maplibre-gl-three` and NASA-AMMOS 3DTilesRendererJS | Same map, camera, selection and base layers as today; MapLibre's own examples show 3D Tiles, terrain and picking this way [[3]](#sources); BSD-3, MIT, Apache-2.0 | The bridge is young and needs MapLibre 6; the app has version 5.24 |
| B. CesiumJS | Terrain, 3D Tiles and Gaussian splat tilesets built in [[4]](#sources); Apache-2.0 | A second map engine beside MapLibre: large download, styles and interactions built twice |
| C. deck.gl over MapLibre | Instanced glTF with little code; MIT | Its layers are not draped over MapLibre terrain [[5]](#sources) |

**Proposal: A**, decided by measurement in phase 0. B is the fallback, and the tiles are the same.

## 4. Models of equipment

**Own parametric parts first.** Poles differ in height, taper and shape, crossarms in length, spacers and brackets by
utility. These are simple shapes that the service generates in the real size, with a few triangles each: round and
double-T concrete poles, wooden and steel poles, crossarms, brackets, spacers, pin, post and suspension insulators, fuse
cut-outs, disconnectors, pole-mounted transformers (round and rectangular tank), cabins, lattice towers, busbars. No
licence question, and level of detail comes for free.

**Published models for what is tedious to build.** Checked on 2026-12-25 for licence, triangle count and picture:

| Part | Model | Licence | Triangles | Note |
|---|---|---|---|---|
| Pole set: poles, crossarms, insulators, transformers, junction boxes | [Modular Electricity Poles](https://polyhaven.com/a/modular_electricity_poles), Poly Haven | CC0 | 200,610 (whole set) | Weathered wood, North American style; good for textures and small parts |
| Street cabinets | [Utility Box 01](https://polyhaven.com/a/utility_box_01), [02](https://polyhaven.com/a/utility_box_02), Poly Haven | CC0 | 4,404 / 6,268 | |
| Concrete and wooden poles with two transformer types | [Powe Poles](https://sketchfab.com/3d-models/powe-poles-cbc37f2a61a9416eaa33aad157507670), Gunnar Correa | CC BY 4.0 | 3,758 | Closest to Brazilian streets |
| Recloser | [Reconectador](https://sketchfab.com/3d-models/reconectador-5be222ad12ad49078c59974f30915285), Omwekiatl | CC BY 4.0 | 20,178 | |
| Recloser, 38 kV | [Recloser_38kv_SH](https://sketchfab.com/3d-models/recloser-38kv-sh-23bebec0ce22420293bbde42346eaa89), gte123v | CC BY 4.0 | 100,466 | Needs simplification |
| Single-phase pole transformer | [Reconectador Transformador](https://sketchfab.com/3d-models/reconectador-transformador-31b51b5ca9e64f5ea841b5a49501b9a0), Omwekiatl | CC BY 4.0 | 3,566 | |
| Substation transformer | [Power Transformer](https://sketchfab.com/3d-models/power-transformer-74fcc717921c47f786f1847108ba11a2), YodhaGameStudio | CC BY 4.0 | 27,012 | |
| Capacitor bank | [Rack Capacitors](https://sketchfab.com/3d-models/rack-capacitors-capacitor-bank-e110e371fb2a4e5fa28a6960174446e6), Chfirchco | CC BY 4.0 | 161,792 | Needs simplification |
| Lattice tower | [Power Transmission Tower](https://sketchfab.com/3d-models/power-transmission-tower-e471b57b273449d88a1c83dcad48869f), gisexpert | CC BY 4.0 | 11,464 | Based on another author's model: credit both |

No open model was found for a fuse cut-out, a pole-mounted disconnector or a spacer; they are own parts. Search results
are not proof of size or correctness: each model is measured against a datasheet before it goes in.

**Rules for the library** (`gridwright-3d/assets/library.yaml`, checked by a test):

- Accepted licences: CC0, CC BY 4.0, or made for this project. Not accepted: non-commercial, no-derivatives and
  marketplace "royalty-free" licences, which forbid passing the file on in an open repository.
- Every entry has source address, author, licence, date and what was changed. `GET /v1/credits` and the app's credits
  are generated from it.
- glTF 2.0, metres, Y up, origin at the mounting point, named attachment points for conductors, at most 5,000 triangles
  near and 500 far.

## 5. Gaussian splats

A Gaussian splat is a photo-realistic 3D picture of a real place, made from photos or drone video. It suits a substation or
a street where a planner wants to see surroundings the data does not have: trees, façades, access.

| Question | Answer |
|---|---|
| Can it replace the model? | No. A splat has no elements, ids or voltages, and thin structures such as cables are still a known weakness of photo-based reconstruction [[6]](#sources). Conductors and poles always come from the data, drawn over the splat |
| Making one | Photos with position → camera poses (COLMAP, BSD) → training (`gsplat` / Nerfstudio, Apache-2.0) → SPZ → glTF with `KHR_gaussian_splatting` in the same 3D Tiles tree. Not the original Inria code: its licence allows research only [[7]](#sources) |
| Hardware | An NVIDIA GPU: about 6 GB of memory for a small scene, 24 GB for a large one [[8]](#sources). Only for making a splat, not for viewing it, so it is a separate command |
| Showing it | Spark (MIT, three.js) or the splat plugin of 3DTilesRendererJS with option A; built into CesiumJS with option B |
| Placing it | Ground control points: at least four poles clicked in the splat and matched to their structures; the error is reported |
| People | Faces, number plates and the inside of homes are blurred in the photos before training. A capture needs the drone permission of the country and the owner's consent for a substation |

## 6. Phases

Each phase ends with something usable, its tests and its docs.

| Phase | Content | Done when |
|---|---|---|
| 0. Trial | One feeder (about 1,600 poles) as instances in options A and B, with terrain | Frame rate, picking and effort are measured on the project's PC; the viewer is chosen in an ADR |
| 1. Feeder scene | Service skeleton, own parts, rules for crossarms and sag, conductors, transformers, switches; "3D" beside Map and SLD | A click on any element opens the same properties as on the map; every pole stands on the ground within 0.5 m; every derived value is listed |
| 2. Study results | Colours for voltage, loading and faults; switch states; study cards open the place in 3D | The colours are those of the map for the same study |
| 3. Substation and whole area | Substation yard, high-voltage lines, low voltage, 3D Tiles with levels of detail, buildings, street lamps | 16 feeders open in under 5 s and stay above 30 frames per second on the project's PC |
| 4. Planning in 3D | Draft feeders in 3D, clearance check of conductors to ground and buildings, pole height suggestions | A clearance finding names the span, the distance and the rule |
| 5. Splats | Capture guide, pipeline command, placement, one real or freely licensed place | The model lies on the splat within 0.3 m at the control points |

## 7. Risks

| Risk | Answer |
|---|---|
| The elevation model is a surface model of about 30 m: near trees and buildings it is some metres too high | Terrain and structures use the same model, so nothing floats; better local terrain can replace it |
| Utility construction standards are copyrighted | Dimensions are used and cited; no drawing is copied |
| Heavy scenes on office PCs | Triangle limits per part, instances, levels of detail, a budget test |
| Coordinates of a metre or less in 32-bit graphics | Every tile has its own origin |
| The CC BY list grows and credits are forgotten | The credits are generated; a test fails for an entry without author or licence |

## 8. To decide before phase 1

1. **Viewer**: A or B, after the trial.
2. **Look**: clean technical models (proposed), or photo-like textures from the start.
3. **Splats**: is there a place that may be photographed, and a computer with an NVIDIA GPU? Without them phase 5 uses a
   freely licensed capture as a demonstration.

## Sources

Read on 2026-12-25.

1. Pole setting depth `L / 10 + 0.6 m` for every type of pole: Enel Distribuição, [Foundations for poles of the overhead distribution network](https://www.eneldistribuicao.com.br/rj/documentos/CNS-OMBR-MAT-21-1022-EDBR-Funda%C3%A7%C3%B5es%20para%20Postes%20da%20Rede%20de%20Distribui%C3%A7%C3%A3o%20A%C3%A9rea.pdf), equation 1.
2. Neoenergia group standards (found, not read yet): [DIS-NOR-013](https://neoenergia.com/documents/d/rn/dis-nor-013-rev-08-pdf), [DIS-NOR-016](https://neoenergia.com/documents/d/rn/dis-nor-016-rev-03-pdf), [DIS-NOR-018](https://neoenergia.com/documents/d/pernambuco/dis-nor-018).
3. MapLibre GL JS examples: [3D Tiles, objects and models with three.js](https://maplibre.org/maplibre-gl-js/docs/examples/add-3d-tiles-3d-objects-and-models-using-threejs/), [picking in 3D Tiles](https://maplibre.org/maplibre-gl-js/docs/examples/raycast-3d-tiles-using-threejs/). Libraries: [maplibre-gl-three](https://www.npmjs.com/package/maplibre-gl-three) (MIT, 3.1.0, needs MapLibre 6.20 and three.js 0.187), [3DTilesRendererJS](https://github.com/NASA-AMMOS/3DTilesRendererJS) (Apache-2.0).
4. Cesium: [Gaussian splats with level of detail in 3D Tiles](https://cesium.com/blog/2026/04/27/3d-gaussian-splats-lod/) (2026-04-27).
5. deck.gl: [using with MapLibre](https://deck.gl/docs/developer-guide/base-maps/using-with-maplibre).
6. Power towers from drone photos with Gaussian splatting: [Sustainability 2026, 18(2), 726](https://www.mdpi.com/2071-1050/18/2/726).
7. Licences: [gsplat](https://www.jmlr.org/beta/papers/v26/24-1476.html) (Apache-2.0), [Inria Gaussian splatting](https://scancode-licensedb.aboutcode.org/gaussian-splatting-2024.html) (research and evaluation only), [Spark](https://github.com/sparkjsdev/spark) (MIT).
8. Memory for training: [Splatfacto](https://radiancefields.com/splatfacto-big-added-to-nerfstudio) (6 GB, large variant 12 GB); the 24 GB for large scenes is a [provider's advice](https://www.spheron.network/blog/deploy-3d-gaussian-splatting-gpu-cloud/), not a measurement.
