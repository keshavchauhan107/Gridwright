# The `.nahb` file format (version 1.3.0)

A `.nahb` file stores one or more distribution networks together with their hierarchy and the
equipment they use. It is a ZIP container of JSON documents, similar in spirit to `.docx`, **sealed** with the
server's key (ADR 0013): the file on disk is not a ZIP and opens only in Gridwright.

## Sealed container (ADR 0013)

| Offset | Size | Field |
|---|---|---|
| 0 | 4 | magic `NAHB` |
| 4 | 1 | container version `2` (version 1 was the plain ZIP; no longer accepted) |
| 5 | 1 | algorithm `1` = AES-256-GCM |
| 6 | 1 | key-id length `n` (1-32) |
| 7 | n | key id (ASCII `A-Z a-z 0-9 _ -`) |
| 7+n | 12 | random nonce |
| 19+n | rest | ciphertext of the ZIP below, followed by the 16-byte GCM tag |

Bytes 0..7+n are authenticated as associated data, so any modified byte makes the file unreadable. Keys are
server settings (`GRIDWRIGHT_NAHB_KEYS`, `GRIDWRIGHT_NAHB_KEYS_FILE`; `<id>:<base64url of 32 bytes>`, first = active).
Files sealed with an older key open while that key stays in the ring. HTTP media type: `application/vnd.nahb`.
Everything below describes the decrypted ZIP.

## Layout

