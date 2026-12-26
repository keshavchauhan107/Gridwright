# Feeder design and the deterministic builder

> Part of the [flow docs](README.md). Last verified against the code: 2026-10-19.

## 1. What it does

A planner asks for a new 11 kV feeder in chat ("Create a feeder from Riverside Grid to Elm Grove with 20 single-phase DTs and 3 RMUs"). The agent (LLM or the rule-based planner) turns that request into a typed brief, a `FeederDesignSpec`. Deterministic Python code then builds the complete network from it: source, feeder breaker, trunk cable, RMUs, protected distribution transformers (DTs), loads and an optional normally-open tie. The new feeder is saved as a **draft**, validated with the rule book (load flow included), and the result comes back as a card with a bill of quantities (BoQ). The LLM never invents topology or coordinates: that is [ADR 0003](../adr/0003-llm-plans-code-builds.md) ("the LLM plans, deterministic code builds and validates"). Default equipment comes from the utility's own practice, learned from `NET.mdb` into `knowledge/design_profile.json` (the "design profile").

## 2. Entry points

| Trigger | Where | Calls |
|---|---|---|
| Chat message ("create a feeder ...") with an LLM | `designer` specialist, [prompts.py:68](../../backend/src/gridwright/agents/prompts.py#L68) | `plan_route` (optional) then `create_feeder` tool |
| Chat message without an LLM | rule planner, [rules_planner.py:292](../../backend/src/gridwright/agents/rules_planner.py#L292) | `parse_feeder_brief()` then `create_feeder` tool |
| "Plan feeder" button of the generative-UI `FeederForm` | [library.ts:258](../../frontend/src/app/features/genui/library.ts#L258) | Sends a chat message (it does not call REST) |
| REST `POST /api/v1/feeders` (body = `FeederDesignSpec`) | [feeders.py:35](../../backend/src/gridwright/api/v1/feeders.py#L35) | `NetworkService.create_feeder()` |
| REST `POST /api/v1/feeders/preview?view=geo\|schematic` | [feeders.py:40](../../backend/src/gridwright/api/v1/feeders.py#L40) | `NetworkService.build()` (nothing is saved) |
| REST `GET /api/v1/feeders/{code}/boq` | [feeders.py:220](../../backend/src/gridwright/api/v1/feeders.py#L220) | `NetworkService.bill_of_quantities()` |
| MCP tool `create_feeder` | [mcp_server.py:50](../../backend/src/gridwright/mcp_server.py#L50) | Same tool handler as chat |
| CLI `gridwright profile --eqp ... --net ...` | [cli.py:207](../../backend/src/gridwright/cli.py#L207) | `build_design_profile()` → `knowledge/design_profile.json` (or the database with `--db`) |

## 3. Flow at a glance

```mermaid
sequenceDiagram
    participant UI as Chat panel (Angular)
    participant Chat as ChatService / agent loop
    participant Tool as tools.create_feeder
    participant Geo as GeoService
    participant NS as NetworkService
    participant B as design.builder
    participant L as layout.schematic
    participant St as Store (MemoryStore / PostgresStore)
    participant R as rules.engine + loadflow

    UI->>Chat: POST /api/v1/chat/threads/{id}/messages (SSE) "create a feeder ..."
    Chat->>Tool: execute(ctx, "plan_route", args) (geo, optional)
    Tool->>Geo: geocode() + route()  -> Route stored in ctx.routes["route1"]
    Chat->>Tool: execute(ctx, "create_feeder", {route_ref:"route1", ...})
    Tool->>Tool: resolve_substation / ensure_placeholder / find_places
    Tool->>Tool: FeederDesignSpec.model_validate(values)
    Tool->>NS: create_feeder(spec, actor="agent", thread_id)
    NS->>NS: resolve_spec(spec) (substation, tie target node)
    NS->>St: hierarchy(), library()
    NS->>B: build_feeder(spec, library, station, existing_codes, defaults)
    B-->>NS: BuildResult(feeder, network, commands, bill_of_quantities, warnings)
    NS->>St: save_entity(feeder), save_network(network), append_commands(build_feeder record)
    NS->>R: validate(code, trigger="create") -> run_load_flow + rules
    R-->>NS: ValidationReport (recorded in validation history)
    NS-->>Tool: CreateResult
    Tool-->>Chat: digest {feeder, summary, validation, bill_of_quantities, warnings, route}
    Chat-->>UI: SSE "message" (genui card + actions focus_feeder, refresh_hierarchy, show_route)
    UI->>UI: applyActions() -> refresh tree, load feeder GeoJSON, draw dashed route
```

## 4. Step-by-step walkthrough

### 4.1 From words to tool arguments

1. **LLM path.** The supervisor delegates to the `designer` specialist, whose prompt ([prompts.py:68](../../backend/src/gridwright/agents/prompts.py#L68)) says: for a geo feeder call `plan_route` first and pass its `route_ref` to `create_feeder`; for connectivity-only use `mode=schematic`; without a substation pass `start_query` or `start_lon/start_lat`; `like_feeder` copies an existing feeder's style. The LLM sees the tool's JSON schema generated from `CreateFeederArgs` (`Tool.schema()`, [tools.py:100](../../backend/src/gridwright/agents/tools.py#L100)).
2. **Rule path (no LLM keys).** [`parse_feeder_brief()`](../../backend/src/gridwright/agents/rules_planner.py#L49) extracts with regular expressions: `tie_to_feeder`, `like_feeder`, `name` ("named X"), `substation` ("from X" / "at X grid"), `start_query` ("at/in/near X"), `destination_query` ("to X"), `dt_count`, `dt_kva`, `rmu_count`, `target_load_kva` (MW/MVA × 1000), `trunk_length_m` (km/m), `mode=schematic` ("connectivity", "schematic", "SLD", "without map"), `dt_strategy` ("three phase"/"3P" → `three_phase`; "single phase"/"HVDS" → `hvds_1p`; `dt_kva > 50` → `three_phase`), `construction=overhead` ("overhead", "OH", "line"). If neither a substation, start nor destination is found and the mode is not schematic, the planner shows the `FeederForm` card and asks where the feeder goes ([rules_planner.py:294](../../backend/src/gridwright/agents/rules_planner.py#L294)). Otherwise it defaults `name` to the place name and calls `create_feeder`.
3. Every tool call goes through [`execute()`](../../backend/src/gridwright/agents/tools.py#L138): arguments are validated with the Pydantic model (errors become `{"error": "Invalid arguments", ...}`), approval rules are checked (`create_feeder` is `mutating=True` but **does not** need approval), the handler runs, `GridPlanError` becomes `{"error": message}`, and `ctx.ui.from_tool()` builds the generative-UI card.

### 4.2 `create_feeder` tool ([tools.py:580](../../backend/src/gridwright/agents/tools.py#L580))

Receives `CreateFeederArgs` ([tools.py:536](../../backend/src/gridwright/agents/tools.py#L536)). Steps:

1. **Start point.** `start = (start_lon, start_lat)` when both are given.
2. **Substation.** If `substation` is given, `resolve_substation()` ([tools.py:188](../../backend/src/gridwright/agents/tools.py#L188)) tries an exact code, then a fuzzy hierarchy search. If not found, the text is reused as `start_query` and a note says the feeder goes under `UNASSIGNED`. With no substation at all, `hierarchy.ensure_placeholder(SUBSTATION)` creates (or reuses) the `UNASSIGNED` substation chain and the feeder hangs there (see [hierarchy management](04-hierarchy-management.md)).
3. **Geocode the start** (geo mode only): `find_places(ctx, start_query)` ([tools.py:212](../../backend/src/gridwright/agents/tools.py#L212)) → first hit. No hit → error "Could not locate ...".
4. **Origin check.** `origin = start or station.location`. In geo mode with no origin and no `route_ref`, the destination is geocoded and used as the origin; if still nothing, the tool returns an error asking for a start or `mode=schematic`.
5. **Template (`like_feeder`).** `KnowledgeService.spec_like()` ([service.py:291](../../backend/src/gridwright/knowledge/service.py#L291)) reads the source feeder and returns a spec with its DT strategy (1P vs 3P majority), DT count (1–600), RMU count (`switches // 2`, 1–30), trunk length (sum of 3-phase cable lengths, clamped 500–30 000 m), most-used 3P cable and most-used non-placeholder DT.
6. **Merge values.** `substation_code`, `name`, `mode` are always set. For `dt_count, dt_strategy, dt_kva, rmu_count, target_load_kva, construction, trunk_equipment, dt_equipment, trunk_length_m`: an explicitly passed argument wins; otherwise the template value; otherwise the argument default. `start` is set when known.
7. **Route.** Geo mode only:
   - `route_ref` given → look it up in `ctx.routes` (same turn). If missing but it equals `thread.entities["last_route"]["ref"]`, the route is rebuilt from the coordinates kept in the thread (so a route planned in an earlier turn still works). Otherwise → error "Unknown route_ref; call plan_route first".
   - No `route_ref` but `destination_query` and an origin → `find_places(..., near=origin)`, then `ctx.geo.route([origin, place])` and a `show_route` action. If the place is not found, a note says a straight line of `trunk_length_m` (default 3 km) was drawn.
   - With a route, `values["route"] = route.coordinates` and `trunk_length_m` is dropped (the route defines the length).
   See [geo routing](09-geo-routing-and-geocoding.md) for `route_ref` details.
8. **Tie.** `tie_to_feeder` → `resolve_feeder()` → `TieSpec(to_feeder=code)`.
9. `FeederDesignSpec.model_validate(values)` (Pydantic bounds apply), then `services.networks.create_feeder(spec, actor="agent", thread_id=...)`.
10. **Side effects on the turn.** `ctx.changed_feeders.add(code)` (triggers a knowledge rebuild after the turn), `thread.entities["active_substation"]`, `ctx.focus(code, mode)` (sets `active_feeder` and queues a `focus_feeder` action), and a `refresh_hierarchy` action.
11. **Returns** `{feeder, name, status, mode, summary, validation, bill_of_quantities, warnings: [notes..., builder warnings...], route: {distance_m, source, warning} | null}`.

### 4.3 `NetworkService.create_feeder()` ([network_service.py:172](../../backend/src/gridwright/services/network_service.py#L172))

1. **`build(spec)`** ([network_service.py:162](../../backend/src/gridwright/services/network_service.py#L162)):
   1. **`resolve_spec(spec)`** ([network_service.py:139](../../backend/src/gridwright/services/network_service.py#L139)) loads the `Substation` (404 `NotFoundError` if unknown). For a tie without `to_lonlat` it loads the other feeder's network and picks the target node: `tie.to_node` if it exists there; otherwise the node nearest (haversine) to the trunk end (`destination`, last route point, or `start`/substation + 3 km east). Without coordinates it takes the other feeder's last node. No node → `ValidationFailedError`. The spec is copied with `to_node` and `to_lonlat` filled.
   2. Reads the hierarchy (existing feeder codes) and the equipment library from the store.
   3. **`build_feeder(spec, library, station, existing_codes, self.defaults)`** (section 4.4). `self.defaults` is the profile's `typical` map (section 4.5).
   4. No layout step: the builder's network carries map positions only (geo mode) or none (schematic mode). The single-line diagram is a separate document laid out and stored on the feeder's first SLD view ([24](24-sld-diagram.md)).
2. `store.save_entity(result.feeder)` (adds the feeder to the hierarchy) and `store.save_network(result.network)`.
3. `store.append_commands(CommandRecord(..., commands=[{"op": "build_feeder", "spec": spec}]))`. The record holds the **spec**, not the expanded commands, and has no inverse; `NetworkService.undo()` refuses to undo a `build_feeder` record ("delete the feeder instead", [network_service.py:126](../../backend/src/gridwright/services/network_service.py#L126)).
4. **Validation after build**: `validate(code, net, feeder, trigger="create", actor, thread_id)` ([network_service.py:231](../../backend/src/gridwright/services/network_service.py#L231)) runs the effective rule book with a load flow (the network has loads) and records the run in the validation history. Details in [validation and rule book](11-validation-and-rulebook.md) and [load flow](10-load-flow-analysis.md).
5. Returns `CreateResult(feeder, summary=network.summary(), bill_of_quantities, validation=report.summary(), warnings)`.

### 4.4 The builder ([builder.py](../../backend/src/gridwright/design/builder.py))

**`build_feeder()`** ([builder.py:534](../../backend/src/gridwright/design/builder.py#L534)):

- **Feeder code.** `spec.feeder_code` or `next_feeder_code(prefix, existing, kV)` ([builder.py:524](../../backend/src/gridwright/design/builder.py#L524)). The prefix is the substation code upper-cased with non-alphanumerics removed, cut to 6 characters (`LINDEN_FAIRVIEW_SS` → `LINDEN`); `FDR` for the `UNASSIGNED` substation. The number is `max(existing numbers for that prefix, default 900000) + 1`, zero-padded to 6 digits: `RVSD-11KV-029178`, `NEW-11KV-900001`. This matches `NAME-001`'s pattern `^[A-Z0-9]+-\d+(\.\d+)?KV-\d{6}$`.
- An explicit code that already exists → `ValidationFailedError("Feeder ... already exists")`.
- **Practice.** `construction`, `dt_strategy` and `power_factor_pct` that the spec leaves out come from the profile's `practice` (4.5); without a profile they are underground, `hvds_1p` and 98 %.
- Creates `_Builder(spec, library, substation, code, defaults, practice)` and calls `run()`.

**Equipment choice** — `_Builder._equipment(etype, requested, default_key)` ([builder.py:84](../../backend/src/gridwright/design/builder.py#L84)):

1. `requested` (the spec's `*_equipment` field). If given but not in the library → `ValidationFailedError("Equipment ... is not in the library")`. No silent substitution of an explicit choice.
2. `defaults[default_key]`, where `defaults = FALLBACK_DEFAULTS` ([builder.py:40](../../backend/src/gridwright/design/builder.py#L40)) overlaid with the profile's non-empty `typical` values.
3. Otherwise the first non-placeholder item of that type whose rated kV suits the substation (0.5 to 1.6 times), with a warning "Default X not found; using Y". No item at all → error.

**Lines** — `_Builder._line(requested, cable_key, overhead_key)`: a requested id decides between cable and overhead line by the library list it is in. Without one, `construction: overhead` takes the overhead role when the library has it, else the cable role. The trunk, laterals, taps and ties all go through it.

| Role (`default_key`) | Fallback default | Used for |
|---|---|---|
| `trunk_cable_3p` | `11KV_3P_300_AL_XLPE` | Trunk (underground), tie > 20 m |
| `trunk_overhead` | `3P_11KV_DOG_AL` | Trunk (overhead) |
| `lateral_cable_3p` / `lateral_overhead` | `11KV_3P_150_AL_HTABC` / — | 3-phase DT laterals |
| `tap_cable_1p` / `tap_overhead_1p` | `6.35KV_1P_1C X 95 SQ.MM` / — | HVDS taps |
| `busbar_jumper` | `11KV_BUSBAR_AL` | RMU jumpers (2 m), DT tee (1 m), short ties |
| `feeder_breaker` | `11KV_3P_1250A` | Head breaker; 3P DT tee when no fuse fits |
| `rmu_switch` | `11KV_3P_400A` | RMU ring-in/ring-out, tie NOP |
| `dt_fuse` | `11KV_3P_10A` | DT fuses |
| `dt_1p` / `dt_3p` | `1P_6.35/0.24KV_25KVA` / `3P_11/0.415KV_400KVA` | DTs |

**Transformer choice** — `_transformer()` ([builder.py:117](../../backend/src/gridwright/design/builder.py#L117)): explicit `dt_equipment` wins; without `dt_kva` the role default (`dt_1p` for HVDS, `dt_3p` otherwise); with `dt_kva` the smallest non-placeholder transformer of the right phase count with `rated_kva >= dt_kva` (largest available + warning if none is big enough).

**`run()`** ([builder.py:199](../../backend/src/gridwright/design/builder.py#L199)):

1. Resolve all equipment (`_line` for the trunk, tap or lateral, `_equipment` for the rest).
2. **Trunk geometry** — `_trunk_line()` ([builder.py:311](../../backend/src/gridwright/design/builder.py#L311)): schematic → `None`. Geo: `spec.route` with ≥ 2 points becomes a `Polyline` (this is how a `route_ref` turns into geometry). Otherwise start = `spec.start` or the substation location; no start → `ValidationFailedError("Geo mode needs a route, a start point or a substation location")`; end = `spec.destination` or a point `trunk_length_m` due east (`offset(start, 90°, length)`). Trunk length = polyline length (geo) or `trunk_length_m` (schematic).
3. **Head node and source.** Node `<code>:SRC` (label = substation name, or `"<NAME> START"` under `UNASSIGNED`). `SetSource` with id `<code>:SOURCE`, `equipment_id` = first of `substation.source_equipment_ids`, `kvll = substation.voltage_secondary_kv`, `frequency_hz` from the practice (else 50 Hz). No source impedance is set.
4. **Stations along the trunk** (distance from the start):
   - HVDS: RMU *k* at `L·k/(rmu_count+1)` (RMUs inside the trunk) and DT tap *i* at `L·(i+1)/dt_count` (the last tap is at the trunk end).
   - 3-phase: RMU *k* at `L·k/rmu_count` (the last RMU sits at the trunk end).
   - Neither RMUs nor taps → one `end` station at `L`.
   - Sorted by distance; at equal distance taps come before RMUs.
5. **Trunk sections.** For each station a node at `line.point_at(dist)` and a 3-phase section from the previous node, carrying the conductor device (`length_m = max(dist - prev_dist, 1 m)`) and, in geo mode, the route vertices strictly between the two distances (`vertices_between`). The **first** trunk section also gets the feeder breaker at its `from` end.
6. **RMU** — `_rmu()` ([builder.py:323](../../backend/src/gridwright/design/builder.py#L323)): bus node 2 m ahead (along the trunk bearing), ring-in section (busbar jumper 2 m + switch at `from`), ring-out node 4 m ahead with a ring-out section (jumper + switch at `to`). The trunk continues from the ring-out node. The last 3-phase RMU at the trunk end without a tie has no ring-out (`ring_out=False`). RMU bus/ring-out nodes become `dt_slots`.
7. **HVDS tap** — `_hvds_tap()` ([builder.py:385](../../backend/src/gridwright/design/builder.py#L385)): phase rotates A, B, C; side alternates ±90° from the trunk bearing; DT node `tap_length_m` away; single-phase section with tap cable, fuse at `from`, transformer at `to` (label `TRF-n:<NAME>`), then a load.
8. **3-phase DTs** — `_three_phase_dt()` ([builder.py:411](../../backend/src/gridwright/design/builder.py#L411)), round-robin over the RMU buses (or the trunk end if there are none): tee node 3 m away at angle `(i·47) mod 360`, tee section with a 1 m jumper and a fuse from `_fuse_for()` ([builder.py:446](../../backend/src/gridwright/design/builder.py#L446)) — preferred fuse if its rating is within the practice's `fuse_window` (1.5–3× without one) of the DT primary full-load current (and kV ≥ 90 % of nominal), else the library fuse closest to 2× FLC, else the feeder breaker — then a lateral of `lateral_length_m` with the transformer at `to`, then a 3-phase load.
9. **Loads** — `_load()` ([builder.py:361](../../backend/src/gridwright/design/builder.py#L361)): a load node 8 m beyond the DT, a section with a `spot_load` device and a `CustomerLoad` (`customer_id = <device>-C1`, class `load_class`, `power_factor_pct`). kVA per DT = `target_load_kva / dt_count`, or 50 % of the DT rating when no target is given (`_per_dt_kva`, [builder.py:379](../../backend/src/gridwright/design/builder.py#L379)).
10. **Tie** — `_tie()` ([builder.py:463](../../backend/src/gridwright/design/builder.py#L463)): adds the other feeder's node id (`tie.to_node`, or `<to_feeder>:TIE`) to this network at `to_lonlat` (or 5 m north), a section from the last trunk node with a cable (> 20 m, trunk cable) or jumper, and an **open** switch at `to` labelled `NOP to <feeder>`. Because the open switch makes the section non-conducting, the tie never energises the other feeder (see `NetworkGraph`).
11. **Ids.** Every element id is `<code>:<kind><n>`: nodes `N1..`, sections `S1..`, breakers `CB`, switches `SW`, fuses `FU`, transformers `DT`, loads `LD` (`_PREFIX`, [builder.py:496](../../backend/src/gridwright/design/builder.py#L496)). Conductor devices reuse the section id.
12. Each primitive goes through `_apply()` → `Editor.apply(cmd)` (same command objects as manual editing; see [network editing](06-network-editing-and-undo.md)) and is appended to `commands`. `Editor` rejects duplicate ids.
13. Returns `BuildResult(feeder=Feeder(code, NAME upper-cased, substation_code, voltage_kv, mode, status=draft), network, commands, bill_of_quantities(network), warnings)`.

**Geo vs schematic.** The algorithm is identical. In schematic mode `self.geo` is false, so nodes get `lonlat=None` and sections no vertices; lengths still come from `trunk_length_m`, `tap_length_m`, `lateral_length_m`. Positions for the diagram come from `layout_commands()` in `NetworkService.build()`.

### 4.5 Design profile (design envelope and typical equipment)

- **Built** by [`build_design_profile()`](../../backend/src/gridwright/knowledge/profile.py#L79) from imported networks: per-feeder metrics ([`feeder_metrics()`](../../backend/src/gridwright/knowledge/profile.py#L52): sections, transformers, installed/connected kVA, 3P/1P conductor length, switches, open points, breakers); `envelope` = quantiles (min/p10/median/p90/max/mean) of each metric; equipment usage; top section patterns; phase usage; fuse–transformer pairs; feeder head devices; consumer classes; `practice` ([`learn_practice()`](../../backend/src/gridwright/knowledge/profile.py#L146): voltage, frequency, overhead or underground, single- or three-phase transformers, fuse ratio, power factor); and `typical` = the most-used non-placeholder item per role ([`_typical_choices()`](../../backend/src/gridwright/knowledge/profile.py#L192)).
- **Loaded** at startup by [`build_services()`](../../backend/src/gridwright/services/container.py#L89) from `GRIDWRIGHT_KNOWLEDGE_DIR/design_profile.json`. With a database, [`load_database_profile()`](../../backend/src/gridwright/services/database.py#L48) prefers the `design_profile` knowledge document; on first start it learns the profile from the training data in the store (or falls back to the file) and stores it, then `Services.apply_profile()` rebuilds `NetworkService` and `EquipmentService`.
- **Used** in four places:
  1. `typical` → `NetworkService.defaults` → builder defaults (overrides `FALLBACK_DEFAULTS`). Today the file's `typical.dt_3p` is `3P_11/0.415KV_100KVA`, so 3-phase DTs without `dt_kva` are 100 kVA, not the 400 kVA fallback.
  2. `practice` → the builder's defaults above, `nominal_kv` and the fuse window of the rules, and the voltage of new substations ([04](04-hierarchy-management.md)).
  3. `envelope` → [`params_from_profile()`](../../backend/src/gridwright/services/container.py#L33): `max_transformers` = envelope transformers max, `max_installed_kva` = installed_kva max, `max_conductor_length_3p_m` = length_3p_m max. These drive rules `ENV-001` and `LOAD-003` that check every new feeder against the utility's envelope.
  4. `typical` → knowledge corpus chunk "Typical equipment choices" ([corpus.py:134](../../backend/src/gridwright/knowledge/corpus.py#L134)) and `GET /api/v1/equipment/stats` (`EquipmentService.stats()` returns `typical`).

### 4.6 Back to the UI

The tool result becomes a generative-UI card ([`UiBuilder._create_feeder()`](../../backend/src/gridwright/agents/genui/__init__.py#L185)): metrics (DTs, connected kVA, conductor km, route km, validation), a BoQ table, up to three warning callouts (including the route warning) and buttons "Show on map", "Validate", "Load flow". `ChatService._finalize()` ([service.py:175](../../backend/src/gridwright/agents/service.py#L175)) attaches `ctx.actions` to the final `message` SSE event. The frontend [`WorkspaceStore.applyActions()`](../../frontend/src/app/core/workspace.store.ts#L545) handles `refresh_hierarchy` (reload tree), `focus_feeder` (load the feeder GeoJSON in the requested view; see [map overview](05-map-overview-and-feeder-loading.md)) and `show_route` (dashed blue line). See [generative UI](16-generative-ui-openui.md) and [chat turn](12-chat-turn-end-to-end.md).

## 5. Data contracts

**`FeederDesignSpec`** ([spec.py:33](../../backend/src/gridwright/design/spec.py#L33), `extra="forbid"`):

| Field | Type / default | Notes |
|---|---|---|
| `substation_code` | str (required) | Must exist (or `UNASSIGNED`) |
| `name` | str 1–120 | Stored upper-case on the `Feeder` |
| `feeder_code` | str? | Generated when omitted |
| `mode` | `geo` \| `schematic` = `geo` | |
| `route` | list[LonLat] = [] | Trunk path (geo), ≥ 2 points to be used |
| `start`, `destination` | LonLat? | Straight trunk when no route |
| `trunk_length_m` | 3000, 0 < x ≤ 30 000 | Ignored in geo mode when a route/destination exists |
| `construction` | `underground` \| `overhead` | Cable vs overhead trunk |
| `rmu_count` | 3, 0–30 | |
| `dt_strategy` | `hvds_1p` \| `three_phase` | |
| `dt_count` | 20, 0–600 | |
| `dt_kva` | float? > 0 | Picks the smallest DT ≥ this |
| `target_load_kva` | float? ≥ 0 | Spread evenly over DTs |
| `load_class`, `power_factor_pct` | `MIX`, 98 | Copied to every load |
| `tap_length_m`, `lateral_length_m` | 30 (≤ 2000), 60 (≤ 5000) | |
| `tie` | `TieSpec{to_feeder, to_node?, to_lonlat?}` | Normally-open tie |
| `trunk_/lateral_/tap_/busbar_/breaker_/switch_/fuse_/dt_equipment` | str? | Library ids; unknown id → 422 |

Example `POST /api/v1/feeders` body:

```json
{"substation_code": "RVSD", "name": "Elm Grove", "dt_count": 12, "rmu_count": 2,
 "route": [[77.2555, 28.7123], [77.2600, 28.7123], [77.2600, 28.7170]],
 "tie": {"to_feeder": "HLTP-11KV-000002"}}
```

Response `CreateResult` ([network_service.py:35](../../backend/src/gridwright/services/network_service.py#L35)), status 201:

```json
{"feeder": {"code": "RVSD-11KV-900001", "name": "ELM GROVE", "substation_code": "RVSD",
            "voltage_kv": 11.0, "mode": "geo", "status": "draft"},
 "summary": {"feeder": "RVSD-11KV-900001", "nodes": 52, "sections": 51, "transformers": 12,
             "open_points": 1, "conductor_length_m": 1310.4, "connected_load_kva": 150.0, "...": "..."},
 "bill_of_quantities": {"items": {"breaker:11KV_3P_1250A": 1, "fuse:11KV_3P_10A": 12,
                                  "switch:11KV_3P_400A": 5, "transformer:1P_6.35/0.24KV_25KVA": 12},
                        "conductor_m": {"11KV_3P_300_AL_XLPE": 949.2, "11KV_BUSBAR_AL": 8.0,
                                        "6.35KV_1P_1C X 95 SQ.MM": 360.0},
                        "connected_kva": 150.0},
 "validation": {"feeder": "RVSD-11KV-900001", "passed": true, "counts": {"error": 0, "warning": 0, "info": 1},
                "by_rule": {"...": 1}, "rulebook_version": "..."},
 "warnings": []}
```

**Bill of quantities** — [`bill_of_quantities(net)`](../../backend/src/gridwright/design/builder.py#L512): `items` counts every non-conductor, non-load device as `"<device type>:<equipment id>"`; `conductor_m` sums conductor `length_m` per equipment id (rounded to 0.1 m); `connected_kva` sums all loads. The same function serves `GET /feeders/{code}/boq` for any feeder (imported or edited).

**Command record** written on creation: `{"op": "build_feeder", "spec": {...FeederDesignSpec JSON...}}`, actor `agent` (chat) or `user` (REST).

**Preview** (`POST /feeders/preview`): `{feeder, geojson (FeatureCollection in the requested view), bill_of_quantities, warnings}`. The frontend does not call it today.

## 6. State, persistence and side effects

| What | Where |
|---|---|
| New `Feeder` entity | `store.save_entity()` → hierarchy (`.nahb` workspace in MemoryStore, or the feeders table in PostgresStore; see [persistence](03-persistence-store-and-database.md)) |
| Network (nodes, sections, devices, loads, source) | `store.save_network()`; the SLD document follows on first view ([24](24-sld-diagram.md)) |
| Audit record (`build_feeder` + spec) | `store.append_commands()` → command history (no inverse; not undoable) |
| Validation run (`trigger="create"`) | `RulebookService.record()` → validation history |
| Routes of the turn | `ToolContext.routes` (memory, one turn) and `thread.entities["last_route"]` (≤ 2000 coordinates, persisted with the thread) |
| Working context | `thread.entities["active_feeder"]`, `["active_substation"]` |
| Knowledge graph | Rebuilt in the background after the turn because `ctx.changed_feeders` is not empty |
| Frontend | `WorkspaceStore` tree refreshed, active feeder + view set, `route` signal set |
| Design profile | Read-only at runtime (file in `knowledge/`, or `design_profile` document in the database) |

## 7. Errors, edge cases and fallbacks

| Situation | Result |
|---|---|
| Unknown substation code in REST spec | `NotFoundError` → HTTP 404 |
| Unknown equipment id in the spec | `ValidationFailedError` → HTTP 422 / tool `{"error": ...}` |
| Profile default missing from the library | First non-placeholder item of that type + warning |
| No transformer of the needed phase count | `ValidationFailedError` |
| Geo mode with no route, start or substation location | `ValidationFailedError("Geo mode needs ...")` (builder) or a tool error asking for a start / `mode=schematic` |
| Substation name not found (tool) | Feeder created under `UNASSIGNED`, the text is geocoded as the start |
| Destination not found (tool) | Straight trunk of `trunk_length_m` to the east + note |
| OSRM unavailable | Straight-line route with `warning` (shown on the card) |
| `route_ref` unknown | Tool error "call plan_route first" |
| Tie feeder has no nodes | `ValidationFailedError` |
| Explicit `feeder_code` already used | `ValidationFailedError` |
| Spec out of bounds (e.g. `dt_count` 700) | Pydantic error → 422 / "Invalid arguments" |
| Undo right after creation | Refused; delete the feeder instead (`delete_feeder` needs approval) |
| `dt_count = 0` (HVDS) with RMUs | The trunk ends at the last RMU (no taps to reach `L`) |
| Validation errors after build | Feeder is still saved as draft; findings are reported on the card |

## 8. Configuration

| Setting | Default | Effect |
|---|---|---|
| `GRIDWRIGHT_KNOWLEDGE_DIR` | `<project>/knowledge` | Location of `design_profile.json` (typical equipment, envelope) |
| `GRIDWRIGHT_DATABASE_URL` | unset | With a database the profile is read from / learned into the `design_profile` document |
| `GRIDWRIGHT_GEO_OFFLINE` and map URLs | see [geo doc](09-geo-routing-and-geocoding.md) | Whether routes follow roads |
| Rule book parameters (`max_transformers`, `max_installed_kva`, `max_conductor_length_3p_m`, ...) | from profile envelope, then rule-book overrides | Validation after build |
| `FALLBACK_DEFAULTS` (code constant) | see 4.4 | Equipment when the profile has no value |
| `MAX_PLACE_DISTANCE_M` (code constant, tools.py) | 150 km | Geocoded starts/destinations farther from the network are dropped |

## 9. Tests

- [test_builder_loadflow.py](../../backend/tests/unit/test_builder_loadflow.py) `TestBuilder`: HVDS structure and phase rotation, geo trunk following a route (lengths and vertices), schematic without coordinates, three-phase DT sizing (smallest ≥ 500 kVA), normally-open tie, unknown equipment, feeder codes; `test_feeder_code_prefix_is_short_and_clean`.
- [test_profile.py](../../backend/tests/unit/test_profile.py): `feeder_metrics`, `build_design_profile` (typical equipment, patterns, fuse–DT pairs, envelope).
- [test_services.py](../../backend/tests/unit/test_services.py) `TestNetworks.test_create_feeder_and_tie`, `test_geo_needs_location`.
- [test_api.py](../../backend/tests/unit/test_api.py) `test_feeder_lifecycle` (preview, create, BoQ).
- [test_agents.py](../../backend/tests/unit/test_agents.py): `test_feeder_brief`, `test_schematic_three_phase_named`, `test_like`, `test_geo_feeder_with_unknown_place_still_builds`, `test_geo_feeder_from_coordinates_without_substation`, `test_supervisor_delegates_to_designer`.

```bash
cd backend && uv run pytest tests/unit/test_builder_loadflow.py tests/unit/test_profile.py tests/unit/test_services.py -q
```

## 10. How to extend or change this flow

- **New spec field** (e.g. `cable_parallel`): add it to `FeederDesignSpec` → use it in `_Builder` → expose it in `CreateFeederArgs` and the merge list in `create_feeder` ([tools.py:625](../../backend/src/gridwright/agents/tools.py#L625)) → optionally parse it in `parse_feeder_brief` → add a builder test.
- **New equipment role**: add a key to `FALLBACK_DEFAULTS`, a matching entry in `_typical_choices()`, regenerate the profile (`gridwright profile --eqp ... --net ...`, or `--db`), and call `_equipment(..., "<role>")` in the builder.
- **New topology pattern** (e.g. a lateral with a recloser): add a `_Builder` method that uses `node()`, `section()`, `device()`, `_load()`; keep ids under `<code>:`; make sure `GEO-002` lengths match drawn geometry within tolerance; run the validation tests.
- **New DT strategy**: extend `DtStrategy`, `_transformer()`, the station plan in `run()`, the tool description and `parse_feeder_brief`.
- Changing behaviour visible to the LLM: update the designer prompt in [prompts.py](../../backend/src/gridwright/agents/prompts.py) and the tool description.
- Always: update this doc's diagram and steps, its Change history, the README change log.

## 11. Change history

| Date | Change | Files |
|---|---|---|
| 2026-10-11 | ADR 0003 accepted: LLM fills `FeederDesignSpec`, deterministic builder creates topology | `docs/adr/0003-llm-plans-code-builds.md` |
| 2026-10-19 | Flow documented | — |
| 2026-10-28 | `build()` no longer applies `layout_commands` (removed); the SLD is laid out by `SldService` on first view | `services/network_service.py` |
| 2026-12-26 | A design follows the utility's practice: construction, transformer strategy, power factor, frequency and fuse sizes come from the learned `practice`; overhead laterals and taps; fallback equipment must suit the voltage | `design/builder.py`, `design/spec.py`, `knowledge/profile.py`, `services/container.py` |
