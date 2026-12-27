# Data model

Gridwright models feeders the way CYME (CYMDIST 9.0) does, so imports are lossless and planners see
familiar concepts. The hierarchy and the grid around the feeders follow IEC CIM. This page describes the domain model
and maps the CYME tables to it; the mapping of the Brazilian BDGD is in [bdgd.md](../gridwright-etl/docs/bdgd.md#what-is-imported).

## Hierarchy

| Gridwright | IEC CIM class | CYME source | BDGD source | Notes |
|---|---|---|---|---|
| Region | `GeographicalRegion` | — | `BASE` (the distributor) | Not in CYME: its imports create `UNASSIGNED`. |
| Sub-region | `SubGeographicalRegion` | `CYMNETWORK.Group3` | `CONJ` (supply area) | CYME: the code is the upper-case name with `_` separators, e.g. `HILLTOP`. |
| Substation | `Substation` | `CYMNETWORK.Group1`, feeder-id prefix | `SUB` | Code is the feeder-id prefix (`RVSD`, `HLTP`, `ASHB`, `MAPL`, `BRKV`, `2LK1`). Name variants such as `… GRID SSTN` become aliases. Location is the mean of its feeders' head nodes. |
| Feeder | `Feeder` | `CYMNETWORK.NetworkId` | `CTMT` | Code `<SS>-<kV>KV-<number>`, e.g. `RVSD-11KV-000001`; CYME: name after the separator. The original id is kept as an alias for export. |

Until December 2026 the levels were circle > division > sub-division > substation > feeder. Databases (migration
`0008`) and `.nahb` files up to 1.2 are converted: a circle becomes a region, a division a sub-region, and the
substations of a sub-division move to the sub-region of its division.

A substation whose CYME feeders belong to several sub-regions is assigned to the majority and
reported (`SUBSTATION_MULTI_SUB_REGION`). In the sample data this affects `2LK1`, `MAPL` and `BRKV`.

### Elements without a known parent

Substations, feeders and the other levels can be created before their place in the hierarchy is known.
A missing parent is replaced by an `UNASSIGNED` element at that level (created on demand, with its own
`UNASSIGNED` parents). Move the element later with `PATCH /api/v1/hierarchy/{level}/{code}` (new parent
code) or in chat: "assign substation LINDEN FAIRVIEW SS to sub-region X", "move feeder FDR-11KV-900001 to
substation RIVERSIDE GRID". Feeders created without a substation get codes `FDR-11KV-<number>` and start
at a given place or coordinates; a parent given explicitly must exist.

## Feeder network

| Gridwright | CYME | Notes |
|---|---|---|
| `FeederNetwork.head_node_id` | `CYMHEADNODE.NodeId` | |
| `Source` | `CYMSOURCE` + `CYMEQUIVALENTSOURCE` | kV LL, operating kV LN per phase, R1/X1/R0/X0; `frequency_hz` (default 50) |
| `Node` | `CYMNODE` (+ `CYMNODEINTER` for nodes shared by two feeders) | X/Y transformed to WGS84; `structure_id`: the pole or tower it is on |
| `Section` | `CYMSECTION` + `CYMINTERMEDIATEPOINT` | Phase set; polyline vertices ordered by `PointIndex` |
| `Device` | `CYMSECTIONDEVICE` + detail table | See below |
| `CustomerLoad` | `CYMCUSTOMERLOAD` | Converted to kVA and PF %. A record can be a total: `customers`, `energy_kwh_year` |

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

## The grid around the feeders

A feeder network is what a planner edits. What sits above it, below it and carries it is reference data
(`gridwright.domain.grid.GridModel`), stored in tables of its own and read per substation or per feeder
(`GET /api/v1/grid`). Only the BDGD import fills it today.

| Record | IEC CIM class | Belongs to | Main fields |
|---|---|---|---|
| `Structure` | `Pole`, `Tower`, `UndergroundStructure`, `Structure` | the place; shared by every circuit | position, ground elevation, height, material, shape, rated top load |
| `PowerTransformer` | `PowerTransformer` + ends | substation | kV per winding, MVA natural and forced, %R, %X, no-load loss, vector group, busbars |
| `SubstationEquipment` | `BusbarSection`, `Bay`, `Breaker`, `Disconnector`, `LoadBreakSwitch`, `Fuse`, `LinearShuntCompensator` | substation | kV, nodes, state, rated current |
| `HvLine`, `HvSegment` | `Line`, `ACLineSegment` | region | kV, substations it joins; path, conductor, supports at both ends |
| `LvSegment` | `ACLineSegment` | feeder and transformer | path, phases, conductor, supports at both ends |
| `LvLoad` | `EnergyConsumer` | node of a transformer | per class and phase: customers, kWh per year, kVA at the feeder's peak, PV kW |
| `LoadProfile` | `ConformLoadSchedule` | consumer class or feeder | values of one day at equal steps (BDGD: 96 quarter-hours): working day, Saturday, Sunday |

- A feeder refers to its transformer with `power_transformer_id`, a feeder node to its pole with `structure_id`.
- The height of a pole is its total length, buried part included (`Pole.length` in CIM); of a tower, the visible height
  (`Structure.height`).
- No record describes one customer.

## Design profile

`gridwright.knowledge.profile` learns from the imported networks how the utility builds, and stores it as
`kb_document` (`design_profile`): `envelope` (limits seen, e.g. installed kVA), `typical` (most used equipment per role) and
`practice`.

| `practice` key | Meaning | Used by |
|---|---|---|
| `voltage_kv` | Most common feeder voltage | rule limits (`nominal_kv`), new substations and feeders, sketches, `GET /meta` |
| `frequency_hz` | System frequency | new feeders, studies |
| `construction` | `overhead` or `underground`, by metres | builder |
| `dt_strategy` | `hvds_1p` or `three_phase`, by number of transformers | builder |
| `fuse_ratio` | Fuse rating / transformer full-load current: p10, median, p90 (from 30 pairs on) | rule PROT-003, builder |
| `power_factor_pct` | Most common power factor of the loads | builder |

A key without evidence is left out, and the built-in default applies.

## Coordinates

Gridwright stores WGS84 longitude/latitude (EPSG:4326), elevations in metres above the EGM2008 geoid.

- **CYME**: "Lambert Conformal Conic Projection for India, Meter" on WGS84 (standard parallels 31.84° and 11.16°,
  central meridian 82.5°), read from `CYMDBPARAMETERS.CoordinateSystem`. The round trip is accurate to a few millimetres.
- **BDGD**: SIRGAS 2000 (EPSG:4674), which agrees with WGS84 to within centimetres; stored unchanged.

## PostgreSQL schema (`GRIDWRIGHT_DATABASE_SCHEMA`, default `gridplan`)

No database extensions are needed: coordinates are `lon`/`lat` columns (WGS84) and embeddings `real[]` arrays.

- Hierarchy and network: `region`, `sub_region`, `substation` (lon/lat), `feeder` (`map_crs`), `node` (lon/lat),
  `section` (from/to node, phase, vertices JSONB), `device`, `customer_load` (one row per phase), `equipment`.
- Grid around the feeders (migration 0008, ADR 0017): `structure`, `power_transformer`, `substation_equipment`,
  `hv_line`, `hv_segment`, `lv_segment`, `lv_load`, `load_profile`.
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
