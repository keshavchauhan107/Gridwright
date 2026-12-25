# Hand-drawn SLD → CIM network: build prompt

> Feature specification for the engineers and coding agents who build it. It extends `prompt.md` (the master
> specification) and follows its principles. Status (2026-10-15): **steps 1-8 implemented** (ADR 0010); step 0 (the
> real-sketch dataset and baseline) waits for drawings from the utility. See "Implementation" at the end.

## Role

Act as a senior power-systems engineer, computer-vision engineer and software architect who knows IEC CIM
(IEC 61970-301, IEC 61968-11/-13) and 11 kV distribution planning.

## Objective

Convert a hand-drawn single-line diagram (photo, scan or PDF) into a **validated, persistent, editable feeder
network** in Gridwright. The output is an electrical model (terminals, connectivity nodes,
equipment, ratings), not a redrawn picture. Once approved, it behaves like any other feeder: it renders in the
schematic view, can be edited with the network tools and the chat, validates against the rule book, runs load
flow, and exports to `.nahb` and CIM.

## Non-negotiable principles

1. **Never invent topology.** Each connection is `confirmed`, `proposed` (with evidence and a confidence score) or
   `ambiguous`. A crossing is not a junction unless there is a dot, a T-joint or a label saying so. Unresolved items
   block approval.
2. **AI proposes; deterministic code builds.** This is ADR 0003. Vision models and detectors produce an
   intermediate representation (IR). Python code turns the IR into `EditCommand`s, and the commands are applied
   through `NetworkService`, which keeps the audit trail, undo and validation.
3. **Proposals are labelled, never silently defaulted.** When a rating is missing, a library item may be suggested,
   but it is marked `suggested` until the user accepts it or the review policy allows it.
4. **Traceability.** Keep the original file, the preprocessed image, every detection with its evidence, the IR
   revisions, the user corrections and the model and prompt versions.
5. **Reuse before adding.** Use the existing domain model, CIM mapping (`gridwright.cim`), rule engine,
   schematic layout, attachment store, LLM gateway and PostgreSQL schema. New tables are only for what has no
   home today.

## Why this approach (decision summary)

| Question | Decision | Reason |
|---|---|---|
| Symbol detection | Start with a vision-language model behind a `SymbolDetector` interface. Add a trained detector once enough reviewed sketches exist. | No labelled hand-drawn 11 kV SLD dataset exists yet, so a CV-first detector cannot be trained on day one. Every reviewed sketch becomes training data. |
| Wires, junctions, crossings | OpenCV geometry: deterministic, no training. | VLMs read symbols and handwriting well but are unreliable at tracing wires and telling crossings from junctions. |
| OCR | The VLM by default. Evaluate RapidOCR (ONNX) as an optional cross-check. | PaddleOCR needs `paddlepaddle`, which is heavy and fragile on Windows with Python 3.12. |
| Fusion | Detections, geometry and text are matched by position. Disagreements become review items. | Two independent sources catch each other's errors. |
| CIM model | The platform model stays the source of truth. CIM is generated deterministically with `feeder_to_cim` (stable UUID v5 mRIDs). Add a CIM RDF/XML (CDPSM/CGMES-style) exporter. | This avoids two diverging copies. The existing CIM-001..010 rules already check the CIM view. |
| Detector licence | Do not ship `ultralytics` (AGPL-3.0) without a licence decision. Prefer Apache/MIT detectors (YOLOX, RT-DETR via `transformers`, RTMDet). | This keeps licensing safe for the product. |
| Rendering | The feeder's single-line diagram (ADR 0011): symbols, busbars and wires where they were drawn, over the processed drawing (`sketch/diagram.py`) in the review; the approved feeder's SLD is the automatic layout (`sld/layout.py`, since 2026-11-02). | Corrections are made where the reading went wrong; the SLD view stays a clean SLD. |

## Existing building blocks (inspected 2026-10-15)

- Domain: `domain/network.py` (Node, Section, Device with `attributes`, CustomerLoad, Source),
  `domain/commands.py` (atomic batches with inverses). The CIM importer already stores the original class in
  `attributes["cim_type"]`; the IR uses the same convention.
- CIM: `cim/ontology.py` (includes BusbarSection, Disconnector, LoadBreakSwitch, PowerTransformer(End),
  LinearShuntCompensator, EnergyConsumer, Terminal, ConnectivityNode, DiagramObject),
  `cim/mapping.py::feeder_to_cim`.
- Validation: `rules/` (45 rules before this feature, rule book stored in the database, every run recorded in `validation_run` and
  `validation_finding`).
