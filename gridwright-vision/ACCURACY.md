# Accuracy of gridwright-vision

## The platform's 63 feeders (2026-11-14)

Every feeder in Gridwright was exported exactly as the SLD editor draws it, and read back. The expected
output is the document the drawing was made from and the feeder's network (`tools/export_platform_slds.py`,
test mode, nothing written to any database). 63 feeders, **21,298 symbols** (6,806 loads, 6,794 transformers,
6,555 fuses, 604 load switches, 474 breakers, 64 sources, 1 voltmeter), 98 normally-open devices, 5,988 busbars.
Drawings range from 3 to 1,561 symbols; the largest is 90,000 diagram units wide.

### What is measured (`drawn.py`, `gridwright-vision eval` with `<name>.gold.sld.json`)

Both documents are read as a person sees them: an unnamed symbol shows its id, parameters count only when the
label mode writes them.

| Measure | Meaning |
|---|---|
| kind F1 | symbols by kind |
| name F1 | symbols by (kind, name) |
| param F1 | (kind, name, parameter, value) for every parameter written on the drawing (`1250A`, `0.4MVA`, `11/0.433`) |
| state F1 | (kind, name, open) |
| wiring F1 | (kind, pin) pairs sharing a piece of wire: which pin every wire is on |
| topology exact | the whole symbol / pin / wire / busbar graph is the same (Weisfeiler-Lehman hash) |
| exact | the same graph with every name and every written parameter: the drawing is reproduced |
| exact with state | and every open/closed state |

### Results

| Input | Reader | Feeders | kind | name | param | state | wiring | topology exact | **exact with state** | time |
|---|---|---|---|---|---|---|---|---|---|---|
| raster PNG, old reader (before) | shape rules + OCR | 28 of 34 | 0.358 | 0.009 | 0.003 | 0.009 | 0.029 | 0/28 | **0/28** | about 1 min each (run stopped at 28) |
| **SVG export** | `vector.py` | 63 | 1.0 | 1.0 | 1.0 | 1.0 | 1.0 | 63/63 | **63/63** | 5 min for all 63 |
| **PNG export of the editor** | `exact.read_embedded` | 63 | 1.0 | 1.0 | 1.0 | 1.0 | 1.0 | 63/63 | **63/63** | 31 s for all 63 |
| raster PNG, pixels only (screenshot) | `cad.py` + OCR | 34 that fit at 2 px/unit | 0.997 | 0.958 | 0.954 | 0.958 | 0.987 | 28/34 | **19/34** | 15 min for 34 |

Pixels only, by symbol: 99.7 % of symbols found with the right kind, 98.7 % of wiring pairs right. What keeps
15 of the 34 from being exact is the writing: the label font is 14 pixels high at this scale and RapidOCR misreads
about one line in eight (`BRIJPURI` -> `BRUPURI`, `:PL` -> `:PI`, `IIIF` -> `IIF`, an extra space), and where a
label is written across a transformer's circle a letter can be lost. In 6 feeders a symbol under writing was missed or a
small piece of text taken for a capacitor, which also breaks the wiring around it.

"Before" is the reader as it was this morning on the same PNGs: it could not read platform drawings at all (it
was built for sketches: it found a third of the symbols, almost no names and almost no wiring).

### How each row works

* **SVG** (`vector.py`): each group of strokes is matched to the symbol catalogue in all 8 turns/mirrors at any
  scale, so every symbol is found at its exact place with its exact pins. Busbars, wires, junction dots and text
  are taken as drawn. No model, no OCR.
* **PNG export** (`exact.read_embedded`): the editor's PNG export now carries the document it was drawn from in a
  standard PNG text chunk (`iTXt` `gridplan.sld`, zlib), the way diagrams.net does. Image viewers ignore it; the
  reader takes it back exactly. A picture that was copied to the clipboard or screenshotted has lost the chunk.
* **Pixels only** (`cad.py`, the screenshot case): the scale is measured from the 10-unit grid every line is drawn
  on (a Fourier sum over the positions of the straight runs, exact to 0.1 %), symbols are found by matching the
  catalogue's own strokes (with an empty band around them), turned symbols where a wire ends on nothing, busbars
  and wires by straight runs, junctions by dots, and the writing by OCR (RapidOCR), with letters read for digits
  corrected inside values (`OkA` -> `0kA`).

### What changed to get there

1. **Open and closed looked the same.** The editor drew an open switch exactly like a closed one, so no reader
   could get the 98 normally-open points from any drawing (state F1 was 0.964 at best even with a perfect
   reading). The editor now writes `N/O` under an open switching device and `BLOWN` under a blown fuse, on the
   canvas and in every export; the readers turn the mark back into the state.
