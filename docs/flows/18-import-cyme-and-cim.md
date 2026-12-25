# Import: CYME databases and CIM terminal exports

> Part of the [flow docs](README.md). Last verified against the code: 2026-10-19.

## 1. What it does

The platform has two kinds of training data and one importer for each:

- **CYME (CYMDIST 9) databases**: `EQP.mdb` (equipment library) and `NET.mdb` (63 feeders of the utility). The CYME
  importer reads the Access tables through ODBC and maps them onto the platform's CYME-shaped domain model: hierarchy,
  `FeederNetwork` (nodes, sections, devices, loads, source) and `EquipmentLibrary`. Coordinates are reprojected from
  the CYME Lambert projection to WGS84.
- **IEC CIM terminal export**: `training data/CIM/combined.csv` (65 radial reference feeders at 17.28 kV and 4.16 kV).
  The CIM importer rebuilds feeders from oriented terminal rows, derives equipment datasheets from the per-instance
  attributes and lays out a schematic.

Both produce an **import report**: data-quality issues aggregated by code with counts and samples, so bad source data
is explained rather than silently fixed or rejected. On first start the app imports both automatically. The CLI
imports them on demand, to a `.nahb` file or to PostgreSQL.

Related ADRs: [0001](../adr/0001-cyme-compatible-model.md) (keep the CYME section/device model, imports are lossless),
[0007](../adr/0007-database-system-of-record-and-cim.md) (import into the database on first start) and
[0009](../adr/0009-rulebook-as-data-and-cim-reference-feeders.md) (CIM reference feeders, validated on import).

## 2. Entry points

