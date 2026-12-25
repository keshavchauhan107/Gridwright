# Gridwright Vision service (standalone `gridwright-vision/`)

> Part of the [flow docs](README.md). Last verified against the code: 2026-11-12.

## 1. What it does

`gridwright-vision/` is a separate Python project, outside the backend. It converts a hand-drawn, photographed or scanned
single-line diagram into a FeederNetwork JSON that validates against
[`network.schema.json`](../nahb-schema/network.schema.json). It is built for maximum accuracy, not for the in-app
review flow ([21](21-sld-sketch-import.md)):

- **Set-of-Mark recognition:** boxes come from the ink, and the vision model only classifies the numbered marks.
- **Ensemble vote:** several readings across several models.
- **Deterministic wire tracing.**
- **Wiring cross-check:** the models' view of the wiring repairs open ends only.
- **Render-and-critique pass:** a fix needs the agreement of several critics.
- **Local reader (no language model):** a YOLO detector or shape rules, plus OCR, answers the same mark
  requests. It runs alone (`--provider local`) or inside the ensemble (`local::reader`). This follows
  `gridwright-vision/research.md`.
- **Rule checks and generic exports:** label/class and rating checks for the reviewer, and CSV, CIM RDF/XML and
  pandapower exports.
- **SLD over the drawing:** besides the network, each drawing gets `<name>.sld.json`, the platform's SLD document
  2.0 — the SLD editor's `DiagramFile` ([`docs/sld-document.md`](../sld-document.md),
  [`sld.schema.json`](../nahb-schema/sld.schema.json), [24](24-sld-diagram.md)) — laid over the prepared image
  (`<name>.underlay.jpg`, `meta.gridplan.underlay`): catalogue symbols placed so their pins land on the drawn
  terminals, wires along the traced ink, `ref`s into `<name>.network.json`, and drawing-only symbols (CT, PT,
  arrester, earth, meter, relay) that the network has no device for. It opens unchanged in the app's editor.
  `gridwright-vision view` shows every drawing with its SLD on top; `gridwright-vision check` validates a folder.

It shares no code with `gridwright`. Its contract with the platform is the schemas and the symbol catalogue
(`sld-symbols.json`), vendored and checked by drift tests.

## 2. Entry points

| Trigger | Where | Calls |
|---|---|---|
| `gridwright-vision convert FILES/FOLDERS` | [cli.py](../../gridwright-vision/src/gridwright_vision/cli.py) `cmd_convert` | `pipeline.convert` per drawing |
| `POST /convert` (multipart) | [api.py](../../gridwright-vision/src/gridwright_vision/api.py) `post_convert` | `pipeline.convert` in a thread |
| Python | `from gridwright_vision.pipeline import convert` | — |
| `gridwright-vision view FOLDER [-o page.html]` | `cmd_view` | `view.build_view`: one self-contained HTML page, each drawing with its SLD over it |
| `gridwright-vision marks` | `cmd_marks` | `image.prepare` → `ink.analyse` (no model) |
| `gridwright-vision synth` / `eval` | `cmd_synth`, `cmd_eval` | `synth.make_sld`, `evaluate.compare` |
| `gridwright-vision export` / `convert --export` | `cmd_export` | `export.write` (csv, cim, pandapower) |
| `gridwright-vision dataset` | `cmd_dataset` | `dataset.write_yolo` → `dataset.make_sheet` + `glyphs` drawers |
| `gridwright-vision train` | `cmd_train` | Ultralytics `YOLO.train` (the `detect` extra) |

## 3. Flow at a glance

```mermaid
sequenceDiagram
    participant C as CLI / API
    participant P as pipeline.convert
    participant I as image + ink
    participant R as recognise (VLM ensemble and/or local reader)
    participant T as topology (+ wires.trace)
    participant V as verify (critics)
    participant B as build + validate
    C->>P: bytes, settings, feeder_code
    P->>I: load → prepare → analyse
    I-->>P: Prepared, InkLayers (marks, text boxes)
    P->>R: read_marks (whole sheet + tiles) × votes × models
    R-->>P: Reading (per-mark class, text, confidence; wiring votes)
    P->>T: assemble
    T->>T: split multi-symbol marks, trace wires, terminals, cross-check
    T-->>P: Diagram
    loop verify_rounds
        P->>V: critique(original+marks, reconstruction)
        V-->>P: patches agreed by critic_votes critics
        P->>T: assemble again
    end
    P->>P: checks.check (rule checks → issues)
    P->>B: build_network(points) → validate
    P->>B: sld.build_sld(network, diagram, points, underlay) → validate_sld
    B-->>C: network.json + sld.json + underlay.jpg + report.json (+ PNGs, + csv / cim / pandapower exports)
```

