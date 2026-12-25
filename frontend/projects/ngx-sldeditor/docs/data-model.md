# Data model — `DiagramFile`

A diagram is one JSON document, `DiagramFile`. It is the single source of truth: the editor
compiles it into an in-memory model for rendering and analysis, and every edit produces a new
`DiagramFile`. Undo/redo snapshots `DiagramFile`s. Files written by the React `sldeditor` open
unchanged in `ngx-sldeditor` and the other way round: the model code is the same.

Source of truth for the types: `projects/ngx-sldeditor/src/lib/core/model/types.ts`,
`library.ts`, `binding.ts`, `sheet.ts`.

## 1. Top level

```jsonc
{
  "version": "1",
  "meta": { "title": "10 kV single bus", "labelMode": "all", "symbolStandard": "iec" },
  "elements": [ /* devices */ ],
  "buses": [ /* busbars */ ],
  "junctions": [ /* free connection points */ ],
  "wires": [ /* two-ended connections */ ],
  "layout": { /* device placements, by element id */ },
  "annotations": [ /* text / rect / ellipse / line / table */ ],
  "sheets": [ /* paper frames */ ],
  "customKinds": [ /* symbols defined in this document */ ],
  "tags": [ /* data points for the runtime viewer */ ],
  "bindings": [ /* element property ← tag */ ]
}
```

Only `version` and `elements` are required. Everything else is optional; an absent field means
"none" or "the default".

| Field | Type | Meaning |
|---|---|---|
| `version` | `"1"` | Format version. |
| `meta` | `DiagramMeta` | Title, description, author, timestamps and document-wide settings (§7). |
| `elements` | `Element[]` | Devices only (breakers, transformers, loads…). |
| `buses` | `Bus[]` | Busbars. A bus is a *node*, not an element: anything wired to it shares one electrical node. |
| `junctions` | `Junction[]` | Point connection nodes (a dot where wires meet). |
| `wires` | `Wire[]` | Binary connections between two ends. |
| `layout` | `Record<ElementId, Placement>` | Device placements. Missing entries are filled by auto-layout. |
| `annotations` | `Annotation[]` | Decoration; never part of the electrical model. |
| `sheets` | `Sheet[]` | Drawing sheets (paper frame + title block), in page order. |
| `customKinds` | `LibraryEntry[]` | Symbols embedded in this document (ids start with `custom:`). |
| `tags`, `bindings` | `Tag[]`, `Binding[]` | Live-data metadata for `<sld-viewer>` (§8). |

## 2. Elements (devices)

```jsonc
{
  "id": "QF1",                 // unique, human-readable
  "kind": "breaker",           // a library entry id (or a custom kind id)
  "name": "101",               // display name; absent → id
  "note": "replaced 2024-Q3",  // free text
  "params": { "In": 630, "Icu": 25 },  // only values that differ from the library defaults
  "state": { "open": true },           // keys declared by the library entry's `state[]`
  "color": "red",              // ink colour (presentational)
  "labelOffset": [12, -4],     // user nudge of the label block, world units
  "labelHidden": false,        // hide this element's label everywhere
  "pinLabels": { "t1": "23" }  // per-instance pin designations (circuit diagrams)
}
```

`kind` is an open string: the library (`core/element-library/*.json`) is the single source of
truth. Adding a symbol means adding a JSON file — no type changes.

**State does not change topology.** An open disconnector keeps both its terminals in their nodes
(as in IEC 61970); state only affects how the symbol is drawn and what a host does with it.

### Terminal references

A device pin is addressed as `"<elementId>.<pinId>"`, e.g. `QF1.t1`, `T1.t2`. Pin ids come
from the library entry's `terminals[]` (`t1`, `t2`, `t_top`, `t_bottom`…). Compiling a reference
to a pin that does not exist is an error.

### Host fields (`ref`, `equipment`)

Not in the React original; optional, kept verbatim by every edit and ignored by the compiler:

| Field | On | Meaning |
|---|---|---|
| `ref` | `Element`, `Bus`, `Junction`, `Wire` | What the item stands for in the host's model, e.g. `"breaker:CB12"`, `"node:N4"`, `"section:S12"`. Copies (copy / cut / paste) drop it: a pasted item is a new thing. Splitting a wire keeps it on both halves. |
| `equipment` | `Element` | `{ type, id }` key of the host's equipment-library record (or `null`). Kept on copies. |

