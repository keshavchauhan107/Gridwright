# Gridwright Vision (`gridwright-vision/`, package `gridwright_vision`)

> **An optional [Gridwright](../README.md) connector.** Without it, the main app reads every drawing with its AI vision-model pipeline instead. See [docs/connectors.md](../docs/connectors.md)
> for how connectors plug in.

Turns a hand-drawn, photographed or scanned **single-line diagram** into a FeederNetwork JSON that validates
against `network.schema.json` (the `.nahb` network schema of Gridwright). It is a standalone
project: it does not import or call the backend, and its only contract with the platform is the schema (a copy
is in `src/gridwright_vision/schema/`, and a test fails if it drifts from `docs/nahb-schema/network.schema.json`).

Marks can be read by vision models, by a **local reader that needs no language model** (a trained symbol detector
or shape rules, plus OCR; see `research.md`), or by both in one ensemble. The result can also be exported as a CSV
netlist, CIM RDF/XML or a pandapower network.

Beside the network, every drawing gets its **single-line diagram** (`<name>.sld.json`): the platform's SLD document
2.0, which is the SLD editor's `DiagramFile` with the platform's extension fields (contract:
`docs/sld-document.md`). Every symbol, busbar, junction and wire is placed **over the drawing it was read from**. The
prepared image is saved as `<name>.underlay.jpg` and referenced as `meta.gridplan.underlay` (0.5 diagram units per
pixel), so the SLD editor, or `gridwright-vision view`, shows the digital SLD on top of the ink. A wrong reading stands out
where the two disagree, and editing starts from the drawing's own geometry.
- `meta.gridplan`: `format "gridplan.sld"`, `format_version "2.0.0"`, `feeder_code`, `revision 0`,
  `source "vision"`, `underlay`.
- Elements use the platform's symbol catalogue (`src/gridwright_vision/schema/sld-symbols.json`, vendored from
  `docs/nahb-schema/sld-symbols.json` and drift-tested). Each network device has `ref "<type>:<id>"`, `equipment: null`,
  `state.open` (fuse: `state.blown`) and `params` taken from the ratings written on the drawing (transformer `S` in MVA
  and `ratio`, load `P` in MW, capacitor `Q` in Mvar, `In` in A).
- Symbols the network has no device for (CT, PT, surge arrester, earth, meter, relay) are **drawing-only elements**
  (no `ref`), wired where they were drawn. A CT stays in the line; the network is unchanged by them.
- `layout[id].at` is the symbol's **hotspot**. Turn, mirror and scale are chosen so the catalogue pins land on the
  points where the drawn wires reach the symbol (pins are not symmetric about the hotspot).
- Busbars keep their drawn length (`layout.at` is the middle of the bar, `rot 90` a vertical bar). A net drawn as one
  long straight line also becomes a busbar. Other network nodes become junctions where their wires meet in the ink.
- Wires (`ends` = `"<element>.<pin>"` or a bus/junction id, `ref "section:<id>"`, the editor's content-hash id)
  follow the traced ink. Their `path` is orthogonal and starts and ends on the pin or node.
- Nothing is snapped to the 10-unit grid: the overlay on the drawing matters more. Ends of a straight wire that are
  almost in line are lined up (moving a symbol at most 3 units).

## As a service for the Gridwright main app

```bash
gridwright-vision serve --port 8090                       # then in backend/.env: GRIDWRIGHT_VISION_URL=http://127.0.0.1:8090
```

The platform's "Import an SLD" (and the chat's import) posts every drawing to `POST /convert` with
`reader=exact` first: a PNG exported by the SLD editor, an SVG or a screenshot of the editor comes back as the
network and SLD document, exactly, and becomes the feeder at once; anything else is answered 422
`{"code": "not_exact"}` and the platform reads it as a sketch. No model and no API key are needed for this.

## Three readers, chosen by what the drawing is