The local reader sits behind the same request interface:

```mermaid
flowchart LR
    Q[classify request<br/>marks, clean image,<br/>ink, stroke, text boxes] --> D{detector<br/>weights?}
    D -- yes --> Y[YOLO detections<br/>matched to marks]
    D -- no --> S[shape rules per mark<br/>split into ink groups]
    S --> L[OCR: letter inside<br/>an outline]
    Q --> O[OCR every text box<br/>upscale small text]
    O --> A[nearest-symbol<br/>association]
    Y --> F[vote: shape + keyword<br/>+ letter → class, confidence]
    L --> F
    A --> F
    F --> R[same reply as a<br/>vision model; no wiring]
```

## 4. Step-by-step walkthrough

1. **`image.load` / `image.prepare`**: bytes are read into BGR. Transparent PNGs are put on white, PDFs are
   rasterised with pypdfium2, and EXIF orientation is applied. The image is resized to between 1400 and 3200 px.
   Then come paper perspective (a quadrilateral covering 35–97 % of the image), lighting flattening, binarising
   (Otsu AND adaptive), deskew (Hough, 0.3–15°), stroke width and speck removal.
2. **`ink.analyse`**: horizontal and vertical openings longer than `line_len` (the largest of 9 strokes, 3 % of
   the sheet and 25 px) give the wire layer, plus long slanted Hough lines. Two kinds of shape are handed back to
   the symbols:
   - straight strokes whose two ends touch nothing (capacitor plates, earth bars), in `_free_ends_dropped`;
   - small closed shapes of the wire layer whose sides stop at the corners (big breaker squares, fuse
     rectangles, double-line busbars), in `_boxed_symbols`.

   The residual ink is split into symbol candidates (blobs touching a wire, clustered within 3 strokes) and text
   groups (small free blobs, joined along a line). Long lines (≥ 18 % of the sheet) become `B#` marks.
3. **`recognise.read_marks`**: `plan_jobs` makes one job for the whole sheet and, for sheets larger than
   `tile_px` × 1.3 or with more than 60 marks, overlapping full-resolution tiles. Each job is repeated `votes`
   times, round-robin over `models`. Each request sends the marked image and the clean image with
   `CLASSIFY_SCHEMA`. The votes are weighted (a tile counts 1.0, the whole sheet 0.6 when tiled). Per mark, the
   majority kind and class sequence win, and their share is the confidence. Wiring pairs are voted the same way.
   **Local reader** (`local/reader.py`, when the job's model is `local::...`): the job also carries the
   prepared ink, the stroke width and the text boxes (`_local_meta`), and repeats of a local model are not
   planned, because it is deterministic. Its steps:
   - YOLO detections whose centre falls inside a mark become its symbols.
   - Without a detection, `local/detector.classify_shape` reads the mark's ink: outline holes (nested letter holes
     ignored), parallel plates, shrinking bars, a slanted blade on the skeleton, a filled triangle.
   - A mark with several ink groups (1.5-stroke gap) is classified per group. Groups that the OCR reads as words
     become writing.
   - `local/ocr` recognises each text box. Crops under ~40 px high are upscaled and sharpened, and tall crops are
     tried at both 90° turns.
   - Each text goes to the nearest symbol part within 4 text heights, and bus labels go to the nearest `B#`
     line.
   - The class is voted from the shape (its own confidence), the designation keyword (`labels.keyword_class`,
     0.9 in a look-alike family, else 0.7) and a letter inside the outline. The share of the winner is the
     mark's `confidence`, which `read_marks` multiplies into the agreement.
   - A line is a busbar when it is labelled BUS or is at least 1.8 strokes thick. `connections` stay empty.