- Photos: `agents/attachments.py` (`chat_attachment`), with the vision input to the planner model.
- LLM: `llm/gateway.py` (OpenRouter key pool, `json_schema` structured output, `llm_call` usage log).
- Layout and UI: `sld/` (diagram model, layout, drawn geometry), `sketch/diagram.py`, `features/sld/*` (canvas),
  `features/map/*` (network tools).
- Not present yet: OpenCV, PDF rasterisation, a CIM RDF/XML export, generator and grounding device types.

## Step-by-step implementation

Each step ends with passing tests, updated docs (`prompt.md`, this file, an ADR where needed) and a short demo.

### Step 0: Dataset and baseline (runs alongside steps 1–3)
- Collect 20–30 real hand-drawn SLDs from the utility: clean, noisy, photographed, with crossings, missing labels
  and disconnected parts. Store them under `backend/tests/data/sketches/` (or a private bucket) with a
  hand-made golden IR for each.
- Write `tests/evals/sketch_eval.py`. It measures symbol precision and recall, label accuracy, connection
  precision and recall, junction-versus-crossing accuracy, CIM-rule pass rate, cost and latency.
- After the first baseline, set targets in this file. Do not invent targets before measuring.

### Step 1: Intermediate representation (pure Python, no I/O)
`gridwright/sketch/ir.py`, Pydantic, versioned (`ir_version`):
- `SketchSource`: file id, SHA-256, pages, preprocessing applied, image size.
- `Detection`: id, class (configurable symbol catalogue), bounding box in source pixels, confidence, detector,
  model version, extracted text and its bounding box.
- `IrEquipment`: id, `cim_class` (e.g. `Breaker`, `Disconnector`, `PowerTransformer`), terminal count, attributes
  (kV, kVA, A, sq mm, length, phase, normal state), each with a value, source text, `status`
  (`read | suggested | user | missing`) and confidence. Links to its detections.
- `IrTerminal` (equipment, sequence number) → `IrConnectivityNode`.
- `IrConnection` (terminal to connectivity node): `status` (`confirmed | proposed | ambiguous`), evidence (wire
  pixels, junction dot, label), confidence.
- `IrIssue`: kind (`ambiguous_crossing`, `dangling_wire`, `unlabelled_rating`, `unknown_symbol`, ...), element ids,
  message.
- `Layout`: drawing positions, kept separate from topology.
- The symbol catalogue lives in a configurable YAML file (`sketch/symbols.yaml`). For each symbol: the CIM class,
  the platform `DeviceType` (or `attributes.cim_type` when there is none), the terminal count, and synonyms
  ("CB", "VCB", "RMU", "DT", "NOP").

### Step 2: Input and preprocessing
`gridwright/sketch/preprocess.py`:
- Accept PNG, JPEG, WebP and PDF. Rasterise PDF pages with `pypdfium2` (Apache/BSD licence; not PyMuPDF, which is
  AGPL). Apply the existing signature and size checks plus a page limit.
- OpenCV (`opencv-python-headless`): EXIF orientation, deskew, perspective correction for photos, denoising,
  CLAHE contrast, adaptive binarisation, resize.
- Keep the original and every intermediate image, linked by SHA-256. Processing the same input twice reuses the
  stored result, so it is idempotent.

### Step 3: Recognition
`gridwright/sketch/detect.py` and `geometry.py`:
1. **Symbols and text** (`SymbolDetector` protocol). `VlmDetector` sends the image to the vision model through the
   gateway with a strict JSON schema: symbols with bounding boxes, classes, confidence, text and ratings.
   Large sheets are split into overlapping tiles and the results merged. The vision model is set with
   `GRIDWRIGHT_LLM_MODEL_VISION`. A `TrainedDetector` slot is reserved for a later Apache/MIT-licensed model.
2. **Wires** (deterministic). Mask out the detected symbols, skeletonise, find segments with Hough and contour
   tracing, then find endpoints, T-joints, junction dots and crossings (four-way with no dot means not connected).
3. **Terminals.** Terminal points per symbol come from the catalogue: a 2-terminal symbol gets its two ends along
   its main axis, a busbar gets taps along its length.
4. **Fusion** (`sketch/fuse.py`, NetworkX). Snap wire endpoints to terminals within a tolerance and build the
   connectivity nodes. Each connection gets a status: `confirmed` (clean geometric contact), `proposed` (contact
   only within a wider tolerance, or the VLM says so but geometry is unclear) or `ambiguous` (a crossing without
   evidence, or several candidate terminals). Assign each text box to its nearest symbol. Parse ratings with
   regexes ("25 kVA", "11/0.433 kV", "300 sq mm", "630 A", "NO"/"NOP" for open).