| Trigger | Where | Calls |
|---|---|---|
| First start, empty equipment library | [bootstrap.py:17](../../backend/src/gridwright/services/bootstrap.py#L17) `ensure_seed_data` (from [main.py:51](../../backend/src/gridwright/main.py#L51)) | `import_cyme(EQP.mdb, NET.mdb)` in a worker thread → `store.save_*` |
| First start, no `CIMREF` circle | [bootstrap.py:47](../../backend/src/gridwright/services/bootstrap.py#L47) `ensure_cim_reference` (from [main.py:54](../../backend/src/gridwright/main.py#L54)) | `import_cim_reference` → `import_cim` → `store.save_*` → `networks.validate(trigger="import")` |
| `gridwright import-cyme --eqp X [--net Y] [--out f.nahb] [--report r.json] [--db]` | [cli.py:32](../../backend/src/gridwright/cli.py#L32) | `import_cyme` → print reports → `write_nahb` / `persist_import` |
| `gridwright import-cim PATH [--out f.nahb] [--validate/--no-validate] [--db]` | [cli.py:83](../../backend/src/gridwright/cli.py#L83) | `import_cim` → `_print_validation` → `write_nahb` / `_persist_cim` |
| `gridwright profile --eqp X --net Y` | [cli.py:208](../../backend/src/gridwright/cli.py#L208) | `import_cyme` then `build_design_profile` (see [17](17-knowledge-graph-rag-and-memory.md#48-design-profile-knowledgeprofilepy)) |

There is no REST route or UI button that imports MDB or CIM files. The UI imports `.nahb` files instead
([19-nahb-files-and-cim-export.md](19-nahb-files-and-cim-export.md)).

## 3. Flow at a glance

```mermaid
sequenceDiagram
    autonumber
    participant T as Trigger (lifespan / CLI)
    participant IC as importers.cyme.import_cyme
    participant ODBC as AccessOdbcSource (pyodbc)
    participant EQ as import_equipment
    participant NI as CymeNetworkImporter
    participant CIM as importers.cim.import_cim
    participant FB as _FeederBuilder
    participant ST as Store (Memory / Postgres)
    participant NS as NetworkService.validate

    T->>IC: import_cyme(eqp_path, net_path)
    IC->>ODBC: open EQP.mdb (ReadOnly=1)
    IC->>EQ: import_equipment(source, report)
    EQ->>ODBC: rows("CYMEQCABLE"), rows("CYMEQTRANSFORMER"), ...
    EQ-->>IC: EquipmentLibrary
    IC->>ODBC: open NET.mdb
    IC->>NI: CymeNetworkImporter(net, library).run()
    NI->>ODBC: CYMDBPARAMETERS, CYMNETWORK, CYMNODE, CYMSECTION, CYMSECTIONDEVICE, detail tables ...
    NI->>NI: _build_hierarchy, _nodes (CRS → WGS84), _sections, _devices, _loads, _check_equipment
    NI-->>IC: hierarchy, networks, report
    IC-->>T: CymeImportResult
    T->>ST: save_equipment, save_entity (each), save_network (each)

    T->>CIM: import_cim(folder)
    CIM->>CIM: locate(combined.csv) → read_terminals (csv.DictReader)
    CIM->>FB: per feeder_mrid: breaker → series → inherit_phases → capacitor → load → generator → accessory
    FB-->>CIM: FeederNetwork; apply_batch(layout_commands)
    CIM-->>T: CimImportResult
    T->>ST: save_equipment, save_entity, save_network
    T->>NS: validate(code, net, trigger="import", actor="cim-import")
```

## 4. Step-by-step walkthrough

### 4.1 Reading MDB files: `importers/cyme/source.py`

- [`TableSource`](../../backend/src/gridwright/importers/cyme/source.py#L21) is a protocol with `tables()` and
  `rows(table) -> Iterator[dict]`. The importers only depend on it, so tests use
  [`InMemorySource`](../../backend/src/gridwright/importers/cyme/source.py#L40) (fixtures in
  `tests/fixtures/cyme_tables.py`).
- [`AccessOdbcSource`](../../backend/src/gridwright/importers/cyme/source.py#L53) is a context manager:
  - the constructor raises `SourceDataError` when the file does not exist;
  - [`__enter__`](../../backend/src/gridwright/importers/cyme/source.py#L65) imports `pyodbc` (installed only on Windows,
    see `pyproject.toml`) and checks that the driver `Microsoft Access Driver (*.mdb, *.accdb)` is installed; either
    missing raises `DependencyUnavailableError`. It connects with `DBQ=<path>;ReadOnly=1`;
  - [`rows`](../../backend/src/gridwright/importers/cyme/source.py#L92) returns nothing for a missing table, otherwise runs
    `SELECT * FROM [table]` (the name is checked against the catalogue first) and streams in batches of 5000;
  - every value goes through [`clean_value`](../../backend/src/gridwright/importers/cyme/source.py#L27): `Decimal` → int
    or float, dates → ISO strings, binary → `None`, strings stripped.

### 4.2 Orchestration: `import_cyme`

[`import_cyme(eqp_path, net_path)`](../../backend/src/gridwright/importers/cyme/__init__.py#L59) opens both sources and
calls [`import_cyme_sources`](../../backend/src/gridwright/importers/cyme/__init__.py#L37):

1. `import_equipment(equipment, ImportReport(source="EQP.mdb"))`.
2. Without a network database it returns an empty hierarchy and no networks.
3. Otherwise `CymeNetworkImporter(network, library, "NET.mdb").run()`.
4. Returns [`CymeImportResult`](../../backend/src/gridwright/importers/cyme/__init__.py#L27): `hierarchy`, `networks`,
   `library`, `equipment_report`, `network_report`, `source_crs`, `feeder_source_ids` (feeder code → CYME
   `NetworkId`).

### 4.3 Equipment library: `importers/cyme/equipment.py`

[`import_equipment`](../../backend/src/gridwright/importers/cyme/equipment.py#L248) walks
[`TABLE_SPECS`](../../backend/src/gridwright/importers/cyme/equipment.py#L78) (17 `CYMEQ*` tables). Each
[`_Spec`](../../backend/src/gridwright/importers/cyme/equipment.py#L31) names the `EquipmentType`, the columns for rated kV,
current and kVA, a column → param map and a phase rule. For every row
[`equipment_from_row`](../../backend/src/gridwright/importers/cyme/equipment.py#L218):

- skips rows without `EquipmentId` (issue `EQUIPMENT_WITHOUT_ID`, warning);
- copies numeric, string and boolean params (sequence impedances, seasonal ratings, interrupting rating, ...);
- `rated_kv` from its column, else parsed from the id (`"11KV_..."` → 11.0), and for transformers from
  `PrimaryVoltageKVLL`;
- `phases`: cables are 1-phase when `LevelKV < 10` and the id has no `3P`; transformers, capacitors and regulators use
  `PhaseType` (1 → 1, 2/3 → 3); overhead lines starting with `6.35KV` are 1-phase; otherwise `1P`/`3P` in the id;
- keeps the cleaned source row in `raw` (minus `ComponentMask`, `Flags`, `Favorite`).

A duplicate `(type, id)` is reported (`EQUIPMENT_DUPLICATE`; the last record wins). Counts per type go to
`report.counts["equipment.<type>"]`. Populated `CYMEQ*` tables that are not in `TABLE_SPECS` are reported as
`EQUIPMENT_TABLE_NOT_IMPORTED` (info).

### 4.4 Networks: `CymeNetworkImporter.run`

[`run`](../../backend/src/gridwright/importers/cyme/network.py#L162) reads every table once and groups rows by
`NetworkId`:

1. **CRS**: `CYMDBPARAMETERS` row `CoordinateSystem` → `crs_from_cyme_parameter` → `CoordinateTransformer`
   (see [09-geo-routing-and-geocoding.md](09-geo-routing-and-geocoding.md)).
2. **Shared nodes**: a node listed in `CYMNODEINTER` for another network is copied into that network's node list
   (`SHARED_NODE`, info).
3. **Detail tables**: for every device type in
   [`DEVICE_TABLES`](../../backend/src/gridwright/importers/cyme/network.py#L63) the detail rows are indexed by
   `(NetworkId, DeviceNumber)`. `CYMDEVICETAG` gives labels.
4. **Hierarchy** via [`_build_hierarchy`](../../backend/src/gridwright/importers/cyme/network.py#L229):
   - [`parse_network_id`](../../backend/src/gridwright/importers/cyme/naming.py#L32) splits
     `"RVSD-11KV-013272 - RIVERSIDE-6"` into substation `RVSD`, 11 kV, number `013272`, name `RIVERSIDE-6`; the
     feeder code is `RVSD-11KV-013272`. An id that does not parse is reported (`NETWORK_ID_UNPARSED`) and coded with
     [`to_code`](../../backend/src/gridwright/importers/cyme/naming.py#L45); a second network with the same code is
     reported (`FEEDER_CODE_COLLISION`) and gets `to_code(NetworkId)`.
   - `Group3` becomes a division (under the `UNASSIGNED` circle); each division gets one placeholder sub-division
     `UNASSIGNED-<division>` (`CIRCLE_SUBDIVISION_UNASSIGNED`, info).
   - `Group1` names the substation. Names are normalised with
     [`canonical_substation_name`](../../backend/src/gridwright/importers/cyme/naming.py#L50) (strips `SSTN`, `S/STN`,
     `SUBSTATION`, `S/S`); the most common becomes the display name and the rest aliases (`SUBSTATION_ALIAS_MERGED`
     or, when the canonical names really differ, `SUBSTATION_NAME_CONFLICT`). A substation feeding several divisions
     goes to the majority (`SUBSTATION_MULTI_DIVISION`).
   - Substation location = mean of its feeders' head-node coordinates; secondary kV = most common feeder kV;
     `source_equipment_ids` from `CYMSOURCE`.
   - Feeders get `mode=geo`, `status=imported` and `aliases=(NetworkId,)`.
5. **Per feeder** a `FeederNetwork` is assembled:
   - [`_source`](../../backend/src/gridwright/importers/cyme/network.py#L377): first `CYMSOURCE` row plus
     `CYMEQUIVALENTSOURCE` (kV LL, operating kV LN per phase, R1/X1/R0/X0). Missing → `SOURCE_MISSING` (error);
     several → `SOURCE_MULTIPLE`.
   - [`_nodes`](../../backend/src/gridwright/importers/cyme/network.py#L407): X/Y batch-transformed to lon/lat; (0, 0) or
     missing → no coordinates (`NODE_WITHOUT_COORDINATES`); ids like `XXX1ADMINISTRATOR` are flagged
     `ADMIN_PLACEHOLDER_ID`.
   - [`_sections`](../../backend/src/gridwright/importers/cyme/network.py#L426): from/to node, phase (`Phase.from_cyme`;
     none → `SECTION_WITHOUT_PHASE`) and polyline vertices from `CYMINTERMEDIATEPOINT` ordered by `PointIndex`.
   - [`_devices`](../../backend/src/gridwright/importers/cyme/network.py#L448): `CYMSECTIONDEVICE.DeviceType` →
     `DeviceType.from_cyme` (unknown → `DEVICE_TYPE_UNSUPPORTED`, skipped); detail row (missing →
     `DEVICE_DETAIL_MISSING`); equipment id from the detail table's column; switching devices are `open` when
     `ClosedPhase` is 0; conductor `length_m`; location 0/1/2 → body/from/to; a few detail columns kept as
     `attributes`.
   - [`_loads`](../../backend/src/gridwright/importers/cyme/network.py#L508) via
     [`_kva_and_pf`](../../backend/src/gridwright/importers/cyme/network.py#L119): `LoadValueType` 0 = kW/kVAR, 1 =
     kVA/PF, 2 = kW/PF; unsupported type → `LOAD_VALUE_TYPE_UNSUPPORTED`; PF ≤ 0 or > 100 → 90 % (`LOAD_PF_DEFAULTED`).
   - No head node → `HEAD_NODE_MISSING` (error). Each `network.reference_errors()` entry → `REFERENCE_ERROR` (error).
6. [`_check_equipment`](../../backend/src/gridwright/importers/cyme/network.py#L526): device without an equipment id
   (`DEVICE_WITHOUT_EQUIPMENT`), placeholder ids `DEFAULT`/`NA`/`XMER`/`0/0` (`PLACEHOLDER_EQUIPMENT`) and ids missing
   from the library (`EQUIPMENT_NOT_IN_LIBRARY`, error).
7. [`_count`](../../backend/src/gridwright/importers/cyme/network.py#L555) fills `report.counts` (divisions,
   substations, feeders, nodes, sections, devices, customer_loads, `devices.<type>`).

The full CYME → platform column mapping is in [docs/data-model.md](../data-model.md#feeder-network).

### 4.5 CIM terminal export: `importers/cim/*`

1. [`import_cim(path)`](../../backend/src/gridwright/importers/cim/__init__.py#L13): a folder is resolved with
   [`locate`](../../backend/src/gridwright/importers/cim/source.py#L115) (`combined.csv` preferred because it carries
   geometry, else `connectivity.csv`; neither → `FileNotFoundError`); a file is used as is.
2. [`read_terminals`](../../backend/src/gridwright/importers/cim/source.py#L123) raises the CSV field limit and yields one
   [`TerminalRow`](../../backend/src/gridwright/importers/cim/source.py#L76) per row: `feeder_mrid`, `circuit_key`,
   `equipment_id`, `node_id`, `linked_type`, `upstream`, `downstream`, all non-`NULL` values (minus the bulky
   `geometry`, `asset_properties`, `library_props` columns) and parsed geometry features
   ([`_features`](../../backend/src/gridwright/importers/cim/source.py#L94): JSON list with Python-literal coordinates).
3. [`build_networks`](../../backend/src/gridwright/importers/cim/network.py#L449) groups rows by `feeder_mrid` (counting
   `rows.<linked_type>`), sorts feeders by circuit key and, for each, runs a
   [`_FeederBuilder`](../../backend/src/gridwright/importers/cim/network.py#L109). A circuit without a
   `CIRCUIT HEAD BREAKER` row (no kV) is reported `CIM_NO_SOURCE` (error) and skipped.
4. [`_FeederBuilder.build`](../../backend/src/gridwright/importers/cim/network.py#L367) sorts rows into roles and processes
   them in this order:
   - [`breaker`](../../backend/src/gridwright/importers/cim/network.py#L183): head node (label `Source`), first section,
     breaker device, and the `Source` with impedance derived from `externalgrid_sc_mva`, `rx`, `x0x`, `r0x0`
     (Z = kV² / Sk).
   - [`series`](../../backend/src/gridwright/importers/cim/network.py#L214): conductors (`OH_`/`UG_PRIMARY_CONDUCTOR` →
     overhead line / cable with length in metres), transformers (device at the `to` end), `LINE_REGULATOR`, and
     everything else through [`_switching`](../../backend/src/gridwright/importers/cim/network.py#L238): fuses, reclosers,
     or switch (bus, elbow, junction bar, pothead, transformer location, tap, tie cable). `switch_status_value` FALSE
     → open. Unknown types → `CIM_UNKNOWN_TYPE` (warning). Tie cables record `tie_to`/`tie_from`.
   - [`inherit_phases`](../../backend/src/gridwright/importers/cim/network.py#L344): `OH_TRANSFORMER_LOCATION` sections with
     a generic ABC phase take the phases of the section feeding them (`CIM_PHASE_INHERITED`).
   - [`capacitor`](../../backend/src/gridwright/importers/cim/network.py#L275) (stub section to a `-777777…` node, control
     settings in attributes), [`load`](../../backend/src/gridwright/importers/cim/network.py#L295) (spot load on its own
     section from the transformer secondary, kVA from summed per-phase P and Q, zero → `CIM_LOAD_ZERO`),
     [`generator`](../../backend/src/gridwright/importers/cim/network.py#L323) (DER entry in the host spot load's
     `attributes["der"]`; an export-only spot load is created when no load exists), accessories (node labels only).
   - Section and device ids are the CIM equipment id, suffixed `~2`, `~3` when repeated. Every device keeps
     `attributes["cim_type"]`.
5. Back in `build_networks`: feeder code from [`feeder_code`](../../backend/src/gridwright/importers/cim/network.py#L88)
   (`CKT_9024_07660` at 17.28 kV → `CIM9024-17.28KV-007660`); mode `geo` only when every node has coordinates, else
   `schematic`; schematic positions are added with `apply_batch(net, layout_commands(net))`. The feeder name is the
   circuit's own name from its tie cables (`ALBACORE$BLUEGILL_...` → `ALBACORE`), else the circuit key.
6. [`_hierarchy`](../../backend/src/gridwright/importers/cim/network.py#L416): circle `CIMREF`, division `CIMREF-DIV`,
   sub-division `CIMREF-SD`, one substation per voltage (`CIMREF-17.28KV`, `CIMREF-4.16KV`) located at the centroid of
   its feeders' nodes.
7. Equipment: [`EquipmentCatalogue`](../../backend/src/gridwright/importers/cim/equipment.py#L30) turns per-instance
   attributes into shared datasheets whose id spells the parameters, for example `CIM-OH-280A-R0.7084-X0.5032-3P`
   ([`line`](../../backend/src/gridwright/importers/cim/equipment.py#L41)),
   `CIM-XF-25KVA-17.28/240V-1P` ([`transformer`](../../backend/src/gridwright/importers/cim/equipment.py#L69)),
   `CIM-FU-…A-3P` ([`switchgear`](../../backend/src/gridwright/importers/cim/equipment.py#L101)), `CIM-REG-…`,
   `CIM-CAP-…`, `CIM-SRC-<kV>KV`. All carry `source="cim"`.
8. Returns [`CimImportResult`](../../backend/src/gridwright/importers/cim/network.py#L80): `hierarchy`, `networks`,
   `library`, `report`, `feeder_mrids` (code → CIM Feeder mRID).

### 4.6 First-start auto import (links to [01](01-startup-and-configuration.md))

- [`ensure_seed_data`](../../backend/src/gridwright/services/bootstrap.py#L17) runs when the lifespan is called with
  `seed=True`. It does nothing when the store already has equipment or `GRIDWRIGHT_AUTO_IMPORT_CYME` is false. It needs
  `<training data>/EQP.mdb` (warning otherwise); `NET.mdb` is optional. The import runs in `asyncio.to_thread`. Any
  exception (driver missing, unreadable file) is logged (`automatic CYME import failed`) and startup continues with an
  empty workspace. On success it saves the library, every hierarchy entity (`hierarchy_entities(h)`) and every
  network through the active store (see [03](03-persistence-store-and-database.md)). The reports are not stored and
  the CYME feeders are not validated here.
- [`ensure_cim_reference`](../../backend/src/gridwright/services/bootstrap.py#L47) runs after the profile is loaded. It
  skips when `GRIDWRIGHT_AUTO_IMPORT_CIM` is false, `<training data>/CIM` is missing, or a circle `CIMREF` exists. It
  calls [`import_cim_reference`](../../backend/src/gridwright/services/bootstrap.py#L67), which saves everything and then
  validates every imported feeder with `services.networks.validate(code, net=network, trigger="import",
  actor="cim-import")`. With a trigger, each run is recorded in the validation history (`validation_run`,
  `validation_finding` in database mode; see [11-validation-and-rulebook.md](11-validation-and-rulebook.md)). Failures
  are logged (`CIM reference import failed`) and return 0.

### 4.7 CLI imports

- **`import-cyme`** ([cli.py:32](../../backend/src/gridwright/cli.py#L32)) prints both reports with
  [`ImportReport.to_text`](../../backend/src/gridwright/importers/cyme/report.py#L49), optionally writes them as JSON
  (`--report`), optionally writes a `.nahb` (`--out`, with provenance `source`, `equipment_db`, `network_db`,
  `source_crs`, `feeder_source_ids`; equipment pruned to referenced items when `--net` is given), and with `--db` calls
  [`persist_import`](../../backend/src/gridwright/services/import_service.py#L17).
- **`persist_import`** opens its own engine and, in **one transaction**, inserts an `import_job` row
  (`status="running"`), `upsert_equipment`, `upsert_hierarchy`, `replace_network` per feeder, then sets the job to
  `succeeded` with `counts` (equipment, feeders and the top-level network counts) and `report` (both reports as
  JSON). On an exception the transaction rolls back, so no job row is left. The engine is disposed in `finally`.
- **`import-cim`** ([cli.py:83](../../backend/src/gridwright/cli.py#L83)) prints the report and, unless
  `--no-validate`, [`_print_validation`](../../backend/src/gridwright/cli.py#L118) runs the rule engine on every feeder
  with built-in `RuleParams(nominal_kv=feeder kV)` (not the operator's rule book) and prints `n/m feeders without
  errors` and finding counts per rule. `--out` writes a `.nahb` (provenance `source="cim"`, `feeder_mrids`). `--db`
  runs [`_persist_cim`](../../backend/src/gridwright/cli.py#L139): `build_services`, migrate, `rulebook.sync`,
  `load_database_profile`, then the same `import_cim_reference` as at startup (validation runs recorded with the
  effective rule book). Without `GRIDWRIGHT_DATABASE_URL` it fails with `BadParameter`.

### 4.8 How imported feeders get validated

| Path | Validation |
|---|---|
| CIM at startup or `import-cim --db` | `NetworkService.validate(trigger="import")` per feeder, recorded in the history |
| `import-cim` without `--db` | Printed summary only (`_print_validation`), nothing recorded |
| CYME at startup, `import-cyme` | None at import time. The structural problems are in the import report. Feeders are validated when a user or agent asks (`validate_feeder`, `POST /feeders/{code}/validate`) |

## 5. Data contracts

Import report (`--report r.json` writes `{"equipment": ImportReport, "network": ImportReport}`):

```json
{
  "source": "NET.mdb",
  "counts": {"feeders": 63, "nodes": 35165, "sections": 35106, "devices": 49454, "...": 0},
  "issues": [
    {"code": "PLACEHOLDER_EQUIPMENT", "severity": "warning",
     "message": "Placeholder equipment id used (DEFAULT, NA, XMER, 0/0 kV)", "count": 12,
     "samples": ["transformer:XMER"]},
    {"code": "SHARED_NODE", "severity": "info",
     "message": "Node shared between feeders (inter-feeder connection)", "count": 120, "samples": ["..."]}
  ]
}
```

(Shortened; the `PLACEHOLDER_EQUIPMENT` count is illustrative. `SHARED_NODE` x120 is asserted by `test_real_mdb.py`.) Models:
[`ImportReport`](../../backend/src/gridwright/importers/cyme/report.py#L25) (`source`, `counts`, `issues`; `add()`
aggregates by code and keeps up to 10 distinct samples; `has_errors`),
[`ImportIssue`](../../backend/src/gridwright/importers/cyme/report.py#L17),
[`IssueSeverity`](../../backend/src/gridwright/importers/cyme/report.py#L11) (`info`, `warning`, `error`). The CIM importer
reuses the same report class.

Issue codes:

| Importer | Codes |
|---|---|
| CYME equipment | `EQUIPMENT_WITHOUT_ID`, `EQUIPMENT_DUPLICATE`, `EQUIPMENT_TABLE_NOT_IMPORTED` |
| CYME network | `SHARED_NODE`, `NETWORK_ID_UNPARSED`, `FEEDER_CODE_COLLISION`, `VOLTAGE_LABEL_VARIANTS`, `SUBSTATION_NAME_CONFLICT`, `SUBSTATION_ALIAS_MERGED`, `SUBSTATION_MULTI_DIVISION`, `CIRCLE_SUBDIVISION_UNASSIGNED`, `SOURCE_MISSING`, `SOURCE_MULTIPLE`, `NODE_WITHOUT_COORDINATES`, `ADMIN_PLACEHOLDER_ID`, `SECTION_WITHOUT_PHASE`, `DEVICE_TYPE_UNSUPPORTED`, `DEVICE_DETAIL_MISSING`, `LOAD_VALUE_TYPE_UNSUPPORTED`, `LOAD_PF_DEFAULTED`, `HEAD_NODE_MISSING`, `REFERENCE_ERROR`, `DEVICE_WITHOUT_EQUIPMENT`, `PLACEHOLDER_EQUIPMENT`, `EQUIPMENT_NOT_IN_LIBRARY` |
| CIM | `CIM_NO_SOURCE`, `CIM_BREAKER_NO_BUS`, `CIM_NO_EDGE`, `CIM_UNKNOWN_TYPE`, `CIM_PHASE_INHERITED`, `CIM_LOAD_NO_NODE`, `CIM_LOAD_ZERO` |

Database (database mode or `--db`): the store writes `equipment`, `circle`, `division`, `sub_division`, `substation`,
`feeder`, `node`, `section`, `device`, `customer_load` (see [03](03-persistence-store-and-database.md)).
`persist_import` also writes `import_job` (`id`, `source`, `status`, `started_at`, `finished_at`, `counts`, `report`;
[models.py:234](../../backend/src/gridwright/db/models.py#L234)). CIM imports write `validation_run` and
`validation_finding`.

## 6. State, persistence and side effects

- Importers are pure: they read sources and return domain objects. Persistence happens in the callers.
- Startup imports write through the active store: `MemoryStore` (autosaved to `workspace.nahb`) or `PostgresStore`.
- `persist_import` bypasses the store and uses `db.repository` functions directly in one transaction.
- After a first-start import with a database, `load_database_profile` learns the design profile from the imported
  networks (it runs between the CYME and CIM imports). The knowledge warm-up then indexes the new feeders
  ([17](17-knowledge-graph-rag-and-memory.md)).
- A CLI `--db` import into the database of a running server is picked up by the map overview on its next request
  (`PostgresStore.overview` compares a network fingerprint, see [05](05-map-overview-and-feeder-loading.md)); the
  knowledge index only after a rebuild ([17](17-knowledge-graph-rag-and-memory.md#44-when-the-index-is-rebuilt)).

## 7. Errors, edge cases and fallbacks

| Situation | Behaviour |
|---|---|
| `pyodbc` or the Access driver missing (Linux, macOS, 32/64-bit mismatch) | `DependencyUnavailableError`; at startup logged and skipped; in the CLI the command fails |
| MDB path missing | Typer's `exists=True` rejects it in the CLI; `AccessOdbcSource` raises `SourceDataError` |
| No `EQP.mdb` in training data | Startup logs a warning and starts empty; import a `.nahb` instead |
| A table missing in the MDB | Treated as empty (`rows` yields nothing) |
| Broken CIM row (no nodes, no bus) | Reported and skipped; the feeder still imports |
| Circuit without a head breaker | Feeder skipped (`CIM_NO_SOURCE`) |
| Feeder codes clash with existing ones | Startup imports only run on an empty library / missing `CIMREF`, so they do not clash; `persist_import` upserts and replaces networks with the same code |
| Errors in the report | Never abort the import. `ImportReport.has_errors` exists but no caller blocks on it |

## 8. Configuration

| Setting | Default | Effect |
|---|---|---|
| `GRIDWRIGHT_TRAINING_DATA_DIR` | `<repo>/training data` | Where `EQP.mdb`, `NET.mdb` and `CIM/` are looked up at startup |
| `GRIDWRIGHT_AUTO_IMPORT_CYME` | `true` | Import CYME on first start when the library is empty |
| `GRIDWRIGHT_AUTO_IMPORT_CIM` | `true` | Import the CIM reference feeders when no `CIMREF` circle exists |
| `GRIDWRIGHT_CYME_SOURCE_CRS` | India LCC PROJ string | Declared CRS setting; the importer reads the CRS from `CYMDBPARAMETERS` through `crs_from_cyme_parameter` |
| `GRIDWRIGHT_DATABASE_URL`, `GRIDWRIGHT_DATABASE_SCHEMA` | unset, `gridplan` | Target for `--db` and for startup imports in database mode |

## 9. Tests

| Test | Covers |
|---|---|
| `tests/unit/test_cyme_import.py` | equipment catalogues and ratings, rows without id, hierarchy (aliases, divisions), feeder content, loads, report codes, unknown equipment as error, admin node without coordinates (in-memory tables from `tests/fixtures/cyme_tables.py`) |
| `tests/unit/test_cim_import.py` | feeder code rule, hierarchy and source, devices and attributes, equipment library, phase inheritance, structural rules passing (synthetic export from `tests/fixtures/cim_export.py`) |
| `tests/integration/test_real_mdb.py` | real `EQP.mdb` + `NET.mdb`: counts, integrity, geometry in the service territory, known data-quality issues, open points, `.nahb` round trip, profile (marker `mdb`; skipped without the files or the Access driver) |
| `tests/integration/test_real_cim.py` | real `training data/CIM`: 65 feeders, 6851 loads, 17.28 and 4.16 kV, validation (skipped when absent) |

```bash
cd backend
uv run pytest tests/unit/test_cyme_import.py tests/unit/test_cim_import.py
uv run pytest tests/integration/test_real_mdb.py tests/integration/test_real_cim.py   # needs the training data
```

## 10. How to extend or change this flow

- **Import a new CYME equipment table**: add a `_Spec` to `TABLE_SPECS` (add an `EquipmentType` if needed), extend
  `docs/data-model.md`, add a fixture table in `tests/fixtures/cyme_tables.py` and a test.
- **Import a new CYME device type**: add the `DeviceType` and its CYME code in `domain/enums.py`, an entry in
  `DEVICE_TABLES` (and `_DETAIL_ATTRIBUTES` for extra columns), and the CIM class in `cim/mapping.DEVICE_CLASS`
  ([19](19-nahb-files-and-cim-export.md)).
- **Map a new CIM `linked_equiptype`**: add it to the right set at the top of `importers/cim/network.py` (or a new
  role in `_FeederBuilder.build`), extend the mapping table in `docs/rulebook.md` section 3, add a row to the fixture.
- **New data-quality check**: call `report.add(CODE, severity, message, sample)`; list the code in section 5 here.
- **Record imports in the history**: `ensure_seed_data` does not write `import_job`; reuse `persist_import`'s pattern if
  that is needed.
- Update this doc (diagram, steps, issue codes), its change history, the change log in [README.md](README.md) and
  `prompt.md` (sections 3 and 4).

## 11. Change history

| Date | Change | Files |
|---|---|---|
| 2026-10-11 | CYME importer (EQP.mdb, NET.mdb) with import report; `import-cyme` command (Phase 1) | `importers/cyme/*`, `cli.py` |
| 2026-10-12 | `--db` import into PostgreSQL with `import_job`; first-start import into the database (ADR 0007) | `services/import_service.py`, `services/bootstrap.py` |
| 2026-10-14 | CIM terminal-export importer, `import-cim`, CIM reference feeders imported and validated on first start (ADR 0009) | `importers/cim/*`, `services/bootstrap.py` |
| 2026-10-19 | Flow documented | — |
| 2026-12-13 | CYME device types 45 (photovoltaic) and 80 (BESS) import as pv / bess without ratings (DER-002 reports them); CIM export of DER (PowerElectronicsConnection + PhotoVoltaicUnit / BatteryUnit, SynchronousMachine) | importers/cyme/network.py, cim/mapping.py, cim/ontology.py |