4. **`topology.assemble`**: `components_from_reading` splits a mark that the vote says holds N symbols at its
   thinnest necks (`ink.split_box`), parses ratings (`ratings.parse`) and erases writing.

   `wires.trace` erases symbols and text, skeletonises the rest and builds a junction graph (each net also keeps
   its traced pieces as `TracedNet.paths`, sampled every ~2 strokes, which become `Diagram.wires`):
   - thinning artefacts (short edges between junctions) are merged;
   - a 4-way junction with no dot is split into straight-through pairs;
   - wire ends within the padding of a symbol attach to it;
   - small facing gaps are bridged.

   Terminals: two-terminal symbols split their wires along the axis of greatest spread (`_two_sides`), one-terminal
   symbols join theirs, and busbars and pass-through symbols (CT) join both sides. Where the wires reach each
   terminal is kept as `Component.terminal_points`, and a busbar net keeps its drawn box as `Net.extent` (a net not marked as a busbar gets one too when its traced ink is one dominant run of collinear straight pieces, `topology._bar_extent`: a busbar drawn as a plain line). Model wiring pairs with ≥ 50 %
   of the votes that the traced wires do not join are then used: open end to open end first, otherwise an open
   end takes the other mark's nearest net. A stub that reaches only one symbol counts as an open end. Each repair
   is a `proposed_connection` issue, and its confidence is multiplied by 0.8.
5. **`verify.critique`** (if `verify_rounds` > 0): `critic_votes` critics compare the marked original with
   `render.render_diagram`. Patches (`set_class`, `set_open`, `connect`) are applied only if every critic proposes
   them. `disconnect` never cuts a traced wire; it becomes an issue. After a patch the diagram is assembled again.
6. **`build.build_network`**: nets become nodes, an open end gets its own node. The head is the source, otherwise
   the busbar with the highest kV, otherwise the topmost node. Sections are oriented breadth first:
   - switching devices `from`, transformers `to`, conductors `body`;
   - normally-open devices are `state: open`, `phase: NONE`;
   - loads, capacitors and generators sit on their own section;
   - an RMU is a bus node with one switch per way.

   Device `attributes` carry the evidence (including `component`, the diagram component id). Islands become an
   issue. Nodes carry no positions (schema 1.1); the drawn node positions are returned in `points`.
