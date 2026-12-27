# `.nahb` files and CIM export

> Part of the [flow docs](README.md). Last verified against the code: 2026-12-26.

## 1. What it does

Networks leave and enter the platform in two formats:

- **`.nahb`**, the native exchange file: a ZIP container of JSON documents (manifest with SHA-256 checksums, hierarchy,
  one file per feeder, the referenced equipment, optional validation and provenance), **sealed** with AES-256-GCM
  and a server-held key (ADR 0013), so it opens only in Gridwright; plain ZIP files are refused. The REST API validates, imports
  and exports `.nahb` files; the chat agent prepares downloads with the `export_nahb` tool; the CLI writes them from
  CYME and CIM imports and inspects them. Without a database the whole workspace is itself a `.nahb` file
  (`backend/var/workspace.nahb`).
- **IEC CIM**: any feeder can be viewed as IEC 61970-301 / IEC 61968-11 objects (`GET /feeders/{code}/cim`, JSON) or
  downloaded as CIM RDF/XML (`GET /feeders/{code}/cim.xml`). The same CIM view feeds the CIM conformance rules and the
  knowledge graph. The grid around the feeders (substations, high- and low-voltage network, poles) exports the same way
  with `GET /grid/cim.xml`.

Related ADRs: [0002](../adr/0002-nahb-zip-container.md) (`.nahb` as ZIP of JSON, reader safety limits),
[0013](../adr/0013-sealed-nahb-files.md) (sealed container, server keys, plain files refused),
[0001](../adr/0001-cyme-compatible-model.md) (the CYME-shaped model the files carry),
[0007](../adr/0007-database-system-of-record-and-cim.md) (CIM as the network ontology) and
[0010](../adr/0010-hand-drawn-sld-import.md) (RDF/XML export, first used by the sketch import). The format reference is
[docs/nahb-format.md](../nahb-format.md); JSON Schemas are in [docs/nahb-schema/](../nahb-schema/).

## 2. Entry points