5. Optional **check pass**: a second VLM call sees the image and the proposed IR, and lists missed or doubtful
   items as `IrIssue`s. It never edits the topology.

### Step 4: IR → platform network → CIM
`gridwright/sketch/interpret.py` (pure, deterministic):
- Connectivity nodes become `Node`. Two-terminal series equipment becomes a `Section` with its devices, following
  the CYME conventions in `prompt.md` §3.3 (breaker or fuse at the from-end, DT at the to-end, a conductor with
  its length in the body). A busbar becomes a busbar section (`attributes.cim_type = BusbarSection`). An RMU symbol
  expands to ring-in switch, bus and ring-out switch. A source or grid symbol becomes `Source` plus the head node.
  Loads become spot loads with customer loads.
- Equipment matching: rating text → the nearest library item through `EquipmentService`, recorded as `suggested`
  with the reason. A missing rating stays `missing`, and an `IrIssue` is raised.
- Set the orientation from the source (feeding direction). When the source is unknown, raise an issue rather
  than guessing.
- Output: commands, assumptions and an issue list. `feeder_to_cim` then gives the CIM view.
- `gridwright/cim/export_rdf.py`: CIM RDF/XML export of a feeder (rdf:ID = mRID, `cim:` namespace of the
  configured CIM version), validated against the profile's required attributes and cardinalities. Exposed as
  `GET /feeders/{code}/cim.xml`. This also answers `prompt.md` open question 10.
- Device types with no platform equivalent yet (SynchronousMachine, grounding) are kept through
  `attributes.cim_type` on the closest type, and an issue is raised. Extending `DeviceType` is a separate,
  approved change.

### Step 5: Validation and review policy
- Run the existing rule book (including CIM-001..010) on the proposed network. Add sketch rules in category
  `sketch` (in `rulebook.yaml`, so they reach the database and `docs/rulebook.md`):
  `SKETCH-001` no `ambiguous` connection, `SKETCH-002` no unconfirmed `proposed` connection below the confidence
  threshold, `SKETCH-003` every equipment has its required ratings or an accepted suggestion,
  `SKETCH-004` every symbol is mapped to a CIM class, `SKETCH-005` isolated equipment is intended (the user
  marked it so).
- Open switches, isolated islands the user has confirmed, and boundaries to other feeders are legitimate. Do not
  reject them.
- States: `uploaded → preprocessing → recognising → needs_review → approved | rejected | failed`.
  Approval requires zero errors and zero unresolved items, unless an explicit review policy (configurable, and
  recorded with the approval) allows warnings.
- Topology validation stays separate from load flow and short-circuit results.

### Step 6: Persistence (migration 0004)
Reuse `chat_attachment` for the file bytes, `feeder`/`node`/`section`/`device` for the approved network,
`edit_command` for the audit trail and `validation_run` for checks. New tables:
- `sketch_job`: id, attachment ids, SHA-256, status, error, timings, model and prompt versions, cost, actor,
  thread, resulting feeder code.
- `sketch_revision`: job, revision number, IR JSON, issues, validation summary, created by (`system | user`).
- `sketch_correction`: job, revision, element, before, after, user and time. This is the feedback for training.
- `sketch_detection` (optional, if the IR JSON gets too large to query): one row per detection.

Approval writes the feeder in one transaction: build the network, apply it as one `build_feeder`-style command
record, record the validation run, set the job to `approved`. Re-approving the same job updates its feeder; it
never creates a duplicate. Existing feeders are never overwritten without an explicit "replace" approval card.
File mode (no database) keeps the same records in the `.nahb` workspace and `backend/var`.

### Step 7: API, chat and review UI
- API (`api/v1/sketches.py`): `POST /sketches` (upload or attachment ids, optional substation and name) → job;
  `GET /sketches/{id}` (status, IR, issues, preview GeoJSON, image URLs);
  `POST /sketches/{id}/corrections` (typed edits on the IR → new revision, regenerate, re-validate);
  `POST /sketches/{id}/approve`; `POST /sketches/{id}/auto-complete` (settle the review with stated assumptions
  and create the feeder when no error remains); `POST /sketches/{id}/reject`. Long steps run as background tasks with status
  polling or SSE.
- Agent tool `import_sld_sketch` (supervisor). Chat photos with "convert this SLD" start a job and
  return a card. Without LLM keys the rule-based planner explains that recognition needs the vision model.
