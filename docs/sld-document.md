# SLD document 2.0 — the editor's `DiagramFile` as the platform's single-line diagram

> Contract for the 2026-11-12 transformation (ADR 0012). Implemented and verified 2026-11-12; §10 lists the details
> settled during implementation. Backend (`gridplan.sld`), frontend
> (`features/sld` on `ngx-sldeditor`) and `gridwright-vision` all read and write exactly this document.
> It replaces `gridplan.sld` 1.0 (`SldDiagram`: `elements[].at` = box centre, `SldEnd`, `route`).

## 1. Principles

1. **One drawing format.** A feeder's SLD is a `DiagramFile` — the JSON the SLD editor
   (`ngx-sldeditor`, port of sldeditor 0.33.1) opens and saves. Base format:
   [`frontend/projects/ngx-sldeditor/docs/data-model.md`](../frontend/projects/ngx-sldeditor/docs/data-model.md). No second diagram model anywhere.
2. **The network stays the electrical truth.** `FeederNetwork` (nodes, sections, devices, loads;
   `network.schema.json`) keeps topology, equipment, map geometry, rules, CIM. The diagram *draws*
   it. Every drawn thing that stands for a network item carries a `ref` to it.
3. **Properties come from the equipment library**, never from the symbol. A symbol is only a
   picture with pins. What a device *is* (ratings, impedances, maker) is its library record
   (`Device.equipment_id`); what was *set* on this one device (tap position, pickup…) is stored
   on the device (`Device.attributes["settings"]`). See §6.
4. **Additive extension.** The platform adds optional fields to the base format (`ref`,
   `equipment`, `meta.gridplan`). A plain sldeditor file is a valid SLD document without them, and
   the original editor ignores them.

## 2. Coordinates and symbols

