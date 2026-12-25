# ADR 0010: Hand-drawn SLDs become networks through a reviewed intermediate representation

Status: accepted (2026-10-15)

## Context
The product owner wants planners to photograph or scan a hand-drawn single-line diagram and get an editable network
in the system. They called this one of the most important features. A second specification asked for a CIM-compliant
result, explicit terminals and connectivity nodes, no invented connections, a human review and full traceability.
That specification proposed a custom-trained YOLO detector with PaddleOCR first.

Constraints found while planning:
- There is no labelled dataset of hand-drawn 11 kV SLDs, so a detector cannot be trained yet.
- Vision-language models read symbols and handwriting well, but they are unreliable at tracing wires and at telling
  a crossing from a junction.
- `ultralytics` (YOLO) is AGPL-3.0, and PaddleOCR depends on `paddlepaddle`, which is fragile on Windows with
  Python 3.12.
- ADR 0003 applies: the LLM plans, deterministic code builds.

## Decision
- **Pipeline:**
  1. Preprocessing with OpenCV and pypdfium2: perspective, lighting, binarisation, deskew.
  2. Symbols and text from a vision model behind a `SymbolDetector` protocol (`VlmDetector`; a trained detector
     can implement the same protocol later).
  3. Wires from deterministic geometry: skeleton graph; T and dot junctions join; crossings without a dot do not.
  4. Fusion into an **intermediate representation (IR)**: equipment, terminals, connectivity nodes, and connections
     with a status (`confirmed`, `proposed`, `ambiguous`, `rejected`), a confidence and evidence.
- **Nothing uncertain is presented as verified.** A model-only link is at most `proposed`. Near misses and drawn
  adjacency are `proposed`. Ambiguous knots are review issues. Ratings are `read`, `suggested` (with a reason),
  entered by the `user`, or `missing`. Lengths and loads are never suggested.
- **Interpretation is deterministic.** The IR is converted to platform commands following the CYME conventions
  (orientation from the source, device locations, RMU expansion). It reuses the edit-command and validation path,
  so the CIM view (`feeder_to_cim`) and the new CIM RDF/XML export (`cim/export_rdf.py`) follow automatically. The
  platform model stays the source of truth; no parallel CIM copy is stored.
- **Rules SKETCH-001..006** (rule book scope `sketch`) block approval while recognition issues, unconfirmed
  low-confidence connections, missing ratings, unknown symbols, unintended islands or a missing source remain.
  Warnings need explicit acceptance, and the review policy is recorded with the approval.
- **Review before anything is created.** The planner corrects the IR with typed, stored corrections. Approval
  creates the feeder (or updates it on re-approval), records an `import_sketch` command and a `sketch` validation
  run, and keeps the link to the job.
- **Persistence** (migration 0004): `sketch_job`, `sketch_file`, `sketch_revision` and `sketch_correction`.
  Uploads are deduplicated by SHA-256 and page.
  - The bytes are kept in `sketch_file` rather than `chat_attachment`, which accepts no PDFs and is deleted with
    its chat.
  - Detections stay inside the IR JSON; no separate detection table is created.

## Consequences
- The feature works today without a dataset. Every reviewed sketch produces training data (image, final IR,
  corrections) for a licence-safe detector, which is enabled only when the evaluation beats the vision-model
  baseline (`gridwright sketch eval`).
- Recognition needs the vision model (OpenRouter keys) and costs one call per page, two with
  `GRIDWRIGHT_SKETCH_VERIFY_PASS`. Without keys, jobs fail with a clear reason, and the rule-based chat explains it.
- Bounding boxes from vision models are approximate, so they are tightened against the ink. Topology quality depends
  mostly on the traced geometry, which can be tested deterministically.
- Generators and earthing have no platform device type yet. Generators are kept as spot loads with a DER attribute;
  earthing and meters are recorded but not modelled.
