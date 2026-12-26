# Geo: geocoding, road routing, roads and coordinate systems

> Part of the [flow docs](README.md). Last verified against the code: 2026-10-19.

## 1. What it does

Geo-mode feeders live on a real map, so the system must turn place names into coordinates ("Elm Grove" → lon/lat), draw cable routes along roads, and convert the utility's projected CYME coordinates into WGS84. `GeoService` ([osm.py:67](../../backend/src/gridwright/geo/osm.py#L67)) wraps three OpenStreetMap services — Nominatim (geocoding, with Photon as fallback), OSRM (road routing) and Overpass (road centrelines) — behind an in-memory cache, an identifying User-Agent and graceful fallbacks. A **local gazetteer** answers first for names the utility itself uses (substations, feeder areas). Agents never see route coordinates: `plan_route` stores the route in the turn and hands back a short `route_ref` that `create_feeder` resolves (context engineering, see the header of [tools.py](../../backend/src/gridwright/agents/tools.py#L1)). Everything is stored in WGS84 (EPSG:4326); `geo/crs.py` converts CYME's Lambert Conformal Conic coordinates on import.

## 2. Entry points

| Trigger | Where | Calls |
|---|---|---|
| Map search box (Enter) | [map-view.component.ts:442](../../frontend/src/app/features/map/map-view.component.ts#L442) | `ApiService.searchPlaces()` → `GET /api/v1/geo/search` |
| REST `GET /api/v1/geo/search?q=&lon=&lat=` | [geo.py:34](../../backend/src/gridwright/api/v1/geo.py#L34) | `GeoService.geocode(q, near, limit=8)` |
| REST `POST /api/v1/geo/route` | [geo.py:50](../../backend/src/gridwright/api/v1/geo.py#L50) | `GeoService.route(points, profile)` |
| REST `GET /api/v1/geo/roads?west=&south=&east=&north=` | [geo.py:57](../../backend/src/gridwright/api/v1/geo.py#L57) | `GeoService.roads(bbox)` |
| Agent tool `plan_route` | [tools.py:490](../../backend/src/gridwright/agents/tools.py#L490) | `find_places()` → `geo.route()` → `route_ref` |
| Agent tools `create_feeder`, `create_hierarchy_element`, `update_hierarchy_element` | [tools.py](../../backend/src/gridwright/agents/tools.py) | `find_places()` (start, destination, substation location) and `geo.route()` |
| CYME import | [network.py:164](../../backend/src/gridwright/importers/cyme/network.py#L164) | `crs_from_cyme_parameter()` + `CoordinateTransformer` |
| Startup | [extensions.py:44](../../backend/src/gridwright/services/extensions.py#L44), [mcp_server.py:52](../../backend/src/gridwright/mcp_server.py#L52) | `GeoService(settings, gazetteer=make_gazetteer(services))` |

## 3. Flow at a glance

```mermaid
sequenceDiagram
    participant LLM as Designer agent
    participant T as tools.plan_route / create_feeder
    participant FP as find_places()
    participant G as GeoService
    participant Gz as local gazetteer
    participant N as Nominatim
    participant P as Photon
    participant O as OSRM
    participant UI as WorkspaceStore / MapView

    LLM->>T: plan_route(from_substation="RVSD", to_query="Elm Grove")
    T->>T: resolve_substation() -> start = station.location
    T->>FP: find_places(ctx, "Elm Grove", near=start)
    FP->>G: geocode(query, near)
    G->>Gz: lookup(query)
    alt strong substation match
        Gz-->>G: [Place(source="gridplan")]
    else
        G->>N: GET /search (cached, 1 req/s)
        alt no results / HTTP error
            G->>P: GET /api/ (cached)
        end
        G-->>G: local + remote, sorted gridplan-first then by distance
    end
    FP-->>T: places within 150 km of reference
    T->>G: route([start, end])
    alt online
        G->>O: GET /route/v1/driving/{coords}?overview=full&geometries=geojson
        O-->>G: geometry, distance, duration
    else offline or OSRM failed
        G-->>G: straight line + warning
    end
    T->>T: ctx.routes["route1"] = Route; thread.entities["last_route"]
    T-->>LLM: {route_ref:"route1", to, distance_m, source, warning}
    LLM->>T: create_feeder(route_ref="route1", ...)
    T->>T: spec.route = route.coordinates (see 08)
    Note over UI: final SSE message carries {type:"show_route", coordinates}
    UI->>UI: store.route.set(coords) -> 'gridplan-route' dashed line
```

## 4. Step-by-step walkthrough

### 4.1 Wiring at startup

[`attach_extensions()`](../../backend/src/gridwright/services/extensions.py#L42) creates one `GeoService(settings, gazetteer=make_gazetteer(services))`, stores it in `services.extras["geo"]`, passes it to `ChatService` (which puts it on every `ToolContext`), and registers `geo.close` as a shutdown closer. The REST router fetches it with `_geo(services)` ([geo.py:20](../../backend/src/gridwright/api/v1/geo.py#L20)); if it is missing → `DependencyUnavailableError` (HTTP 503). The MCP server builds its own instance ([mcp_server.py:52](../../backend/src/gridwright/mcp_server.py#L52)).

The constructor ([osm.py:68](../../backend/src/gridwright/geo/osm.py#L68)) makes one `httpx.AsyncClient` with `timeout=GRIDWRIGHT_HTTP_TIMEOUT_SECONDS`, headers `User-Agent: GRIDWRIGHT_OSM_USER_AGENT` (Nominatim policy) and `Accept-Language: en`, an optional test `transport`, a `_TTLCache` (1 h TTL, 512 entries, oldest evicted first, [osm.py:50](../../backend/src/gridwright/geo/osm.py#L50)) and an `asyncio.Lock` that spaces Nominatim calls. `online` is `not settings.geo_offline`.

### 4.2 Local gazetteer ([gazetteer.py:17](../../backend/src/gridwright/geo/gazetteer.py#L17))

`make_gazetteer(services, cache_s=300)` returns `lookup(query) -> list[Place]`:

1. `services.hierarchy.search(query, limit=6)`; hits with `score < 0.6` are dropped.
2. Substation hit with a location → `Place(name=station.name, lonlat=station.location, kind="substation", source="gridplan", ref=code)`.
3. Feeder hit → `Place(name="<name> (area of feeder <code>)", lonlat=<centroid of the feeder's located nodes>, kind="feeder_area", source="gridplan", ref=code)`. Centroids are cached for 5 minutes (`feeder_centroid`).

It works fully offline.

### 4.3 Geocoding — `GeoService.geocode(query, near=None, limit=5)` ([osm.py:93](../../backend/src/gridwright/geo/osm.py#L93))

1. Empty query → `[]`.
2. Ask the gazetteer. If the first local hit is a **substation** and its name and the query contain each other (`_strong()`, [osm.py:271](../../backend/src/gridwright/geo/osm.py#L271)), return the local hits only — no network call.
3. If online: `_nominatim()` ([osm.py:120](../../backend/src/gridwright/geo/osm.py#L120)) with `q, format=jsonv2, limit` and `countrycodes` from `GRIDWRIGHT_GEOCODE_COUNTRIES` (left out when empty); with `near`, a ±0.15° `viewbox` and `bounded=0` (a bias, not a filter). The cache key is the sorted parameters. Inside the lock it waits until 1 s has passed since the last Nominatim call, then `GET {nominatim_url}/search`. Each item → `Place(name=display_name, lonlat=(lon, lat), kind=type|category, bbox=(W, S, E, N))`. HTTP errors are logged and swallowed.
4. If Nominatim gave nothing (no results, 403 refusal, timeout) and `GRIDWRIGHT_PHOTON_URL` is set: `_photon()` ([osm.py:149](../../backend/src/gridwright/geo/osm.py#L149)) → `GET {photon_url}/api/?q=&limit=&lon=&lat=`; label = "name, city, state, country"; `source="photon"`.
5. Result = local + remote. With `near`, sorted so `gridwright` places come first, then by haversine distance to `near`. Cut to `limit`.

`reverse(lonlat)` ([osm.py:174](../../backend/src/gridwright/geo/osm.py#L174)) exists (Nominatim `/reverse`, cached) but no route or tool calls it today.

### 4.4 Plausibility filter — `find_places()` ([tools.py:212](../../backend/src/gridwright/agents/tools.py#L212))

Agent tools never call `geocode` directly. `find_places(ctx, query, near=None)`:

1. Reference point = `near`, or `service_centre()` ([tools.py:207](../../backend/src/gridwright/agents/tools.py#L207)): the mean of all substation locations.
2. `geo.geocode(query, near=reference)`.
3. Drops places farther than `MAX_PLACE_DISTANCE_M = 150 km` from the reference ([tools.py:204](../../backend/src/gridwright/agents/tools.py#L204)) and logs when everything was rejected ("this feeder" matching a village in another state). Without any substation location there is no filter.

The REST `/geo/search` route does **not** apply this filter; it uses the map centre as the bias only.

### 4.5 Routing — `GeoService.route(points, profile="driving")` ([osm.py:196](../../backend/src/gridwright/geo/osm.py#L196))

1. Fewer than two points → `ValueError`.
2. Prepares a `straight` route: the points themselves, `distance_m` = sum of haversine legs, `source="straight"`.
3. Offline → straight + warning "Routing is offline; straight lines were used".
4. Cache key `route:{profile}:{lon,lat;...}` (6 decimals).
5. `GET {osrm_url}/route/v1/{profile}/{coords}?overview=full&geometries=geojson`. Any HTTP/parse error → straight + warning "Road routing failed; straight lines were used".
6. Otherwise `Route(coordinates=geometry rounded to 7 decimals, distance_m, duration_s, source="osrm")`, and the **exact** start and end points are prepended/appended, because OSRM snaps to the nearest road and the trunk must start at the substation. `distance_m` stays OSRM's figure; the builder later measures the polyline itself, so the trunk length includes the snap legs.

### 4.6 `plan_route` tool and `route_ref` ([tools.py:496](../../backend/src/gridwright/agents/tools.py#L496))

`RouteArgs`: `from_substation`, `from_query`, `to_query`, `to_lon`, `to_lat`.

1. **Start**: if `from_substation` is given or there is no `from_query`, `resolve_substation()` (falls back to `thread.entities["active_substation"]`); a substation without a location → error "set one first". Otherwise `find_places(from_query)`.
2. **End**: `to_lon/to_lat` if both given; else `find_places(to_query, near=start)`; else error.
3. `route = await ctx.geo.route([start, end])`.
4. `ref = f"route{len(ctx.routes) + 1}"`; `ctx.routes[ref] = route` (per turn, never sent to the LLM).
5. `thread.entities["last_route"] = {ref, coordinates[:2000], distance_m}` — persisted with the thread so a later turn can still say `route_ref="route1"`. The prompt context hides the coordinates: [`_entity_context()`](../../backend/src/gridwright/agents/runtime.py#L123) and [service.py:111](../../backend/src/gridwright/agents/service.py#L111) drop `last_route` and expose only `last_route_ref`.
6. Queues the UI action `{"type": "show_route", "coordinates": [...]}`.
7. Returns `{route_ref, to, distance_m (rounded), source, warning}` — about 100 bytes instead of thousands of coordinates.

`create_feeder` resolves the ref ([tools.py:642](../../backend/src/gridwright/agents/tools.py#L642)): `ctx.routes[ref]`, else rebuilt from `last_route` if the ref matches, else an error. It also plans a route itself when given `destination_query` without a `route_ref`. The route's coordinates become `FeederDesignSpec.route`; the builder turns them into the trunk polyline (see [feeder design](08-feeder-design-and-builder.md#44-the-builder-builderpy)).

In the MCP server one `ToolContext` lives for the whole session, so `ctx.routes` persists across MCP calls.

### 4.7 Polyline helpers ([polyline.py](../../backend/src/gridwright/geo/polyline.py))

Used by the builder and the network service on WGS84 points with a local planar approximation (111 320 m per degree latitude):

| Function | What |
|---|---|
| `offset(point, bearing_deg, distance_m)` ([L15](../../backend/src/gridwright/geo/polyline.py#L15)) | Move a point; 0° = north, clockwise; rounded to 7 decimals |
| `bearing(a, b)` ([L24](../../backend/src/gridwright/geo/polyline.py#L24)) | Initial great-circle bearing in degrees |
| `Polyline(points)` ([L33](../../backend/src/gridwright/geo/polyline.py#L33)) | Needs ≥ 2 points (`ValueError`); `cumulative` haversine distances; `length_m` |
| `point_at(d)` | Linear interpolation at distance `d` (clamped to `[0, length]`) |
| `bearing_at(d)` | Bearing of the segment containing `d` (used to place RMUs and DT taps beside the trunk) |
| `vertices_between(start, end)` | Original vertices strictly between two distances (section vertices, so the drawn cable keeps the road's corners) |

### 4.8 Roads — `GeoService.roads(bbox, max_ways=500)` ([osm.py:233](../../backend/src/gridwright/geo/osm.py#L233))

Overpass QL `way["highway"](s,w,n,e); out geom 500;` posted to `GRIDWRIGHT_OVERPASS_URL`, cached; each way becomes a GeoJSON `LineString` feature `{id: "way/<id>", properties: {highway, name}}`. Offline or on error → empty `FeatureCollection`. The REST route rejects boxes larger than 0.01 deg² (about 0.1° × 0.1°) with 422. No frontend code calls it today.

### 4.9 Coordinate reference systems ([crs.py](../../backend/src/gridwright/geo/crs.py))

- `CYME_INDIA_LCC_PROJ` ([L18](../../backend/src/gridwright/geo/crs.py#L18)): "Lambert Conformal Conic for India, metre" on WGS84 (`lat_1=31.84, lat_2=11.16, lon_0=82.5`), copied from `NET.mdb` `CYMDBPARAMETERS`.
- `crs_from_cyme_parameter(value)` ([L25](../../backend/src/gridwright/geo/crs.py#L25)): extracts the balanced-bracket WKT (`PROJCS[`/`GEOGCS[`/`PROJCRS[`/`GEOGCRS[`) from the CYME `CoordinateSystem` parameter text, validates it with `pyproj`, and falls back to the default for empty, garbage or unterminated input.
- `CoordinateTransformer(source_crs, precision=7)` ([L53](../../backend/src/gridwright/geo/crs.py#L53)): `to_lonlat(x, y)`, `to_source(lon, lat)` (mm precision), and vectorised `many_to_lonlat(points)`. `pyproj` transformers are cached (`lru_cache(16)`, `always_xy=True`).
- The CYME importer ([network.py:164](../../backend/src/gridwright/importers/cyme/network.py#L164)) reads the parameter, builds one transformer, converts node and section-vertex coordinates, and sets each substation location to the mean of its feeders' head-node positions. See [CYME and CIM import](18-import-cyme-and-cim.md).

### 4.10 Frontend

- **Search**: the map's search box calls [`ApiService.searchPlaces(q, near)`](../../frontend/src/app/core/api.service.ts#L150) with the map centre. [`pick(place)`](../../frontend/src/app/features/map/map-view.component.ts#L755): a `feeder_area` with `ref` focuses that feeder in geo view; anything else switches to geo view and flies to the point at zoom 16. Empty result → toast "Nothing found".
- **Route display**: `show_route` actions arrive with the final chat message (`ChatService` → [`WorkspaceStore.applyActions()`](../../frontend/src/app/core/workspace.store.ts#L545)) and set the `route` signal. An effect ([map-view.component.ts:166](../../frontend/src/app/features/map/map-view.component.ts#L166)) writes it to the `gridplan-route` source, drawn as a dashed blue line ([L258](../../frontend/src/app/features/map/map-view.component.ts#L259)) in geo view only. The route stays until the next `show_route`.
- **fly_to**: `create_hierarchy_element` queues `{type: "fly_to", lonlat, zoom: 15}` when a new substation has a location.
- Routing and roads endpoints are not called by the frontend.

### 4.11 Geo rules

Two rules check geometry after every build or edit (see [validation](11-validation-and-rulebook.md)):

- `GEO-001` (error, geo feeders only, [checks.py:498](../../backend/src/gridwright/rules/checks.py#L498)): every node has coordinates.
- `GEO-002` (warning, [checks.py:509](../../backend/src/gridwright/rules/checks.py#L509)): a conductor's `length_m` is within `max(geo_length_tolerance_m = 5 m, geo_length_tolerance_pct = 10 %)` of its drawn polyline (from node, vertices, to node); it proposes an `update_device` fix with the drawn length (applied by `auto_fix`).

## 5. Data contracts

`Place` ([osm.py:31](../../backend/src/gridwright/geo/osm.py#L31)) / TS `Place` ([models.ts:129](../../frontend/src/app/core/models.ts#L129)):

```json
[{"name": "RIVERSIDE GRID", "lonlat": [77.2555, 28.7123], "kind": "substation", "source": "gridplan", "bbox": null, "ref": "RVSD"},
 {"name": "Elm Grove, Metro City", "lonlat": [77.25, 28.72], "kind": "suburb", "source": "nominatim",
  "bbox": [77.24, 28.71, 77.26, 28.73], "ref": null}]
```

`POST /api/v1/geo/route` — request `RouteRequest` ([geo.py:45](../../backend/src/gridwright/api/v1/geo.py#L45)): `{"points": [[77.255, 28.712], [77.256, 28.721]], "profile": "driving"}` (2–25 points; profile one of driving, walking, cycling, foot, bike). Response `Route` ([osm.py:42](../../backend/src/gridwright/geo/osm.py#L42)):

```json
{"coordinates": [[77.255, 28.712], [77.2551, 28.712], [77.256, 28.72], [77.256, 28.721]],
 "distance_m": 1234.5, "duration_s": 99.0, "source": "osrm", "warning": null}
```

`GET /api/v1/geo/roads` → GeoJSON `FeatureCollection` of `LineString`s with `properties.highway`, `properties.name`.

`plan_route` tool result: `{"route_ref": "route1", "to": "Elm Grove, Metro City", "distance_m": 1235, "source": "osrm", "warning": null}`.

UI action: `{"type": "show_route", "coordinates": [[lon, lat], ...]}` (`UiAction`, [models.ts:65](../../frontend/src/app/core/models.ts#L65)).

## 6. State, persistence and side effects

| State | Where | Lifetime |
|---|---|---|
| Geocode / route / roads / reverse results | `GeoService.cache` (`_TTLCache`) | 1 h, 512 entries, per process |
| Nominatim pacing | `_nominatim_lock`, `_last_nominatim` | per process |
| Feeder-area centroids | closure in `make_gazetteer` | 5 min |
| Routes of the current turn | `ToolContext.routes` | one chat turn (whole session for MCP) |
| Last route | `thread.entities["last_route"]` (≤ 2000 coordinates) | persisted with the thread (file or `PostgresThreadStore`) |
| Map route line | `WorkspaceStore.route` signal | until the next `show_route` |

No geo data is written to the network store by these services; coordinates reach the database only through the feeder builder or imports.

## 7. Errors, edge cases and fallbacks

| Situation | Behaviour |
|---|---|
| `GRIDWRIGHT_GEO_OFFLINE=true` | Geocoding uses only the gazetteer; routing returns straight lines + warning; roads empty; reverse `None` |
| Nominatim refuses (403), times out or returns nothing | Photon is tried; if that fails too, only local places |
| OSRM error, unexpected JSON or no route | Straight line with warning "Road routing failed; straight lines were used" (shown on the feeder card) |
| Overpass error | Empty `FeatureCollection` |
| Geocoded place > 150 km from the network | Dropped by `find_places()` → tool error "Could not find ..." |
| `q` shorter than 2 or longer than 200 chars | 422 (FastAPI validation) |
| Roads bbox too large | `ValidationFailedError` → 422 |
| Unsupported routing profile | 422 |
| Route with < 2 points | `ValueError` (REST model requires ≥ 2 anyway) |
| Geo service not attached | 503 `dependency_unavailable` |
| Unknown `route_ref` | `create_feeder` error "call plan_route first" |
| Substation without location in `plan_route` | Tool error "set one first" |

## 8. Configuration

All from [config.py](../../backend/src/gridwright/config.py#L87):

| Setting | Default | Effect |
|---|---|---|
| `GRIDWRIGHT_NOMINATIM_URL` | `https://nominatim.openstreetmap.org` | Geocoder (`/search`, `/reverse`) |
| `GRIDWRIGHT_PHOTON_URL` | `https://photon.komoot.io` | Fallback geocoder; empty disables it |
| `GRIDWRIGHT_OSRM_URL` | `https://router.project-osrm.org` | Road routing |
| `GRIDWRIGHT_OVERPASS_URL` | `https://overpass-api.de/api/interpreter` | Roads in a bounding box |
| `GRIDWRIGHT_OSM_USER_AGENT` | `Gridwright/0.1 (+https://gridplan.local/about)` | Identifying User-Agent; production should add an organisation contact |
| `GRIDWRIGHT_GEO_OFFLINE` | `false` | Never call public map services (tests set it `true`) |
| `GRIDWRIGHT_HTTP_TIMEOUT_SECONDS` | `20.0` | httpx timeout for all map calls |
| `GRIDWRIGHT_CYME_SOURCE_CRS` | `CYME_INDIA_LCC_PROJ` | Declared, but the importer derives the CRS from the CYME parameter (or the code default) and does not read this setting |

Code constants: `MAX_PLACE_DISTANCE_M = 150_000` (tools.py), cache TTL 3600 s / 512 entries, Nominatim spacing 1 s, viewbox ±0.15°, roads `max_ways=500`, gazetteer score threshold 0.6 and centroid cache 300 s.

## 9. Tests

- [test_llm_geo.py](../../backend/tests/unit/test_llm_geo.py) `TestGeo`: `test_geocode_route_roads` (User-Agent, bbox, cache hit, OSRM endpoints kept, Overpass parsing), `test_offline_and_failures`, `test_gazetteer_prefers_known_substations`; `test_photon_fallback_when_nominatim_refuses`. External calls are mocked with `httpx.MockTransport`.
- [test_crs_and_naming.py](../../backend/tests/unit/test_crs_and_naming.py) `TestCrs`: CYME point lands where expected, round trip to mm, WKT extraction, bad parameter fallback, vectorised transform.
- [test_builder_loadflow.py](../../backend/tests/unit/test_builder_loadflow.py) `TestPolyline` and `test_geo_trunk_follows_route`.
- [test_agents.py](../../backend/tests/unit/test_agents.py): `test_geo_and_knowledge_api` (REST routes), `test_far_away_places_are_rejected`, `test_geo_feeder_with_unknown_place_still_builds`.
- [test_rules.py](../../backend/tests/unit/test_rules.py) `TestGeoAndNaming.test_geo_rules` (GEO-001/002).

```bash
cd backend && uv run pytest tests/unit/test_llm_geo.py tests/unit/test_crs_and_naming.py -q
```

## 10. How to extend or change this flow

- **Self-hosted services**: set the `GRIDWRIGHT_*_URL` settings; no code change. Remove the 1 s spacing only if your Nominatim allows it ([osm.py:129](../../backend/src/gridwright/geo/osm.py#L129)).
- **Another geocoder**: add a `_provider()` method returning `list[Place]` with its own cache key and `source`, call it in `geocode()` after Photon, add a `GRIDWRIGHT_*_URL` setting in `config.py`, and mock it in `test_llm_geo.py`.
- **Another country**: set `GRIDWRIGHT_GEOCODE_COUNTRIES` (ISO 3166 codes, for example `br` or `br,py`). Empty searches everywhere; results near the network still come first.
- **Route laterals along roads** (prompt.md section 6 step 5 asks for it; today only the trunk follows roads): call `geo.route()` in the tool layer and pass the geometry in the spec; the builder must stay network-free.
- **New gazetteer source** (e.g. landmarks table): extend `lookup()` in `gazetteer.py`; keep `source="gridplan"` so results sort first.
- **Show roads on the map**: add an `ApiService` method for `/geo/roads` and a MapLibre layer.
- Always: update this doc's diagram and steps, its Change history, the README change log.

## 11. Change history

| Date | Change | Files |
|---|---|---|
| 2026-10-19 | Flow documented | — |
| 2026-12-26 | Place search is not tied to a country: `GRIDWRIGHT_GEOCODE_COUNTRIES`; without a start point it looks near the centre of the network's substations | `geo/osm.py`, `config.py`, `services/hierarchy_service.py` |