| The drawing is | Reader | How | Model / OCR |
|---|---|---|---|
| a **PNG exported by the SLD editor** | `exact.read_embedded` | the export carries its `DiagramFile` in an `iTXt` chunk (`gridplan.sld`, zlib), like diagrams.net PNGs: it is read back exactly | none |
| an **SVG** (the SLD editor's export, or any SVG drawn with the platform's symbol catalogue) | `vector.py` | every stroke is read as geometry: each group of strokes is matched to the catalogue in all turns, mirrors and scales; busbars, wires, dots and writing are taken as they are | none |
| a **clean raster render** of the catalogue (the editor's PNG export, a screenshot of it) | `cad.py` | the scale comes from the 10-unit grid the lines are drawn on; symbols are found by matching catalogue templates; busbars, wires and dots by straight runs; writing by OCR | OCR only |
| a **sketch, photo or scan** | the hybrid pipeline below | marks, vision models and/or the local reader, wire tracing | models and/or OCR |

`gridwright-vision convert` picks the reader itself (`--reader auto`; `render` reads the pixels even of an editor PNG, `sketch` forces the sketch pipeline). A copied-and-pasted picture or a screenshot has lost the chunk and is read from its pixels. The first two produce
a `Scene` (symbols at exact catalogue placements, busbars, wires, junction dots, label blocks) that `scene.py` turns
into the SLD document and the network purely by geometry:

- a wire end on a pin is that pin, on a busbar the busbar, anything else a junction where wire ends meet;
- a wire that merely touches another wire joins it **only where a junction dot is drawn** (the editor draws a dot
  wherever three or more wires meet, so a touch or a crossing without one is not a joint);
- a label block belongs to the symbol it is written beside: its first line is the name, the following lines are
  the parameters the catalogue writes on the canvas, in catalogue order (`1250A` is `In`, `25kA` is `Icu`,
  `0.4MVA` is `S`, `11/0.433` is `ratio`), and a line `N/O` (or `BLOWN`) is the state. With OCR, a letter read
  for a digit in a value is corrected (`OkA` is `0kA`);
- a symmetric symbol fits in several turns with different pins: the turn whose pins the wires reach is taken.

**What a drawing can say.** A single-line diagram shows symbols, their names and written ratings, the busbars and
which pin every wire is on. It does not show cable types, lengths or equipment ids (lines are plain wires), so a
network read from a drawing has none: `eval` compares networks with cables and lines as wire, and `drawn.py`
compares the read document with the drawn one (kinds, names, parameters, states, pins, busbars). Since
2026-11-14 the editor writes `N/O` under an open switch and `BLOWN` under a blown fuse, on the canvas and in every
export: before, open and closed looked identical and the state could not be read from any drawing.

**Resolution.** The render reader needs about 1.5 pixels per diagram unit for writing (the label font is 7 units
high) and about 0.5 for symbols and wires. The editor's PNG export at scale 2 is exact; a large feeder squeezed
into one image is not (a 90,000-unit-wide sheet in a 16,000-pixel image is 0.18 pixels per unit: the writing is
gone). Export large feeders as SVG: it is small, exact at any size, and reads in seconds.

```bash
gridwright-vision convert feeder.svg -o out                     # vector: exact, no model, no OCR
gridwright-vision convert feeder.png -o out                     # a clean render is recognised and read by geometry
gridwright-vision convert feeder.png -o out --reader render --kinds all    # look for every catalogue symbol, not only network devices
gridwright-vision eval out gold-folder                          # with <name>.gold.sld.json: the "drawn" comparison too
python tools/export_platform_slds.py --base http://127.0.0.1:8010 -o data/platform   # test set from a running platform
```

## Why it is built this way (accuracy first)

Vision models read symbols and handwriting well. They are poor at exact geometry: boxes land 50–150 px off, and
they confuse wire crossings with junctions. So each job goes to the component that does it reliably:

| Stage | Who | What |
|---|---|---|
| 1. Preprocess | OpenCV | EXIF, transparent PNG onto white, PDF raster, paper perspective, lighting flattening, binarise, deskew |
| 2. Ink marks | OpenCV | long straight strokes = wires; closed boxes and everything else = numbered **marks** (Set-of-Mark), writing grouped separately |
| 3. Read marks | Vision models and/or the local reader | classify every numbered mark (never draw boxes), read its writing; models also say which marks are wired together |
| 4. Vote | code | `votes` readings spread over several models, plus full-resolution tiles on big sheets; weighted majority per mark; agreement = confidence |
| 5. Trace wires | scikit-image + code | skeleton graph: T or dot = joined, a plain 4-way crossing = **not** joined, small pen gaps bridged |
| 6. Fuse | code | terminals from where wires reach each symbol; where tracing left an end open and the models' majority says it is wired, the link is added as a flagged proposal |
| 7. Critic | Vision models | the original and our reconstruction side by side; a fix is applied only when `critic_votes` critics agree |
| 8. Checks | code | rule checks for the reviewer: a label naming other equipment, a rating that does not fit, duplicate names |
| 9. Build + validate | code | deterministic FeederNetwork, CYME conventions, JSON Schema and reference checks |
| 10. Export (optional) | code | CSV netlist, CIM RDF/XML, pandapower JSON |

Every device keeps its evidence in `attributes` (`sld_class`, `cim_type`, `confidence`, `marks`, `text`, parsed
ratings such as `kva`, `kv`, `kvar`, `length_m`). Anything uncertain is listed in the report's `issues`, never
silently guessed.

## Local reader: no language model (from `research.md`)

The literature recognises SLDs with classic image processing, a fine-tuned object detector and OCR, and no LLM.
That is `--provider local` (or the model name `local::reader` inside an ensemble):

1. **Symbols.** A YOLO detector (`--detector best.pt`) trained on synthetic sheets and, best, on corrected real
   drawings. Without weights, shape rules classify each mark's ink: closed outlines, round or square holes, parallel
   plates, shrinking earth bars, slanted blades and filled arrows. A mark holding several things is split into
   tighter ink groups first.
2. **Writing.** Every text line found by the ink stage is recognised by OCR (`--ocr`: RapidOCR by default, or
   EasyOCR, PaddleOCR, Tesseract). Small writing is upscaled first, and vertical writing is tried both ways.
3. **Association.** Each text goes to the nearest symbol (geometric matching); bus labels go to the nearest long
   line.
4. **Fusion.** The shape, the designation keyword (`VCB-3` is a breaker, `PT` a voltage transformer) and a letter
   inside the outline (`G`, `M`, `R`, `kWh`) are voted. Their agreement is the confidence.

Wires are traced from the ink exactly as in the model path, so everything after stage 3 is shared. The local
reader is deterministic, free and offline. It never claims wiring, so cut wires are not repaired.

**Training data.** There is no public SLD dataset, so `gridwright-vision dataset` draws class-balanced synthetic sheets.
It covers 19 symbol classes in clean and hand style, under uneven light, some turned 90 degrees, with written
designations and ratings, plus full feeder drawings. It writes them in YOLO format, and `gridwright-vision train`
fine-tunes YOLO11 or YOLOv8 on them. Add corrected real drawings to the same folders for the real gain.

> **Licensing of training data and the detector.** Only train on drawings you are allowed to use. In particular,
> do **not** train on diagrams exported from Gridwright's SLD editor: its symbols derive from QElectroTech, whose
> license forbids using them as machine-learning training data (see the repository's `NOTICE`). The synthetic
> sheets above draw their own symbols and are fine. The `detect` extra installs Ultralytics YOLO, which is licensed
> under AGPL-3.0 (as is Gridwright).

## Install

```bash
cd gridwright-vision
# optional, if the repository is inside OneDrive or Dropbox: keep the environment outside it
# export UV_PROJECT_ENVIRONMENT=~/.venvs/gridwright-vision UV_LINK_MODE=copy
uv sync --extra dev --extra pdf --extra api
uv sync --extra ocr --extra pandapower           # local reader OCR (RapidOCR) and the pandapower export
uv sync --extra detect                            # YOLO training and detection (pulls torch)
```

Copy `.env.example` to `.env` and set a provider and key(s).

## Use

```bash
# convert one drawing or a whole folder -> out/<name>.network.json, .sld.json, .underlay.jpg, .report.json
# (+ marks / reconstruction / preview PNGs with --images)
gridwright-vision convert "../training data/SLD" -o out --images
gridwright-vision view out                          # out/sld-view.html: every drawing with its SLD laid over it
gridwright-vision convert sketch.jpg --code FDR-12 --models "anthropic::claude-opus-5-5,google/gemini-2.5-pro" --votes 3

gridwright-vision marks drawing.png -o out        # ink analysis only, no model, free: check the numbered marks
gridwright-vision validate out/*.network.json      # schema + reference checks
gridwright-vision synth -o synth -n 20 --mixed     # synthetic drawings + <name>.gold.network.json
gridwright-vision eval out synth                   # element F1, connection F1, whole-network match, SLD check
gridwright-vision check out                        # SLD documents: valid, consistent with their network, overlay error
gridwright-vision serve --port 8090                # POST /convert (multipart file) -> {network, sld, report}
gridwright-vision synth -o synth -n 10 --extras    # also draw a CT and a surge arrester (drawing-only symbols)

# no language model: shape rules (or a trained detector) + OCR
gridwright-vision convert drawing.png --provider local --export csv,cim,pandapower
gridwright-vision convert drawing.png --provider local --detector runs/detect/sld-symbols/weights/best.pt
gridwright-vision convert drawing.png --models "local::reader,anthropic::claude-opus-5-5"   # mixed ensemble
gridwright-vision dataset -o data/symbols -n 600                  # synthetic YOLO dataset (data.yaml, images/, labels/)
gridwright-vision train data/symbols/data.yaml --epochs 80        # -> runs/detect/sld-symbols/weights/best.pt
gridwright-vision export out/x.network.json --to csv,cim,pandapower   # bus x/y from out/x.sld.json when present
```

`--mode direct` asks the model for the whole netlist without wire tracing (fallback for drawings without usable
ink; it is less accurate on connectivity, and hybrid falls back to it automatically when no marks are found).

## Models and cost

* `SLDV_MODELS` is the ensemble. Mixing model families helps most, because they make different mistakes. Use
  `provider::model` to mix providers (`anthropic::…`, `gemini::…`, `ollama::qwen2.5vl:72b` for local open weights).
* Cost per drawing ≈ (1 + tiles) × `votes` reading calls + `verify_rounds` × `critic_votes` critic calls. The
  defaults (3 votes, 1 critic round with 2 critics) are about 5 calls for a normal sheet. For the cheapest run
  use `--votes 1 --verify-rounds 0` (1 call).
* Responses are cached in `.cache/` by request hash, so re-running a drawing costs nothing.

## Accuracy so far

The latest measurement, with commands to reproduce it, is in [`ACCURACY.md`](ACCURACY.md) (2026-11-12: local
reader, 40 mixed + 20 hand-style synthetic drawings, SLD document checks, a subset of the real drawings).

* (2026-10-24) With a perfect reader standing in for the model, the deterministic stages rebuild **16/16 synthetic
  drawings exactly**: clean and hand-style, 3–7 bays, a normally-open tie, a crossing without a dot. They also
  rebuild a perspective phone-photo case and two cut wires that the models' majority repairs (`tests/`).
* (2026-10-27) The **local reader** (shape rules + RapidOCR, no model, no detector) rebuilds **13/16** of the same
  synthetic drawings exactly. The other three have element F1 0.96–0.98: on dense 6–7 bay sheets a label touches
  a transformer, so the capacitor next to it is lost. Without OCR, 0/16 are exact, because the open tie and the
  ratings come only from the writing.
* (2026-10-28) The local reader now converts **all 34** Wikimedia drawings in `../training data/SLD`, each with an
  SLD over its drawing and no SLD schema errors. Before, 20 crashed: the OCR cache key failed for crops of 256 px
  or more, and an empty mark slice crashed OpenCV. A full run takes about 75 min on CPU, mostly OCR on large sheets.
  Reading quality on these real sheets is low without a trained detector (mean confidence 0.23–0.6). The overlay
  shows where.
* Not measured yet: accuracy with real models on real sketches. The configured OpenRouter keys had no credit.
  The next step is to run `convert` on `../training data/SLD` and on the utility's own drawings, correct a set
  into `<name>.gold.network.json`, and track `gridwright-vision eval`.

## Known limits

* A double-line busbar is joined only if the model calls its end ticks (or the shape) a busbar.
* A symbol drawn with no gap to its neighbour shares one mark with it. The model lists both, and the mark is
  split at its thinnest neck; if that fails, only the main symbol is kept and the rest is flagged.
* Wires are traced as drawn, so a wire that only looks connected because a label overlaps it is not joined
  unless the models' majority says so.
* Local reader without detector weights: the shape rules cannot tell look-alikes apart on their own. These are a
  recloser from a breaker, a generator, motor or relay from a source circle, a voltage transformer from a
  transformer, and a sectionaliser from an isolator. The letter inside the outline or the written designation
  decides, so OCR is required. A symbol touching its own writing stays one blob. Real drawings need a trained
  detector.
* Exports: a drawing gives no impedances, so CSV/CIM/pandapower carry typical placeholders (listed as assumptions).
  Bus voltages come from bus labels and transformer ratios, with 11/0.433 kV assumed where none is written.