| Trigger | Where | Calls |
|---|---|---|
| `POST /api/v1/files/nahb/validate` (multipart `file`) | [files.py:36](../../backend/src/gridwright/api/v1/files.py#L36) | `read_manifest`, `read_nahb`, `integrity_errors`, `summary`, `reference_errors` |
| `POST /api/v1/files/nahb/import?overwrite=` (multipart `file`) | [files.py:50](../../backend/src/gridwright/api/v1/files.py#L50) | `read_nahb` → clash check → `store.save_equipment`, `save_entity`, `save_network` |
| `GET /api/v1/files/nahb/export?feeders=&substation=` | [files.py:91](../../backend/src/gridwright/api/v1/files.py#L91) | sub-hierarchy → `networks.get` per feeder → `nahb_bytes` |
| Agent tool `export_nahb(feeders, substation)` | [tools.py:968](../../backend/src/gridwright/agents/tools.py#L968) | resolves codes, adds a `download` action with the export URL |
| UI `download` action | [workspace.store.ts:226](../../frontend/src/app/core/workspace.store.ts#L226) | `window.open(url, '_blank')` |
| `GET /api/v1/feeders/{code}/cim?cls=` | [feeders.py:92](../../backend/src/gridwright/api/v1/feeders.py#L92) | `feeder_to_cim` → `CimModel` JSON |
| `GET /api/v1/feeders/{code}/cim.xml` | [feeders.py:113](../../backend/src/gridwright/api/v1/feeders.py#L113) | `feeder_to_cim` → `feeder_to_rdf` |
| `GET /api/v1/grid/cim.xml?substation=\|feeder=` | [grid.py:39](../../backend/src/gridwright/api/v1/grid.py#L39) | `grid_to_cim` → `feeder_to_rdf` |
| CIM rules | [rules/base.py:95](../../backend/src/gridwright/rules/base.py#L95) `RuleContext.cim` | `feeder_to_cim` (cached per context) |
| Sketch CIM XML | `sketch/service.py` (see [21](21-sld-sketch-import.md)) | `feeder_to_cim` → `feeder_to_rdf` |
| `gridwright inspect FILE` | [cli.py:331](../../backend/src/gridwright/cli.py#L331) | `read_manifest`, `read_nahb`, `summary()` |
| `gridwright schemas [--out]` | [cli.py:316](../../backend/src/gridwright/cli.py#L316) | `json_schemas()` → `docs/nahb-schema/*.json` |
| `gridwright import-cyme/import-cim --out f.nahb`, `gridwright-etl run PATH --out f.nahb` | [cli.py:32](../../backend/src/gridwright/cli.py#L32), [cli.py:83](../../backend/src/gridwright/cli.py#L83) | `write_nahb` (see [18](18-import-cyme-and-cim.md)) |
| `MemoryStore` load and autosave | [store/memory.py](../../backend/src/gridwright/store/memory.py) | `read_nahb(workspace)`, `nahb_bytes(doc, prune_equipment=False)` (see [03](03-persistence-store-and-database.md)) |

The Angular app has no upload button for `.nahb` files at the moment; import goes through the REST route (for example
from the OpenAPI page at `/docs`) or `gridwright db import-files`. Export reaches the user through the chat.

## 3. Flow at a glance

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant CH as Chat panel / WorkspaceStore
    participant TL as tool export_nahb
    participant API as files.export_nahb
    participant SV as HierarchyService / NetworkService
    participant ST as Store
    participant CO as nahb.codec

    U->>CH: "export RIVERSIDE feeders"
    CH->>TL: (chat turn) export_nahb(substation="RVSD")
    TL-->>CH: action {type: download, url: /api/v1/files/nahb/export?substation=RVSD}
    CH->>API: window.open(url) → GET
    API->>SV: hierarchy.get()
    API->>API: select feeders, trim hierarchy to their ancestors
    loop each feeder
        API->>SV: networks.get(code)
        SV->>ST: get_network(code)
    end
    API->>ST: library()
    API->>CO: nahb_bytes(NahbDocument)
    CO->>CO: prune equipment, sorted JSON, SHA-256 per entry, manifest, ZIP
    API-->>U: 200 application/vnd.nahb+zip (attachment RVSD.nahb)

    U->>API: GET /feeders/{code}/cim.xml
    API->>SV: networks.feeder(code), networks.get(code), store.library()
    API->>API: feeder_to_cim → CimModel
    API->>API: feeder_to_rdf(model, substation) → XML + check_export
    API-->>U: application/rdf+xml, X-CIM-Problems: n
```

## 4. Step-by-step walkthrough

### 4.1 The document model: `formats/nahb/models.py`

- [`NahbDocument`](../../backend/src/gridwright/formats/nahb/models.py#L82) (in memory): `title`, `author`, `mode`,
  `hierarchy: Hierarchy`, `networks: list[FeederNetwork]`, `diagrams: list[SldDiagram]` (since 1.1.0), `equipment: EquipmentLibrary`, `grid: GridModel` (since 1.3.0), `validation` (list of dicts
  or `None`), `provenance` (dict or `None`). `extra="forbid"`.
- [`Manifest`](../../backend/src/gridwright/formats/nahb/models.py#L59): `format="nahb"`, `format_version`
  ([`FORMAT_VERSION`](../../backend/src/gridwright/formats/nahb/models.py#L34) `1.3.0`), `app_version`, `created_at`,
  `title`, `author`, `mode`, `crs="EPSG:4326"` (map positions in the networks), `diagram_crs="SLD-GRID"` (the SLD
  diagrams), `feeders` (code → entry path), `diagrams` (code → SLD entry path), `entries` (path →
  [`EntryInfo`](../../backend/src/gridwright/formats/nahb/models.py#L51) `sha256`, `size`, `media_type`), `stats` (now with `diagrams`).
  `extra="allow"` so newer minor versions can add fields.
- Entry names: `mimetype`, `manifest.json`, `hierarchy.json`, `equipment.json`, `grid.json` (only when the file has a grid), `networks/<code>.json`,
  `diagrams/<code>.sld.json` (single-line diagram, [24](24-sld-diagram.md); written only for feeders in the file),
  `validation.json`, `provenance.json`. [`MIMETYPE`](../../backend/src/gridwright/formats/nahb/models.py#L37) is
  `application/vnd.nahb+zip`.

### 4.2 Writing: `write_nahb` / `nahb_bytes`

[`write_nahb(document, target, *, created_at=None, prune_equipment=True, keyring=None)`](../../backend/src/gridwright/formats/nahb/codec.py#L117):

1. Sorts networks by feeder code.
2. With `prune_equipment`, keeps only [`referenced_equipment`](../../backend/src/gridwright/formats/nahb/codec.py#L79):
   every `(EquipmentType.for_device(device.type), equipment_id)`, the source's equipment and the datasheets of the
   grid's transformers, capacitor banks and spans. Items are sorted by
   `(type, id)`.
3. Serialises each part with [`_dumps`](../../backend/src/gridwright/formats/nahb/codec.py#L63) (sorted keys, compact
   separators, UTF-8). Feeder entry names come from
   [`network_entry_name`](../../backend/src/gridwright/formats/nahb/codec.py#L71) (characters outside `A-Za-z0-9._-`
   become `_`). Two feeders mapping to one name raise `FileFormatError`.
4. Builds the `Manifest` with a SHA-256 and size per entry and `stats` (feeders, nodes, sections, devices,
   equipment). The manifest itself is pretty-printed JSON and not listed in `entries`.
5. Writes the ZIP: `mimetype` first and **stored** (uncompressed), then `manifest.json`, then the other entries in
   sorted order, all deflated, with the fixed timestamp 1980-01-01 and mode 0644
   ([`_entry`](../../backend/src/gridwright/formats/nahb/codec.py#L110)) into an in-memory buffer. The same document therefore gives the same plaintext except for
   `manifest.created_at`.
6. **Seals** the ZIP with [`seal(plain, keyring)`](../../backend/src/gridwright/formats/nahb/crypto.py#L140): header `NAHB`, version 2, algorithm 1, the active key
   id, a fresh 12-byte nonce, then AES-256-GCM ciphertext + tag (header authenticated as associated data). `keyring`
   `None` means [`default_keyring()`](../../backend/src/gridwright/formats/nahb/crypto.py#L121), the keys of `get_settings()`; the API, the workspace store and
   `db import-files` pass `NahbKeyring.from_settings(settings)` explicitly. No key configured raises `NahbKeyError`.
7. Writes the sealed bytes to the path or stream and returns the manifest.
   [`nahb_bytes`](../../backend/src/gridwright/formats/nahb/codec.py#L197) writes to a `BytesIO` and returns the bytes.

### 4.3 Reading: `read_manifest` / `read_nahb`

[`open_inner`](../../backend/src/gridwright/formats/nahb/codec.py#L214) runs first: it reads at most `ReadLimits.max_total_bytes` and calls
[`unseal`](../../backend/src/gridwright/formats/nahb/crypto.py#L171), which checks the header ([`sealed_key_id`](../../backend/src/gridwright/formats/nahb/crypto.py#L148)), refuses a plain ZIP
(`Unencrypted .nahb files are not accepted…`) or anything else (`Not a .nahb file`), looks the key id up in the key
ring (`NahbKeyError` when missing) and decrypts; a failed GCM tag gives `damaged or was modified outside Grid
Planning Agent`. The decrypted ZIP then goes to [`read_inner_zip`](../../backend/src/gridwright/formats/nahb/codec.py#L276), where
[`_check_archive`](../../backend/src/gridwright/formats/nahb/codec.py#L221) enforces [`ReadLimits`](../../backend/src/gridwright/formats/nahb/codec.py#L56):

| Check | Limit | Error |
|---|---|---|
| Entry count | 20,000 | `Too many entries` |
| Entry name | not absolute, no `\`, no `..` segment, no `:` | `Unsafe entry name` |
| Entry size | 512 MB uncompressed | `Entry ... is too large` |
| Compression ratio | 200 | `suspicious compression ratio` (zip bomb) |
| Total size | 2 GB uncompressed | `Archive is too large when uncompressed` |
| First entry | `mimetype` with the exact MIME type | `Not a .nahb file` |

[`read_manifest`](../../backend/src/gridwright/formats/nahb/codec.py#L251) then parses `manifest.json`.
[`read_nahb(source, limits, verify_checksums=True, keyring=None)`](../../backend/src/gridwright/formats/nahb/codec.py#L263) also:

1. rejects a different **major** version ([`_major`](../../backend/src/gridwright/formats/nahb/codec.py#L244));
2. loads each entry through `load(name)`, which raises on a missing entry and on a checksum mismatch (entries without a
   manifest checksum are accepted);
3. validates `hierarchy.json`, `equipment.json`, every `manifest.feeders` path and every `manifest.diagrams` path
   with the Pydantic models (this is the schema validation; the JSON Schema files are generated from the same models).
   1.0 files still read: they have no `diagrams`, and the `schematic_xy` they kept on nodes is dropped by
   [`Node._drop_legacy`](../../backend/src/gridwright/domain/network.py#L39);
   Hierarchies from before 1.3 are converted by
   [`upgrade_legacy_hierarchy`](../../backend/src/gridwright/domain/hierarchy.py#L55) ([04](04-hierarchy-management.md));
4. reads `grid.json`, `validation.json` and `provenance.json` when present;
5. maps `BadZipFile` to `FileFormatError("Not a valid ZIP container")` and Pydantic errors to `FileFormatError` with up
   to 20 errors in `details`.

### 4.4 REST routes: `api/v1/files.py`

All three routes read the upload with [`_read_upload`](../../backend/src/gridwright/api/v1/files.py#L27), which reads at
most `GRIDWRIGHT_MAX_UPLOAD_MB` + 1 byte and raises `FileFormatError` when the file is larger.

- **Validate** ([files.py:36](../../backend/src/gridwright/api/v1/files.py#L36)): `read_manifest` + `read_nahb`, then
  returns the manifest without `entries`, `hierarchy.integrity_errors()` and per feeder `summary()` plus the first 20
  `reference_errors()`. Nothing is stored.
- **Import** ([files.py:50](../../backend/src/gridwright/api/v1/files.py#L50)):
  1. `read_nahb`; hierarchy integrity errors → `FileFormatError` (400) with up to 20 errors.
  2. Feeder codes that already exist → 400 with the clashing codes, unless `overwrite=true`.
  3. `store.save_equipment(doc.equipment)` (merge/upsert: existing items with the same key are replaced, others kept),
     `save_entity` for every hierarchy entity (`hierarchy_entities(h)`), `save_network` for every network, `save_grid`.
  4. Returns `{"feeders": n, "overwritten": [...], "equipment": n}`.
  The import does not validate the feeders, does not record edit history and does not rebuild the knowledge index.
- **Export** ([files.py:91](../../backend/src/gridwright/api/v1/files.py#L91)):
  1. Codes = `feeders` split on commas, or every feeder. `substation` filters them to that substation. Without either
     the file holds the whole workspace: the complete hierarchy and grid, also substations without feeders.
  2. No codes → `NotFoundError` (404).
  3. Otherwise builds a sub-hierarchy with only the selected feeders and their substations, sub-regions and regions, and the
     part of the grid that belongs to those substations and feeders (`_grid_of`).
  4. Loads each network with `services.networks.get(code)` and the whole library; `nahb_bytes(doc)` prunes the
     equipment.
  5. Responds with `application/vnd.nahb+zip` and `Content-Disposition: attachment; filename="<substation | single
     code | network>.nahb"` (`/` replaced by `_`). `validation.json` and `provenance.json` are not written.

### 4.5 The `export_nahb` agent tool

[`export_nahb`](../../backend/src/gridwright/agents/tools.py#L1033) resolves every feeder name or code with
`resolve_feeder` and the substation with `resolve_substation` (unknown names become tool errors), builds
`/api/v1/files/nahb/export?feeders=...&substation=...`, appends `{"type": "download", "url": url}` to `ctx.actions`
and returns `{"download_url": url}`. The final chat message carries the action; the frontend's
[`applyActions`](../../frontend/src/app/core/workspace.store.ts#L545) opens the URL in a new tab. The rule-based
planner calls the same tool for "export"/"download" requests (see [14](14-agent-tools-and-specialists.md)).

### 4.6 CIM ontology: `cim/ontology.py`

[`ontology.py`](../../backend/src/gridwright/cim/ontology.py) declares 50 CIM classes the platform uses (Core, Topology,
Wires, DiagramLayout, Common, Assets/AssetInfo, Metering), each a
[`CimClass`](../../backend/src/gridwright/cim/ontology.py#L34) with `package`, `standard`, `description`, `parent`,
`attributes` (name → meaning), `associations` ([`Association`](../../backend/src/gridwright/cim/ontology.py#L27): role,
target, multiplicity) and enumeration literals. Abstract intermediates the platform does not need are folded into
their subclasses. Helpers: [`cim_classes()`](../../backend/src/gridwright/cim/ontology.py#L688) (cached dict),
[`ancestors(name)`](../../backend/src/gridwright/cim/ontology.py#L692) (nearest first),
[`is_a`](../../backend/src/gridwright/cim/ontology.py#L703) and
[`all_attributes`](../../backend/src/gridwright/cim/ontology.py#L707). The ontology is also the source of the `cim`
knowledge chunks and graph edges ([17](17-knowledge-graph-rag-and-memory.md)).

### 4.7 Feeder → CIM view: `cim/mapping.py`

[`feeder_to_cim(net, library, feeder)`](../../backend/src/gridwright/cim/mapping.py#L498) runs
[`_Builder.build`](../../backend/src/gridwright/cim/mapping.py#L383):

1. Adds `BaseVoltage` (feeder kV, else source kV, else 11) and the WGS84 `CoordinateSystem`.
2. For each section, the **series** devices (everything except spot loads and capacitors) are ordered by location
   (`from`, `body`, `to`; conductors first within a location) and chained between the section's from-node and
   to-node through internal nodes `<section>~1`, `~2`, .... Each device becomes one ConductingEquipment through
   [`equipment`](../../backend/src/gridwright/cim/mapping.py#L264):
   - class from [`DEVICE_CLASS`](../../backend/src/gridwright/cim/mapping.py#L31) (cable and overhead line →
     `ACLineSegment`, switch → `LoadBreakSwitch`, regulator → `PowerTransformer` + `RatioTapChanger`, ...), refined to
     `Disconnector` when `attributes.cim_type` says so;
   - attributes: `length` for lines; `normalOpen`, `open`, `ratedCurrent` for switching devices; `nomU` for
     capacitors; `p` and `customerCount` for consumers;
   - refs: `EquipmentContainer` (the Feeder), `BaseVoltage`, `AssetDatasheet`, `Location`;
   - one or two `Terminal`s ([`terminal`](../../backend/src/gridwright/cim/mapping.py#L263)) on `ConnectivityNode`s,
     with `phases`;
   - transformers get two `PowerTransformerEnd`s (rated U and S from the library);
   - consumers get one `UsagePoint` per customer load;
   - a `Location` with the node coordinates and the section's vertices for conductors.
3. **Shunt** devices (spot loads, capacitors) get one terminal on the from- or to-node of their section.
4. Datasheets: [`asset_info`](../../backend/src/gridwright/cim/mapping.py#L217) creates one `CableInfo`,
   `OverheadWireInfo`, `SwitchInfo` or `TransformerTankInfo` (+ two `TransformerEndInfo`) per equipment item used.
5. The `EnergySource` gets a terminal on the source node. The Feeder's `NormalHeadTerminal` is the breaker terminal on
   the head node when there is one, else the source terminal. `NormalEnergizingSubstation` is
   `mrid("substation", substation_code)`.
6. Every node becomes a `ConnectivityNode` (internal nodes unnamed). When the caller passes the feeder's SLD
   (`feeder_to_cim(net, library, feeder, diagram)`, [mapping.py:457](../../backend/src/gridwright/cim/mapping.py#L457);
   the feeder routes do), each node gets a `DiagramObject` at its busbar/junction position in one `Diagram`.

mRIDs are deterministic UUID v5 values ([`mrid`](../../backend/src/gridwright/cim/mapping.py#L130), fixed namespace),
so the same feeder always exports the same ids. The result is a
[`CimModel`](../../backend/src/gridwright/cim/mapping.py#L144) (`feeder_code`, `objects:
list[CimObject]`) with helpers `of_class`, `by_mrid`, `terminals_of`, `counts`.

### 4.8 CIM RDF/XML: `cim/export_rdf.py`

[`feeder_to_rdf(model, description=None, substation=None)`](../../backend/src/gridwright/cim/export_rdf.py#L126):

1. Writes an `md:FullModel` header (random `urn:uuid`, created time, description, modelling authority).
2. Expands embedded coordinate lists into `PositionPoint` / `DiagramObjectPoint` objects
   ([`_point_objects`](../../backend/src/gridwright/cim/export_rdf.py#L95)).
3. Adds the energising `Substation` (code, name) when the Feeder refers to it and it is not yet present.
4. Writes each object as `<cim:Class rdf:ID="_<mRID>">` with `IdentifiedObject.name` and `.mRID`. Each attribute and
   association is qualified by the class that declares it, found by walking the ontology
   ([`_owner`](../../backend/src/gridwright/cim/export_rdf.py#L65)); `Terminal.phases` is written as a `PhaseCode`
   resource. Values are converted to SI ([`_value`](../../backend/src/gridwright/cim/export_rdf.py#L80): kV → V, kVA → VA,
   kW → W). Properties the ontology does not declare go to the `gp:` extension namespace and are listed in the report.
5. Runs [`check_export`](../../backend/src/gridwright/cim/export_rdf.py#L197): duplicate `rdf:ID`s, references to missing
   objects, and mandatory associations (multiplicity `1` or `1..*`, except plural roles navigable from the other end).
6. Returns `(xml, ExportReport)` ([`ExportReport`](../../backend/src/gridwright/cim/export_rdf.py#L53): `objects`,
   `counts`, `extension_properties`, `problems`, `valid`).

The route [`cim_xml`](../../backend/src/gridwright/api/v1/feeders.py#L114) looks up the substation name in the hierarchy
and returns the XML with `Content-Disposition: attachment; filename="<code>.xml"` and header `X-CIM-Problems` (count of
problems). Problems do not block the download.

### 4.9 The grid as CIM: `cim/grid.py`

[`grid_to_cim(hierarchy, grid, library, name)`](../../backend/src/gridwright/cim/grid.py#L363) turns a `GridModel` into the same
`CimModel`, so the RDF writer and its checks are shared:

- the hierarchy becomes `GeographicalRegion`, `SubGeographicalRegion`, `Substation`, `VoltageLevel` and `Feeder`;
- power transformers get their ends and datasheets; substation equipment becomes `BusbarSection`, `Bay`, `Breaker`,
  `Disconnector` and so on;
- high- and low-voltage spans become `ACLineSegment`s in a `Line` or feeder, with `Location` points along the span;
- structures become `Pole`, `Tower` or `UndergroundStructure` with `Location` (the ground elevation is `zPosition`).
  CIM separates the full length of a pole, `Pole.length`, from the visible height of a structure, `Structure.height`:
  a pole writes the first, a tower the second. `Structure.materialKind` is a `StructureMaterialKind`. Shape and strength
  have no CIM attribute and go to the `gp:` extension;
- low-voltage load totals become `EnergyConsumer`s, never one per customer.

Ids are the same as in the feeder export, so both files describe the same `Substation` and `Feeder` objects.

## 5. Data contracts

`POST /files/nahb/validate` response:

```json
{
  "manifest": {"format": "nahb", "format_version": "1.3.0", "app_version": "0.1.0",
               "created_at": "2026-10-19T08:30:00Z", "title": "Gridwright export (2 feeders)",
               "author": null, "mode": null, "crs": "EPSG:4326",
               "feeders": {"RVSD-11KV-013272": "networks/RVSD-11KV-013272.json"},
               "stats": {"feeders": 2, "nodes": 1210, "sections": 1205, "devices": 1702, "equipment": 9}},
  "hierarchy_errors": [],
  "feeders": [{"feeder": "RVSD-11KV-013272", "nodes": 605, "sections": 603, "devices": {"cable": 410, "...": 0},
               "transformers": 120, "open_points": 2, "conductor_length_m": 18234.5,
               "connected_load_kva": 2950.0, "reference_errors": []}]
}
```

`POST /files/nahb/import?overwrite=true` → `{"feeders": 2, "overwritten": ["RVSD-11KV-013272", "..."], "equipment": 9}`.

`GET /feeders/{code}/cim?cls=Breaker`:

```json
{"feeder": "RVSD-11KV-013272", "standard": ["IEC 61970-301", "IEC 61968-11"],
 "counts": {"ACLineSegment": 410, "Breaker": 1, "ConnectivityNode": 1400, "Feeder": 1, "Terminal": 3300, "...": 0},
 "objects": [{"mrid": "4b1c...", "cls": "Breaker", "name": "258001", "source": "device:breaker:258001",
              "attributes": {"normallyInService": true, "normalOpen": false, "open": false, "ratedCurrent": 1250.0},
              "refs": {"EquipmentContainer": "9d3e...", "BaseVoltage": "1f0a...", "AssetDatasheet": "77c2..."}}]}
```

(Counts and ids illustrative.) `counts` always covers the whole feeder; `cls` filters only `objects`.

RDF/XML excerpt:

```xml
<cim:ACLineSegment rdf:ID="_5e0c...">
  <cim:IdentifiedObject.name>258910</cim:IdentifiedObject.name>
  <cim:IdentifiedObject.mRID>5e0c...</cim:IdentifiedObject.mRID>
  <cim:Conductor.length>42.5</cim:Conductor.length>
  <cim:Equipment.EquipmentContainer rdf:resource="#_9d3e..."/>
</cim:ACLineSegment>
```

Types: [`NahbDocument`](../../backend/src/gridwright/formats/nahb/models.py#L82),
[`Manifest`](../../backend/src/gridwright/formats/nahb/models.py#L59),
[`ReadLimits`](../../backend/src/gridwright/formats/nahb/codec.py#L56),
[`CimObject`](../../backend/src/gridwright/cim/mapping.py#L135) (`mrid`, `cls`, `name`, `source`, `attributes`, `refs`),
[`CimModel`](../../backend/src/gridwright/cim/mapping.py#L144),
[`ExportReport`](../../backend/src/gridwright/cim/export_rdf.py#L53). JSON Schemas:
[manifest](../nahb-schema/manifest.schema.json), [hierarchy](../nahb-schema/hierarchy.schema.json),
[network](../nahb-schema/network.schema.json), [equipment](../nahb-schema/equipment.schema.json),
[grid](../nahb-schema/grid.schema.json), [sld](../nahb-schema/sld.schema.json), generated by
[`json_schemas()`](../../backend/src/gridwright/formats/nahb/__init__.py#L43) with `$schema` draft 2020-12 and
`$id https://gridplan.local/schemas/1.3.0/<name>`.

## 6. State, persistence and side effects

- Validate and export are read-only. Export loads every selected network through the store (one round trip set per
  feeder in database mode).
- Import writes through the store: in workspace mode the `MemoryStore` marks itself dirty and rewrites
  `workspace.nahb` 0.5 s later (unpruned equipment, last 500 history records in `provenance.history`); in database
  mode the Postgres store upserts rows. The frontend is not notified; reload the hierarchy to see new feeders.
- The CIM view is computed on every request and not stored; `RuleContext.cim` caches it for one validation run.

## 7. Errors, edge cases and fallbacks

| Situation | HTTP / result |
|---|---|
| Plain (unencrypted) ZIP, not a sealed file, modified bytes (GCM tag), unknown container version or algorithm | `FileFormatError` → 400 `invalid_file` |
| Sealed with a key id this server lacks / no key configured | `NahbKeyError` (a `FileFormatError`) → 400, `details.key_id`; on startup a sealed workspace without its key stops the app |
| Inner archive: not a ZIP, wrong `mimetype`, unsafe names, zip bomb, checksum mismatch, wrong major version, invalid JSON content | `FileFormatError` → 400 `invalid_file` (problem+json, `details` with validation errors when available) |
| Upload larger than `GRIDWRIGHT_MAX_UPLOAD_MB` | 400 |
| Import: inconsistent hierarchy | 400 with `details.errors` |
| Import: existing feeders without `overwrite` | 400 with `details.feeders` |
| Import: a network whose feeder is not in the hierarchy | `MemoryStore.save_network` raises `NotFoundError` (404) after earlier entities were saved (no rollback) |
| Export: no feeders selected / unknown code | 404 |
| CIM routes: unknown feeder | 404 from `networks.get` / `networks.feeder` |
| CIM export problems | Still 200; the count is in `X-CIM-Problems`, unknown properties are in the `gp:` namespace |
| Downloads with API keys enabled | `window.open` sends no `X-API-Key` header; the security middleware also accepts `?api_key=` |

## 8. Configuration

| Setting | Default | Effect |
|---|---|---|
| `GRIDWRIGHT_MAX_UPLOAD_MB` | 512 | Upload cap for the three `.nahb` routes |
| `GRIDWRIGHT_NAHB_KEYS` | empty | Comma-separated `<id>:<base64url 32 bytes>`; first seals new files (ADR 0013) |
| `GRIDWRIGHT_NAHB_KEYS_FILE` | unset | One key entry per line (`#` comments), merged after `NAHB_KEYS`; `gridwright nahb keygen` writes `secrets/nahb_keys.txt` |
| `GRIDWRIGHT_WORKSPACE_FILE` | `backend/var/workspace.nahb` | The workspace file read and autosaved by `MemoryStore` (no database) |
| `GRIDWRIGHT_API_KEYS` | empty | When set, downloads need the key (header or `api_key` query) |

Code constants: `ReadLimits` defaults (20,000 entries, 512 MB per entry, 2 GB total, ratio 200), `FORMAT_VERSION`
`1.2.0`, `MEDIA_TYPE` `application/vnd.nahb` (downloads), crypto `CONTAINER_VERSION` 2 / `ALG_AES_256_GCM` 1, `MRID_NAMESPACE` in mapping.py, `CIM_NS = http://iec.ch/TC57/CIM100#`, `GP_NS` extension namespace.

## 9. Tests

| Test | Covers |
|---|---|
| `tests/unit/test_nahb_format.py::TestRoundTrip` | lossless round trip, equipment pruning, deterministic bytes, layout and manifest, diagrams round trip, format 1.0 files with node `schematic_xy`, empty document |
| `tests/unit/test_nahb_format.py::TestHostileFiles` | not a ZIP, wrong mimetype, checksum mismatch, path traversal, major version, zip-bomb ratio, limits, invalid content |
| `tests/unit/test_nahb_format.py::test_json_schemas` | generated schemas |
| `tests/unit/test_api.py::test_nahb_files` | validate, import (clash and overwrite), export by substation, bad upload |
| `tests/unit/test_cim.py` | ontology closure, `feeder_to_cim`, CIM rules, rules naming CIM classes, `/feeders/{code}/cim` |
| `tests/unit/test_sketch.py::test_cim_rdf_export`, `test_disconnector_keeps_its_cim_class`, `test_cim_xml_of_a_sketch` | RDF/XML export and `check_export` |
| `tests/integration/test_real_mdb.py::test_nahb_round_trip` | round trip of the real network |

```bash
cd backend
uv run pytest tests/unit/test_nahb_format.py tests/unit/test_cim.py tests/unit/test_api.py -k "nahb or cim"
```

## 10. How to extend or change this flow

- **Add a field to the network model**: change the Pydantic model, run `uv run gridwright schemas` to regenerate
  `docs/nahb-schema/`, and update `docs/nahb-format.md`. A breaking change bumps the major `FORMAT_VERSION` (old
  readers then reject the file); an additive one bumps the minor.
- **Add a new entry to the container**: add the name in `models.py`, write it in `write_nahb`, read it in `read_nahb`
  (optional entries must stay optional), add a field to `NahbDocument`.
- **Map a new device type to CIM**: add it to `DEVICE_CLASS` (and `ASSET_INFO_CLASS`), make sure the class and its
  attributes exist in `ontology.py`, add a `CONCEPTS` row, and check `check_export` reports no new problems.
- **Add a CIM class**: add a `CimClass` in `ontology.py` (parent, attributes, associations); it automatically becomes a
  knowledge chunk and graph node at the next build.
- **Add a UI upload**: call `POST /files/nahb/validate` first, show the summary, then `POST /files/nahb/import`, then
  refresh the hierarchy.
- Update this doc, its change history, the change log in [README.md](README.md), `docs/nahb-format.md`.

## 11. Change history

| Date | Change | Files |
|---|---|---|
| 2026-10-11 | `.nahb` v1.0.0 reader/writer, JSON Schemas, file routes, `inspect` and `schemas` commands (ADR 0002) | `formats/nahb/*`, `api/v1/files.py`, `cli.py` |
| 2026-10-12 | CIM ontology, mapping and `GET /feeders/{code}/cim` (ADR 0007) | `cim/ontology.py`, `cim/mapping.py` |
| 2026-10-15 | CIM RDF/XML export with `check_export`; `GET /feeders/{code}/cim.xml` (ADR 0010) | `cim/export_rdf.py`, `api/v1/feeders.py` |
| 2026-10-19 | Flow documented | — |
| 2026-10-28 | `.nahb` 1.1.0: `diagrams/<code>.sld.json`, manifest `diagram_crs`/`diagrams`, `sld.schema.json`; legacy node `schematic_xy` dropped on read; CIM DiagramObjects from the SLD | `formats/nahb/*`, `domain/network.py`, `cim/mapping.py`, `api/v1/feeders.py` |
| 2026-11-15 | Sealed `.nahb` (ADR 0013): AES-256-GCM container with server keys (`GRIDWRIGHT_NAHB_KEYS[_FILE]`), plain ZIPs refused, `gridwright nahb keygen/seal/unpack`, download media type `application/vnd.nahb` | `formats/nahb/{crypto,codec,models,__init__}.py`, `config.py`, `store/memory.py`, `services/{container,file_migration}.py`, `api/v1/files.py`, `cli.py` |
| 2026-11-15 | UI: export the open or ticked feeders as .nahb and import a .nahb file from the map toolbar's Export menu and the Schematic toolbar's `.nahb` menu (`GET /files/nahb/export?feeders=`, `POST /files/nahb/import`, replace prompt on clashing feeders) | `frontend/src/app/core/{api.service,workspace.store}.ts`, `features/map/map-toolbar.component.ts`, `features/sld/sld-view.component.ts` |
| 2026-12-26 | `.nahb` 1.3.0: `grid.json`, CIM hierarchy levels, older hierarchies converted on read; the grid exports as CIM RDF/XML (`GET /grid/cim.xml`); poles carry `Pole.length`, structures `materialKind` | `formats/nahb/*`, `cim/grid.py`, `cim/ontology.py`, `cim/export_rdf.py`, `api/v1/files.py`, `api/v1/grid.py` |
