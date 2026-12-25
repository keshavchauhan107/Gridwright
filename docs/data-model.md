# Data model and CYME mapping

Gridwright models networks the way CYME (CYMDIST 9.0) does, so imports are lossless and planners see
familiar concepts. This page maps each CYME table to the Gridwright domain model.

## Hierarchy

| Gridwright | CYME source | Notes |
|---|---|---|
| Circle | — | Not in CYME. Imports create `UNASSIGNED`. |
| Division | `CYMNETWORK.Group3` | Code is the upper-case name with `_` separators, e.g. `HILLTOP`. |
| Sub-division | — | Not in CYME. Imports create `UNASSIGNED-<division>`. |
| Substation | `CYMNETWORK.Group1`, feeder-id prefix | Code is the feeder-id prefix (`RVSD`, `HLTP`, `ASHB`, `MAPL`, `BRKV`, `2LK1`). Name variants such as `… GRID SSTN` become aliases. Location is the mean of its feeders' head nodes. |
| Feeder | `CYMNETWORK.NetworkId` | Code `<SS>-11KV-<number>`, name after the separator. The original id is kept as an alias for export. |

A substation whose feeders belong to several divisions is assigned to the majority division and
reported (`SUBSTATION_MULTI_DIVISION`). In the sample data this affects `2LK1`, `MAPL` and `BRKV`.

### Elements without a known parent

Substations, feeders and the other levels can be created before their place in the hierarchy is known.
A missing parent is replaced by an `UNASSIGNED` element at that level (created on demand, with its own
`UNASSIGNED` parents). Move the element later with `PATCH /api/v1/hierarchy/{level}/{code}` (new parent
code) or in chat: "assign substation LINDEN FAIRVIEW SS to sub-division X", "move feeder FDR-11KV-900001 to
substation RIVERSIDE GRID". Feeders created without a substation get codes `FDR-11KV-<number>` and start
at a given place or coordinates; a parent given explicitly must exist.

## Feeder network

| Gridwright | CYME | Notes |
|---|---|---|
| `FeederNetwork.head_node_id` | `CYMHEADNODE.NodeId` | |
| `Source` | `CYMSOURCE` + `CYMEQUIVALENTSOURCE` | kV LL, operating kV LN per phase, R1/X1/R0/X0 |
| `Node` | `CYMNODE` (+ `CYMNODEINTER` for nodes shared by two feeders) | X/Y transformed to WGS84 |
| `Section` | `CYMSECTION` + `CYMINTERMEDIATEPOINT` | Phase set; polyline vertices ordered by `PointIndex` |
| `Device` | `CYMSECTIONDEVICE` + detail table | See below |
| `CustomerLoad` | `CYMCUSTOMERLOAD` | Converted to kVA and PF % |

### Devices

| `DeviceType` | CYME code | Detail table | Equipment column |
|---|---|---|---|
| `cable` | 1 | `CYMUNDERGROUNDLINE` | `CableId` |
| `overhead_line` | 2 | `CYMOVERHEADLINE` | `LineId` |
| `regulator` | 4 | `CYMREGULATOR` | `EquipmentId` |
| `transformer` | 5 | `CYMTRANSFORMER` | `EquipmentId` |
| `breaker` | 8 | `CYMBREAKER` | `EquipmentId` |
| `recloser` | 10 | `CYMRECLOSER` | `EquipmentId` |
| `sectionalizer` | 12 | `CYMSECTIONALIZER` | `EquipmentId` |
| `switch` | 13 | `CYMSWITCH` | `EquipmentId` |
| `fuse` | 14 | `CYMFUSE` | `EquipmentId` |
| `shunt_capacitor` | 17 | `CYMSHUNTCAPACITOR` | `EquipmentId` |
| `spot_load` | 20 | `CYMLOAD` | — |
| `pv` | 45 | `CYMPHOTOVOLTAIC` | — (ratings in attributes) |
| `bess` | 80 | `CYMBESS` | — (ratings in attributes) |
| `generator` | — (no confirmed CYME code; never produced by the CYME import) | — | — |

DER devices (`pv`, `bess`, `generator`) are shunt devices at a node, normally at the `to` end of a short section of
their own, with their ratings in `attributes` (no library record): `kw` (AC rating, > 0), `kva`, `pf`; PV
`control_mode` (`fixed_pf` | `volt_var` | `volt_watt`); battery `kwh` (> 0), `soc_min_pct`, `soc_max_pct`,
`soc_initial_pct`, `efficiency_pct` (round trip), `dispatch_mode` (`discharge` | `charge` | `idle` | `schedule`)
and `schedule` (24 hourly kW, + discharge). Convention and checks: `gridwright.domain.der`; rules DER-002 (ratings)
and DER-003 (energised). The CYME import keeps PV/BESS rows without ratings (DER-002 then asks for them).

A device is identified by `(feeder, type, device number)`. CYME reuses numbers across types; for
example a cable and a transformer can both be `258910`.

**Location** (`CYMSECTIONDEVICE.Location`): 0 `body`, 1 `from`, 2 `to`.

**Phase** (`Phase`, `ClosedPhase`): 0 `NONE`, 1 `A`, 2 `B`, 3 `C`, 4 `AB`, 5 `AC`, 6 `BC`, 7 `ABC`.

**State**: a switching device with `ClosedPhase = 0` is `open`; otherwise `closed`.

