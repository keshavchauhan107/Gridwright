# HTTP API, settings and commands

Base address `http://127.0.0.1:8097`. When `GRIDWRIGHT_3D_API_KEY` is set, every endpoint except `/health` needs it in the
header `X-API-Key`. Interactive documentation of the running service: `/docs`.

| Method and path | Purpose |
|---|---|
| `GET /health` | `{status: "ok", version, terrain}`; `terrain` says whether there is an elevation model |
| `POST /v1/scenes?wait=&key=` | Order a scene |
| `GET /v1/scenes?key=` | Find a scene again without sending its content |
| `GET /v1/scenes/{id}?wait=` | State of a scene |
| `DELETE /v1/scenes/{id}` | Delete it (204) |
| `GET /v1/scenes/{id}/tileset.json`, `/parts.bin`, `/t/{name}` | The scene's files ([tiles.md](tiles.md)). They never change and may be cached forever |
| `GET /v1/scenes/{id}/elements/{kind}/{id}?feeder=` | Sizes of one element and what of it is assumed |
| `GET /v1/scenes/{id}/assumptions` | Every rule that filled a gap in the data, with how often |
| `GET /v1/scenes/{id}/assumptions/{rule}?offset=&limit=` | The elements it was used for |
| `GET /v1/scenes/{id}/clearances?feeder=&rule=&online=&offset=&limit=` | Where conductors are too close to the ground or to buildings |
| `POST /v1/captures?wait=&…` | Add a [capture](#captures); the body is the file |
| `GET /v1/captures`, `/v1/captures/{capture_id}?wait=` | All captures, or one, with the progress of its import |
| `GET /v1/captures/room?bytes=` | Whether a file of this size can be taken: ask before sending it |
| `PATCH /v1/captures/{capture_id}` | Change `name`, `credit`, `licence` or `source_url` |
| `PUT /v1/captures/{capture_id}/placement?save=` | Put a capture in its place |
| `DELETE /v1/captures/{capture_id}` | Delete it (204). It cannot be made again without its file |
| `GET /v1/captures/{capture_id}/tileset.json`, `/v1/captures/{capture_id}/t/{name}` | Its files ([tiles.md](tiles.md#captures)). Tiles never change; `tileset.json` does when the capture is placed |
| `GET /v1/terrain`, `/v1/terrain/{z}/{x}/{y}.png` | Elevation tiles for the map: TileJSON and PNG (terrarium encoding, 256 pixels, up to zoom 15) |
| `GET /v1/assets`, `/v1/credits` | The shapes with their licences; everything that has to be named beside a scene |

## Order a scene

`POST /v1/scenes` takes one or more feeders, the part of the grid around them and the equipment they use:
[`contracts/scene-request.schema.json`](contracts/scene-request.schema.json). Field names are those of the platform's network
format ([`docs/nahb-schema`](../../docs/nahb-schema)); fields the service does not know are ignored. The smallest request is one
network whose nodes have coordinates:

```json
{
  "name": "Riverside",
  "networks": [{
    "feeder_code": "RVS-01",
    "source": {"node_id": "N1", "kvll": 13.8},
    "nodes": [
      {"id": "N1", "lonlat": [-50.0, -20.0]},
      {"id": "N2", "lonlat": [-49.9990, -20.0]}
    ],
    "sections": [{"id": "S1", "from_node": "N1", "to_node": "N2"}],
    "devices": [{"id": "L1", "type": "overhead_line", "section_id": "S1"}]
  }]
}
```

| Parameter | Meaning |
|---|---|
| `wait` | Seconds to wait for the result, up to 300 |
| `key` | A name of 8 to 200 characters for this state of the data, by which the client finds the scene again |

Scenes are built one after the other in a process of their own (`GRIDWRIGHT_3D_WORKERS`). The answer is 200 when the scene is
`done` or `failed`, else 202. **The same content gives the same scene**: its id is made from the content, the rules and
the elevation model, so ordering it twice builds it once (`reused: true`).

**Keys.** Reading a large network from a database takes seconds. A client that can tell cheaply whether its data has
changed uses that as `key` and asks `GET /v1/scenes?key=…` first. It gets the scene, or 404 if there is none, if its
build failed, or if the rules or the elevation model have changed since. The app's key is a hash of the store's revision, the
feeders and the equipment library.

## State of a scene

```json
{
  "id": "5f2c0a1b9d8e7f604132", "status": "done", "name": "Riverside", "feeders": ["RVS-01"],
  "seconds": 0.9, "bounds": [-50.0, -20.0, -49.999, -20.0], "centre": [-49.9995, -20.0], "terrain": true,
  "counts": {"structure": 0, "section": 1, "lv_segment": 0, "device": 0, "assumed_poles": 4,
             "parts": 28, "conductors": 9, "tiles": 2},
  "bytes": 61440, "not_drawn": {}, "lowest_conductor_m": 8.1, "error": null, "outdated": false
}
```

| Field | Meaning |
|---|---|
| `status` | `queued`, `building`, `done` or `failed` |
| `error` | `null`, or `{error, message, details?}` of a failed build. `interrupted`: the service was stopped meanwhile; order it again |
| `previous` | Only while it is built: the last finished scene of the same feeders, to be shown meanwhile |
| `outdated` | With the present rules and elevation model, the same request would give another scene |
| `not_drawn` | What the data has and the scene does not show, with numbers |
| `lowest_conductor_m` | The lowest conductor over the ground, as drawn (everyday sag). The clearance check uses the greatest sag |

The `GRIDWRIGHT_3D_SCENES_KEEP` scenes opened last are kept; older ones are deleted.

## One element

Elements are named by `kind` and `id`; `feeder` is needed where an id is only unique within a feeder. Kinds: `section`,
`device`, `lv_segment`, `structure`, `hv_segment`, `power_transformer`, `substation_equipment`, and `support` for a pole the
data does not have. The id of a device is `type:id`, for example `transformer:T1`.

```json
{
  "kind": "structure", "id": "P4", "feeder": "", "tile": "t/17-47330-72993.glb",
  "lonlat": [-49.9989965, -20.0], "height_m": 4.65,
  "facts": {"shape": "circular", "height_above_ground_m": 9.3, "length_m": 11.0, "in_ground_m": 1.7,
            "top_size_m": [0.19, 0.19], "ground_elevation_m": 512.4, "assumed": false},
  "derived": [{"rule": "pole.depth", "text": "Part of the pole in the ground: a tenth of its length plus 0.6 m",
               "source": {"title": "…", "publisher": "…", "url": "…"}}]
}
```

`height_m` is the height of the element's middle over the ground: with `lonlat` and `tile`, a viewer can fly to it. `source`
is `null` where a rule is this project's own choice.

## Clearances

| Parameter | Meaning |
|---|---|
| `feeder` | Only this feeder. It is then checked alone, which takes a fraction of the time |
| `rule` | Only findings of this rule |
| `online` | `false`: fetch no map tiles, so check the ground only (default `true`) |
| `offset`, `limit` | A part of the findings; `limit` 0 to 1000, default 100 |

The first call makes the report, which is then kept with the scene. A report for which some map tiles could not be had
is made again after ten minutes.

```json
{
  "scene": "5f2c0a1b9d8e7f604132", "seconds": 0.4, "terrain": true,
  "checked": {"lv": 0, "mv": 11, "hv": 0},
  "surroundings": {"used": true, "missing": 0},
  "rules": [{"rule": "street", "text": "Above streets and avenues", "findings": 1, "doubtful": 0, "worst_m": 0.62}],
  "sources": {"mv": {"title": "…", "publisher": "…", "url": "…"}},
  "notes": ["Counted at the greatest sag, so lower than the lines are drawn: …"],
  "total": 1, "offset": 0,
  "findings": [{
    "rule": "street", "voltage": "mv", "nominal_kv": 13.8,
    "element": {"kind": "section", "id": "S5", "feeder": "RVS-01"},
    "ends": [{"kind": "structure", "id": "P3", "feeder": "", "height_known": true},
             {"kind": "structure", "id": "P4", "feeder": "", "height_known": true}],
    "span_m": 35.0, "from_start_m": 17.5, "direction_deg": 90.0, "lonlat": [-49.9991639, -20.0],
    "distance_m": 5.38, "required_m": 6.0, "short_m": 0.62, "ground_rise_m": 0.0,
    "span": "13.8 kV, 35 m between P3 and P4",
    "text": "5.38 m above the ground, 6 m needed",
    "doubts": [],
    "suggestions": [{"kind": "longer_poles", "text": "Longer poles: 12 m instead of 9 m at P3",
                     "at": [{"structure": {"kind": "structure", "id": "P3", "feeder": ""}, "lonlat": [-49.99933, -20.0],
                             "length_m": 9.0, "new_length_m": 12.0}]}]
  }]
}
```

| Field of a finding | Meaning |
|---|---|
| `rule` | `highway`, `electric_railway`, `railway`, `street`, `track`, `driveway`, `footpath`, `open` (over the ground); `building` (beside or above one); `through` (the roof is higher than the line that crosses it, so the line or the building is not where the data says) |
| `element`, `ends` | The conductors and the two supports of the span. `height_known`: the data has the height of that pole |
| `from_start_m`, `direction_deg`, `lonlat` | Where on the span, and which way it runs (clockwise from north) |
| `distance_m`, `required_m`, `short_m` | Found, needed, and what is missing |
| `ground_rise_m` | Over the ground: how far the elevation model is above the straight line between the feet of the two poles |
| `building_height_m`, `above_m`, `required_above_m` | At buildings: height over the roof, which is enough if `distance_m` is not. High voltage has only the distance: no building may stand below it |
| `doubts` | Why it may be no problem, in words. Findings with doubts come after those without, `through` comes last |
| `suggestions` | Over the ground, the simplest first: `attach_higher`, `longer_poles`, `raise` (towers and high voltage), `pole_between` |

High-voltage lines belong to no feeder; they are in the report of the whole scene.

## Captures

`POST /v1/captures` takes a file with Gaussian splats (PLY, SPZ or SOG) as its body, not as a form. What is known about it stands in
the address:

| Parameter | Meaning |
|---|---|
| `name`, `credit`, `licence`, `source_url` | Shown with the capture |
| `up` | The axis of the file that is up: `x`, `-x`, `y`, `-y`, `z`, `-z` or `auto` (default) |
| `scale` | Metres for a unit of the file (default 1) |
| `pixel` | Metres on the ground that a pixel of the photos covered; told from the splats if it is missing |
| `lon`, `lat` | Where the place is, roughly |
| `georeferenced` | `true`: `lon` and `lat` are the place of the file's origin, and its axes point east, north and up |
| `wait` | Seconds to wait for the import, up to 300 |

The import runs in the background, one after the other: the answer is 202 with `status` `queued` or `preparing`, `step` and
`progress` (0 to 1). When it is `done`, the capture has `counts`, `bytes`, its `outline` and `area` (metres from its
origin, x east, y north) and `axes`: a point of the file is at `scale · rotation · p + shift`. The same file with the same options
is prepared once (`reused: true`).

**Placing.** Either from points that were found in the capture (`at`, metres) and in the network, or as it is given
(`lon`, `lat`, and optionally `turn` in degrees anticlockwise and `scale`):

```json
{"points": [{"at": [61.6, 86.1, 1.0], "lon": -93.4151, "lat": 45.0359, "name": "Transformer T1"}]}
```

Two points give place, turn and size with the least squares; one only moves the capture. `save=false` changes nothing and only tells how
it would be. The answer is the capture with

| Field of `placement` | Meaning |
|---|---|
| `lon`, `lat`, `height`, `turn`, `scale` | Where its origin lies and how it is turned. The height comes from the elevation model |
| `by` | `points`, `photos` (georeferenced) or `hand` |
| `points[].error_m`, `east_m`, `north_m` | How far the capture is off at this point |
| `points[].without_it_m` | How far it would be off there if only the other points were used, from four points on. The better measure |
| `points[].above_ground_m` | Height of the point over the ground of the capture |
| `rms_m`, `worst_m`, `enough_points` | Over all points; with fewer than four they say nothing |

`bounds` and `on_map` say where it lies on the map. **`GET /v1/terrain` changes with every placed capture**, because its ground joins
the elevation model, and scenes there are built anew.

## Errors

Every error has the same body: `{"error": code, "message": text, "details"?: {…}}`.

| Code | Status | When |
|---|---|---|
| `invalid_request` | 422 | The scene request does not match the contract; `details.errors` names the fields |
| `unauthorised` | 401 | Missing or wrong `X-API-Key` |
| `not_found` | 404 | No such scene, element, tile or key |
| `not_ready` | 409 | The scene or capture is not finished |
| `too_large` | 413 | The file is larger than `GRIDWRIGHT_3D_CAPTURE_MB` |
| `no_room` | 507 | Too little room on the disk: five times the size of the file and 500 MB must be free |
| `scene_error` | 500 | For example, the rules file cannot be read |

A build that fails does not answer with an error status: the scene's `status` is `failed` and its `error` has one of
`nothing_to_show` (nothing in the request has a position), `invalid_request`, `interrupted` or `internal`. Query parameters
out of their range get FastAPI's own 422 body.

## Settings

Environment variables, or lines in `gridwright-3d/.env` (see [`.env.example`](../.env.example)). Relative paths start at the
project folder.

| Setting | Default | Meaning |
|---|---|---|
| `GRIDWRIGHT_3D_HOST`, `GRIDWRIGHT_3D_PORT` | `127.0.0.1`, `8097` | Where the service listens |
| `GRIDWRIGHT_3D_LOG_LEVEL` | `INFO` | |
| `GRIDWRIGHT_3D_API_KEY` | none | Shared secret; blank: no key needed, for use on one computer |
| `GRIDWRIGHT_3D_TERRAIN_DIR` | none | Folder with elevation models: GeoTIFF in longitude and latitude, metres. Blank: flat ground |
| `GRIDWRIGHT_3D_TERRAIN_CREDIT` | Copernicus GLO-30 | Notice shown with the ground |
| `GRIDWRIGHT_3D_SURROUNDINGS_URL` | `https://tiles.openfreemap.org/planet` | TileJSON of vector tiles in the OpenMapTiles schema, for the clearance check. Blank: nothing is fetched |
| `GRIDWRIGHT_3D_SURROUNDINGS_CREDIT` | OpenFreeMap, OpenMapTiles, OpenStreetMap | Notice shown with them |
| `GRIDWRIGHT_3D_SCENES_DIR`, `GRIDWRIGHT_3D_TILES_DIR` | `~/.cache/gridwright-3d/scenes`, `…/tiles` | Caches: finished scenes, map tiles (kept for 30 days). What is missing is made or fetched again |
| `GRIDWRIGHT_3D_SCENES_KEEP` | `30` | Scenes that are kept |
| `GRIDWRIGHT_3D_WORKERS` | `1` | Scenes built at the same time; each needs up to 2 GB for a large network |
| `GRIDWRIGHT_3D_CAPTURES_DIR` | `~/.gridwright-3d/captures` | Captures with the files they were made from. Not a cache: what is deleted there is gone |
| `GRIDWRIGHT_3D_CAPTURE_MB` | `4000` | Largest file that can be added |
| `GRIDWRIGHT_3D_RULES_FILE` | `defaults/construction.yaml` | Construction rules |
| `GRIDWRIGHT_3D_LIBRARY_FILE` | `assets/library.yaml` | List of the shapes with their licences |

## Commands

| Command | Purpose |
|---|---|
| `gridwright-3d serve [--host] [--port]` | Run the service |
| `gridwright-3d build REQUEST.json FOLDER` | Build one scene into a folder, without the service |
| `gridwright-3d parts` | List the shapes and check the library; exit code 1 if one may not be passed on |
| `gridwright-3d capture make PHOTOS` | A capture from photos, with COLMAP and Brush ([guide](captures.md#make-the-capture)). `GRIDWRIGHT_3D_COLMAP` and `GRIDWRIGHT_3D_BRUSH` in the environment say where they are |
| `gridwright-3d capture add FILE` | Add a file with splats |
| `gridwright-3d capture demo` | Fetch and add the example |
| `gridwright-3d capture list`, `capture delete ID` | Show and remove captures |