| Entry | Required | Content | Schema |
|---|---|---|---|
| `mimetype` | yes | The ASCII text `application/vnd.nahb+zip`. First entry, stored without compression. | — |
| `manifest.json` | yes | Format version, app version, creation time, mode, CRS, feeder index, SHA-256 of every other entry, counts | `nahb-schema/manifest.schema.json` |
| `hierarchy.json` | yes | Regions, sub-regions, substations, feeders | `nahb-schema/hierarchy.schema.json` |
| `networks/<feeder>.json` | one per feeder | Nodes, sections, devices, customer loads, source; map positions in `EPSG:4326` | `nahb-schema/network.schema.json` |
| `diagrams/<feeder>.sld.json` | no (since 1.1.0) | The feeder's single-line diagram: an SLD document 2.0, i.e. the SLD editor's `DiagramFile` with `ref`s into the network (`docs/sld-document.md`), in `SLD-GRID` | `nahb-schema/sld.schema.json` |
| `equipment.json` | yes | Every library record referenced by the networks and the grid, so the file is self-contained | `nahb-schema/equipment.schema.json` |
| `grid.json` | no (since 1.3.0) | The grid around the feeders in the file: structures, power transformers, substation equipment, high-voltage lines, low-voltage network, loads per class, load profiles ([data model](data-model.md#the-grid-around-the-feeders)). Left out when there is none | `nahb-schema/grid.schema.json` |
| `validation.json` | no | Latest validation findings | free-form list |
| `provenance.json` | no | Where the content came from (CYME import, chat thread, manual edit) | free-form object |

The feeder file name is the feeder code with characters outside `A–Z a–z 0–9 . _ -` replaced by `_`.
`manifest.feeders` maps each feeder code to its entry, so readers never derive names themselves; `manifest.diagrams`
does the same for diagram entries, and `manifest.diagram_format` names their format (`gridplan.sld/2`). A diagram
is written only together with its network. The equipment property registry (nameplate values and per-device settings,
`Device.attributes.settings`) is published beside the schemas as `nahb-schema/equipment-properties.json`; the symbol
catalogue the diagrams use is `nahb-schema/sld-symbols.json`.

## Conventions

- Two coordinate systems, named in the manifest (ADR 0011): map positions in the networks (`Node.lonlat`,
  `Section.vertices`) are WGS84 longitude/latitude (`crs`, `EPSG:4326`) with 7 decimals (about 1 cm); diagram
  positions are diagram units with the y axis down and a 10-unit grid (`diagram_crs`, `SLD-GRID`); a symbol's
  `layout[id].at` is its hotspot (the symbol drawing's origin), so pins sit on the grid. An underlay image
  (`meta.gridplan.underlay`) is placed by its top-left corner and `scale` diagram units per pixel.
- Lengths are metres, power is kVA, current is amperes, voltage is kV.
- Enumerations are readable strings (`"transformer"`, `"ABC"`, `"from"`). CYME integer codes are documented in `docs/data-model.md`.
- JSON is UTF-8 with sorted keys. ZIP entries carry a fixed 1980-01-01 timestamp, so writing the same document twice gives identical bytes apart from `manifest.created_at`.

## Versioning

`format_version` follows SemVer. A reader accepts any file with the same major version and ignores
entries and manifest fields it does not know. A breaking change increments the major version.

## Reader safety rules

Readers must reject a file when any of these hold:

- the first entry is not `mimetype` or its content differs;
- an entry name is absolute, contains `..`, a backslash or a drive colon;
- an entry exceeds 512 MB, the archive exceeds 2 GB uncompressed, or there are more than 20,000 entries;
- an entry's compression ratio exceeds 200 (zip-bomb protection);
- a checksum listed in the manifest does not match;
- any JSON entry fails schema validation.

## Example manifest

```json
{
  "format": "nahb",
  "format_version": "1.3.0",
  "app_version": "0.1.0",
  "created_at": "2026-10-11T08:30:00Z",
  "title": "CYME import NET.mdb",
  "mode": null,
  "crs": "EPSG:4326",
  "diagram_crs": "SLD-GRID",
  "diagram_format": "gridplan.sld/2",
  "feeders": {"RVSD-11KV-013272": "networks/RVSD-11KV-013272.json"},
  "diagrams": {"RVSD-11KV-013272": "diagrams/RVSD-11KV-013272.sld.json"},
  "entries": {"hierarchy.json": {"sha256": "…", "size": 10234, "media_type": "application/json"}},
  "stats": {"feeders": 63, "nodes": 35165, "sections": 35106, "devices": 49454, "equipment": 67}
}
```

## Tooling

```bash
uv run gridwright import-cyme --eqp "../training data/EQP.mdb" --net "../training data/NET.mdb" --out network.nahb
uv run gridwright inspect network.nahb
uv run gridwright schemas --out ../docs/nahb-schema
```

The full `NET.mdb` (63 feeders, about 49,000 devices) produces a 2.2 MB file.

## Version history

- **1.3.0** (2026-12-25): optional `grid.json`; the hierarchy levels follow the IEC CIM (`regions`, `sub_regions`
  with `region_code`, `substations` with `sub_region_code`). Hierarchies with circles, divisions and sub-divisions
  (1.0 to 1.2) are converted when read: circle → region, division → sub-region, a sub-division is folded into its
  division. Programs older than 1.3 cannot read the new hierarchy. Networks gain optional fields: `Node.structure_id`,
  `Source.frequency_hz` (50 when absent), `CustomerLoad.customers` and `CustomerLoad.energy_kwh_year`.
- **1.2.0** (2026-11-12): diagram entries are SLD documents 2.0 (the SLD editor's `DiagramFile` with `ref`,
  `equipment` and `meta.gridplan`; grid 10, hotspot placement), `manifest.diagram_format = "gridplan.sld/2"`.
  Readers convert a 1.1 entry (`gridplan.sld` 1.0: `"format": "gridplan.sld"` and `format_version` 1.x at the
  root) on read: placed (`user`, `migrated`) diagrams keep their pin positions, `auto`/`sketch` ones are laid out
  again. Settings of a device live in `Device.attributes.settings`.
- **1.1.0** (2026-10-28): optional `diagrams/<feeder>.sld.json` entries, `manifest.diagrams` and
  `manifest.diagram_crs`. `Node.schematic_xy` is gone; a 1.0 file's `schematic_xy` is dropped on read and the
  diagram is laid out again when the feeder is first shown.
- **1.0.0** (2026-10-11): first version.