**Customer load values** (`LoadValueType`): 0 kW and kVAR, 1 kVA and PF %, 2 kW and PF %.
A missing or invalid PF defaults to 90 % and is reported.

## Equipment library

| `EquipmentType` | CYME table | Key fields |
|---|---|---|
| `cable` | `CYMEQCABLE` | `rated_kv` (LevelKV), `rated_current_a`, `phases`, R1/X1/R0/X0 Ω/km, seasonal ratings |
| `overhead_line` | `CYMEQOVERHEADLINE` | `rated_current_a`, conductor and spacing ids, sequence impedances |
| `conductor` | `CYMEQCONDUCTOR` | size, GMR, resistances |
| `cable_conductor`, `cable_insulation`, `cable_concentric_neutral` | `CYMEQCABLE*` | construction details |
| `spacing` | `CYMEQOVERHEADSPACINGOFCOND` | |
| `transformer` | `CYMEQTRANSFORMER` | `rated_kva`, primary/secondary kV, %Z, X/R, no-load loss, phases |
| `fuse`, `breaker`, `switch`, `recloser`, `sectionalizer` | `CYMEQ…` | `rated_current_a`, `rated_kv`, interrupting rating |
| `source` | `CYMEQSOURCE` | nominal kV, MVA, impedances |
| `shunt_capacitor` | `CYMEQSHUNTCAPACITOR` | kVAR, kV |
| `regulator` | `CYMEQREGULATOR` | kVA, kV LN, boost/buck |

Every record keeps its untouched source row in `raw`. Ids `DEFAULT`, `NA`, `XMER` and `0/0` kV
transformers are flagged as placeholders and must not be used in new designs.

## Coordinates

Source coordinates use "Lambert Conformal Conic Projection for India, Meter" on WGS84
(standard parallels 31.84° and 11.16°, central meridian 82.5°), read from
`CYMDBPARAMETERS.CoordinateSystem`. Gridwright stores WGS84 longitude/latitude. The round trip is
accurate to a few millimetres.

## PostgreSQL schema (`GRIDWRIGHT_DATABASE_SCHEMA`, default `gridplan`)

No database extensions are needed: coordinates are `lon`/`lat` columns (WGS84) and embeddings `real[]` arrays.

- Network: `circle`, `division`, `sub_division`, `substation` (lon/lat), `feeder` (`map_crs`), `node` (lon/lat),
  `section` (from/to node, phase, vertices JSONB), `device`, `customer_load` (one row per phase), `equipment`.
- Coordinate systems and diagrams (migration 0006, ADR 0011): `coordinate_system` (`EPSG:4326` for the map,
  `SLD-GRID` for single-line diagrams) and `sld_diagram` (one per feeder: symbols, busbars, junctions, wires and an
  underlay image as JSONB, revision, source). The diagram refers to the network by device uid, node and section id.
- History: `edit_command`, `import_job`.
- Chat sessions: `chat_thread`, `chat_message`, `chat_attachment`.
- Knowledge (Graph RAG): `kb_chunk` (text + embedding), `kb_node`, `kb_edge` (typed relations), `memory_item`,
  `kb_document` (e.g. the design profile).
- Rule book: `rulebook`, `rule_definition` (built-in texts + the operator's enabled flag, severity and parameter
  overrides), `rule_change` (audit).
- Validation history: `validation_run` (feeder, trigger, actor, rule-book version, counts), `validation_finding`.
- LLM usage: `llm_call` (model, tokens, latency, status).
- Hand-drawn SLD import (migration 0004): `sketch_job` (file, SHA-256, status, model, resulting feeder, review
  policy), `sketch_file` (original and preprocessed image), `sketch_revision` (the intermediate representation as
  JSONB), `sketch_correction` (planner corrections).

Migrations live in `backend/src/gridwright/db/migrations` and run on startup (`GRIDWRIGHT_DATABASE_AUTO_MIGRATE`) or with
`gridwright db upgrade`. See [ADR 0007](adr/0007-database-system-of-record-and-cim.md) and
[ADR 0009](adr/0009-rulebook-as-data-and-cim-reference-feeders.md).

## CIM terminal exports (`training data/CIM`)

`gridwright.importers.cim` maps the CIM reference feeders onto this model: breaker and source at the `cbr_` head
node, one section per oriented terminal edge, transformers at the to-end of their primary-to-secondary section,
loads on their own section from the secondary (DER in `attributes.der`), capacitors and tie cables on stub
sections. The full mapping table is in [the rule book](rulebook.md#3-how-the-cim-export-maps-to-the-platform).

## IEC CIM view

`gridwright.cim.feeder_to_cim` maps a feeder onto IEC 61970-301 / IEC 61968-11 classes (ConnectivityNode, Terminal,
ACLineSegment, Breaker, LoadBreakSwitch, Fuse, PowerTransformer + PowerTransformerEnd, EnergySource, EnergyConsumer,
UsagePoint, AssetInfo datasheets, Location, DiagramObject) with stable UUID v5 mRIDs. The mapping table is in
`prompt.md` section 3.7; `GET /api/v1/feeders/{code}/cim` returns the view and `GET /api/v1/feeders/{code}/cim.xml`
the RDF/XML document (CIMXML conventions, SI units, energising substation included). A switch whose
`attributes.cim_type` is `Disconnector` (from a sketch) is exported as `Disconnector`.