## 3. Buses, junctions and wires

```jsonc
"buses": [
  { "id": "B1", "name": "10kV-I", "params": { "Un": 10 },
    "layout": { "at": [200, 100], "span": 600, "rot": 0 }, "color": "blue" }
],
"junctions": [
  { "id": "J1", "layout": { "at": [340, 220] } }
],
"wires": [
  { "id": "w_3f9a1c", "ends": ["QF1.t2", "QS1.t1"] },
  { "id": "w_77b0e2", "ends": ["B1", "QF1.t1"] },
  { "id": "w_19cd04", "ends": ["J1", "L1.t_top"], "path": [[340,220],[340,260]], "label": "L1" }
]
```

- A **wire end** is either a device pin (`"QF1.t2"` — contains a dot) or a bare **node id**
  (`"B1"`, `"J1"` — a bus or a junction; buses and junctions share one id namespace).
- `path` is an optional manual route; absent means automatic orthogonal routing.
- `label` is decoration at the wire's midpoint (phase designations, wire numbers).
- Wire ids are deterministic content hashes of the two ends (`wireIdFromEnds`), so importing the
  same connection twice never creates a duplicate.
- **Connectivity**: the compiler merges every wire's two ends with union-find. Each resulting
  set of terminals/buses/junctions is a `ConnectivityNode`. Wires are binary, but a bus or a
  junction joins any number of them.
- A bus without `layout` and a junction without `layout` are placed by auto-layout.

## 4. Placement

```jsonc
"layout": {
  "QF1": { "at": [300, 200], "rot": 90, "mirror": true, "scale": 1.5 }
}
```

| Field | Meaning |
|---|---|
| `at` | Hotspot position (world units; snap grid = 10). |
| `rot` | `0 \| 90 \| 180 \| 270`, default 0. |
| `mirror` | Horizontal mirror, default false. |
| `scale` | Symbol size factor, clamped to 0.25–4, default 1. Terminals move with it; line weight and label size do not. |

Elements missing from `layout` are placed by auto-layout (bus-first, tiered by topology). Moving
one by hand writes its entry.

## 5. Annotations

Discriminated on `type`; a missing `type` means `text`. Every variant anchors at `at`.

| `type` | Fields |
|---|---|
| `text` (or absent) | `text`, `fontSize?`, `color?` |
| `rect` | `size: [w,h]`, `stroke?` (`solid\|dashed\|dotted`, default dashed), `strokeWidth?` (1–3), `fill?` (`none\|tint`), `color?`, `label?` |
| `ellipse` | as `rect` (bounding box), default stroke `solid` |
| `line` | `points` (≥2, relative to `at`), `stroke?`, `strokeWidth?`, `color?`, `arrow?` (`none\|end\|both`) |
| `table` | `colWidths`, `rowHeights`, `cells[row][col]`, `fontSize?`, `color?` |

## 6. Sheets

```jsonc
"sheets": [
  { "id": "s1", "paper": "A3", "orientation": "landscape", "at": [0, 0], "scale": 1,
    "title": "Main SLD", "number": "E-001", "date": "2026-11-10" }
],
"meta": { "titleBlock": { "project": "Khewra GSS", "client": "…", "designer": "…", "checker": "…" } }
```

Sheets are presentation only (the compiler ignores them). `at` is the top-left of the paper in
world units, `scale` the drawing scale. Per-sheet title-block fields live on the sheet; shared
ones (`project`, `client`, `designer`, `checker`) on `meta.titleBlock`.

## 7. Document settings (`meta`)

| Field | Meaning |
|---|---|
| `title`, `description`, `author`, `createdAt`, `updatedAt` | Descriptive. |
| `labelMode` | `off \| id \| all` — what element labels show. |
| `labelFontSize` | Label type size (5–32, default 7). |
| `symbolStandard` | `iec \| ansi` — how symbols are drawn. Never moves terminals or wiring. |
| `diagramType` | `sld \| circuit` — single-line diagram (default) or IEC circuit diagram. |
| `healthDismissed` | Ids of health issues marked intentional. |
| `titleBlock` | Shared title-block fields. |
| `gridplan` | Host block (Gridwright, `docs/sld-document.md` §3): `format`, `format_version`, `feeder_code`, `revision`, `source`, `underlay`. Opaque to the editor. |