2. **A touch is not a joint.** Two feeders have a wire end lying on the middle of another wire without a joint.
   The editor draws a dot wherever three or more wires meet, so the readers join a wire to the middle of another
   only at a drawn dot.
3. **Names, parameters and pins come from the drawing.** A label block belongs to the symbol it is written
   beside; its first line is the name, the following lines are the catalogue's on-canvas parameters in order.
4. **The comparison itself.** The network comparison used to count cables and lines as devices, but a drawing
   shows them as plain wires, and it took only the first device of a section; it now compares like with like. The
   new document comparison checks names, parameters, states and pins, which the old one could not see.

### What a drawing cannot carry

A single-line diagram shows symbols, names, written ratings, busbars and wiring. It does not show cable types,
conductor lengths, phases, coordinates or which library equipment was chosen, so a network read from any drawing
has none of these (the embedded PNG carries the document, which keeps the equipment choice, but the reader drops it
to stay a drawing reader). Two feeders also contain symbols drawn by hand in the editor that are not part of their
network (`QF1`, `L1`, `voltmeter1`); they are read as drawn.

### Size limit of pictures

A canvas is limited to about 16,000 pixels a side. 29 of the 63 feeders do not fit at 2 pixels per diagram unit,
so their picture is smaller (down to 0.18 pixels per unit for the largest): the 7-unit label font is 1-13 pixels high, which no
OCR can read. For those, use the SVG export or the editor's PNG export (which carries the document).

### Commands

```bash
PY=~/.venvs/gridwright/Scripts/python.exe       # has Playwright + Chrome
$PY tools/export_platform_slds.py --base http://127.0.0.1:8010 -o data/platform --scale 2
SV=~/.venvs/gridwright-vision/Scripts/python.exe
$SV -m gridwright_vision.cli convert data/platform-svg    -o out/vec-platform        # SVG
$SV -m gridwright_vision.cli convert data/platform-export -o out/export-platform     # editor PNG exports
$SV -m gridwright_vision.cli convert data/platform-png2   -o out/cad-platform --reader render   # pixels only
$SV -m gridwright_vision.cli eval out/vec-platform data/platform-svg --no-check -o out/vec-platform.eval.json
```

`data/platform-svg` and `data/platform-export` hold all 63 feeders; `data/platform-png2` the 34 that fit a
canvas at scale 2.

### Hand-drawn drawings

Not measured yet: the gold inputs and outputs for hand-drawn SLDs are to be supplied. The sketch pipeline below is
what reads them; its synthetic results are in the next section.

---

# Earlier results: the sketch pipeline on synthetic drawings (2026-11-12)

Date: **2026-11-12**. Reader: `--provider local` (shape rules + RapidOCR, no trained detector, no language model, no
network call). Everything here can be re-run offline with the commands below (venv
`~/.venvs/gridwright-vision`, run from `gridwright-vision/`, `PYTHONIOENCODING=utf-8`).

## What is measured

| Measure | From | Meaning |
|---|---|---|
| element F1 | network JSON vs gold | multiset of device kinds (`breaker`, `switch:open`, `transformer`…) plus the source |
| connection F1 | network JSON vs gold | multiset of kind pairs sharing an electrical node: the wiring |
| exact | network JSON vs gold | the whole element/node graph is isomorphic (Weisfeiler-Lehman hash) |
| SLD valid | `<stem>.sld.json` | structural check of the SLD document 2.0: ids, kinds in the symbol catalogue, wire ends resolve to pins that exist, paths start and end on their pin/node, refs resolve into the network, every symbol device and node drawn |
| SLD consistent | `<stem>.sld.json` vs its own network | connectivity re-derived from the document alone (union-find over wire ends, drawing-only symbols passed through) gives the same device-kind graph as the network |
| overlay error | document vs the drawing | distance between each point where a drawn wire reaches a symbol and that symbol's pin in the document, in prepared-image pixels (mean over all pins; max = worst pin) |

The synthetic generator draws a grid source, an incomer breaker, an 11 kV busbar and 3-7 bays (breaker or isolator,
transformer, load), a normally-open tie switch between the first two bays (junction dots) and a capacitor spur that
crosses a neighbouring bay without a dot. `--hand` wobbles every stroke and uses a script font with uneven light and
noise; `--mixed` alternates clean and hand. `--extras` (new) also draws a CT in the first bay's line and a surge
arrester on a tap of the incomer: symbols the network has no device for.

## Commands