- Coordinate system `SLD-GRID`: diagram units, y down, snap grid **10** (was 20).
- A device placement `layout[id].at` is the symbol's **hotspot** (the library drawing's local
  origin), not a box centre. Terminal position = `at + R(rot)·M(mirror)·scale·(terminal.x, terminal.y)`
  with the terminal coordinates of the symbol catalogue (mirror flips x before rotation; rotation is
  clockwise on screen, y down — same as the editor's `transformPoint`).
- Symbol catalogue: **`docs/nahb-schema/sld-symbols.json`** (118 symbols: id, English name,
  category, viewBox, width, height, svg, terminals, state, params). Generated from the editor's
  element library by `frontend/projects/ngx-sldeditor/scripts/export-symbols.mjs` (`npm run symbols:export`,
  `symbols:check` in `frontend/`). The backend and
  gridwright-vision vendor a copy each, guarded by drift tests. It replaces the three hand-kept `KINDS`
  tables.

### Network device type → symbol kind

| Network | Symbol `kind` | Pins (series: upstream → downstream) |
|---|---|---|
| source | `grid-source` | `t_bottom` |
| breaker | `breaker` | `t1` → `t2` |
| switch | `load-switch` (`disconnector` when `attributes.cim_type == "Disconnector"`) | `t1` → `t2` |
| fuse | `fuse` | `t1` → `t2` |
| recloser | `recloser` | `t1` → `t2` |
| sectionalizer | `sectionalizer` | `t1` → `t2` |
| regulator | `voltage-regulator` | `t1` → `t2` |
| transformer | `transformer-2w` | `t1` → `t2` |
| shunt_capacitor | `shunt-capacitor` | `t1` (its `t_bottom` stays free) |
| spot_load | `load` (`generator` when `attributes.cim_type` is `SynchronousMachine`/`GeneratingUnit` or `attributes.der`) | `t_top` / `t_bottom` |
| pv | `pv` | `t_dc` (turned 180°) |
| bess | `battery` | `t_left` (turned 90°) |
| generator | `genset` | `t_out` (turned 180°) |
| cable, overhead_line | no symbol — the wires of their section | — |

Reverse (symbol placed in the editor → device type): `breaker`→breaker, `load-switch`/`disconnector`/
`fuse-switch-disconnector`→switch (disconnector sets `cim_type`), `fuse`→fuse, `recloser`→recloser,
`sectionalizer`→sectionalizer, `voltage-regulator`→regulator, `transformer-2w`/`autotransformer`→
transformer, `shunt-capacitor`→shunt_capacitor, `load`→spot_load, `generator`→spot_load with
`attributes.der = true`, `pv`→pv, `battery`→bess, `genset`→generator, `grid-source`→source. **Every other kind is drawing-only**: it is kept in
the diagram (CT, PT, arrester, earth, meters, relays…), has no `ref`, and is electrically
transparent for the network (a two-pin drawing-only symbol in a chain is passed through; a one-pin
one is ignored).

## 3. Extension fields

```jsonc
{
  "version": "1",
  "meta": {
    "title": "FDR-12",
    "gridplan": {                       // platform block
      "format": "gridplan.sld",
      "format_version": "2.0.0",
      "feeder_code": "FDR-12",
      "revision": 7,                    // optimistic lock, +1 per stored change
      "source": "auto",                 // auto | user | sketch | vision | migrated
      "underlay": {                     // only in sketch review / gridwright-vision output
        "kind": "image", "href": "x.underlay.jpg", "width": 3200, "height": 2240,
        "at": [0, 0], "scale": 0.5, "opacity": 0.35, "ref": "gridwright_vision:prepared"
      }
    }
  },
  "elements": [
    { "id": "breaker_CB12", "kind": "breaker", "name": "CB12",
      "ref": "breaker:CB12",                               // network device uid "<type>:<id>" | "source:<id>"
      "equipment": { "type": "breaker", "id": "11KV_3P_630A" },   // library key, null-able
      "state": { "open": false },
      "params": { "In": 630 } }                            // display values rendered from the library (§6)
  ],
  "buses":     [ { "id": "bus_N4", "ref": "node:N4", "name": "N4", "layout": { "at": [200, 100], "span": 320 } } ],
  "junctions": [ { "id": "j_N7",  "ref": "node:N7", "layout": { "at": [340, 220] } } ],
  "wires":     [ { "id": "w_3f9a1c", "ends": ["bus_N4", "breaker_CB12.t1"], "ref": "section:S12",
                   "path": [[200,100],[200,140]] } ],
  "layout": { "breaker_CB12": { "at": [200, 160] } }
}
```

- **Ids** are handles, not references: `[A-Za-z0-9_:-]` only (the editor splits pin references at
  the first `.`), unique across elements, buses and junctions. Rendered ids are derived from the
  ref (`breaker:CB12` → `breaker_CB12`, node `N4` → `bus_N4` / `j_N4`), made unique with a
  numeric suffix. Wire ids are the editor's `wireIdFromEnds` hash (`w_` + 6 hex); the backend may
  use any unique id.
- **`ref`** — `"<device type>:<device id>"`, `"source:<source id>"`, `"node:<node id>"`,
  `"section:<section id>"` (wires of a section; the source lead has none). An item without `ref`
  is either new (placed in the editor, not yet in the network) or drawing-only.
- **`equipment`** — `{type, id}` copy of the device's library key, written by the backend on every
  render so the editor and exports can show it without the network. The network's
  `Device.equipment_id` is the truth; on save an `equipment` that differs from the network is
  applied as an equipment change.
- **`state.open`** mirrors `Device.state` (`open`/`closed`); `fuse` uses `state.blown`.
- **`params`** on a ref'd element are *rendered*: rating values for the symbol's on-canvas label
  (breaker `In`, transformer `S` and `ratio`, load `P`, capacitor `Q`…). They are overwritten on
  every render and ignored on save.
- Annotations, sheets, colours, label offsets, pin labels, custom kinds: plain base format, kept
  verbatim.

JSON Schema: `docs/nahb-schema/sld.schema.json` (generated from the backend's Pydantic models,
`extra="allow"` so base-format additions survive; vendored by gridwright-vision).

## 4. Network → diagram (`gridwright.sld.render`)

`render(net, stored=None, library=None) -> DiagramFile`

- One element per non-conductor device and one for the source; busbars for branching nodes
  (≥ 2 children or a "BUS" label), junctions for other nodes that need a dot; one section = a chain
  `anchor — [series devices in from/body/to order] — anchor` of wires, each wire `ref`
  `section:<id>` with an explicit `path` (so the editor never auto-routes a rendered feeder).
- Positions come from the existing automatic layout (`sld/layout.py`: breadth first from the head,
  160-unit columns, loops across, islands to the right), re-expressed in hotspot coordinates so the
  pins — not the boxes — sit on the grid lines.
- **Reconciliation** with a stored document whose `source` is not `auto`: everything that still
  exists keeps its placement (`layout`, bus/junction `layout`, `color`, `labelOffset`,
  `labelHidden`, wire `path` when the two ends are unchanged); new network items are placed next to
  their nearest placed neighbour; items whose network object is gone are dropped; drawing-only
  elements, their wires, annotations and sheets are kept verbatim.
- A stored 1.0 diagram (legacy JSONB parts, `.nahb` 1.1 entry) is converted once: `auto`/`sketch`
  sources are laid out again; `user`/`migrated` placements are carried over (centre → hotspot).
  This is how every network already in the database becomes compatible: the first read renders it.

## 5. Diagram → network (`gridwright.sld.sync`)

`plan(net, diagram) -> (commands, target_network)` — called on save.

1. **Connectivity**: union-find over wire ends. A bus or junction with `ref node:X` names its set
   `X`. Drawing-only two-pin symbols join their two sets; a junction without `ref` with exactly two
   attachments is a pass-through.
2. **Anchors** are sets that hold a bus/junction that is a network node, have three or more
   attachments, or end a chain. An anchor without a node `ref` becomes a new node.
3. **Chains** of series devices between two anchors are sections. A chain is an existing section
   when its ref'd devices (or wire refs) name one section; then un-ref'd mapped symbols in it are
   new devices on that section (`from`/`body`/`to` by position in the chain). A chain with no
   existing section between its anchors is a new section. One-pin mapped symbols (load, capacitor,
   generator) on an anchor are shunt devices on their own stub section, as today.
4. **Target network**: built from the diagram, carrying over by id everything the diagram does not
   show (node `lonlat`, section `vertices` and `phase`, conductor devices and lengths, loads,
   attributes, settings).
5. **Diff → commands** (`add_node`, `add_section`, `add_device`, `add_load`, `update_device`,
   `remove_device`, `remove_section`, …) applied through `NetworkService.apply`, so audit, undo and
   validation work as for every other edit.

**Invariant (tested on every training feeder):** `plan(net, render(net))` yields no commands.

What a save does, by kind of edit:

| Edit in the editor | Effect |
|---|---|
| move / rotate / mirror / resize / route / colour / label drag / annotations / sheets | diagram stored, `source = user`; network untouched |
| rename | `update_device label` |
| toggle open/closed (or fuse blown) | `update_device state` |
| delete a ref'd symbol | `remove_device` (a section left without content is removed) |
| place a mapped symbol on a wire of a section | `add_device` on that section |
| draw a new branch (wires + symbols from a node) | `add_node` / `add_section` / `add_device` |
| place a load / capacitor on a node | stub node + section + device (+ `add_load` for a load) |
| move a wire end to another node | section removed and re-added between the new nodes with its devices |
| place a drawing-only symbol | diagram only |

The response carries the re-rendered diagram (new items now have refs and ids) and what changed.

## 6. Equipment properties

A property belongs to one of two groups:

- **nameplate** — a fact of the equipment type, read from the library record (`Equipment` typed
  fields and `params`). Read-only on a device. To change it, pick another library record.
- **setting** — chosen per installed device, stored in `Device.attributes["settings"]`, editable,
  with a default (from the library where it has one). Device fields that already exist
  (`state`, `phase`, `length_m`, load kVA / power factor) are settings too and keep their fields.

Registry: `gridwright.domain.properties` — per equipment type an ordered list of

```python
PropertyDef(key, label, group: "nameplate" | "setting", type: "number" | "integer" | "string" | "boolean" | "enum",
            unit=None, source=None,      # nameplate: "rated_kva" | "params.z1_pct" …
            default=None, minimum=None, maximum=None, options=None, help=None)
```

Minimum content (the registry may carry more):

| Type | Nameplate (read-only) | Settings (editable; default) |
|---|---|---|
| transformer | rated kVA, primary kV, secondary kV, phases, Z1 %, Z0 %, X/R, no-load loss kW, connection / vector group, phase shift, insulation | `tap_count` (5), `tap_step_pct` (2.5), `tap_position` (0 = nominal, within ±(tap_count−1)/2), `tap_side` (primary) |
| regulator | rated kV, rated kVA, max boost %, max buck %, taps | `tap_position` (0), `target_voltage_pu` (1.0), `bandwidth_pct` (2.0), `control_mode` (auto / manual) |
| breaker | rated kV, rated A, interrupting kA, interrupting time s, remote controlled, automated, manufacturer, model | `pickup_a`, `time_dial` (1.0), `instantaneous_a`, `reclose_enabled` (false) |
| recloser | as breaker + recloser type | `pickup_a`, `shots_to_lockout` (4), `fast_curve_ops` (2), `reclose_interval_s` (2.0) |
| sectionalizer | rated kV, rated A, interrupting kA | `counts_to_open` (3), `reset_time_s` (30) |
| switch | rated kV, rated A, interrupting kA, remote controlled, automated | — (state only) |
| fuse | rated kV, rated A, interrupting kA, TCC rating, manufacturer, model | — (state only) |
| shunt_capacitor | rated kV, kvar, losses kW | `steps_in_service` (1), `control_mode` (fixed / voltage / var / time), `on_setpoint`, `off_setpoint` |
| cable / overhead_line | R1, X1, R0, X0 per km, B1, B0, ampacity, type, conductors | — (length, phase) |
| source | rated kV, capacity MVA, R1, X1, R0, X0 | `operating_voltage_pu` (1.0) |

API:

- `GET /api/v1/equipment/properties` → `{ "<equipment type>": PropertyDef[] }`.
- `GET /api/v1/feeders/{code}/devices/{type}/{id}` gains
  `properties: [{ ...PropertyDef, value, editable, is_default }]` (nameplate values resolved from
  the library record, settings from the device or the default).
- Command `update_device` gains `settings: dict | null` — merged into
  `attributes["settings"]` (a `null` value removes the key → back to the default). Unknown keys,
  nameplate keys and out-of-range values are rejected (422). `attributes` may no longer be used to
  write `settings`.

Published copy of the registry: `docs/nahb-schema/equipment-properties.json`.

## 7. API

| Route | Body → response |
|---|---|
| `GET /feeders/{code}/sld` | → `SldView { feeder_code, revision, diagram: DiagramFile }` — reconciled with the network, stored when it changed |
| `PUT /feeders/{code}/sld` | `{ diagram, base_revision }` → `SldSaveResult { feeder_code, revision, diagram, network_changed, commands: int, summary: str[], findings? }`; 409 when `base_revision` is stale; 422 with messages when the diagram cannot be mapped |
| `POST /feeders/{code}/sld/layout` | → `SldView` — automatic layout again (drawing-only items and annotations are kept) |
| `GET /sld/symbols` | → the symbol catalogue |

`SldInfo` (the side table of labels) is gone: names, state, equipment and ratings are in the
elements.

## 8. Storage

- Table `sld_diagram`: new column `document JSONB` (the whole `DiagramFile`), `format_version`
  `2.0.0`. Legacy part columns (`elements`, `buses`, `junctions`, `wires`, `underlay`) become
  nullable and are read only to convert a row that has no `document` yet (migration 0007; a later
  migration drops them). `coordinate_system` `SLD-GRID`: grid 10.
- `.nahb` **1.2.0**: `diagrams/<feeder>.sld.json` is a `DiagramFile`; `manifest.diagram_format =
  "gridplan.sld/2"`. Readers convert a 1.1 entry (`"format": "gridplan.sld"`, `format_version`
  1.x at the root) on read. The `.nahb` import and export routes now carry diagrams.

## 9. gridwright-vision

`<name>.sld.json` is this document: `meta.gridplan.source = "vision"`, the prepared image as
`meta.gridplan.underlay` (scale 0.5 diagram units per pixel), every recognised symbol an element —
including the ones the network has no device for (CT, PT, arrester, earth, meter, relay), which
become drawing-only elements — with `ref`s into `<name>.network.json`. The service's
`POST /convert` returns `{ network, sld, report }` with the same document.

## 10. Settled during implementation (2026-11-12)

Backend (`gridplan.sld`):

- **Deleting a symbol** removes its device; a section left with no content is removed, and so is a node that it
  leaves with no connections. A section that still has content keeps its devices; the next render closes the gap.
- **A wire drawn straight between two existing network nodes** is a bare (conductor-less) section: two sets that
  name different nodes are never merged.
- **Location of new devices on a section**: alone → `from` for switching types, else `body`; in a chain → first
  `from`, last `to`, the rest `body`. New sections run away from the head node.
- **New ids**: devices `<feeder>:<element name or id>`, nodes `<feeder>:N<n>`, sections `<feeder>:S<n>`.
- **Not changeable from the drawing**: the feeder's source (removal or a second source is reported in `notes`).
- **Symbols not wired yet**: a new device symbol (or a string of them) that touches nothing is not added to the
  network; it stays on the drawing, survives re-renders, is reported in `notes` ("not connected to the network:
  added once wired"), and becomes a device on the save after it is wired.
- **Parallel sections** between the same two nodes are drawn through an extra pass-through junction (the
  editor's content-hash wire ids would otherwise merge them).
- `autotransformer` maps `t1 → t_bottom`; `generator` is rendered turned 180° (its pin is at the bottom).
- `SldSaveResult` also carries `notes: [str]` and `record_id`; `findings` is the validation summary.
- A `GET` of a placed (`user`) diagram runs render → refresh → a `plan` consistency check: about 0.2 s extra on
  the largest training feeder (1 179 nodes, 1 635 devices: render 0.68 s, plan 0.22 s).

Editor (`ngx-sldeditor`):

- **Dropping a two-pin symbol onto a wire inserts it into the wire** (one undo step; both halves keep the wire's
  `ref`, `label`, `color`; a manual path is split at the symbol). This is how "put a breaker on this line" works.
- Copy / cut / paste drop `ref` on the copies (a copy is a new device) and keep `equipment`.
- Minimum zoom 2 % so "fit" shows a whole utility feeder.
- Edits made while a network-changing save is in flight are discarded with a message (the returned document
  replaces the editor's; keeping them would add the same devices twice).
- A wire (section) click does not select its conductor device: the document has no conductor id on wires.

gridwright-vision:

- Placements are not snapped to the grid (the overlay on the drawing matters more); near-collinear wire ends are
  lined up by at most 3 units.
- Loads', capacitors' and generators' own stub nodes get no junction: the symbol pin stands for the node.
- Raw text read beside a symbol goes to `note`; `equipment` is `null` (nothing maps to a library record yet);
  rendered `params` use the catalogue units (transformer `S` MVA + `ratio`, load `P` MW, capacitor `Q` Mvar).
- RMU ways are `load-switch` symbols from the RMU's bus node (the catalogue has no RMU symbol).
- Scale is clamped to 0.25–4 like the editor, so a symbol drawn far smaller than its catalogue size keeps one pin
  off the ink.

### State marks in labels (2026-11-14)

A symbol looks the same open or closed, so the editor writes the state under its label: `N/O` for a switching
device whose `state.open` is true, `BLOWN` for a fuse whose `state.blown` is true (after the name, and after the
parameters in label mode `all`). It is drawn on the canvas and in every export, so a printed or pasted drawing
says which points are normally open, and `gridwright-vision` reads the mark back into `state`.

### Vertical busbars (2026-12-26)

A busbar with `layout.rot` 90 stands upright. Which busbars do is kept in the diagram only (the network has no such thing):
`SldService.draw_bars(feeder, {node: "vertical" | "horizontal" | null})` turns them, and `bar_directions(diagram)` reads it
back. The automatic layout draws a vertical bar with its branches to the right, below each other, and keeps the direction
when the network changes, as long as the diagram is laid out automatically. In a diagram the user arranged, only the turned
bar changes. Used by drawing by voice ([voice-agent.md](voice-agent.md) section 8).

### The diagram inside an exported PNG (2026-11-14)

A PNG exported by the SLD editor (Export menu, `SldEditorApi.downloadPng` / `exportPng`) keeps the document it was
drawn from in a PNG `iTXt` chunk: keyword `gridplan.sld`, compression flag 1 (zlib), UTF-8 JSON of the
`DiagramFile`. Image viewers ignore it; `gridwright-vision` reads it back exactly instead of reading the pixels. Copying
the picture to the clipboard or taking a screenshot drops the chunk. `readDiagramFromPng` in the editor library
reads it too.