An **underlay** (`Underlay`: `{ kind?: 'image', href, width, height, at?: [x, y], scale?, opacity?, ref? }`)
is an image drawn below the diagram in world coordinates: `at` is its top-left corner, `scale` world
units per pixel (default 1), `opacity` default 0.35. The editor and the viewer draw it when passed
through their `underlay` input (the document does not draw it by itself).

## 8. Runtime binding (`tags`, `bindings`)

```ts
interface Tag { path: string; type: 'bool'|'int'|'float'|'string'|'enum'; unit?: string; enum?: string[]; description?: string }
interface Binding { target: ElementId; prop: 'visible'|'label.text'|'alarm'|'value'|'badge'|`state.${string}`; tag: string; mapping?: Mapping }
type Mapping = { type: 'pass' } | { type: 'discrete'; cases: { when: string|number|boolean|null; out: unknown }[]; default?: unknown }
interface TagValue { v: unknown; q?: 'good'|'bad'|'stale'; t?: number }
```

- `tags` is only an index (dropdowns, units). A binding may name an undeclared tag.
- One binding per `target + prop` (`upsertBinding` replaces).
- `discrete` matches `when` with strict equality, else `default`, else the property is not set.
- `q: 'bad'` samples are not applied (symbol greyed + `?`); `stale` ones are applied and greyed.
- The editor keeps bindings verbatim and deletes only those whose target is deleted.

## 9. Symbol library entries (`LibraryEntry`)

Built-ins live in `core/element-library/<id>.json`; documents can embed their own in
`customKinds` (ids `custom:…`, SVG sanitized by `sanitizeSymbolSvg`).

| Field | Meaning |
|---|---|
| `id`, `name`, `category`, `keywords` | Identity and palette search. |
| `viewBox`, `width`, `height`, `svg` | The drawing (strokes in `black`; the editor recolours to the theme ink). |
| `terminalLabelsSvg` | Pin-number glyphs, shown while wiring. |
| `terminals[]` | `{ id, x, y, orientation: n\|s\|e\|w, label? }` — the legal pins. |
| `stretchable` | `{ axis, minLength, naturalSpan }` for busbar-like symbols. |
| `state[]`, `params[]` | Declared state fields and parameters (`type`, `default`, `unit`, `showOnCanvas`). |
| `label` | Anchor of the label block. |
| `variants.ansi` | Alternative drawing for the ANSI standard (same terminals, by construction). |
| `diagramTypes` | Which drawing types offer the symbol. |

## 10. Compile diagnostics

`compile(diagram)` returns an `InternalModel` (resolved elements, buses, junctions, terminal
geometry, connectivity nodes, wire routes) plus `diagnostics`:

| Code | Meaning |
|---|---|
| `E001` | Duplicate id. |
| `E002` | A wire references an element that does not exist. |
| `E003` | Unknown `kind` (rendered as a red `?` placeholder). |
| `E004` | A `layout` key references an element that does not exist. |
| `W001` | Element with no connections. |

The health check (`checkHealth`) goes further: unwired devices, dangling wires, ends that only
*look* joined, unsupplied equipment, voltage mixes, transformer ratio mismatches, overloads,
label/parameter mismatches, and circuit-diagram coil/contact tag checks.

## 11. Example

```json
{
  "version": "1",
  "meta": { "title": "10 kV single bus" },
  "elements": [
    { "id": "L_in", "kind": "grid-source", "name": "Incomer" },
    { "id": "QS_in", "kind": "disconnector", "name": "01" },
    { "id": "QF1", "kind": "breaker", "name": "101" },
    { "id": "L1", "kind": "load", "name": "Feeder 1" }
  ],
  "buses": [{ "id": "B1", "name": "10kV-I", "params": { "Un": 10 } }],
  "wires": [
    { "id": "w1", "ends": ["L_in.t_bottom", "QS_in.t1"] },
    { "id": "w2", "ends": ["QS_in.t2", "B1"] },
    { "id": "w3", "ends": ["B1", "QF1.t1"] },
    { "id": "w4", "ends": ["QF1.t2", "L1.t_top"] }
  ]
}
```

No `layout`: the editor places everything automatically on load.
