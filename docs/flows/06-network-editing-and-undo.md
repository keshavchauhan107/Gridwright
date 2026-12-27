# Network editing and undo

> Part of the [flow docs](README.md). Last verified against the code: 2026-10-19.

## 1. What it does

A feeder network changes only through typed **edit commands** (add/update/remove node, section, device, load; set
source; set head). The map's network tools, the device properties panel, the chat agents, the feeder builder, the
SLD tools and rule auto-fixes all produce the same commands. A batch is applied atomically to a copy;
applying each command returns its inverse, so every batch is stored with the batch that undoes it, and **Undo**
replays that inverse. After every edit the feeder is revalidated against the rule book and the run is recorded.
The model follows CYME's section/device structure (ADR 0001); the LLM never edits data directly, it emits commands
that code applies (ADR 0003).

## 2. Entry points

| Trigger | Where | Calls |
|---|---|---|
| Network tool click on the map (node, line, device, load) | [map-view.component.ts:563](../../frontend/src/app/features/map/map-view.component.ts#L563) `applyTool()` | `store.applyCommands()` → `POST /api/v1/feeders/{code}/commands` |
| Properties panel Apply / Remove | [device-properties.component.ts:205](../../frontend/src/app/features/map/device-properties.component.ts#L205), [:256](../../frontend/src/app/features/map/device-properties.component.ts#L256) | `store.applyCommands()` |
| Properties panel load | [device-properties.component.ts:114](../../frontend/src/app/features/map/device-properties.component.ts#L114) | `GET /api/v1/feeders/{code}/devices/{type}/{id}` |
| Undo button (map controls column, SLD editor top bar) | `map-view.component.ts`, `sld-view.component.ts` | `store.undo()` → `POST /api/v1/feeders/{code}/undo` |
| Validate button / map settings | [workspace.store.ts:198](../../frontend/src/app/core/workspace.store.ts#L198) `validateActive()` | `POST /api/v1/feeders/{code}/validate` ([11](11-validation-and-rulebook.md)) |
| REST batch | `POST /api/v1/feeders/{code}/commands` → [feeders.py:173](../../backend/src/gridwright/api/v1/feeders.py#L173) | `NetworkService.apply()` |
| REST undo | `POST /api/v1/feeders/{code}/undo` → [feeders.py:178](../../backend/src/gridwright/api/v1/feeders.py#L178) | `NetworkService.undo()` |
| REST history | `GET /api/v1/feeders/{code}/history?limit=` → [feeders.py:183](../../backend/src/gridwright/api/v1/feeders.py#L183) | `NetworkService.history()` |
| REST auto-fix | `POST /api/v1/feeders/{code}/fix` → [feeders.py:197](../../backend/src/gridwright/api/v1/feeders.py#L197) | `NetworkService.auto_fix()` → `apply()` |
| SLD view tools | [`SldViewComponent.applyTool`](../../frontend/src/app/features/sld/sld-view.component.ts#L334) | `store.applyCommands()` → `POST /commands` ([24](24-sld-diagram.md)) |
| Agent tools | `edit_feeder`, `set_switch`, `undo_last_change`, `auto_fix` in [tools.py:703](../../backend/src/gridwright/agents/tools.py#L703) | `NetworkService.apply()` / `.undo()` ([14](14-agent-tools-and-specialists.md)) |

## 3. Flow at a glance

```mermaid
sequenceDiagram
    participant MV as MapView / DeviceProperties
    participant WS as WorkspaceStore
    participant R as POST /feeders/{code}/commands
    participant NS as NetworkService.apply
    participant CMD as domain.commands (parse_commands, apply_batch, Editor)
    participant ST as Store
    participant RB as validate() + RulebookService.record

    MV->>WS: applyCommands(commands, summary)
    WS->>R: {commands, summary}
    R->>NS: apply(code, commands, summary)
    NS->>CMD: parse_commands(raw) (discriminated by "op")
    NS->>ST: get_network(code)
    NS->>CMD: apply_batch(net, cmds)
    CMD-->>NS: (new_net, inverse) or CommandError
    NS->>ST: save_network(new_net)
    NS->>ST: append_commands(CommandRecord{commands, inverse})
    NS->>RB: validate(trigger="edit") (rules + load flow)
    NS-->>R: ChangeResult{record_id, summary, validation}
    R-->>WS: 200
    WS->>WS: reloadActive() → focusFeeder(fresh)
    WS-->>MV: activeGeojson updated → map + panel reload

    Note over WS,NS: Undo
    WS->>R: POST /feeders/{code}/undo
    R->>NS: undo(code)
    NS->>ST: history(code, 200) → newest record not undone, actor != "undo"
    NS->>NS: apply(code, record.inverse, actor="undo")
    NS->>ST: mark_undone(record.id)
```

## 4. Step-by-step walkthrough

### 4.1 The network model

[`FeederNetwork`](../../backend/src/gridwright/domain/network.py#L121) holds `feeder_code`, `head_node_id`, `source`,
`nodes`, `sections`, `devices`, `loads`:

- [`Node`](../../backend/src/gridwright/domain/network.py#L23): `id`, `lonlat` (map, EPSG:4326), `label`. Where a node
  is drawn on the single-line diagram lives in the SLD document ([24](24-sld-diagram.md)); a legacy `schematic_xy`
  in input is dropped.
- [`Section`](../../backend/src/gridwright/domain/network.py#L48): edge `from_node` → `to_node`, `phase` (default `ABC`),
  polyline `vertices`.
- [`Device`](../../backend/src/gridwright/domain/network.py#L60): `id` (unique per type), `type`
  ([`DeviceType`](../../backend/src/gridwright/domain/enums.py#L12): cable, overhead_line, transformer, breaker, switch,
  fuse, recloser, sectionalizer, shunt_capacitor, regulator, spot_load), `section_id`, `location`
  ([`DeviceLocation`](../../backend/src/gridwright/domain/enums.py#L128) body/from/to), `equipment_id`, `phase` (closed
  phases of switching devices), `state` (open/closed), `length_m` (conductors), `normal_feeding_node`, `label`,
  `attributes`. `uid = "<type>:<id>"`.
- [`CustomerLoad`](../../backend/src/gridwright/domain/network.py#L84): keyed by `(device_id, customer_id)` on a
  `spot_load` device; `kva`, `power_factor_pct`, `consumer_class`, `phase`, `load_year`.
- [`Source`](../../backend/src/gridwright/domain/network.py#L109): `node_id`, `equipment_id`, `kvll`, impedance.
- Enum helpers: `is_conductor` (cable, overhead_line), `is_protective`, `is_switching` (protective + switch),
  [`Phase`](../../backend/src/gridwright/domain/enums.py#L79) set logic. CYME integer codes are kept for lossless
  import/export.
- [`reference_errors()`](../../backend/src/gridwright/domain/network.py#L144) and
  [`summary()`](../../backend/src/gridwright/domain/network.py#L177) (the digest returned after every edit).
- Topology lives in [`NetworkGraph`](../../backend/src/gridwright/domain/graph.py#L28): a section with an open
  switching device does not conduct; BFS from the head gives the radial tree (`parent`, `depth`, `children`,
  `loop_sections`) used by rules, load flow and layout.

### 4.2 Commands and their inverses

All commands are Pydantic models with `extra="forbid"` and an `op` literal, joined into the discriminated union
[`Command`](../../backend/src/gridwright/domain/commands.py#L121). [`Editor.apply()`](../../backend/src/gridwright/domain/commands.py#L180)
works on dicts keyed by id (nodes, sections), `(type, id)` (devices) and `(device_id, customer_id)` (loads):

| `op` | Fields | Checks (raise `CommandError`) | Inverse |
|---|---|---|---|
| [`add_node`](../../backend/src/gridwright/domain/commands.py#L28) | `node` | id unused | `remove_node` |
| [`update_node`](../../backend/src/gridwright/domain/commands.py#L33) | `id`, `lonlat`, `label`, `clear_lonlat` | node exists | `update_node` with all previous values |
| [`remove_node`](../../backend/src/gridwright/domain/commands.py#L42) | `id` | exists, no section touches it, not the head | `add_node` |
| [`add_section`](../../backend/src/gridwright/domain/commands.py#L47) | `section` | id unused, both nodes exist, from ≠ to | `remove_section` |
| [`update_section`](../../backend/src/gridwright/domain/commands.py#L52) | `id`, `phase`, `vertices` | exists | `update_section` with previous phase and vertices |
| [`remove_section`](../../backend/src/gridwright/domain/commands.py#L59) | `id` | exists; also removes its devices and their loads | `restore` (section, devices, loads) |
| [`add_device`](../../backend/src/gridwright/domain/commands.py#L66) | `device` | `(type, id)` unused, section exists | `remove_device` |
| [`update_device`](../../backend/src/gridwright/domain/commands.py#L71) | `type`, `id` + any of `equipment_id`, `state`, `phase`, `length_m` (≥ 0), `location`, `label`, `attributes` | device exists | `update_device` with all previous values |
| [`remove_device`](../../backend/src/gridwright/domain/commands.py#L84) | `type`, `id` | exists; removes loads of a spot load | `restore` (device, loads) |
| [`add_load`](../../backend/src/gridwright/domain/commands.py#L90) | `load` | key unused, spot load device exists | `remove_load` |
| [`remove_load`](../../backend/src/gridwright/domain/commands.py#L95) | `device_id`, `customer_id` | exists | `add_load` |
| [`set_source`](../../backend/src/gridwright/domain/commands.py#L101) | `source` or `null` | source node exists | `set_source` previous |
| [`set_head`](../../backend/src/gridwright/domain/commands.py#L106) | `node_id` | node exists | `set_head` previous |
| [`restore`](../../backend/src/gridwright/domain/commands.py#L111) | `nodes`, `sections`, `devices`, `loads` | none (internal) | removes loads, devices, sections, nodes in that order |

Partial updates use [`_explicit()`](../../backend/src/gridwright/domain/commands.py#L142) (`model_fields_set`): only
fields the caller sent change. For `update_device`, an explicit `null` clears `equipment_id`, `phase`, `length_m` or
`label`, while `state`, `location` and `attributes` ignore `null` (they cannot be cleared). For `update_node`, explicit
`null` clears `lonlat`/`label` (`clear_lonlat: true` does the same for `lonlat`). For
`update_section`, `null` values are ignored. Inverses carry every previous value explicitly, so undo restores even
cleared fields. `attributes` in `update_device` replaces the whole dict.

[`apply_batch(net, commands)`](../../backend/src/gridwright/domain/commands.py#L325) builds one `Editor` (a copy of the
network's dicts), applies the commands in order and prepends each inverse (`inverse = editor.apply(cmd) + inverse`),
so the undo batch runs in reverse order. Any `CommandError` is re-raised as
`Command <i> (<op>) failed: <reason>` with `details={"index": i}`; nothing is committed because the original network
was never touched. [`parse_commands(raw)`](../../backend/src/gridwright/domain/commands.py#L339) validates a list of dicts
through `COMMANDS_ADAPTER`. The REST body model `CommandBatch` types commands as plain dicts, so a malformed command
is only caught here, as a Pydantic `ValidationError` that no handler maps (see section 7).

### 4.3 Applying a batch: `NetworkService.apply()`

[`apply(feeder_code, commands, *, actor="user", thread_id=None, summary="", validate_after=True)`](../../backend/src/gridwright/services/network_service.py#L77):

1. Accepts either command objects or raw dicts (decided by the first element); dicts go through `parse_commands`.
   Empty → `ValidationFailedError("No commands to apply")`.
2. `store.get_network(code)` (404 if the feeder does not exist).
3. `apply_batch(net, cmds)` → `(new_net, inverse)`.
4. `store.save_network(new_net)`: `MemoryStore` replaces the network and schedules an autosave; `PostgresStore`
   [`replace_network`](../../backend/src/gridwright/db/repository.py#L261) deletes the feeder's `customer_load`,
   `device`, `section`, `node` rows, updates `head_node_id`, `source` and increments `version` (which changes the
   overview fingerprint, see [05](05-map-overview-and-feeder-loading.md)), then bulk-inserts in chunks of 5000.
5. `store.append_commands(CommandRecord(...))` with `actor`, `thread_id`, `summary or "<n> edit(s)"`, `commands`
   and `inverse` as JSON dumps. `MemoryStore` assigns `last id + 1` and keeps the last 500 records in the workspace
   provenance; `PostgresStore` inserts an `edit_command` row (`command = {summary, commands}`,
   `inverse = {commands}`).
6. If `validate_after`, [`validate(code, net=new_net, trigger="edit", actor, thread_id)`](../../backend/src/gridwright/services/network_service.py#L227):
   loads the feeder (voltage sets `nominal_kv`), the node index of other feeders and the library, runs a load flow
   when the network has a head and loads, evaluates the active rule book and records a validation run (trigger
   `edit`). See [11](11-validation-and-rulebook.md) and [10](10-load-flow-analysis.md).
7. Returns [`ChangeResult`](../../backend/src/gridwright/services/network_service.py#L28): `feeder_code`, `record_id`,
   `summary` (new network digest), `validation` (`ValidationReport.summary()`: `passed`, `counts`, `by_rule`,
   `rulebook_version`).

Save and history append are separate store calls (in PostgreSQL, separate transactions).

### 4.4 Undo: `NetworkService.undo()`

[`undo(feeder_code, actor="user")`](../../backend/src/gridwright/services/network_service.py#L121):

1. Reads the last 200 records of the feeder, newest first.
2. Picks the first record that is not `undone` and whose actor is not `undo`. So repeated Undo walks back through
   edits; an undo itself is never undone (there is no redo). `layout`, `agent` and `user` records are all undoable.
3. A record whose first command op is `build_feeder` or `import_sketch` (feeder creation, stored without an inverse)
   raises `ValidationFailedError` "Undoing a feeder creation deletes it; delete the feeder instead".
4. None found → `NotFoundError("Nothing to undo on ...")` (404). Imported feeders have no records.
5. Parses `record.inverse` and calls `apply(..., actor="undo", summary="Undo #<id>: <summary>")`, which saves,
   appends an `undo` record and revalidates.
6. `store.mark_undone(record.id)`: sets `undone` on the memory record, or `command.undone = true` in the
   `edit_command` JSON.

### 4.5 History, auto-fix, layout

- [`history()`](../../backend/src/gridwright/services/network_service.py#L135) → newest first `CommandRecord`s.
- [`auto_fix()`](../../backend/src/gridwright/services/network_service.py#L264) validates, collects the de-duplicated
  `fix` command dicts of all findings and applies them as one batch (`summary "Auto-fix N finding(s)"`); `None` when
  no finding has a fix (`{"applied": false}`).
- Layout is no longer a network edit: `relayout()` was removed on 2026-10-28. The SLD layout is a separate
  document (`POST /feeders/{code}/sld/layout`, [24](24-sld-diagram.md)); moving symbols creates no edit command.

### 4.6 Frontend: the network tools rail (removed 2026-11-13)

> Removed at the user's request: devices are now placed and edited in the SLD editor ([24](24-sld-diagram.md)),
> whose saves become the same commands. Undo and Validate moved to the map view's right control column
> (`map-view.component.ts`). `TOOL_GROUPS`/`store.selectTool` remain in the code but no UI activates a tool. The
> text below describes the rail as it was.

[`NetworkToolsComponent`](../../frontend/src/app/features/map/network-tools.component.ts#L83) renders
[`TOOL_GROUPS`](../../frontend/src/app/core/symbols.ts#L65) as a rail of six group buttons, then Undo and Validate
(both disabled without an active feeder). Clicking a group opens a flyout ([`toggle()`](../../frontend/src/app/features/map/network-tools.component.ts#L93));
a single-tool group (Substation) selects its tool at once; opening loads the library for its tools
([07](07-equipment-library-and-picker.md)). Clicking a tool calls
[`store.selectTool()`](../../frontend/src/app/core/workspace.store.ts#L452) (toggles; warns when there is no active
feeder, except for the substation tool). The active tool shows its equipment picker and hint.

| Group | Tools (`id` → behaviour, device type, default location) |
|---|---|
| `source` Substation | `grid` → substation |
| `lines` Lines & cables | `cable` (3P), `tap` (1P cable, phase `A`), `overhead`, `busbar` (overhead_line) → line |
| `switchgear` Switchgear & protection | `breaker`, `switch`, `fuse`, `recloser`, `sectionalizer` → device at `from`; `tie` → open switch at `to` |
| `transformers` | `dt1p`, `dt3p` → transformer at `to`; `regulator` at `body` |
| `loads` Loads & compensation | `load`, `customer` → load; `capacitor` → shunt_capacitor at `to` |
| `nodes` Nodes & buses | `node`, `bus` → node |

### 4.7 Frontend: drawing interactions on the map

With a tool active, [`onClick()`](../../frontend/src/app/features/map/map-view.component.ts#L835) calls
[`applyTool()`](../../frontend/src/app/features/map/map-view.component.ts#L910). New ids come from
[`newId(prefix)`](../../frontend/src/app/features/map/map-view.component.ts#L901): `<feeder>:<prefix><base36 time><random>`.
Coordinates come from `nodeProps()`: `lonlat` (the map tools work in the Map view only). In the Schematic view the
same tools act on the SLD canvas instead: device on a clicked wire, load on a busbar/junction, node at the clicked
point, line between anchors (length prompted); the new nodes are then placed where they were clicked in the SLD
document ([24](24-sld-diagram.md) §4.7).

- **substation**: [`placeSubstation()`](../../frontend/src/app/features/map/map-view.component.ts#L951) creates a
  hierarchy element, not a network edit ([04](04-hierarchy-management.md)).
- **node**: one `add_node` (`label: "BUS"` for the bus tool).
- **line**: [`drawLine()`](../../frontend/src/app/features/map/map-view.component.ts#L972). First click must hit an
  existing node or the source (the source maps to the head node); it sets `lineStart`, and `onMove()` draws a dashed
  draft line. Second click: an existing different node becomes the end, otherwise a new node is added. The batch is
  `[add_node?, add_section (phase A for tap, else ABC), add_device (conductor, id = section id, equipment from the
  picker, length_m = haversine length, min 1)]`. On success the end becomes the next start,
  so clicks continue the line.
- **device**: the click must hit an active section; one `add_device` with the tool's type and location, equipment
  from the picker, `phase` = section phase for switching devices (`NONE` for the tie), `state` `open` for the tie.
- **load**: [`placeLoad()`](../../frontend/src/app/features/map/map-view.component.ts#L1004) needs a node, prompts for
  kVA, then `[add_node (small offset), add_section, add_device spot_load, add_load (customer_id "<dev>-C1",
  class "Domestic" for the customer tool else "MIX", pf 95, ABC)]`.

Esc or right-click cancels the tool (`cancelTool()` clears `lineStart` and the draft); Esc without a tool clears the
selection.

[`store.applyCommands(commands, summary)`](../../frontend/src/app/core/workspace.store.ts#L473) posts the batch,
then `reloadActive()` (re-fetches the active feeder bypassing the view cache) and shows `summary` as a success toast;
on error it shows the problem `detail` ("Command 1 (remove_node) failed: ...") and returns `false`.

### 4.8 Frontend: the device properties panel

1. Selection: clicking an active device sets `store.selected = {type, id}`; clicking a section selects its cable or
   overhead line (from the section's `devices` list). The map rings the selection (`gridplan-selection`).
2. [`DevicePropertiesComponent`](../../frontend/src/app/features/map/device-properties.component.ts#L46) has an
   effect on `selected`, `activeFeeder` and `activeGeojson`, so it reloads after every redraw (edits, undo, agent
   changes). [`load()`](../../frontend/src/app/features/map/device-properties.component.ts#L114) calls
   `GET /feeders/{code}/devices/{type}/{id}` (the id's `/` segments are encoded one by one), ignores stale responses,
   keeps an unsaved draft of the same device, and closes the panel if the device is gone (404, e.g. after undo).
3. Backend [`device_detail()`](../../backend/src/gridwright/api/v1/feeders.py#L140) loads the network, finds the
   device (404 otherwise), its section, sibling devices on that section (`type`, `id`, `equipment_id`, `state`), its
   customer loads (spot loads), the equipment type via `EquipmentType.for_device` and the library record (without
   `raw`), and `equipment_missing` when an id is set but not found.
4. The draft ([`toDraft()`](../../frontend/src/app/features/map/device-properties.component.ts#L290)) holds type,
   equipment, state, phase, location, label, length, attributes as key/value rows, and loads. Editing helpers:
   `setType()` swaps within a family (breaker/switch/fuse/recloser/sectionalizer, or cable/overhead_line) and
   pre-selects a typical or first library item; `setState('open')` sets phase `NONE`, closing restores the section
   phase; loads and attributes can be added/removed. [`changes`](../../frontend/src/app/features/map/device-properties.component.ts#L85)
   lists the changed fields (drives "Apply N changes" and Revert).
5. [`apply()`](../../frontend/src/app/features/map/device-properties.component.ts#L205) validates kVA ≥ 0, power
   factor 0-100 and length ≥ 0, then builds **one batch**: a type swap is `remove_device` + `add_device` (same id and
   section, new type); otherwise one `update_device` with only the changed fields. Attribute rows go back to an
   object with [`attrObject()`](../../frontend/src/app/features/map/device-properties.component.ts#L306) (values that
   look like numbers, booleans or JSON are parsed unless the old value was a string). Loads: `remove_load` for every
   removed or changed customer, then `add_load` for every new or changed one. One `applyCommands` call means one
   history record, so one Undo reverts the whole panel change. After a type swap the selection moves to the new uid.
6. [`remove()`](../../frontend/src/app/features/map/device-properties.component.ts#L256): a conductor removes its
   whole section (`remove_section`, which also removes the devices on it), any other device `remove_device`.
7. Findings shown in the panel are `store.findings()` filtered by the device uid.

### 4.9 Revalidation after an edit

The backend revalidates on every `apply()` (except layout) and records the run, and `ChangeResult.validation`
carries the summary. The UI does not read it: `applyCommands()` only reloads the map. The findings list
(`store.findings`) changes only when the user presses Validate (`validateActive()`), the agent sends a
`show_findings` action, or the findings panel is closed. So after a manual edit the findings shown may be stale until
the next validation. Details of rules and runs: [11-validation-and-rulebook.md](11-validation-and-rulebook.md).

## 5. Data contracts

`POST /api/v1/feeders/RVSD-11KV-000001/commands` (body model
[`CommandBatch`](../../backend/src/gridwright/api/v1/feeders.py#L25)):

```json
{"summary": "Added 3-phase cable (74 m)",
 "commands": [
   {"op": "add_node", "node": {"id": "RVSD-11KV-000001:Nmgx3k1a", "lonlat": [77.2871, 28.6801]}},
   {"op": "add_section", "section": {"id": "RVSD-11KV-000001:Smgx3k2b", "from_node": "N7",
     "to_node": "RVSD-11KV-000001:Nmgx3k1a", "phase": "ABC"}},
   {"op": "add_device", "device": {"id": "RVSD-11KV-000001:Smgx3k2b", "type": "cable",
     "section_id": "RVSD-11KV-000001:Smgx3k2b", "location": "body",
     "equipment_id": "11KV_3P_300_AL_XLPE", "length_m": 74.2}}
 ]}
```

Response [`ChangeResult`](../../backend/src/gridwright/services/network_service.py#L28):

```json
{"feeder_code": "RVSD-11KV-000001", "record_id": 42,
 "summary": {"feeder": "RVSD-11KV-000001", "nodes": 413, "sections": 412, "devices": {"cable": 381, "...": 0},
             "transformers": 12, "open_points": 1, "conductor_length_m": 8197.6, "connected_load_kva": 2150.0,
             "georeferenced_nodes": 413},
 "validation": {"feeder": "RVSD-11KV-000001", "passed": true, "counts": {"error": 0, "warning": 2, "info": 0},
                "by_rule": {"EQP-003": 2}, "rulebook_version": "..."}}
```

Properties-panel batch (switch opened and relabelled, one customer changed):

```json
[{"op": "update_device", "type": "switch", "id": "SW3", "state": "open", "phase": "NONE", "label": "TIE-2"},
 {"op": "remove_load", "device_id": "LD9", "customer_id": "LD9-C1"},
 {"op": "add_load", "load": {"device_id": "LD9", "customer_id": "LD9-C1", "consumer_class": "Domestic",
   "kva": 12, "power_factor_pct": 95, "phase": "ABC"}}]
```

`GET /api/v1/feeders/{code}/devices/{type}/{id}` (TS `DeviceDetail`):

```json
{"feeder": "RVSD-11KV-000001",
 "device": {"id": "DT4", "type": "transformer", "section_id": "S40", "location": "to",
            "equipment_id": "1P_6.35/0.24KV_25KVA", "phase": null, "state": "closed", "length_m": null,
            "normal_feeding_node": null, "label": null, "attributes": {}},
 "section": {"id": "S40", "from_node": "N39", "to_node": "N40", "phase": "A", "vertices": []},
 "siblings": [{"type": "cable", "id": "S40", "equipment_id": "6.35KV_1P_1C X 95 SQ.MM", "state": "closed"}],
 "loads": [], "equipment_type": "transformer",
 "equipment": {"type": "transformer", "id": "1P_6.35/0.24KV_25KVA", "rated_kva": 25, "phases": 1, "params": {}},
 "equipment_missing": false}
```

`GET /api/v1/feeders/{code}/history` → `CommandRecord[]`
([store/base.py:23](../../backend/src/gridwright/store/base.py#L23)): `id`, `feeder_code`, `thread_id`, `actor`
(`user`, `agent`, `undo`, `layout`, ...), `summary`, `commands`, `inverse`, `created_at`, `undone`.

DB: `edit_command(id, feeder_code, thread_id, actor, command JSON {summary, commands, undone?}, inverse JSON
{commands}, created_at)`, index `ix_edit_command_feeder_id` (migration 0005); network tables replaced per save.

## 6. State, persistence and side effects

- Every successful batch: network replaced, one history record, one validation run (trigger `edit`, or none for
  layout), `feeder.version` +1 in PostgreSQL (invalidates the overview cache), workspace autosave in memory mode.
- Undo: the same, plus `undone` flag on the original record.
- Frontend: `activeGeojson` (via `reloadActive`), `toast`, `selected` (closed on remove, moved on type swap),
  `activeTool`, `equipmentChoice`; map-local `lineStart` and the draft source. `findings` is not refreshed by edits.
- Agent edits additionally add the feeder to `ctx.changed_feeders` and emit a `focus_feeder` UI action.

## 7. Errors, edge cases and fallbacks

| Situation | Error | HTTP / UI |
|---|---|---|
| Unknown feeder | `NotFoundError` | 404; toast with detail |
| Command fails (duplicate id, missing node/section/device, removing a node with sections or the head, self-loop) | `CommandError` (a `ValidationFailedError`) "Command i (op) failed: ...", `details.index` | 422; toast "The edit was rejected" or the detail |
| Empty batch | `ValidationFailedError` | 422 |
| Unknown `op` or bad field in a command dict | Pydantic `ValidationError` from `parse_commands` inside the service (not a `GridPlanError`) | 500 problem "Internal server error" |
| Nothing to undo | `NotFoundError` | 404; toast "Nothing to undo" (info) |
| Undo of a feeder creation | `ValidationFailedError` | 422 |
| Device detail for an unknown device / bad type | `NotFoundError` / enum validation | 404 / 422; the panel closes |
| Tool used with no active feeder | `applyCommands` returns `false` silently | toast from `selectTool` only |

Batches are atomic in the domain; there is no locking between concurrent editors of the same feeder (last write wins
on `save_network`). Undo looks back at most 200 records. The properties panel never sends `normal_feeding_node`.

## 8. Configuration

| Setting / constant | Default | Effect |
|---|---|---|
| `GRIDWRIGHT_DATABASE_URL` | unset | History in `edit_command` vs workspace provenance (last 500 records) |
| `GRIDWRIGHT_WORKSPACE_FILE` | `backend/var/workspace.nahb` | Where memory-mode edits are saved (0.5 s debounce) |
| Design profile `typical` (`knowledge/design_profile.json`) | see file | Default equipment per tool role (`meta.typical_equipment`) |
| `FAMILIES`, `PHASES` | [device-properties.component.ts:18](../../frontend/src/app/features/map/device-properties.component.ts#L18) | Allowed type swaps, phase buttons |
| `TOOL_GROUPS` | [symbols.ts:61](../../frontend/src/app/core/symbols.ts#L61) | Tools, behaviours, device types, locations, equipment roles |

## 9. Tests

- [test_graph_commands_layout.py](../../backend/tests/unit/test_graph_commands_layout.py) `TestCommands`: apply and
  undo restore the original, remove_section restores devices and loads, batch atomicity, errors, guards, explicit
  `None` clears and undo restores, `parse_commands`.
- [test_services.py](../../backend/tests/unit/test_services.py) `test_apply_undo_history` (history order, `undo`
  actor, `undone` flag), `test_auto_fix`.
- [test_api.py](../../backend/tests/unit/test_api.py) `test_feeder_lifecycle` (commands, undo, device detail,
  history count, fix, layout) and `test_bad_commands_are_rejected_atomically`.
- [test_domain.py](../../backend/tests/unit/test_domain.py) `TestNetwork`, `TestEnums`.
- [tests/e2e/test_ui.py](../../backend/tests/e2e/test_ui.py) `test_device_properties_and_equipment_picker`.
- [symbols.spec.ts](../../frontend/src/app/core/symbols.spec.ts) checks the 6 groups, 19 tools and their device and
  equipment types.
- Run: `cd backend && uv run pytest tests/unit/test_graph_commands_layout.py tests/unit/test_services.py tests/unit/test_api.py`.

## 10. How to extend or change this flow

- **New command**: add a `_Cmd` subclass with an `op` literal in [commands.py](../../backend/src/gridwright/domain/commands.py),
  add it to the `Command` union, add a `case` in `Editor.apply()` that returns an exact inverse, add a round-trip test
  in `TestCommands`; document it for the agent prompts ([14](14-agent-tools-and-specialists.md)) and in the `edit_feeder`
  tool description if the LLM should use it.
- **New device type**: `DeviceType` (+ CYME code map), `EquipmentType.for_device` mapping, `_KIND_PRIORITY` in
  geojson, `DEVICE_ICONS`/`SYMBOLS`, a tool in `TOOL_GROUPS`, `LABELS`/`FAMILIES` in the properties panel, the CIM
  mapping ([19](19-nahb-files-and-cim-export.md)), importers ([18](18-import-cyme-and-cim.md)) and rules
  ([11](11-validation-and-rulebook.md)).
- **New map tool**: add a `ToolDef` (behaviour, deviceType, equipmentType, equipmentRole, location); if the behaviour
  is new, add a case in `applyTool()` and `toolHint()`; update `symbols.spec.ts` counts.
- **New editable property in the panel**: add it to `Draft`, `toDraft`, `changes`, the `update_device` construction
  in `apply()` and the template; the backend `UpdateDevice` must accept it.
- **Show fresh findings after edits**: read `ChangeResult.validation` in `applyCommands()` or call
  `validateActive()`.
- Then update this doc's diagram and steps, its change history, the change log in [README.md](README.md) and
  `prompt.md`.

## 11. Change history

| Date | Change | Files |
|---|---|---|
| 2026-10-17 | Device properties panel: edit library item, type swap, state, phases, position, label, length, customers, attributes as one undoable batch; `GET /feeders/{code}/devices/{type}/{id}` | `device-properties.component.*`, `api/v1/feeders.py` |
| 2026-10-17 | Migration 0005: `ix_edit_command_feeder_id` for history and undo | `0005_network_read_indexes.py` |
| 2026-10-19 | Flow documented | — |
| 2026-10-28 | `UpdateNode.schematic_xy` and `NetworkService.relayout()` removed (SLD is its own document); network tools also work on the SLD canvas | `domain/commands.py`, `services/network_service.py`, `features/sld/sld-view.component.ts`, `map-view.component.ts` |
| 2026-11-13 | Network tools rail removed (devices are placed in the SLD editor); Undo and Validate moved to the map's right control column | `features/map/map-view.component.ts`, `features/map/network-tools.component.*` (deleted) |
| 2026-12-13 | apply_study_recommendation applies add_der as add_node + add_section + add_device (pv / bess / generator) and add_protection as a new fuse / recloser | services/study_apply.py |
