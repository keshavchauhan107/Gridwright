# Gridwright 3D (`gridwright-3d/`, package `gridwright_3d`)

> **An optional [Gridwright](../README.md) connector.** Without it, the app has no "3D" button; everything else works. See
> [docs/connectors.md](../docs/connectors.md) for how connectors plug in.

Shows the network as it stands in the street. The service gets feeders, poles and equipment as JSON and makes a scene of
[3D Tiles](docs/tiles.md) from them: poles at their height on real ground, conductors with their sag, transformers,
switches and reclosers on their poles, street lamps, the substation yard and the high-voltage towers. It also checks how
far the conductors are from the ground, streets and buildings, and suggests what would help where they are too close.

It knows nothing of the app: no database, no language model, no imports from `gridwright`. The app sends what a scene needs
and draws the tiles on its own map ([flow 29](../docs/flows/29-3d-view.md), decision in
[ADR 0019](../docs/adr/0019-3d-view-own-layer-in-maplibre.md)). Any other viewer of 3D Tiles can show them too.

| Contract | File | Direction |
|---|---|---|
| Scene request (`POST /v1/scenes`) | [`docs/contracts/scene-request.schema.json`](docs/contracts/scene-request.schema.json) | client → service |
| Scene | 3D Tiles 1.1, described in [`docs/tiles.md`](docs/tiles.md) | service → viewer |
| Everything else | [`docs/api.md`](docs/api.md) | service → client |

## Run

```bash
cd gridwright-3d
uv sync
uv run gridwright-3d serve                          # http://127.0.0.1:8097
uv run gridwright-3d build request.json out/        # a scene from a file, for any viewer of 3D Tiles
uv run gridwright-3d parts                          # all shapes with triangles, sources and licences
```

On Windows with the repository inside OneDrive, keep the environment outside it:
`UV_PROJECT_ENVIRONMENT=~/.venvs/gridwright-3d UV_LINK_MODE=copy uv sync`. The app's `start.ps1` starts the service from
there.

In the app, set `GRIDWRIGHT_SCENE_URL=http://127.0.0.1:8097` in `backend/.env`. The button "3D" then appears beside Map and
Schematic.