- Review panel (Angular, `features/sketch/`): the original image with detection boxes and wires on the left, the
  proposed schematic on the right, with selection linked between the two. Colours: confirmed (solid), proposed
  (dashed), ambiguous (red). Actions: change class or id, edit attributes, accept a suggestion, connect or
  disconnect terminals, mark a crossing as a junction or not, mark isolated as intended. An issue list jumps to
  each item, and the validation findings are shown. Approve is disabled while blockers remain.
- Auto-complete (opt-in: "Auto-complete and create" in the review, or "Build automatically" on upload) skips the
  review: proposed and likeliest unclear connections are kept, missing lengths (50 m) and loads (25 kVA) assumed,
  suggestions and the closest library items accepted, and parts cut off from the source joined at the shortest gap
  on the drawing. Devices read with both ends on one node are repaired (the feeder breaker is put in series after
  the source), the source is set to the feeder voltage and a fuse is added ahead of each unprotected transformer.
  Substation key diagrams are completed by rule too: the feeder voltage comes from the busbars when none matches
  the entered one, a source is added on the feeder-voltage busbar when none is drawn (the higher-voltage side is
  then left out as upstream), loops get an open point on a switch, and transformers are matched by primary voltage,
  so the feeder rules pass. What cannot be built (no library item of its type) is left out. Every assumption, join and
  omission is recorded (attribute reasons, IR notes, the stored `auto_complete` correction), and the review opens
  only when errors remain.
- After approval the feeder opens in the schematic view with a clean SLD (the automatic layout); the drawing and
  the SLD over it are shown only in the review.

### Step 8: Learning loop and hardening
- Export reviewed jobs (image, final IR, corrections) as a COCO/YOLO-format dataset. Train and evaluate a
  licence-safe detector, and enable it in fusion only when the eval beats the VLM baseline.
- Use the eval suite in CI (scripted LLM for determinism, plus an optional run against the real model).
- Structured logs with the job id, and a diagnosable error stored on failure.

## Acceptance criteria

- PNG, JPEG and PDF inputs upload and process, and the original is retrievable.
- Detections carry class, bounding box, confidence and text. Labels are attached to equipment where possible.
- Connectivity is explicit (terminals → connectivity nodes), and every connection has a status and evidence.
  Crossings without evidence are never joined.
- Ambiguities and missing attributes appear as review items. A network with blockers cannot be approved
  without a recorded policy.
- The IR converts to the platform model and to CIM. CIM rules and the RDF/XML export validation pass on
  approved networks.
- The approved feeder is stored in PostgreSQL, reopens in the schematic view, is editable, and keeps a link to its
  source sketch.
- Corrections are stored and replayable. Reprocessing the same file does not duplicate networks.
- Failures are logged with the job id and a reason.
- The eval runs on the representative set (noisy images, overlaps, crossings, missing labels, disconnected
  parts). Precision, recall, connectivity accuracy and CIM pass-rate targets are set after the baseline.

## Open questions for the product owner

1. **GridDI**: the pasted specification targets "GridDI". Is that this Gridwright, or a separate system
   that must receive the network? If it is separate: which interface (CIM RDF/XML, REST, shared database), which
   CIM version and profile (CGMES 3, CDPSM, the IEC 61968-13 edition)?
2. Sample sketches: can the utility supply 20–30 real drawings with their correct networks?
3. Symbol conventions used by the planners (IS 12032 / IEC 60617 or local habits)? One feeder per sheet, or
   whole substations?
4. Should a sketch only create new feeders, or also propose changes to an existing feeder?
5. Review policy: may a network with warnings (but no errors or unresolved items) be approved?
6. Detector licence: is AGPL-3.0 (ultralytics) acceptable, or only permissive licences?
7. Budget per conversion (vision calls cost about 3–10k tokens per page; the OpenRouter credit is low today).

## Implementation (2026-10-15)