6a. **`sld.build_sld`**: the SLD document in the prepared image's frame × `SCALE` = 0.5. A busbar net becomes a
   busbar of its drawn extent, other nodes junctions at their drawn points; each non-conductor device is a symbol
   (kind from the device type and `cim_type`) at the midpoint of its two drawn terminal points (else its mark
   centre), turned to the rotation whose terminals meet those points and scaled to their distance (0.4–4). Wires
   follow each section (anchor → device terminals → anchor; a load's own node sits on its terminal) and take their
   bends from the traced path that passes within 14 units of both ends, else one orthogonal bend. RMU ways and
   items without a position are placed next to what they are wired to. `validate_sld` checks the vendored
   `sld.schema.json` and the references; errors go to `report.sld_errors`. The underlay is the prepared colour image
   (`images["underlay"]`) at scale 0.5, written by the CLI as `<name>.underlay.jpg`.
   **Since 2026-11-12** the document is the editor's `DiagramFile`: placements are symbol hotspots solved so the
   catalogue pins (`schema/sld-symbols.json`) land on the drawn terminal points (`rot`/`mirror`/`scale` 0.25–4),
   wires are `{ends: ["<el>.<pin>" | node item], ref: "section:<id>", path}` with editor wire ids, and the
   drawing-only symbols kept by `topology.py` (`Diagram.extras`) are elements without `ref`. `validate_sld` checks
   structure, pins, refs and that every network symbol device and node is drawn; `report.sld_overlay` gives the
   pin-to-ink distance.
7. **`checks.check`** (before the build): `label_mismatch` (the designation names another family),
   `rating_mismatch` (kVAr off a capacitor, a kV ratio on a switch), `missing_rating`, `duplicate_name` and
   `no_source`. They are only issues; nothing is changed.
8. **`export`** (optional, from the validated network JSON): `bus_voltages` treats everything joined without a
   transformer as one zone. A zone takes the kV of its bus labels, otherwise the kV carried through the
   transformer ratios, with 11/0.433 kV assumed where none is written. `to_csv` writes buses, branches and loads.
   `to_cim` writes CIM16 RDF/XML. `to_pandapower` builds buses, ext_grid, bus-bus switches, transformers, lines,
   loads, shunts and sgens. Placeholders (line impedance, transformer vk/vkr, a missing kVA) are listed as
   assumptions. Bus x/y in the CSV and pandapower geodata come from the SLD's node positions
   (`sld.node_positions`); `gridwright-vision export` reads a sibling `<name>.sld.json` when present.
9. **`validate.validate`**: JSON Schema (Draft 2020-12) plus the references the schema cannot express (node, section,
   device and load ids, head and source nodes).

### 4.9 Exact readers (2026-11-14): vector drawings and clean renders

Drawings made by the platform are not sketches: every symbol is the catalogue's own picture. They are read by
geometry, with no language model.

1. **Choice** (`cli.cmd_convert`, `api.post_convert`): a PNG exported by the SLD editor carries its document
   (`iTXt` chunk `gridplan.sld`, zlib; `exact.embedded_diagram`): `exact.read_embedded` takes it as drawn (minus the
   platform's equipment choices) and derives the network with `scene.network_of`. An `.svg` goes to
   `exact.read_vector`; any other image is
   first offered to `exact.read_render` (`--reader auto`), which declines photos and pencil sketches
   (`cad.looks_rendered`: flat paper, no mid tones) and images in which no catalogue symbol is found; those go on to
   the sketch pipeline of 4.1-4.8.
2. **Vector** (`vector.py`): `read_groups` flattens the SVG (nested groups, transforms, inherited styles) into
   primitives in drawing coordinates. `match_symbols` compares each group with every catalogue symbol in the 8
   turns/mirrors at any scale (a normal form: box at the origin, larger side 1, tolerance 2 %; where a letter is
   written counts, so a turned ammeter is told from an upright one) and returns every placement that fits, closest
   first. `read_scene` takes, among equivalent placements, the one whose pins the wires reach. Thick straight
   strokes are busbars, the others wires, filled circles junction dots; consecutive text lines one line height
   apart are a label block. Ids in the file decide nothing.
3. **Render** (`cad.py`):
   - *scale* (`find_scale`): the thin stroke width caps the range; `grid_candidates` measures the period of the
     straight runs (everything is drawn on a 10-unit grid) by a Fourier sum over their positions, exact to a
     fraction of a percent; among the candidates (a half and a double also fit a grid) the largest one at which
     whole catalogue symbols sit exactly on the ink is the scale;
   - *symbols* (`find_symbols`): one template per kind and per distinct turn (`template`: strokes, a band beside
     them that must be empty, an erase mask). Score = strokes covered by ink minus ink in the band, by
     `cv2.matchTemplate` over tiles. Upright templates first; then symbols partly hidden by a label's white halo
     (most strokes on ink, the rest under writing); turned and mirrored templates only in windows around wire ends
     that reach nothing (`_loose_ends`). Where candidates overlap the better fit wins, then the one explaining
     more ink;
   - *the rest*: symbols are erased; long straight runs are busbars (thick) or wires (thin), runs cut by a label
     are joined again; discs wider than a busbar are junction dots; the remaining ink is writing, grouped into
     lines, read by OCR with everything but the writing whited out, and grouped into label blocks. Positions are
     rounded to the whole unit they were drawn on.
4. **Scene to outputs** (`scene.py`, `exact.finish`): `to_document` builds the SLD document 2.0 by coincidence of
   points (pins, busbars, junctions; wire paths end exactly on what they join; a pin-to-pin wire gets a junction in
   its middle; T joints only at dots). `network_of` derives the `Diagram` from the document (union-find over wire
   ends, drawing-only symbols pass through), runs the same `build_network` as every reader and writes every `ref`.
5. **Comparison** (`drawn.py`, `gridwright-vision eval`): with `<name>.gold.sld.json` beside the gold network, the read
   document is compared with the drawn one: kinds, (kind, name), written parameters, states, (kind, pin) wiring
   pairs, and a Weisfeiler-Lehman hash of the symbol/wire graph with pins (`topology_exact`), with names
   (`exact`) and with states (`exact_with_state`). The network comparison (`evaluate.compare`) now expands a
   section carrying several devices into a chain and counts cables and lines as wire when the read network has
   none.
6. **Test set** (`tools/export_platform_slds.py`): for every feeder of a running platform, the editor's own
   export (SVG, and PNG at scale 2 or the largest that fits a 16,000-pixel canvas) with the feeder's network and
   SLD document as expected output. Results: `gridwright-vision/ACCURACY.md`.

## 5. Data contracts

- **Output:** `<name>.network.json` is exactly `network.schema.json` (1.1: no positions on nodes);
  `<name>.sld.json` is an SLD document 2.0 / `sld.schema.json` (`meta.gridplan.source` `vision`, underlay `href` =
  `<name>.underlay.jpg`, relative; details and deviations in `docs/sld-document.md` §9–10);
  `<name>.underlay.jpg` is the prepared image the diagram coordinates refer to. Both schemas are vendored in
  `src/gridwright_vision/schema/` and drift-tested against `docs/nahb-schema/`.
- **Device evidence** in `attributes`: `sld_class`, `cim_type` (when the CIM class differs from the platform
  type), `confidence`, `marks`, `evidence` (`cv+vlm`, `vlm` or `critic`), `text`, and the parsed ratings (`kva`,
  `kv`, `kv_ratio`, `kvar`, `kw`, `current_a`, `length_m`, `cross_section_mm2`, `phases`), plus `rmu_way` and
  `der` where they apply.
- **`<name>.report.json`:** version, prompt version, input SHA-256, mode, models, votes, preprocess steps, image
  size, marks, title, voltages, summary (counts, mean confidence, low-confidence ids, error and warning counts),
  `issues[]` (kind, message, refs, severity), assumptions, critic patches, schema errors, vision calls and
  failures, usage (tokens, cost, cache hits), timings, `sld_errors`, and the full `diagram`.
- **Report, local reader:** `local_reader` is `{ocr, detector}` (or null when no local model is used).
- **Exports:** `<name>.buses.csv`, `.branches.csv`, `.loads.csv` (+ `.assumptions.txt`), `<name>.cim.xml`, and
  `<name>.pandapower.json` (+ `.pandapower.assumptions.json`).
- **Dataset:** `data.yaml` (`names` = `glyphs.DETECT_CLASSES`, catalogue class names), `images/{train,val}/*.jpg`,
  `labels/{train,val}/*.txt` (YOLO `class cx cy w h`, normalised). A detector trained elsewhere works if its class
  names are catalogue names.
- **API:** `POST /convert` takes the form fields `file`, `feeder_code`, `mode`, `votes`, `verify_rounds`,
  `models`, `provider` and `default_kv`, and returns `{network, sld, report}` (the report without `diagram`; the
  SLD has no underlay because the API keeps no files).

## 6. State, persistence and side effects

The service has no database. Vision responses are cached in `gridwright-vision/.cache/<call>-<hash>.json`, keyed by
model, prompt, schema, temperature, vote tag and image bytes. The CLI writes only to `--out`.

## 7. Errors, edge cases and fallbacks

| Situation | What happens |
|---|---|
| A key returns 401/402/403/429 | The key cools down (402: 1 h) and the next key is used |
| Every key is out of credit | `VisionError`; the CLI reports FAIL for that drawing and goes on |
| The provider rejects `response_format` json_schema | Retries with json_object, then with the schema in the prompt |
| Some vision calls fail | The vote uses the rest, and `vision_failures` lists the failures |
| All vision calls fail | `VisionError`; the API returns 502 |
| No symbol marks | Falls back to `direct` mode (netlist from the model; every element `evidence = vlm`, plus a `vision_only` warning) |
| Unknown symbol | Its wires are joined so connectivity survives, and an `unknown_symbol` error is raised |
| Crossing that is neither straight-through nor dotted | Joined, with an `ambiguous_crossing` warning |
| Local reader, no OCR backend installed | `auto` falls back to `none` with a warning: symbols are read, names and ratings are not |
| Local reader asked for `direct` mode (no marks) | `VisionError`: a drawing without usable ink needs a vision model |
| Local reader, symbol touching its own writing | One blob; the main shape wins and the neighbour may be lost (a detector fixes this) |
| `--provider local` while `.env` sets `SLDV_MODELS` | The explicit provider wins: `local::reader` only |
| OCR crop of 256 px or more | Fixed 2026-10-28: the OCR cache key used `bytes(crop.shape)`, which failed ("bytes must be in range(0, 256)"); it now uses `repr(shape)` |
| A mark box outside the image | Fixed 2026-10-28: `ink._components` returns nothing for an empty slice (OpenCV raised "Unknown C++ exception") |

## 8. Configuration

`SLDV_PROVIDER`, `SLDV_API_KEYS` / `SLDV_API_KEYS_FILE`, `SLDV_<PROVIDER>_API_KEYS` / `_BASE_URL`, `SLDV_MODELS`
(`provider::model` mixes providers), `SLDV_VOTES` (3), `SLDV_VERIFY_ROUNDS` (1), `SLDV_CRITIC_VOTES` (2),
`SLDV_TILE_PX` (1400), `SLDV_MAX_TOKENS` (8000), `SLDV_TEMPERATURE` (0), `SLDV_TIMEOUT_S` (180),
`SLDV_CACHE_DIR` (`off` disables), `SLDV_OCR` (`auto`), `SLDV_DETECTOR` (YOLO weights; unset = shape rules),
`SLDV_DETECTOR_CONF` (0.25). The values are read from the environment and `gridwright-vision/.env`
(`.env.example`).

## 9. Tests

```bash
cd gridwright-vision && C:/Users/<you>/.venvs/gridwright-vision/Scripts/python.exe -m pytest -q   # 80 tests, ~1.5 min
```

`tests/test_pipeline.py` runs end to end on synthetic drawings, with `synth.oracle` standing in for a perfect
model. It covers exact reconstruction (clean and hand-style), output conventions, a crossing without a dot, a
perspective photo, broken wires, the ensemble outvoting a wrong model, critic agreement both ways, direct mode and
validation. `tests/test_units.py` covers ratings, JSON extraction, the HTTP client (key rotation, format fallback,
cache, Anthropic tool call, out of credit), boxed symbols and transparent PNGs. `tests/test_api.py` covers the
endpoints. `tests/test_local.py` covers the shape rules per glyph (clean and hand), label parsing, the local
reader end to end with RapidOCR (skipped if not installed) and without OCR, ensemble routing, the provider
override, rule checks, CSV/CIM exports, a pandapower load flow (skipped without pandapower), the YOLO dataset and
class balance. `tests/test_sld.py` covers the SLD: vendored `sld.schema.json` matches the platform; on synthetic
drawings (oracle) the SLD validates, every symbol is drawn where it was drawn, ≥ 90 % of two-terminal symbols meet
their drawn wire ends, wires have bends from the ink; exports take bus positions from the SLD; the two batch fixes;
the `view` page.

## 10. How to extend or change this flow

- **New symbol:** add it to `catalogue.SYMBOLS` (keep it in step with `backend/.../sketch/symbols.yaml`). Add
  build handling only if the model is new.
- **Prompt change:** edit `vlm/prompts.py` and bump `PROMPT_VERSION`; the cache key changes with the prompt.
- **New provider:** add `BASE_URLS` and `_KEY_VARS` in `vlm/client.py`. Anything OpenAI-compatible works with
  `SLDV_<NAME>_BASE_URL` alone.
- **Schema change in the platform:** copy `docs/nahb-schema/network.schema.json` into
  `gridwright-vision/src/gridwright_vision/schema/` (`test_vendored_schema_matches_platform` fails until you do), then update
  `build.py`.
- **New detector class:** add a drawer to `glyphs.SERIES` or `glyphs.ENDS` (the name must be a catalogue class).
  Then regenerate the dataset and retrain. The class ids follow `DETECT_CLASSES`, so old weights must be
  retrained.
- **New shape rule:** extend `local/detector.classify_shape`, and add the class to `SHAPE_CLASSES` in
  `tests/test_local.py`.
- **New export:** add a `to_<fmt>` in `export.py`, register it in `FORMATS` and `write`.
- **Accuracy work:** add real drawings with `<name>.gold.network.json`, run `gridwright-vision convert` then
  `gridwright-vision eval`, and compare F1 before and after.

## 11. Change history

| Date | Change | Files |
|---|---|---|
| 2026-10-24 | Standalone project created: Set-of-Mark ensemble, wire tracing, model cross-check, critic loop, schema output, CLI/API, synthetic eval | `gridwright-vision/` |
| 2026-10-27 | From `research.md`: local reader without a language model (YOLO detector or shape rules + OCR backends, geometric text association, keyword/letter vote), routing in mixed ensembles, synthetic YOLO dataset + `train`, rule checks, CSV/CIM/pandapower exports | `local/`, `glyphs.py`, `dataset.py`, `labels.py`, `checks.py`, `export.py`, `recognise.py`, `config.py`, `vlm/client.py`, `cli.py`, `api.py`, `tests/test_local.py` |
| 2026-10-28 | SLD document over the drawing (`sld.py`, `<name>.sld.json` + `.underlay.jpg`, `report.sld_errors`), `gridwright-vision view` (`view.py`), traced paths / terminal points / busbar extents kept for it (also for busbars drawn as plain lines), positions removed from network nodes (schema 1.1; exports read the SLD), vendored `sld.schema.json`; batch fixes (OCR cache key, empty mask) | `sld.py`, `view.py`, `wires.py`, `topology.py`, `diagram.py`, `build.py`, `pipeline.py`, `export.py`, `render.py`, `cli.py`, `api.py`, `local/reader.py`, `ink.py`, `schema/`, `tests/test_sld.py` |
| 2026-11-12 | SLD output = SLD document 2.0 (the editor's `DiagramFile`, shared symbol catalogue, hotspot placement on drawn pins, drawing-only symbols, editor wire ids); `eval` also checks SLD validity, consistency with the network and overlay error; `check` command; `synth --extras`; local reader: writing goes to the symbol it names, pen-thick blades recognised (40 mixed: 28→32/40 exact; 20 hand: 11→16/20; see `gridwright-vision/ACCURACY.md`) | `sld.py`, `evaluate.py`, `topology.py`, `diagram.py`, `pipeline.py`, `view.py`, `render.py`, `export.py`, `cli.py`, `synth.py`, `local/detector.py`, `local/reader.py`, `schema/`, `tests/test_sld.py`, `ACCURACY.md` |
| 2026-11-14 | Exact readers for platform drawings: `vector.py` (SVG read stroke by stroke against the catalogue), `cad.py` (clean raster renders: grid scale, template matching, runs, OCR), `scene.py` (scene -> document -> network), `exact.py`, `drawn.py` (document-level comparison), `tools/export_platform_slds.py` (63-feeder test set); `convert --reader/--kinds`, API `reader`; network comparison expands multi-device sections and treats conductors as wire | `gridwright-vision/src/gridwright_vision/{vector,cad,scene,exact,drawn,evaluate,cli,api}.py`, `gridwright-vision/tools/`, `gridwright-vision/tests/test_exact.py` |
| 2026-11-14 | PNG exports of the SLD editor carry their `DiagramFile` (`iTXt` `gridplan.sld`); `exact.read_embedded` reads it back (63/63 exact); `drawn.compare_documents` reads both sides as drawn (an unnamed symbol shows its id, hidden parameters are not on the drawing); test set also saves `<code>.export.png` | `gridwright-vision/src/gridwright_vision/{exact,cli,api,drawn}.py`, `gridwright-vision/tools/export_platform_slds.py` |
| 2026-11-15 | Runs as a service for the platform: `POST /convert` `reader=exact` answers only with exact readings (embedded PNG, SVG, clean render) and 422 `{code: not_exact}` otherwise; the backend calls it for every SLD upload (flow 21 §4.0) | `gridwright-vision/src/gridwright_vision/api.py` |