```bash
PY=~/.venvs/gridwright-vision/Scripts/python.exe
$PY -m gridwright_vision.cli synth -o out/synth-mixed -n 40 --mixed --seed 100
$PY -m gridwright_vision.cli synth -o out/synth-hand  -n 20 --hand  --seed 200
$PY -m gridwright_vision.cli synth -o out/synth-extras -n 20 --mixed --extras --seed 300
$PY -m gridwright_vision.cli convert out/synth-mixed -o out/v2-mixed --provider local --no-cache
$PY -m gridwright_vision.cli convert out/synth-hand  -o out/v2-hand  --provider local --no-cache
$PY -m gridwright_vision.cli convert out/synth-extras -o out/v2-extras --provider local --no-cache
$PY -m gridwright_vision.cli eval out/v2-mixed  out/synth-mixed  -o out/v2-mixed.eval.json
$PY -m gridwright_vision.cli eval out/v2-hand   out/synth-hand   -o out/v2-hand.eval.json
$PY -m gridwright_vision.cli eval out/v2-extras out/synth-extras -o out/v2-extras.eval.json
```

The "before" rows were produced the same way with the code as it was this morning (`out/base-mixed`,
`out/base-hand`); that code wrote the old SLD document 1.0, so it has no SLD columns. Conversion time on this CPU:
6-9 s per synthetic drawing (4 min for the 40 mixed, 3 min for the 20 hand-style), mostly OCR.

## Synthetic drawings

| Set | Code | element F1 | connection F1 | exact | SLD valid | SLD consistent | overlay mean / max (px) |
|---|---|---|---|---|---|---|---|
| 40 mixed (seed 100) | before | 0.990 | 0.976 | 28/40 | – | – | – |
| 40 mixed (seed 100) | new document, reader unchanged | 0.990 | 0.976 | 28/40 | 40/40 | 40/40 | 1.22 / 24.1 |
| 40 mixed (seed 100) | **after** | **0.996** | **0.988** | **32/40** | 40/40 | 40/40 | 1.11 / 17.7 |
| 20 hand (seed 200) | before | 0.985 | 0.969 | 11/20 | – | – | – |
| 20 hand (seed 200) | new document, reader unchanged | 0.985 | 0.969 | 11/20 | 20/20 | 20/20 | 1.32 / 24.1 |
| 20 hand (seed 200) | **after** | **0.996** | **0.988** | **16/20** | 20/20 | 20/20 | 1.10 / 17.0 |
| 20 mixed with CT + arrester (seed 300) | after | 0.996 | 0.988 | 16/20 | 20/20 | 20/20 | 1.09 / 17.2 |

On the drawings read exactly, the overlay error is 0.89 px mean and at most 2.5 px (mixed), 0.88 / 2.0 px (hand):
every pin of the document sits on the ink. The large maxima (16-18 px) all come from the one misread symbol of the
failing drawings (see below), so a large overlay error is itself a useful flag for review. On the extras set all
40 drawing-only symbols were found and drawn with the right kind (20 `ct` in series in the line, 20 `arrester` on
the incomer tap), and the networks are unchanged by them.

### Failures, by cause (before -> after)

| Cause | before (mixed / hand) | after (mixed / hand) |
|---|---|---|
| 6-bay sheets: the transformer label "DT-4" sits 1 px from the capacitor plates drawn beside it; the capacitor took the label and the keyword vote turned it into a transformer | 4 / 4 | 0 / 0 |
| hand-drawn isolator blade not recognised (`unknown`, its wires joined) | 2 / 1 | 0 / 0 |
| 7-bay sheets: the capacitor plates overlap the neighbouring transformer's label, so plates, label, rating and transformer are one ink blob, read as one transformer | 8 / 4 | 8 / 4 |

Per-class confusion over all 60 drawings after the change: capacitor -> transformer 12 (the 7-bay blob); nothing
else. Before: capacitor -> transformer 20, disconnector -> unknown 3.

### What changed in the reader (deterministic, not tied to the generator)

1. **Writing goes to the symbol it names** (`local/reader.py`). A line of writing that names a class (a designation
   keyword such as `DT`, `VCB`, `CAP`, or a rating unit: `kVAr` -> capacitor, `kVA` -> transformer/generator) is
   given to the nearest symbol whose shape fits it, when one is within the usual reach; otherwise to the nearest
   symbol as before. This is the semantic part of geometric label association: a label next to two symbols belongs
   to the one it describes.
2. **A thick slanted stroke is a blade** (`local/detector.py`). The Hough test on the one-pixel skeleton misses a
   blade drawn as thick as the pen (the skeleton is a staircase). When it finds nothing, the ink's own principal
   axis is measured: one connected piece, at least half the mark long, about a stroke thick, at 18-72 degrees.

Not fixed: the 7-bay blob. Separating two parallel plates from overlapping writing inside one ink component needs
stroke-level analysis (or a trained detector) and per-symbol boxes passed from the reader to the fusion stage. Doing
that only for this generator's layout would be overfitting, so it is left as a known limit.

## Real drawings (no gold)

A subset of 10 varied drawings from `../training data/SLD` (Wikimedia illustrations: Spanish busbar schemes, an
Italian and an English panel, a draw.io feeder, three substation drawings), converted in 13 min:

```bash
T="../training data/SLD"
$PY -m gridwright_vision.cli convert "$T/Barra_Anillo.png" "$T/Doblebarra.png" "$T/Interruptorymedio.png" \
  "$T/Impianto_1_UNIFILARE.jpg" "$T/Feeder_oneLine_GFM_GFL1.drawio.png" "$T/Example_of_switching_diagram.jpg" \
  "$T/Single-line_wiring_diagram.jpg" "$T/Distribution_substation_wiring.jpg" "$T/110kV_substation_wiring.jpg" \
  "$T/Schema_Unifilare_Cabina_Primaria.png" -o out/local-v2 --provider local --no-cache --images
$PY -m gridwright_vision.cli check out/local-v2 -o out/local-v2.check.json
$PY -m gridwright_vision.cli view out/local-v2          # out/local-v2/sld-view.html
```

| Drawing | devices | mean confidence | SLD valid | consistent | drawing-only | overlay mean / max (px) |
|---|---|---|---|---|---|---|
| Barra_Anillo | 4 | 0.60 | yes | yes | 2 | 0.60 / 0.8 |
| Doblebarra | 6 | 0.46 | yes | yes | 2 | 4.09 / 24.9 |
| Interruptorymedio | 6 | 0.60 | yes | yes | 2 | 0.86 / 1.0 |
| Impianto_1_UNIFILARE | 6 | 0.58 | yes | yes | 0 | 15.35 / 24.9 |
| Feeder_oneLine_GFM_GFL1.drawio | 5 | 0.52 | yes | yes | 0 | 0.34 / 1.0 |
| Example_of_switching_diagram | 6 | 0.41 | yes | yes | 6 | 3.76 / 18.9 |
| Single-line_wiring_diagram | 12 | 0.40 | yes | yes | 0 | 4.76 / 7.2 |
| Distribution_substation_wiring | 20 | 0.42 | yes | yes | 4 | 6.14 / 18.3 |
| 110kV_substation_wiring | 34 | 0.46 | yes | yes | 0 | 2.56 / 16.5 |
| Schema_Unifilare_Cabina_Primaria | 20 | 0.45 | yes | yes | 3 | 1.65 / 7.0 |
| **all** | 119 | | **10/10** | **10/10** | 19 | **3.43 / 24.9** (214 pins) |

The first run of this subset found one inconsistent document (110kV_substation_wiring): the ways of a ring main
unit were wired from the wrong end when the section ran towards the RMU's bus. That was a bug in the document
builder, fixed and covered by a test (`test_rmu_ways_run_from_its_bus`); the table is the run after the fix.

What this says, honestly:

* The **document** is right about what was read: every SLD is valid and says exactly what its network says, and on
  simple, clean drawings (Barra_Anillo, Interruptorymedio, the draw.io feeder) the pins lie within a pixel of the
  ink.
* The **reading** is poor, as before: mean confidence 0.40-0.60, and looking at the overlays the shape rules
  misread these drawings' own symbol styles (in Impianto_1_UNIFILARE: two large boxes read as breakers, a crossed
  circle read as a capacitor, a single circle read as a transformer, and the wires between them drawn off the ink). The overlay error is large exactly there: a misread symbol
  has drawn wire ends that do not fit the catalogue symbol's two pins (Impianto 15 px mean). The 19 drawing-only
  symbols (11 `arrester`, 7 `ct`, 1 `protective-relay`) are plausible on substation drawings but not checked
  one by one.
* A large catalogue symbol drawn small on the sheet is a second source of overlay error: the editor clamps the
  symbol scale to 0.25-4, so a transformer (140 units between its pins) cannot be drawn shorter than 35 units
  (70 prepared pixels); a smaller drawn transformer keeps one pin off its wire end.
* No accuracy is claimed for real drawings: there is no gold.

## Limits of these numbers

* The synthetic generator has one topology family (source, incomer, one busbar, bays, one tie, one spur). The
  scores say the deterministic stages and the shape rules are right on clean and wobbly strokes of *these*
  symbols; they say little about other symbol styles, other layouts or photographs of paper.
* The local reader never claims wiring, so cut wires are not repaired (vision models can do that).
* No trained detector was used (CPU training is about 5 min per epoch; not started).
* Real drawings have no gold files, so their accuracy is unknown. A gold set would need, per drawing: the corrected
  `<stem>.gold.network.json` (every device with its type and open/closed state, every node, sections between them,
  the source), made by an engineer from the drawing; ideally 30+ drawings of the kind the utility actually has
  (hand sketches and scans, not Wikimedia illustrations), with the symbol boxes kept so the detector can be trained
  and the overlay checked against them. The SLD editor can produce it: open the converted `<stem>.sld.json` over
  its underlay, correct it, save; the network then follows from the document.