| Step | Where | Notes |
|---|---|---|
| 1 IR and catalogue | `backend/src/gridwright/sketch/ir.py`, `sketch/symbols.yaml`, `sketch/catalogue.py` | 20 symbol types with CIM class, platform type, terminals, required attributes, synonyms |
| 2 Input | `sketch/preprocess.py` | PNG, JPEG, WebP, PDF (pypdfium2, 200 dpi, at most 5 pages); paper perspective, lighting flattening, adaptive threshold, deskew (OpenCV 5) |
| 3 Recognition | `sketch/detect.py`, `sketch/geometry.py`, `sketch/fuse.py`, `sketch/text.py` | `VlmDetector` (role `vision`, strict JSON schema, optional tiles, optional check pass); boxes tightened against the ink; Zhang-Suen skeleton graph; T and dot junctions join; crossings without a dot stay apart; near misses and model-only links are proposals |
| 4 Interpretation, CIM | `sketch/equipment.py`, `sketch/interpret.py`, `cim/export_rdf.py` | Written ratings matched to the library (`read` when unique, `suggested` otherwise, `missing` when nothing within 25 %); sections oriented from the source; CIM RDF/XML in SI units with a structural check; `cim_type` Disconnector honoured by the CIM view |
| 5 Rules | `rules/rulebook.yaml` (SKETCH-001..006, scope `sketch`), `sketch/validate.py` | Plus every feeder rule on the proposed network |
| 6 Persistence | `sketch/store.py`, `store/postgres_sketches.py`, migration `0004_sketch_import` | `sketch_job`, `sketch_file` (instead of `chat_attachment`, which takes no PDFs and is deleted with its chat), `sketch_revision`, `sketch_correction`; detections stay in the IR JSON |
| 7 API, chat, UI | `api/v1/sketches.py`, agent tool `import_sld_sketch`, `frontend/src/app/features/sketch/` | Review panel over the map: drawing with evidence, proposed system SLD, inspector; approval opens the feeder in the schematic view |
| 8 Learning loop | `sketch/evaluate.py`, `gridwright sketch read`, `gridwright sketch eval` | Corrections stored per batch; dataset format `<name>.golden.json` next to each drawing |

### Printed boards and photos (2026-10-18)

The first real input was a photo of a printed 132/33 kV board (HVPN Khewra). It exposed four problems, fixed in
geometry and fusion (deterministic, `TestBoards` in `tests/unit/test_sketch.py`):

| Problem | Fix |
|---|---|
| Busbar boxes were masked, erasing the bar and the symbols on it | Busbars are not masked; a bar attaches to the traced lines running along its box; a switch on the bar inside the box (a coupler) splits it into sections |
| Letters, the board frame and the wall became hundreds of wires, crossings and dangling ends | Nets that reach no symbol are left out (one info issue); a short stroke touching a single symbol is a label, not a wire |
| Unrecognised inline symbols (CT coils, arrester and earth-switch branches) broke each bay into ambiguous knots | A knot that exactly one straight line runs through is joined (reported); a CT symbol passes the line through; gaps of about a stroke, and ends facing each other across a label box, are joined |
| Tracing took minutes (one full-image scan per junction) | Node pixels are collected once: 32 s → 1.8 s on the photo |

Recognition: catalogue 2026.10.2 adds `current_transformer`, `surge_arrester` and `voltage_transformer` (recorded,
not modelled) and board wording (SF-6 CB, ISO, T/F, MVA); prompt `sld-vlm-2026.10.2` covers printed and
photographed boards; sheets above 1200 px are read as parallel tiles (on the photo: 63 symbols instead of 29).
On the stored detections of that job the open items fell from 346 to 9.

Still open: the vision model's boxes can be 50-150 px off (worse with the fallback model when the OpenRouter credit
is exhausted). Next step: locate candidate symbols from the ink and let the model classify numbered marks
(Set-of-Mark) instead of drawing boxes; and step 0, a labelled set of real drawings to measure and train on.

### Sample drawings and batch conversion (2026-10-19)

A first step towards step 0. `gridwright sketch fetch-samples` (`sketch/samples.py`) downloads 34 power-network SLDs
from Wikimedia Commons into `training data/SLD`. The list is hand-picked from `Category:One-line diagrams`:
substation photos and scans, busbar schemes, distribution networks, and two public-domain US substation drawings.
House wiring and UPS block diagrams are left out. Every file is CC0, public domain, CC BY or CC BY-SA, and
`SOURCES.json` records the licence, author and page that reuse requires.

`gridwright sketch convert` (`sketch/batch.py`) runs each drawing through the upload pipeline without the review step
or the database and writes `nahb/<name>.nahb`, `nahb/<name>.ir.json` and `nahb/report.json`. The `.nahb` files are
unreviewed proposals. Correcting them, or the IRs, into `<name>.golden.json` gives the labelled set that
`gridwright sketch eval` needs. These drawings are textbook and European/American examples, not the utility's own,
so they complement the 20-30 utility drawings for the baseline but do not replace them.

Tests: `tests/unit/test_sketch.py`, `tests/unit/test_sketch_api.py`, `tests/integration/test_postgres.py`
(`test_sketch_import_in_database`), `tests/e2e/test_ui.py` (`test_hand_drawn_sld_review`),
`tests/unit/test_sketch_batch.py` (batch conversion), synthetic drawings in
`tests/fixtures/sketches.py`. Not yet measured: accuracy on real drawings (step 0).