**Ground.** Download the Copernicus GLO-30 tiles of your area (1° x 1°, GeoTIFF) into one folder and set
`GRIDWRIGHT_3D_TERRAIN_DIR` in `gridwright-3d/.env`. Without them, scenes stand on flat ground. The settings are listed in
[docs/api.md](docs/api.md#settings) and [`.env.example`](.env.example).

## What is data and what is assumed

Every pole, line and device in a scene is an element of the network, with its own id. Place, height, material and
strength of the poles come from the data. What the data does not say is filled in from construction standards, and each
of these values is listed: `GET /v1/scenes/{id}/assumptions`, or **Assumptions** in the app.

The rules are numbers in one file, [`defaults/construction.yaml`](defaults/construction.yaml), each group with its
source. They follow Brazilian standards. For another country, change a copy and point `GRIDWRIGHT_3D_RULES_FILE` to it.

| Assumed | Rule |
|---|---|
| Length of a pole that has none | The most common length of the poles with the same highest voltage; if none is known, 11 m for medium and 9 m for low voltage |
| Part of the pole in the ground | A tenth of its length plus 0.6 m |
| Crossarms, spacers, insulators | From the conductor's covering and arrangement and the angle of the line |
| Sag | Stringing tables at 30 °C; for high voltage, an everyday tension of about a fifth of the breaking load |
| Poles where the data has none | At most 45 m apart between two corners of a line |
| High-voltage structures | Lattice towers and concrete poles with typical distances for their voltage |
| Substation | Devices stand where the data says. Portals, busbars and distances are typical; medium-voltage switchgear stands in cubicles |

Lattice towers and the portals of the yard were compared with aerial pictures of a real substation and its lines.

**Not drawn, but counted** in the scene's `not_drawn`: loads, photovoltaic systems, high-voltage cables, substation devices
without a place of their own, busbars and jumpers shorter than 3.5 m, and everything without coordinates.

## Draft feeders

A feeder that is only planned has no poles yet. Overhead lines get assumed ones, and what the plan puts at one place hangs
on one pole. With cables, everything stands on the ground: a ring main unit as a row of cubicles, a transformer as a steel
case at the end of its cable.

Limit: a planned route is the middle line of its street, so the poles stand there and not at the kerb.

## Clearance check

`GET /v1/scenes/{id}/clearances` measures every span at its greatest sag (50 °C; high voltage 75 °C) and reports the worst
place over the ground and the worst one near a building. A finding names the span, the rule, the distance found and the
one needed, and what makes it doubtful. Over the ground it also says what would help: hang the line higher, longer
poles, or one more pole. The least distances and their sources are in the rules file.

Read a finding as "look here", not as "this is wrong":

- **The ground** comes from an elevation model of about 30 m resolution that includes trees and houses, so it is some
  metres too high there. A finding that only exists because of that says so.
- **Buildings, streets and railways** come from OpenStreetMap, as vector tiles from the internet
  (`GRIDWRIGHT_3D_SURROUNDINGS_URL`). Many buildings have no height there; they count as 5 m, and the finding says so. Whoever
  serves the tiles learns which area is looked at. Leave the setting blank to check the ground only.
- **Which side of the pole** a line hangs on is assumed, about 0.65 m to one side.
- **Other feeders on the same poles** decide how high a line hangs. The check knows only those that are in the scene. The
  assistant in the app always includes them; a scene opened by hand has the feeders that are shown.
- Conductors inside a substation are not checked.

## Captures

Real places can be shown under the network, as they were photographed from all sides (Gaussian splats): trees, façades and
access that the data does not have. `gridwright-3d capture demo` fetches an example; `capture make` makes one from a folder of photos
with COLMAP and Brush, without an NVIDIA card. In the app, a capture is put in its place by clicking the same things in
the photographs and in the model, and the app says how exact that is. **The [guide](docs/captures.md) explains taking photos,
permissions, blurring, making and placing.**

## Parts

All shapes are made by the project's own code in [`parts/`](src/gridwright_3d/parts/), in their real size and with few
triangles. Published models can be added to [`assets/library.yaml`](assets/library.yaml) if their licence is CC0 or CC BY
4.0. `gridwright-3d parts` and a test refuse a part without author, source or accepted licence. `GET /v1/credits` lists
everything that has to be named beside a scene.

A new part is a function with the decorator `@part`. It returns the shape seen from near, the one seen from far (or
`None`), and named points where conductors attach. z is up; x is outward from the pole, or along the line. Add it to the
library file with an example of its sizes.

## Layout

```
gridwright-3d/
├── defaults/construction.yaml   construction practice as numbers, with sources
├── assets/library.yaml          all parts, their origin and licence
├── assets/demo-capture.yaml     where the demonstration capture comes from
├── docs/                        api.md, tiles.md, captures.md, contracts/
├── src/gridwright_3d/
│   ├── model.py          the scene request
│   ├── assemble.py       network, grid and equipment → scene
│   ├── circuits.py       direction and sides of the circuits on their poles
│   ├── supports.py       poles and towers with their size
│   ├── rigging.py        medium and low voltage: crossarms, insulators, spans
│   ├── transmission.py   high voltage: arms, insulator strings, earth wire
│   ├── fittings.py       devices and cables at a pole or on the ground, leads between them
│   ├── yard.py           the substation
│   ├── rules.py          reads construction.yaml; sag
│   ├── scene.py          what a scene consists of
│   ├── parts/, mesh.py, library.py         the shapes
│   ├── tiles.py, gltf.py                   scene → 3D Tiles
│   ├── terrain.py, geo.py, png.py          elevation model, coordinates, terrain tiles
│   ├── clearance.py, nearby.py             distances to ground and buildings
│   ├── surroundings.py, vector_tiles.py    streets and buildings from map tiles
│   ├── reports.py, wording.py              clearance reports and their texts
│   ├── store.py, jobs.py                   finished scenes on disk; building them in the background
│   ├── captures/         photographed places
│   │   ├── formats.py, splats.py           reads PLY, SPZ and SOG
│   │   ├── upright.py, ground.py, clean.py    which way is up, the edge and the ground, what cannot be seen
│   │   ├── tiles.py                        levels of detail, 3D Tiles with KHR_gaussian_splatting
│   │   ├── place.py                        place from matched points, its errors, joining the ground
│   │   ├── make.py, colmap.py              photos → splats
│   │   └── prepare.py, store.py, commands.py  the import in the background, captures on disk, command line
│   └── api.py, cli.py, config.py, errors.py, log.py
├── tests/                made-up data only ("Riverside", a yard of splats), no internet
└── tools/contracts.py    writes the JSON Schema of the scene request
```

## Develop

```bash
uv run pytest -q
uv run ruff check . && uv run ruff format --check . && uv run mypy
```

- After a change to `model.py`, run `uv run python tools/contracts.py`. After a change to the tile format, run
  `uv run python -m tests.browser_fixture`, which writes the sample tile that the app's tests read. Tests fail until you do.
- Raise `SCENE_FORMAT` in `jobs.py` when the same request gives another scene than before, and `REPORT_FORMAT` in
  `reports.py` when the same scene gives another clearance report. Stored results are then made again. Raise `CAPTURE_FORMAT`
  in `captures/prepare.py` when the same file gives other tiles; captures then have to be added again.
- Never use names or ids of a real network in code, tests or docs ([CONTRIBUTING](../CONTRIBUTING.md)).
