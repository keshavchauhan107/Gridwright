# Hand-drawn SLD import (sketch → editable feeder)

> Part of the [flow docs](README.md). Last verified against the code: 2026-10-19.

## 1. What it does

A planner photographs, scans or exports to PDF a hand-drawn or printed single-line diagram (SLD). The system then
proposes an editable feeder from it. The photo or PDF is cleaned up with OpenCV. A vision-language model (VLM)
reads the symbols and the handwriting, and deterministic geometry traces the wires. Both are fused into an
**intermediate representation (IR)**: equipment, terminals, connectivity nodes, and connections that each carry a
status, a confidence and evidence. The planner reviews and corrects the IR in a review panel. Nothing is created
until approval. Approval turns the IR into a schematic feeder with an `import_sketch` history record and a `sketch`
validation run.

Design rationale, principles and open questions are in [docs/sld-sketch-import.md](../sld-sketch-import.md) and
[ADR 0010](../adr/0010-hand-drawn-sld-import.md). This doc covers only the code-level flow. ADR 0003 (the LLM
proposes, deterministic code builds) is the governing principle: the model never writes topology directly.

## 2. Entry points

| Trigger | Where | Calls |
|---|---|---|
| Pen button in the map tool column | [map-view.component.ts:70](../../frontend/src/app/features/map/map-view.component.ts#L70) | `store.sketchUploadOpen.set(true)` → `<app-sketch-upload>` ([app.ts:18](../../frontend/src/app/app.ts#L18)) |
| Upload dialog "Read the drawing" | [sketch-upload.component.ts:97](../../frontend/src/app/features/sketch/sketch-upload.component.ts#L97) | `ApiService.uploadSketch` → `POST /api/v1/sketches` |
| The camera: "read this sketch", or "Read the drawing" in the camera panel (2026-12-27) | [camera.component.ts](../../frontend/src/app/features/camera/camera.component.ts) `read()` | `ApiService.uploadSketch` → `POST /api/v1/sketches`, with the name, substation and voltage that were said ([28](28-voice-control.md) step 26c) |
| Chat photo + "convert this SLD" | agent tool `import_sld_sketch`, [tools.py:1000](../../backend/src/gridwright/agents/tools.py#L1000) | `SketchService.create` → `SketchService.run` (inline, with progress) |
| Photo already in the chat (REST) | `POST /api/v1/sketches/from-attachment`, [sketches.py:93](../../backend/src/gridwright/api/v1/sketches.py#L93) | `chat.attachments.get` → `SketchService.create` → `start` |
| Review panel poll | `GET /api/v1/sketches/{id}`, [sketches.py:116](../../backend/src/gridwright/api/v1/sketches.py#L116) | `SketchService.view` |
| Review corrections | `POST /api/v1/sketches/{id}/corrections`, [sketches.py:146](../../backend/src/gridwright/api/v1/sketches.py#L146) | `SketchService.correct` |
| Approve | `POST /api/v1/sketches/{id}/approve`, [sketches.py:156](../../backend/src/gridwright/api/v1/sketches.py#L156) | `SketchService.approve` |
| "Auto-complete and create" / upload with "Build automatically" | `POST /api/v1/sketches/{id}/auto-complete` `{approve, length_m?, load_kva?}`, [sketches.py:173](../../backend/src/gridwright/api/v1/sketches.py#L173) | `SketchService.auto_complete` → `correct([{op: auto_complete}])` → `approve(accept_warnings=True)` when no error remains |
| Discard | `POST /api/v1/sketches/{id}/reject`, [sketches.py:164](../../backend/src/gridwright/api/v1/sketches.py#L164) | `SketchService.reject` |
| "Try again" (failed reading) | `POST /api/v1/sketches/{id}/process`, [sketches.py:136](../../backend/src/gridwright/api/v1/sketches.py#L136) | `SketchService.start(reprocess=True)` → `reprocess` |
| CIM XML link in the review footer | `GET /api/v1/sketches/{id}/cim.xml`, [sketches.py:169](../../backend/src/gridwright/api/v1/sketches.py#L169) | `SketchService.cim_xml` → `feeder_to_cim` → `feeder_to_rdf` |
| Images in the panel | `GET /api/v1/sketches/{id}/files/{original\|processed}`, [sketches.py:124](../../backend/src/gridwright/api/v1/sketches.py#L124) | `store.get_file` |
| Symbol list for the type dropdown | `GET /api/v1/sketches/catalogue`, [sketches.py:47](../../backend/src/gridwright/api/v1/sketches.py#L47) | `SketchService.catalogue` |
| Job list | `GET /api/v1/sketches?limit=`, [sketches.py:57](../../backend/src/gridwright/api/v1/sketches.py#L57) | `store.list_jobs` |
| Correction history | `GET /api/v1/sketches/{id}/corrections`, [sketches.py:151](../../backend/src/gridwright/api/v1/sketches.py#L151) | `store.corrections` |
| CLI: read one drawing (nothing stored) | `gridwright sketch read FILE [--page N] [--out ir.json]`, [cli.py:462](../../backend/src/gridwright/cli.py#L462) | `prepare_drawing` → `recognise` |
| CLI: evaluate against golden IRs | `gridwright sketch eval FOLDER`, [cli.py:497](../../backend/src/gridwright/cli.py#L497) | `prepare_drawing` → `recognise` → `evaluate.score` |
| CLI: download sample SLDs | `gridwright sketch fetch-samples [--dest DIR]`, [cli.py:528](../../backend/src/gridwright/cli.py#L528) | `sketch.samples.fetch_commons_slds` (Wikimedia Commons, licences in `SOURCES.json`) |
| CLI: batch-convert a folder (no review, no DB) | `gridwright sketch convert [FOLDER] [--out DIR] [--limit N]`, [cli.py:544](../../backend/src/gridwright/cli.py#L544) | `sketch.batch.convert_drawing` per drawing → unreviewed `<name>.nahb` + `<name>.ir.json`; see [20-cli-and-mcp-server.md](20-cli-and-mcp-server.md) |
| Startup wiring | [extensions.py:79](../../backend/src/gridwright/services/extensions.py#L79) | `services.extras["sketches"] = SketchService(services, sketch_store)` |

The router is mounted through [extensions_router.py](../../backend/src/gridwright/api/v1/extensions_router.py) with
the chat and geo routers (see [01-startup-and-configuration.md](01-startup-and-configuration.md)). Every route
resolves the service with `_sketches(services)` ([sketches.py:23](../../backend/src/gridwright/api/v1/sketches.py#L23)),
which raises `DependencyUnavailableError` (503) when the extension is not attached.

## 3. Flow at a glance

### 3.1 Upload, background reading and live polling

```mermaid
sequenceDiagram
    autonumber
    participant Up as SketchUploadComponent
    participant Rev as SketchReviewComponent
    participant API as api/v1/sketches.py
    participant Svc as SketchService
    participant Pre as preprocess.py
    participant Det as VlmDetector (detect.py)
    participant LLM as LLMGateway (role vision)
    participant Geo as geometry.py
    participant Fu as fuse.py
    participant Eq as equipment.py
    participant St as SketchStore
    Up->>API: POST /sketches (multipart file, substation, feeder_name, voltage_kv)
    API->>Svc: create(data, media_type, file_name, ...)
    Svc->>Pre: validate_upload(), page_count()
    Svc->>St: find_job(sha256, page) / save_job(UPLOADED) / put_file("original")
    API->>Svc: start(job.id) (asyncio task)
    API-->>Up: 202 SketchJob
    Up->>Rev: store.sketchJob.set(job.id)
    loop every 700 ms while status is working
        Rev->>API: GET /sketches/{id}
        API->>Svc: view(id) returns job + live (no interpretation)
    end
    Svc->>St: save_job(PREPROCESSING)
    Svc->>Pre: prepare_drawing() = decode_pages() + preprocess()
    Svc->>St: put_file("processed", PNG)
    Svc->>St: save_job(RECOGNISING)
    Svc->>Det: recognise(): detector.detect(gray, catalogue, on_symbol)
    Det->>LLM: chat(role="vision", json_schema, on_text) per tile, in parallel
    LLM-->>Det: streamed JSON (symbols arrive one by one via ArrayItems)
    Svc->>Det: refine_bbox() per symbol
    Svc->>Geo: build_wire_graph(ink, wire_masks(...))
    Svc->>Fu: fuse(detections, wires, catalogue) returns SketchIR
    Svc->>Eq: enrich(ir, library, catalogue, defaults)
    opt GRIDWRIGHT_SKETCH_VERIFY_PASS
        Svc->>Det: review(image, summary) adds REVIEW_NOTE issues
    end
    Svc->>Svc: _preview_stages(): _interpret() + _validate() (report only)
    Svc->>St: add_revision(1, created_by=system), save_job(NEEDS_REVIEW)
    Rev->>API: GET /sketches/{id}
    API->>Svc: view(id): interpret() + validate_sketch() + networks.validate()
    API-->>Rev: SketchView (ir, findings, sld over the drawing, preview GeoJSON, element_map...)
```

### 3.2 Review, correction and approval

```mermaid
sequenceDiagram
    autonumber
    participant Rev as SketchReviewComponent
    participant API as api/v1/sketches.py
    participant Svc as SketchService
    participant Cor as corrections.py
    participant Int as interpret.py
    participant Val as validate.py + NetworkService.validate
    participant St as SketchStore
    participant WS as Store (MemoryStore / PostgresStore)
    Rev->>API: POST /sketches/{id}/corrections {corrections:[...]}
    API->>Svc: correct(id, corrections)
    Svc->>Cor: parse_corrections() + apply_corrections(ir copy)
    Svc->>Svc: enrich_equipment() for changed / missing
    Svc->>St: add_revision(n+1, user), add_corrections(record), save_job(NEEDS_REVIEW)
    Svc->>Svc: view(id)
    API-->>Rev: SketchView (new revision)
    Rev->>API: POST /sketches/{id}/approve {accept_warnings}
    API->>Svc: approve(id, ...)
    Svc->>Int: interpret(ir, feeder_code=next_feeder_code(...))
    Svc->>Val: validate_sketch() + networks.validate(net=...)
    alt errors, or warnings without accept_warnings
        Svc-->>API: ValidationFailedError (422)
    else approvable
        Svc->>WS: save_entity(feeder), save_network(network)
        Svc->>WS: append_commands(CommandRecord op=import_sketch)
        Svc->>Val: networks.validate(trigger="sketch") records validation_run
        Svc->>St: save_job(APPROVED, feeder_code, review_policy)
        API-->>Rev: ApproveResult
        Rev->>Rev: notify, refreshTree(), focusFeeder(code, 'schematic')
    end
```

### 3.3 Job state machine

```mermaid
stateDiagram-v2
    [*] --> uploaded: create()
    uploaded --> preprocessing: process()
    preprocessing --> recognising: detector available
    preprocessing --> failed: decode error / no detector
    recognising --> needs_review: revision saved
    recognising --> failed: VLM error, bad JSON, any exception
    needs_review --> needs_review: correct()
    needs_review --> approved: approve() with 0 errors
    needs_review --> rejected: reject()
    approved --> approved: approve() again (updates the same feeder)
    approved --> needs_review: correct() after approval
    failed --> uploaded: reprocess() ("Try again")
    needs_review --> uploaded: reprocess()
    rejected --> uploaded: reprocess() (API only)
    failed --> [*]
    rejected --> [*]
```

`JobStatus.working` ([store.py:37](../../backend/src/gridwright/sketch/store.py#L37)) is true for `uploaded`,
`preprocessing` and `recognising`. `approve()` and `correct()` accept only `needs_review` and `approved`.
`reject()` refuses `approved`. `reprocess()` refuses `approved` only. `process()` refuses `approved` and `rejected`,
but `reprocess()` first resets the job to `uploaded`, so a rejected job can still be re-read through
`POST /process`. The UI only offers "Try again" for failed jobs.

## 4. Step-by-step walkthrough

### 4.0 Drawings the platform made: exact import through gridwright-vision (2026-11-15)

Before anything is read as a sketch, a drawing is offered to the **gridwright-vision service** (`gridwright-vision/`, run as
`gridwright-vision serve --port 8090`; the backend finds it at `GRIDWRIGHT_VISION_URL`, e.g. `http://127.0.0.1:8090`):

1. The upload panel (`sketch-upload.component.ts`) first posts the file to `POST /api/v1/sketches/exact`
   (`api.importExactSld`; PDFs skip this step). SVG is accepted now, by this route only.
2. `SketchService.import_exact` picks the feeder code (`next_feeder_code`, substation or the placeholder) and calls
   `sketch/vision.py` `read_exact`: `POST {url}/convert` with `reader=exact`. gridwright-vision returns the network and
   the SLD document when the file is a PNG exported by the SLD editor (it carries its diagram), an SVG, or a clean
   render of the symbol catalogue (a screenshot of the editor); otherwise 422 `not_exact`.
3. The feeder is saved at once, with no review: `Feeder` (schematic, draft; name from the form, else the drawing's
   title, else the date and time), the `FeederNetwork`, the `DiagramFile` (source `vision`, revision 0) and a
   history record `import_sld_drawing`. The response (`ExactImport`: code, name, mode embedded/vector/render,
   symbols, devices, warnings) lets the panel refresh the hierarchy, open the feeder alone on the SLD view and say
   how it was read.
4. 422 `not_exact` (a hand drawing, a photo) or 503 (no service configured, or not reachable): the panel goes on
   with the sketch upload below, as before. An SVG that is not a platform drawing gets an error (the sketch reader
   does not read SVG).
5. In the chat, `import_sld_sketch` tries the same first (when `GRIDWRIGHT_VISION_URL` is set) and on success
   refreshes the hierarchy and focuses the new feeder in the Schematic view. Chat photos are resized in the browser,
   which drops a PNG's embedded diagram, so they are read from their pixels.

Measured accuracy of these readers on the platform's 63 feeders: `gridwright-vision/ACCURACY.md` (exports 63/63 exact).

### 4.1 Upload (UI and REST)

1. **Pen button.** The map's tool column button ([map-view.component.ts:70](../../frontend/src/app/features/map/map-view.component.ts#L70))
   sets `WorkspaceStore.sketchUploadOpen` ([workspace.store.ts:39](../../frontend/src/app/core/workspace.store.ts#L39)).
   `App` renders `<app-sketch-upload>` while the signal is true and `<app-sketch-review>` while `sketchJob` is set
   ([app.ts:17](../../frontend/src/app/app.ts#L17)).
2. **`SketchUploadComponent.pick`** ([sketch-upload.component.ts:86](../../frontend/src/app/features/sketch/sketch-upload.component.ts#L86))
   accepts one file from drag-and-drop or the file input. It checks the MIME type against
   `image/png,image/jpeg,image/webp,application/pdf` and the size against `MAX_MB = 15`. It shows an object-URL
   preview for images.
3. **`upload()`** ([sketch-upload.component.ts:97](../../frontend/src/app/features/sketch/sketch-upload.component.ts#L97))
   calls `ApiService.uploadSketch` ([api.service.ts:106](../../frontend/src/app/core/api.service.ts#L106)). This
   builds a `FormData` with `file`, plus `substation`, `feeder_name` and `voltage_kv` when set (the kV field defaults
   to 11). On success it closes the dialog and sets `store.sketchJob(job.id)`, which opens the review panel. On error
   it shows `err.error.detail` (the problem-details `detail`).
4. **`upload` route** ([sketches.py:64](../../backend/src/gridwright/api/v1/sketches.py#L64)) reads at most
   `sketch_max_file_mb` MB + 1 byte. If more arrives, it refuses with 422. It then calls `SketchService.create`. If the
   returned job is new (`revision == 0` and `status.working`), it calls `start(job.id)`. It returns **202** with
   the `SketchJob`.
5. **`SketchService.create`** ([service.py:252](../../backend/src/gridwright/sketch/service.py#L252)):
   - `validate_upload(media_type, data, max_bytes)` ([preprocess.py:43](../../backend/src/gridwright/sketch/preprocess.py#L43))
     sniffs the magic bytes (`\x89PNG`, `\xff\xd8\xff`, `RIFF....WEBP`, `%PDF-`). It refuses empty, oversize and
     unknown files. It refuses a declared type that differs from the content, except `application/octet-stream`
     and the `image/jpg`/`image/pjpeg` aliases. It returns the real media type.
   - It computes the SHA-256. With `reuse=True` (always, today) `store.find_job(sha256, page)` returns the newest
     job for the same file and page that is not `failed` or `rejected`. If one exists, that job is returned
     unchanged. This makes uploads idempotent.
   - `page_count` ([preprocess.py:102](../../backend/src/gridwright/sketch/preprocess.py#L102)) checks that `page`
     exists (PDFs only; images have one page).
   - A `substation_code` is resolved by code, name or alias through `_substation`
     ([service.py:463](../../backend/src/gridwright/sketch/service.py#L463)). An unknown substation raises
     `NotFoundError` (404).
   - It builds a `SketchJob` (uuid4 hex id, status `uploaded`, name trimmed to 200 characters, feeder name to 120),
     then calls `store.save_job(job)` and `store.put_file(job.id, "original", media_type, data)`.
6. **`start(job_id, reprocess=False)`** ([service.py:296](../../backend/src/gridwright/sketch/service.py#L296))
   creates an `asyncio` task for `run()` and keeps a reference in `_tasks` until it ends. The HTTP request returns
   at once.

`POST /sketches/from-attachment` ([sketches.py:93](../../backend/src/gridwright/api/v1/sketches.py#L93)) does the
same with the bytes of a chat attachment (`chat.attachments.get(attachment_id)`). It also stores
`attachment_id` on the job. The bytes are copied into `sketch_file`, because `chat_attachment` rows are deleted with
their thread and do not accept PDFs (ADR 0010).

### 4.2 Processing a job (`run` → `process`)

7. **`run(job_id, reprocess=False, on_progress=None)`** ([service.py:302](../../backend/src/gridwright/sketch/service.py#L302))
   calls `process()`, or `reprocess()` when `reprocess=True`. It never raises. On any exception it builds a
   reason (`exc.message` for `GridPlanError`, else `"TypeName: text"` with a logged stack trace). It marks the
   running live stage as `error` (`Progress.fail`), then saves the job as `failed` with `error=reason`.
8. **`process()`** ([service.py:327](../../backend/src/gridwright/sketch/service.py#L327)):
   1. It refuses jobs that are `approved` or `rejected` (422).
   2. `_new_live(job.id)` ([service.py:227](../../backend/src/gridwright/sketch/service.py#L227)) creates a fresh
      `SketchLive` in the in-memory `OrderedDict` (at most 50 jobs, oldest dropped). It wraps it in a `Progress`
      with the optional chat sink.
   3. It saves status `preprocessing` (clears `error`), then starts stage `preprocess`.
   4. It loads the original with `store.get_file(job.id, "original")` and calls
      `prepare_drawing(data, media_type, job.page)` ([service.py:63](../../backend/src/gridwright/sketch/service.py#L63)).
      This runs `decode_pages` and `preprocess` in worker threads (section 4.3). It stores the cleaned grey image
      as PNG file kind `processed` and records `timings.preprocess_s`. It sets `live.width/height` and finishes the
      stage with the size and the list of steps applied.
   5. `self.detector()` ([service.py:235](../../backend/src/gridwright/sketch/service.py#L235)) builds a
      `VlmDetector(llm, tile_px=settings.sketch_vlm_tile_px, max_tokens=settings.sketch_vlm_max_tokens)` from
      `services.extras["llm"]`. Tests inject a detector instance or a factory instead. With no LLM it starts stage
      `detect` and raises `DependencyUnavailableError("Reading a drawing needs the AI vision model; set
      GRIDWRIGHT_OPENROUTER_API_KEYS")`. `run` stores that as the job's `error`.
   6. It saves status `recognising` and builds a `SketchSource` (file name, type, SHA-256, page, pages, width,
      height, preprocessing steps).
   7. `recognise(prepared, detector, catalogue, source=..., progress=...)` returns `(ir, detections, timings)`
      (section 4.4 to 4.7).
   8. Stage `ratings`: it copies job metadata into `ir.meta` (`feeder_name`, `substation_code`, `voltage_kv`; the
      job's values win over what the model read). It calls `enrich(ir, library, catalogue, networks.defaults)`
      (section 4.9) and finishes with a count of read, suggested and missing values (`_ratings_detail`).
   9. Stage `check`: only when `settings.sketch_verify_pass` is true and the detector is a `VlmDetector`.
      `_check_pass` ([service.py:437](../../backend/src/gridwright/sketch/service.py#L437)) sends a compact summary
      (equipment with boxes and known attributes, connections) and the image to `VlmDetector.review`
      ([detect.py:388](../../backend/src/gridwright/sketch/detect.py#L388)). Each remark becomes an `IrIssue` of kind
      `review_note` ("Second look: ...", severity `error` or `warning`). A `DependencyUnavailableError` adds a note
      to `ir.meta.notes` instead. Otherwise the stage is `skipped`.
   10. `ir.recognition["timings"] = timings`.
   11. `_preview_stages` ([service.py:406](../../backend/src/gridwright/sketch/service.py#L406)) runs stages `build`
       and `validate` once, only to report counts in the live view. It interprets with code
       `job.feeder_code or "SKETCH-<first 8 of id>"` and validates. A `GridPlanError` marks `build` as `error`
       and `validate` as `skipped`. It does not fail the job.
   12. It saves `SketchRevision(number = job.revision + 1, ir, created_by="system", summary=ir.stats())`. It then
       saves the job as `needs_review` with `revision`, `detector`, `model`, `prompt_version`, `usage` and
       `timings`.

### 4.3 Preprocessing (`preprocess.py`, OpenCV)

9. **`decode_pages(data, media_type, max_pages)`** ([preprocess.py:64](../../backend/src/gridwright/sketch/preprocess.py#L64))
   - Images: `cv2.imdecode(..., IMREAD_COLOR)`, which applies the EXIF orientation. An undecodable image raises a
     422.
   - PDFs: `_pdf_pages` ([preprocess.py:74](../../backend/src/gridwright/sketch/preprocess.py#L74)) opens the
     file with `pypdfium2`. It renders up to `max_pages` pages at `min(200/72, 3000/longest side)` scale (200 dpi,
     capped at 3000 px) and converts them to BGR arrays. `prepare_drawing` passes `max_pages=page`, so only the
     pages up to the wanted one are rendered. The module constant `MAX_PDF_PAGES = 5` is only the default.
10. **`preprocess(image) -> Prepared`** ([preprocess.py:130](../../backend/src/gridwright/sketch/preprocess.py#L130)).
    Every step that changed the image is appended to `steps`, so the transformation is traceable.

    | Step | Function | What OpenCV does |
    |---|---|---|
    | Grey | `cv2.cvtColor(BGR2GRAY)` | — |
    | Paper perspective | `_paper_perspective` ([L169](../../backend/src/gridwright/sketch/preprocess.py#L169)) | On an 800 px copy: Gaussian blur, Otsu threshold, largest external contour. If it covers 30–95 % of the image and `approxPolyDP` gives a convex quadrilateral of at least 200×200 px, `warpPerspective` straightens the sheet to a rectangle (white border). |
    | Resize | `_resize` ([L156](../../backend/src/gridwright/sketch/preprocess.py#L156)) | Longest side into [1000, 2400] px (`INTER_AREA` down, `INTER_CUBIC` up). |
    | Lighting | `_flatten_lighting` ([L199](../../backend/src/gridwright/sketch/preprocess.py#L199)) | Background = median blur (21) of a 15 px elliptical dilation. The image is divided by it and normalised to 0..255. This removes shadows and gradients. |
    | Ink mask | `_binarise` ([L207](../../backend/src/gridwright/sketch/preprocess.py#L207)) | Adaptive Gaussian threshold, inverted (ink = 255; block ≈ shorter side / 40, C = 12). Connected components smaller than `max(12, 4e-6 × area)` px are removed (paper grain). A 3×3 close bridges pinholes. |
    | Deskew | `_skew_angle` ([L220](../../backend/src/gridwright/sketch/preprocess.py#L220)) + `_rotate` | `HoughLinesP` on the ink (min length = longest side / 12). Angles are folded onto ±45° and lines within ±15° are kept. The angle is the length-weighted median. When it is at least 0.3°, both grey (white border) and ink (nearest-neighbour) are rotated. |
    | Stroke width | `geometry.stroke_width` ([geometry.py:317](../../backend/src/gridwright/sketch/geometry.py#L317)) | 2 × median ridge distance-transform − 1. Used for every tolerance downstream. |

    `Prepared` ([preprocess.py:115](../../backend/src/gridwright/sketch/preprocess.py#L115)) holds `gray` (for the
    VLM and display), `ink` (for geometry), `steps`, `rotation_deg`, `scale` and `stroke_px`. All IR coordinates
    are pixels of this preprocessed image. The review panel's "Cleaned" view shows the same image.

### 4.4 Symbol and text detection (`detect.py`)

11. **`recognise()`** ([service.py:86](../../backend/src/gridwright/sketch/service.py#L86)) starts stage `detect`
    and calls `detector.detect(prepared.gray, catalogue, on_symbol)`. `on_symbol` appends a `LiveSymbol` to
    `live.symbols` for every symbol as it streams in. It updates the stage detail ("12 found so far: 4 breakers,
    ..." via `tally`). It tells the chat sink at most once every 1.5 s; the panel polls the live state anyway.
12. **The detector seam.** `SymbolDetector` ([detect.py:85](../../backend/src/gridwright/sketch/detect.py#L85)) is
    a `Protocol` with `name` and `async detect(image, catalogue, on_symbol=None) -> DetectionResult`. There are two
    implementations:
    - `StaticDetector` ([detect.py:93](../../backend/src/gridwright/sketch/detect.py#L93)) returns a fixed result
      (tests, evals, re-running fusion on stored detections). It still calls `on_symbol` for each symbol.
    - `VlmDetector` ([detect.py:280](../../backend/src/gridwright/sketch/detect.py#L280)) is the production one. A
      future trained detector (YOLOX / RT-DETR, licence-safe) implements the same protocol.
13. **Tiling.** `VlmDetector.detect` ([detect.py:290](../../backend/src/gridwright/sketch/detect.py#L290)) splits
    the image with `_tiles(w, h, tile_px)` ([detect.py:423](../../backend/src/gridwright/sketch/detect.py#L423)).
    With `tile_px <= 0`, or an image that fits in one tile, there is one tile. Otherwise tiles of `tile_px` overlap
    by `tile_px / 6`. All tiles go to `_detect_one` **in parallel** (`asyncio.gather`). With more than one tile, ids
    get a `t<n>.` prefix (`t2.S5`). Links are renamed, texts, notes and usage merged, and
    `_suppress_duplicates` ([detect.py:464](../../backend/src/gridwright/sketch/detect.py#L464)) runs:
    - Symbols are taken in order of confidence. A later symbol that is `_same_symbol` as a kept one is aliased to it
      (same type and IoU > 0.4, or more than 60 % of the smaller box inside the other).
    - `_same_bar` merges busbar pieces from *different* tiles that are in line and overlap or nearly touch. Their
      boxes are unioned. Two bars in line in the same tile stay separate (bus sections).
    - Links are re-pointed through the aliases. Self-links are dropped.
14. **One VLM call.** `_detect_one` ([detect.py:324](../../backend/src/gridwright/sketch/detect.py#L324)):
    - It JPEG-encodes the tile (`encode_jpeg`, quality 85) as a data URL. The system prompt
      (`_system_prompt`, [detect.py:169](../../backend/src/gridwright/sketch/detect.py#L169)) lists every
      catalogue symbol with its label, description and up to six synonyms, plus the reading rules (tight boxes on
      a 0–1000 grid, every instance, links only where a wire can be followed, "two lines that cross without a dot
      are NOT joined").
    - It calls `llm.chat(messages, role="vision", temperature=0.0, json_schema=_schema(catalogue),
      max_tokens=self.max_tokens, on_text=on_text)`. See [15-llm-gateway.md](15-llm-gateway.md) for role routing
      (`GRIDWRIGHT_LLM_MODEL_VISION`, default the planner model), key rotation and streaming. The strict schema
      (`_schema`, [detect.py:112](../../backend/src/gridwright/sketch/detect.py#L112)) requires `symbols`, `links`,
      `texts`, `feeder_name`, `voltage_kv` and `notes`. It restricts `symbol` to catalogue keys plus `unknown`.
    - **Streaming.** `on_text` feeds the growing reply to `ArrayItems("symbols")`
      ([partial_json.py:15](../../backend/src/gridwright/llm/partial_json.py#L15)). Each symbol object is parsed as
      soon as its closing brace arrives and pushed to `on_symbol` with the tile prefix.
    - **Parsing.** `parse_arguments(response.content)`. When the reply was cut off (`_raw` key) or has no
      `symbols` list, `salvage(content, ("symbols","links","texts"))`
      ([partial_json.py:78](../../backend/src/gridwright/llm/partial_json.py#L78)) keeps every complete item.
      If no symbol survives, it raises `DependencyUnavailableError("The vision model did not return the expected
      JSON")`. Otherwise it adds a note saying symbols further down may be missing; the wording differs when
      `finish_reason == "length"` (low OpenRouter credit lowers the cap).
    - `parse_vlm_result(data, catalogue, w, h, offset)` ([detect.py:226](../../backend/src/gridwright/sketch/detect.py#L226))
      converts each `box` from the 0–1000 grid to tile pixels, then shifts it by the tile offset (`_box`,
      [detect.py:198](../../backend/src/gridwright/sketch/detect.py#L198); boxes under 2 px or with NaN are dropped).
      It de-duplicates ids by appending `'`, maps unknown types to `unknown` and clamps confidences to 0..1. It
      keeps links only between known ids and accepts `voltage_kv` only in (0, 1000). Malformed items are dropped
      rather than failing the call.
    - It sets `result.model` and `result.usage` (token counts) from the response.
15. **Boxes tightened against the ink.** Back in `recognise`, each symbol's box goes through `refine_bbox(ink, box,
    stroke)` ([detect.py:493](../../backend/src/gridwright/sketch/detect.py#L493)). It crops the box plus 25 % + one
    stroke, removes long straight strokes (the wires leaving the symbol) with horizontal and vertical morphological
    opens, and takes the components that intersect the original box. The refined box is accepted only if its area
    ratio is 0.25–2.5, its centre moved at most half the box size, and it still contains the original centre.
    Otherwise the model's box is kept. The live symbols are updated with the tightened boxes.

### 4.5 Text and ratings (`text.py`)

16. **`parse_ratings(text)`** ([text.py:35](../../backend/src/gridwright/sketch/text.py#L35)) pulls electrical values
    out of handwriting with tolerant regexes. Example: `"DT-3 25 KVA 11/0.433 kV"` gives
    `{"name": "DT-3", "kva": 25.0, "kv": 11.0, "kv_secondary": 0.433}`.

    | Key | Pattern examples | Notes |
    |---|---|---|
    | `kvar` | `600 kVAr` | checked before kVA |
    | `kva` | `25 KVA`, `1.6 MVA`, `K.V.A`; `150 kW` | MVA ×1000; kW sets `kva_from_kw` (confidence ×0.8 in fusion) |
    | `kv`, `kv_secondary` | `11/0.433 kV`, `33 kV` | ratio first |
    | `size_sqmm` | `300 sq mm`, `sqmm`, `mm2`, `mm²` | |
    | `rated_a` | `630 A`, `630 AMPS` | searched after removing kVA/kV/sq mm text |
    | `length_m` | `450 m`, `1.2 km`, `MTRS` | km ×1000 |
    | `normal_open` | `NO`, `N/O`, `NOP`, `OPEN` → true; `N/C`, `CLOSED` → false | |
    | `phases` | `1PH`, `3 PHASE`, `1Ø` | |
    | `material` | `AL`, `CU`, `XLPE`, `DOG`, `RABBIT`, `PANTHER` ... | upper-cased |
    | `name` | `DT-3`, `RMU2`, `CB-1A` | first identifier left after removing ratings |

    Nothing is guessed: a key is absent when nothing was written. Text items come only from the VLM today
    (`TextItem.source = "vlm"`); OCR is a slot for later.

### 4.6 Wire geometry (`geometry.py`)

17. **Masks.** `wire_masks(detections, catalogue)` ([fuse.py:112](../../backend/src/gridwright/sketch/fuse.py#L112))
    returns every symbol box except busbars (a bus *is* a wire, so it must stay in the ink), plus every text box.
18. **`build_wire_graph(ink, masks, stroke_px)`** ([geometry.py:326](../../backend/src/gridwright/sketch/geometry.py#L326)),
    run in a worker thread:
    1. Blank each mask expanded by one stroke.
    2. **Skeleton**: `thin` ([geometry.py:114](../../backend/src/gridwright/sketch/geometry.py#L114)) is a
       vectorised Zhang–Suen thinning to a one-pixel skeleton.
    3. **Graph**: `_trace` ([geometry.py:155](../../backend/src/gridwright/sketch/geometry.py#L155)). `_degree` counts
       the 8-neighbours of each skeleton pixel. Pixels of degree ≥ 3 are dilated into clusters, and each cluster is
       one junction `GNode` at its centroid. Degree-1 pixels are `end` nodes. Each node's pixels are collected
       **once** (this replaced a whole-image scan per node: 32 s → 1.8 s on a busy photo). `walk` follows strokes
       from each node to the next node into a `Segment` (pixels as `(y, x)`). Two nodes that touch directly get a
       one-pixel segment. Closed loops get an artificial `bend` node.
    4. **Prune**: `_prune` ([geometry.py:269](../../backend/src/gridwright/sketch/geometry.py#L269)), up to three
       passes. It removes spurs shorter than `2.5 × stroke + 4` that hang on a junction, and isolated specks
       shorter than 1.5 × that.
    5. **Classify junctions** ([geometry.py:361](../../backend/src/gridwright/sketch/geometry.py#L361)). A
       union-find joins segments that are electrically one:

       | Node degree | Rule | Result |
       |---|---|---|
       | 1 | — | `end` (a free stroke end) |
       | 2 | — | `bend`: both segments joined |
       | 3, or any degree with a **dot** | `_has_dot`: distance-transform peak ≥ max(3.5, 1.25 × stroke) in a window around the node | `junction`: all joined; point recorded in `junction_points` |
       | 4, two straight pairs (angle error < 50°) | directions measured `3 × stroke` along each stroke | `crossing`: each straight pair joined, the two lines **not** joined; reported as a `Crossing(kind="crossing")` with confidence ≥ 0.5 |
       | ≥ 4, exactly one straight line through (pairs within 30° of 180°, no two disjoint pairs) | — | `knot`: all joined (a CT coil, an arrester branch or a label on the wire); point in `knot_points` |
       | anything else | — | `ambiguous`: nothing joined; `Crossing(kind="ambiguous", confidence=0.3)` |

    6. **Nets.** Union-find groups become `Net`s ([geometry.py:62](../../backend/src/gridwright/sketch/geometry.py#L62)).
       A net's `ends` are its `end` and `ambiguous` node points, de-duplicated within 1.5 px. Crossings that touch
       more than one net are kept. A `label` raster (net index + 1 per skeleton pixel) supports
       `WireGraph.nearest_net(point, radius, exclude)` ([geometry.py:92](../../backend/src/gridwright/sketch/geometry.py#L92)),
       which the near-miss and junction look-ups use.
19. `recognise` stores the segment polylines (`Segment.polyline`, `approxPolyDP` at stroke/2) in `live.wires`. It
    finishes stage `wires` with segment, net and crossing counts, and starts stage `connect`.

### 4.7 Fusion into the IR (`fuse.py`)

20. **`fuse(detections, wires, catalogue, source, stroke_px)`** ([fuse.py:122](../../backend/src/gridwright/sketch/fuse.py#L122))
    builds a fresh `SketchIR`. Tolerances: `tight = 2 × stroke + 3` (confirmed contact) and
    `loose = 6 × stroke + 8` (proposed contact). Evidence is trusted in this order: geometry, adjacency, then the
    model's links.
    1. **Equipment.** Each detected symbol `i` becomes `Detection D<i>` and `IrEquipment E<i>`: catalogue symbol (or
       `unknown`), `cim_class`, name = model label, attributes from `attributes_from_text(label, text)`
       ([fuse.py:98](../../backend/src/gridwright/sketch/fuse.py#L98), status `read`, confidence 0.9), box and
       confidence. If the label gave no name, a `name` parsed from the text is used. Fixed-terminal symbols get
       terminals `E<i>.T1..Tn` now. Busbars and RMUs (`terminals: many`) get theirs during attachment. An unknown
       symbol adds an `unknown_symbol` **error** issue. A recognised but unmodelled symbol (`platform: none`: earth,
       meter, CT, arrester, VT) adds a resolved `not_modelled` info issue.
    2. **Free text.** `_assign_texts` ([fuse.py:336](../../backend/src/gridwright/sketch/fuse.py#L336)) makes each
       text a `TextItem X<i>`. When the nearest equipment box is within 1.5 × its larger side (minimum 20 px) and the
       text holds ratings, the ratings fill attributes that equipment does not have yet (`setdefault`), and
       `equipment_id` is set on the text.
    3. **Contacts** (only when there is geometry):
       - `_bus_contacts` ([fuse.py:397](../../backend/src/gridwright/sketch/fuse.py#L397)): a busbar is every net
         with a long run (≥ 20 % of the bar, ≥ 4 strokes) inside its padded box. If a two-terminal symbol's centre
         lies inside the bar's box (a bus coupler), only the longest run belongs to this bar.
       - `_contacts` ([fuse.py:359](../../backend/src/gridwright/sketch/fuse.py#L359)): every net end within `loose`
         of a non-bus symbol box is a contact with its distance.
       - `_circuit` ([fuse.py:380](../../backend/src/gridwright/sketch/fuse.py#L380)) keeps only circuit wires: nets
         that touch two or more symbols, or are at least 15 strokes long. A short stroke touching one symbol is its
         label or outline. The kept net ids form `kept`.
    4. **Attach terminals.** `_attach` ([fuse.py:439](../../backend/src/gridwright/sketch/fuse.py#L439)). For each
       equipment, its contacts are grouped per terminal:
       - bus: one terminal `T1`; every net on it joins the same node.
       - RMU: one terminal per touching net, numbered left to right then top to bottom.
       - one-terminal symbols: all contacts on `T1`.
       - two-terminal symbols: `_split_two` ([fuse.py:511](../../backend/src/gridwright/sketch/fuse.py#L511))
         chooses the axis from the box shape (or the spread of the contacts for a square box) and cuts at the
         largest gap. `T1` is left/top. A single wire goes to the terminal on its side. More than two distinct
         nets add an `ambiguous_terminal` **warning**.

       Each contact gives a pending connection `(terminal, "net<k>", status, confidence, "geometry", evidence)`.
       It is **confirmed** (0.95) when the distance is ≤ `tight`, else **proposed** (0.7). A second net on the same
       terminal of a non-bus, non-RMU symbol is downgraded to proposed (≤ 0.65, "several wires reach the same
       terminal"). All nets on one terminal are unioned.
    5. **Automatic joins**, each reported as a *resolved* info issue so the planner can still undo it:
       - `_through_labels` ([fuse.py:533](../../backend/src/gridwright/sketch/fuse.py#L533)): two free ends of
         circuit nets near a text box, roughly in a straight line, with their midpoint inside the box are joined (a
         label written over a wire).
       - `_dangling` ([fuse.py:578](../../backend/src/gridwright/sketch/fuse.py#L578)): a free circuit-wire end
         within `3 × stroke + 4` of another circuit net is joined (pen lift). A gap up to `4 × stroke + 6` is a
         `dangling_wire` **warning** ("join them if they are meant to connect"), reported once per net pair. An end
         with nothing near is a resolved info issue ("open end"). Ends next to a crossing, and ends next to a stray
         non-circuit stroke, are skipped.
    6. **Adjacency.** `_adjacency` ([fuse.py:639](../../backend/src/gridwright/sketch/fuse.py#L639)): two symbols
       whose boxes touch (within `tight / 2`) and each have a free terminal facing the other
       (`_facing_free_terminal`) are joined through a key `adj:<a>:<b>` as **proposed** (0.7, source `adjacency`).
       A busbar terminal that is already used is unioned instead.
    7. **CT pass-through.** `_pass_through` ([fuse.py:683](../../backend/src/gridwright/sketch/fuse.py#L683)): for
       an unmodelled two-terminal symbol (`current_transformer`) with both terminals connected, the two groups are
       unioned. The line continues through the CT.
    8. **Stray strokes.** Nets whose group reaches no kept net are left out and counted in one resolved
       `dangling_wire` info issue ("N strokes reach no symbol ..."). Each geometry `knot_point` on a kept net adds
       a resolved `crossing` info issue ("joined automatically").
    9. **Connectivity nodes.** Each union-find root becomes one `IrConnectivityNode CN<n>`. Its point is the mean of
       the net ends and terminal points in the group. `junction=true` when a geometry junction point lies on it.
       Pending connections become `IrConnection C<n>` (one per terminal/node pair). Kept nets with no terminal still
       get a node. Issue element ids of the form `net:<k>` are rewritten to node ids. Kept segments become
       `Wire W<segment>` overlays with their `node_id`.
    10. **Crossings.** Each geometry crossing between two different nodes becomes an issue. A plain `crossing`
        becomes a **resolved info** `crossing` issue ("treated as not connected"). An `ambiguous` knot becomes an
        **error** `ambiguous_crossing` ("say whether they are joined").
    11. **Model links.** `_model_links` ([fuse.py:721](../../backend/src/gridwright/sketch/fuse.py#L721)) never
        confirms anything:
        - Geometry already shares a node between the two symbols: the evidence "the vision model sees this wire
          too" is added, and a proposed connection's confidence rises to at most 0.85.
        - Free terminals and **no geometry at all**: a proposed connection (confidence ≤ 0.7, source `vlm`) to a new
          node, or to the other symbol's node.
        - Free terminals but the geometry disagrees: a proposed connection with confidence `min(0.6 × c, 0.5)`, plus
          a `model_disagrees` **warning**.
21. `recognise` finishes stage `connect` with node and connection counts by status and the number of open issues.
    It returns `(ir, detections, {"detect_s", "fuse_s"})`.

### 4.8 The symbol catalogue (`catalogue.py` + `symbols.yaml`)

22. `builtin_catalogue()` ([catalogue.py:99](../../backend/src/gridwright/sketch/catalogue.py#L99), cached) loads
    [symbols.yaml](../../backend/src/gridwright/sketch/symbols.yaml) (version `2026.10.2`, 20 symbols) into a
    frozen `Catalogue` of `Symbol`s ([catalogue.py:33](../../backend/src/gridwright/sketch/catalogue.py#L33)). Each
    has `label`, `cim_class`, `platform`, `terminals` (1, 2 or `many`), `required` attributes, `synonyms` and
    `description`. Derived properties: `multi_terminal`, `terminal_count`, `series` (2 terminals), `conductor`
    (cable / overhead line), `modelled` (`platform != "none"`). `Catalogue.match_word` finds the longest synonym in
    a text (available for callers; the VLM gets the synonyms in its prompt).

    | Key | CIM class | Platform | Terminals | Required |
    |---|---|---|---|---|
    | source | EnergySource | source | 1 | kv |
    | busbar | BusbarSection | bus | many | — |
    | breaker, disconnector, load_break_switch, fuse, recloser, sectionaliser | Breaker, Disconnector, LoadBreakSwitch, Fuse, Recloser, Sectionaliser | breaker / switch / switch / fuse / recloser / sectionalizer | 2 | equipment_id |
    | transformer | PowerTransformer | transformer | 2 | equipment_id |
    | cable, overhead_line | ACLineSegment | cable / overhead_line | 2 | equipment_id, length_m |
    | load | EnergyConsumer | spot_load | 1 | kva |
    | capacitor | LinearShuntCompensator | shunt_capacitor | 1 | equipment_id |
    | generator | SynchronousMachine | generator | 1 | kva |
    | rmu | LoadBreakSwitch | rmu | many | equipment_id |
    | earth, meter, surge_arrester, voltage_transformer | Ground, Meter, SurgeArrester, PotentialTransformer | none | 1 | — |
    | current_transformer | CurrentTransformer | none | 2 (passes the line through) | — |

    `GET /sketches/catalogue` returns the whole list for the review panel's type dropdown.

### 4.9 Library matching (`equipment.py`)

23. **`enrich(ir, library, catalogue, defaults)`** ([equipment.py:219](../../backend/src/gridwright/sketch/equipment.py#L219))
    calls `enrich_equipment` ([equipment.py:148](../../backend/src/gridwright/sketch/equipment.py#L148)) for every
    equipment. `defaults` is `NetworkService.defaults` (the utility's typical item per role). Rules:
    - `equipment_id` is (re)computed only when absent, `suggested` or `missing`. `read` and `user` values are never
      overwritten.
    - Platform → `EquipmentType` and default role key via `PLATFORM_EQUIPMENT`
      ([equipment.py:20](../../backend/src/gridwright/sketch/equipment.py#L20)). Candidates exclude placeholder
      items.
    - Matchers: `_match_transformer` (written kVA; phases from the text, or inferred from 6.35 kV / < 0.3 kV
      secondary → 1-phase and ≥ 10 kV → 3-phase; exact kVA, else nearest), `_match_conductor` (library id contains
      the written size, with bonuses for material and phases), `_match_rated` (exact amps, else the smallest item
      above).
    - The result is `read` when the match is unique and exact ("only library item matching '25 kVA'"), and
      `suggested` (0.75) when it is the closest of several. It is `missing` when `_too_far`: more than
      `MAX_RATING_MISMATCH = 25 %` off the written kVA/amps, or a switch rated more than 4 × the written amps.
      With nothing written, the typical item (`defaults[key]`, then `FALLBACK_DEFAULTS`, then the first usable item)
      is `suggested` (0.5). An empty library category gives `missing`.
    - A source without a read/user `kv` gets a `suggested` kV: the sheet's voltage, else 11 kV.
    - Every other `required` key that is still absent becomes `missing` with a reason ("write the length of this
      line or cable", "write the load (kVA or kW)"). **Lengths and load kVA are never suggested.**

### 4.10 IR → network (`interpret.py`)

24. **`interpret(ir, catalogue, feeder_code, feeder_name, substation, voltage_kv)`** ([interpret.py:376](../../backend/src/gridwright/sketch/interpret.py#L376))
    is pure and deterministic. kV = argument, else `ir.meta.voltage_kv`, else the substation's secondary voltage,
    else 11. `_Interpreter.run` ([interpret.py:168](../../backend/src/gridwright/sketch/interpret.py#L168)):
    1. `_plan_nodes` ([interpret.py:124](../../backend/src/gridwright/sketch/interpret.py#L124)): each terminal's
       best **active** connection (`SketchIR.terminal_nodes`: confirmed before proposed, then higher confidence)
       maps its connectivity node to platform node `<code>:<CN id>`. A terminal without an active connection gets
       its own node `<code>:<terminal id>` (an open end). Ambiguous and rejected connections never enter the
       network. Positions are the node or terminal point × `SCHEMATIC_PER_PX = 0.5`. Nodes with no point (joined
       only by the model) use the mean of their equipment box centres. Positions are not stored on the nodes: they
       are returned as [`InterpretResult.positions`](../../backend/src/gridwright/sketch/interpret.py#L84) and become
       the SLD document (4.11a).
    2. Classify equipment (unknown and unmodelled symbols are skipped):
       - source → candidate head;
       - bus → its node gets the label `BUS <name>`;
       - RMU → a new bus node `<code>:<E>.bus` plus one switch edge per connected way (`rmu_way` attribute);
       - two-terminal platform types → a series edge. When both ends sit on one node, the second end gets its own
         node and an assumption is recorded ("its second end is left open");
       - load, capacitor, generator → a shunt on their node.
    3. **Head.** The first source's node. More than one source adds an assumption. With no source, the head is the
       first labelled node among the candidates (else the first candidate, else `<code>:HEAD`), with the assumption
       "No source drawn ...". It applies `AddNode` for the head and `SetSource` (substation's first source equipment,
       `kvll` from the source's `kv` attribute, else the feeder kV).
    4. **Orientation.** Breadth-first search from the head over the edges gives each edge its from → to direction.
       Unreached edges keep the drawn order.
    5. `_series` ([interpret.py:294](../../backend/src/gridwright/sketch/interpret.py#L294)) applies
       `AddNode`×2, `AddSection` (phase A when `phases == 1`, with an assumption; else ABC) and `AddDevice`.
       Conductors sit in the `BODY` with `length_m`. A transformer sits at the `TO` end. Breakers, switches, fuses,
       reclosers and sectionalisers sit at the `FROM` end, `OPEN` when `normal_open` is true. Device ids use the
       prefixes CB/SW/FU/RC/SC/DT with counters.
    6. `_shunt` ([interpret.py:335](../../backend/src/gridwright/sketch/interpret.py#L335)) adds a short section
       to a node `<code>:<E>.n`. A capacitor becomes `SHUNT_CAPACITOR` (with `kvar`). A load becomes a `SPOT_LOAD`
       plus a `CustomerLoad` (`kva` or 0, MIX, pf 95 %). A generator becomes a `SPOT_LOAD` with
       `attributes.der = {"type": "generator", "kva": ...}`.
    7. Every device carries `attributes.sketch_ref = <IR equipment id>`. It also carries `attributes.cim_type`
       when the IR CIM class differs from the platform type's (for example `Disconnector` on a `switch`), so the
       CIM view stays faithful.
    8. Returns `InterpretResult` ([interpret.py:78](../../backend/src/gridwright/sketch/interpret.py#L78)): a
       `Feeder` (schematic mode, draft, substation code or `UNASSIGNED`), the `FeederNetwork` built by
       `domain.commands.Editor`, the command list, `element_map` (IR equipment id → `node:`/`section:` refs and
       device uids), `node_map` (CN id → platform node id), `assumptions` and `bill_of_quantities`.

### 4.11 Viewing a revision (`view`)

25. **`view(job_id, revision=None)`** ([service.py:502](../../backend/src/gridwright/sketch/service.py#L502)):
    - Image URLs: `original` always. `processed` once the live state knows the size, or once a revision exists.
    - While `job.revision == 0` or the job is working, it returns only `job`, `revision`, `images` and `live`. This
      cheap path is what the panel polls.
    - Otherwise it loads the revision (latest by default) and interprets it with code
      `job.feeder_code or "SKETCH-<id8>"`. It calls `_validate` ([service.py:490](../../backend/src/gridwright/sketch/service.py#L490)):
      `validate_sketch(ir, ...)` with the active rule book and `networks.params` (nominal kV set to the feeder
      voltage), plus `networks.validate(code, net=..., feeder=...)`. That runs every feeder rule on the proposed
      network without saving it (see [11-validation-and-rulebook.md](11-validation-and-rulebook.md)).
    - If interpretation or validation raises a `GridPlanError`, it returns the IR with one synthetic finding
      `SKETCH-INTERPRET` (error, "Network could not be built"). It **never** returns a 422 here, so the planner can
      still correct the IR.
    - The result is a `SketchView` ([service.py:176](../../backend/src/gridwright/sketch/service.py#L176)) with
      `findings`, `counts` per severity, `can_approve` (zero errors and status `needs_review` or `approved`),
      `needs_warning_acceptance` (warnings > 0), `sld` (the proposed single-line diagram laid over the processed
      image, 4.11a) with `sld_info` (labels and states), `preview` (schematic GeoJSON at the SLD node positions,
      `feeder_to_geojson(network, View.SCHEMATIC, diagram=sld)`), `summary`, `assumptions`, `bill_of_quantities`,
      `element_map`, `node_map`, `images` and `live`.

### 4.11a The proposed SLD over the drawing (`diagram.py`)

[`sketch_diagram(ir, result, catalogue, job_id)`](../../backend/src/gridwright/sketch/diagram.py#L33) builds the SLD
document ([24](24-sld-diagram.md)) in the frame of the processed image (× 0.5): each device's symbol at its IR box
(via `attributes.sketch_ref`; between its drawn terminals for two-terminal symbols; RMU ways left to the layout),
the source symbol, busbar and RMU boxes as busbars, `InterpretResult.positions` as junctions and IR wire polylines as
routes. [`diagram_from_geometry`](../../backend/src/gridwright/sld/geometry.py#L161) turns symbols to face their
wires, scales them to the drawn size and fills in anything without a position. The underlay is
`/api/v1/sketches/{id}/files/processed` at scale 0.5, so the digital SLD lies exactly over the drawing. This view
exists only in the review (`SketchView.sld`), where the planner corrects the reading; the approved feeder's SLD is
the automatic layout (step 31). The batch converter writes the same diagram (without underlay) into its `.nahb`.

### 4.12 Sketch rules (`validate.py`)

26. **`validate_sketch(ir, catalogue, feeder_code, rulebook, params)`** ([validate.py:30](../../backend/src/gridwright/sketch/validate.py#L30))
    runs the six checks for rules that exist and are enabled in the effective rule book (scope `sketch`,
    [rulebook.yaml:732](../../backend/src/gridwright/rules/rulebook.yaml#L732)). A check yields `None` to use the
    rule's operator-set severity, or a fixed `WARNING`. Element ids are prefixed `sketch:`.

    | Rule | Check | Fires as |
    |---|---|---|
    | SKETCH-001 | `_open_issues`: every unresolved IR issue; plus every connection with status `ambiguous` | rule severity for `error` issues and ambiguous connections; WARNING for `warning` issues; `info` issues never |
    | SKETCH-002 | `_proposed`: every `proposed` connection | rule severity below `params.sketch_min_confidence` (default 0.6, [rules/base.py:78](../../backend/src/gridwright/rules/base.py#L78)); WARNING above |
    | SKETCH-003 | `_ratings`: each `required` key of modelled symbols | rule severity when missing or unknown; WARNING when `suggested` |
    | SKETCH-004 | `_symbols`: symbol not in the catalogue | rule severity |
    | SKETCH-005 | `_islands`: breadth-first search from every source over active connections (open switches are traversed); modelled equipment not reached and not `intended_isolated` | rule severity; silent when there is no source (SKETCH-006 reports that) |
    | SKETCH-006 | `_source`: zero or more than one source | rule severity |

    All six are `error` in the built-in rule book.

### 4.13 Corrections (`corrections.py`)

27. **UI.** Every inspector action calls `SketchReviewComponent.correct(corrections)`
    ([sketch-review.component.ts:324](../../frontend/src/app/features/sketch/sketch-review.component.ts#L324)).
    This posts `{corrections}` through `ApiService.correctSketch`
    ([api.service.ts:124](../../frontend/src/app/core/api.service.ts#L124)) and replaces `view` with the returned
    `SketchView`. While a request runs, `busy` blocks further corrections.
28. **Route.** The `Corrections` body ([sketches.py:38](../../backend/src/gridwright/api/v1/sketches.py#L38)) takes
    1–200 raw dicts.
29. **`SketchService.correct`** ([service.py:548](../../backend/src/gridwright/sketch/service.py#L548)):
    - Only `needs_review` or `approved` jobs; an empty list is refused.
    - `parse_corrections` ([corrections.py:135](../../backend/src/gridwright/sketch/corrections.py#L135))
      validates against the discriminated union `Correction` (field `op`; every op model has `extra="forbid"`).
    - `apply_corrections(current.ir, ops, catalogue)` ([corrections.py:333](../../backend/src/gridwright/sketch/corrections.py#L333))
      applies the batch to a **deep copy**. A failing op raises `ValidationFailedError("Correction <i> (<op>)
      failed: ...", details={"index": i})`, and the whole batch is discarded. It returns the new IR and the set of
      equipment whose derived attributes must be recomputed.
    - It calls `enrich_equipment` again for changed equipment and for any equipment that still has a `missing`
      attribute.
    - It stores `SketchRevision(number+1, created_by="user")`, a `CorrectionRecord` (the ops as JSON, actor) and
      the job (`revision`, status back to `needs_review`, also after an approval). It returns `view()`.

    | `op` | Fields | Effect in `_Applier.apply` ([corrections.py:218](../../backend/src/gridwright/sketch/corrections.py#L218)) |
    |---|---|---|
    | `set_symbol` | `equipment_id`, `symbol` | Changes type and CIM class. Drops a non-user `equipment_id`. Syncs terminals (extra ones released). Resolves its `unknown_symbol` issues. |
    | `set_attribute` | `equipment_id`, `key`, `value` | `name` sets the name. Any other key stores `status=user` (or `missing` when `value` is null). A rating input (`kva`, `kv`, `kv_secondary`, `size_sqmm`, `rated_a`, `material`, `phases`) drops a non-user `equipment_id` so it is re-matched. |
    | `accept_suggestions` | `equipment_ids?` (all when omitted) | Every known `suggested` attribute becomes `user` ("accepted suggestion (...)"). |
    | `auto_complete` | `length_m` (50), `load_kva` (25) | Settles the review with stated assumptions: transformer `equipment_id`s that are accepted suggestions (not typed) are dropped for re-matching; proposed connections confirmed; per terminal without an active connection the likeliest `ambiguous` one confirmed, the other ambiguous ones rejected; open issues resolved "accepted as read (auto-complete)"; missing `length_m` / `kva` / `kv` set to the assumed values (`user`, reason "assumed ... (auto-complete)", confidence 0.3); suggestions accepted; `establish_source`: when busbars carry written voltages and none is the entered feeder voltage, `meta.voltage_kv` becomes the lowest busbar voltage; extra sources are removed (the one nearest the feeder voltage, then top-most, stays); with no source, one is added on the top-most busbar at the feeder voltage (else the top-most free terminal), and then everything above the feeder voltage and whatever hangs only on it is removed as upstream (a drawn source is trusted, so this step is skipped then); `unshort`: a two-terminal device read with both ends on one node is repaired (a switching device on the source's node is put in series, the source keeping that node and everything else moving to its other end; any other device has the end drawn farther from the node freed); then `join_islands`: while equipment is cut off from the source, the shortest gap on the drawing between a cut-off terminal (its node, or the terminal) and a connected node is joined (merge or connect), one join per round, each noted in `ir.meta.notes`; `align_source`: a source drawn at another voltage (e.g. 66 kV with an 11 kV secondary) is set to the feeder voltage (CIM-008); `open_loops`: union-find over the two-terminal devices, lines first and switching devices last, so each loop-closing device is a switch where possible: it gets `normal_open` (else one end of the closing device is freed) (TOPO-003); `protect_transformers`: a fuse is inserted on the supply side (fewer devices from the source) of every transformer whose supply node holds anything besides one fuse / breaker / recloser (PROT-002). `SketchService.correct` then re-enriches with `assume=True` (the closest library item even beyond the 25 % rating tolerance; transformers only from items whose primary voltage suits the feeder, `missing` when the library has none), accepts those, and `leave_out_unbuildable` removes equipment whose type has no library item and anything still unreached, with a note each. |
    | `set_connection` | `connection_id`, `status` `confirmed`\|`rejected` | Confirm: other connections of that terminal are rejected; this one becomes confirmed at 1.0. Reject: status `rejected`. |
    | `connect` | `terminal_id` + `node_id` or `other_terminal_id` | New confirmed `user` connection (old ones rejected). To a terminal: joins its node, or creates a new node for both. |
    | `disconnect` | `terminal_id` | All its connections rejected. |
    | `merge_nodes` | `node_ids` (≥ 2) | Connections and wires move to the first node, which becomes a junction. Issues that only referenced these nodes are resolved ("joined by the planner"). |
    | `resolve_issue` | `issue_id`, `join?`, `note?` | `join: true` merges the issue's nodes. The issue is resolved with resolution "joined" / "kept apart" / "reviewed" (or the note). |
    | `mark_intended` | `equipment_id`, `intended` | Sets `intended_isolated` (silences SKETCH-005). |
    | `add_equipment` | `symbol`, `name?`, `bbox?`, `attributes` | New `E<n>` with user attributes and catalogue terminals. |
    | `remove_equipment` | `equipment_id` | Removes it and its connections. Its open issues are resolved ("equipment removed"). |
    | `set_meta` | `feeder_name?`, `substation_code?`, `voltage_kv?` | Only the fields actually sent (`model_fields_set`). |

### 4.14 Approval (`approve`)

30. **UI.** The footer button is enabled by `canApprove`
    ([sketch-review.component.ts:238](../../frontend/src/app/features/sketch/sketch-review.component.ts#L238)):
    `view.can_approve`, and when there are warnings, the "I have checked the N warnings" box. `approve()`
    ([sketch-review.component.ts:494](../../frontend/src/app/features/sketch/sketch-review.component.ts#L494))
    posts `{accept_warnings}`. On success it notifies "Feeder X created from the drawing", closes the
    panel, refreshes the hierarchy tree and focuses the feeder in the schematic view
    (`store.focusFeeder(code, 'schematic')`).
31. **`SketchService.approve(job_id, accept_warnings, actor)`** ([service.py:631](../../backend/src/gridwright/sketch/service.py#L631)):
    1. Status must be `needs_review` or `approved`. It loads the latest revision.
    2. **Replace or create.** `replaced` is true when the job already has a `feeder_code` that still exists in the
       hierarchy. Re-approving updates that feeder and never creates a second one. A feeder created by anything
       else is never overwritten.
    3. **Substation.** It resolves `ir.meta.substation_code` or `job.substation_code`. If neither resolves, it uses
       the placeholder substation (`hierarchy.ensure_placeholder(SUBSTATION)`, code `UNASSIGNED`).
    4. **Code.** For a new feeder: `next_feeder_code(prefix, existing_codes, kv)`. The prefix is the first six
       alphanumerics of the substation code, or `FDR` for `UNASSIGNED`. See
       [08-feeder-design-and-builder.md](08-feeder-design-and-builder.md).
    5. `interpret(...)` with that code, then `_validate`. Any error finding raises 422
       `"N error(s) must be resolved before approval"` with up to 20 errors in `details`. Warnings without
       `accept_warnings` raise 422 `"N warning(s): review them and approve with accept_warnings"`.
    6. **SLD.** The feeder's single-line diagram is always `auto_layout(network)` (a clean SLD, source `auto`, no
       underlay); the drawing and the SLD over it stay in the review ([24](24-sld-diagram.md)).
    7. When replacing, it keeps the previous feeder's `status` and `name`.
    8. **Writes** (through the main `Store` port, see [03-persistence-store-and-database.md](03-persistence-store-and-database.md)):
       `save_entity(feeder)`, `save_network(network)`, `save_diagram(diagram)` (revision after the previous diagram
       when re-approving), and `append_commands(CommandRecord(feeder_code, thread_id,
       actor, summary="Imported|Re-approved hand-drawn SLD <file> (sketch <id8>, revision <n>)",
       commands=[{"op": "import_sketch", "job", "revision", "file"}]))`. The network is written whole; the
       individual `AddNode`/`AddSection`/`AddDevice` commands of the interpreter are not stored. Undo refuses a
       record whose first op is `import_sketch` ([network_service.py:126](../../backend/src/gridwright/services/network_service.py#L126)):
       "delete the feeder instead". Edits after approval are ordinary edit commands with undo
       ([06-network-editing-and-undo.md](06-network-editing-and-undo.md)).
    9. `networks.validate(code, net, feeder, trigger="sketch", actor, thread_id)` records a validation run (feeder
       rules only; the sketch rules were checked in step 5).
    10. The review policy `{accept_warnings, warnings, errors: 0, revision, approved_by, rulebook_version,
        warning_rules}` is saved on the job with status `approved` and `feeder_code`.
    11. It returns `ApproveResult {job, feeder, summary, validation, replaced}`.
32. **`reject`** ([service.py:674](../../backend/src/gridwright/sketch/service.py#L674)) sets `rejected` and
    `review_policy = {"rejected_by": actor}`. It refuses approved jobs ("delete its feeder instead"). The UI asks
    for confirmation ("Discard this drawing? Nothing has been created from it.").

### 4.15 Re-reading (`reprocess`)

33. `POST /sketches/{id}/process` starts `run(reprocess=True)` unless the job is working. It returns the job
    as it was. **`reprocess`** ([service.py:682](../../backend/src/gridwright/sketch/service.py#L682)) refuses
    approved jobs, resets the status to `uploaded`, runs `process()` (a new system revision), then replays every
    stored correction batch through `correct(..., actor="replay:<actor>")`. A batch whose ids no longer exist is
    skipped (counted in a log line). The panel's "Try again" button calls this and then reloads
    ([sketch-review.component.ts:497](../../frontend/src/app/features/sketch/sketch-review.component.ts#L497)).

### 4.16 Live progress (`live.py`)

34. `SketchLive` ([live.py:47](../../backend/src/gridwright/sketch/live.py#L47)) holds eight `LiveStage`s in the
    order of `STAGES` ([live.py:19](../../backend/src/gridwright/sketch/live.py#L19)): `preprocess`, `detect`,
    `wires`, `connect`, `ratings`, `check`, `build`, `validate`. Each has a label, status
    (`pending|running|done|skipped|error`), a plain-language detail and seconds. It also holds `width`/`height`,
    the streamed `symbols` and the traced `wires`. `Progress` ([live.py:64](../../backend/src/gridwright/sketch/live.py#L64))
    mutates it with `start`/`note`/`finish`/`fail` and calls the optional sink with a copy of the stage.
35. The live state lives only in the memory of the process that reads the drawing. `SketchService._live` keeps it
    for at most 50 jobs. It is not persisted, so after a restart or on another worker `live` is `null`.
36. **Delivery.** There is no separate streaming endpoint for sketches:
    - **Panel:** it polls `GET /sketches/{id}` every 700 ms while the status is working. `view()` returns `live`
      cheaply, without interpretation.
    - **Chat:** the tool passes an `on_progress` sink. Each stage change becomes an SSE `progress` event
      `{tool, agent, key: stage.key, text}` through `ToolContext.progress`
      ([tools.py:66](../../backend/src/gridwright/agents/tools.py#L66)); the same key replaces the line. A running stage
      also emits a `status` event with its label. See [12-chat-turn-end-to-end.md](12-chat-turn-end-to-end.md).

### 4.17 Chat path (`import_sld_sketch`)

37. The user attaches a photo (stored by `AttachmentStore`, see
    [13-approvals-threads-and-attachments.md](13-approvals-threads-and-attachments.md)) and asks to convert it. The
    supervisor prompt ([prompts.py:36](../../backend/src/gridwright/agents/prompts.py#L36)) tells the planner to call
    `import_sld_sketch` itself and not to describe the network from the photo. The tool is in `SUPERVISOR_TOOLS`
    ([prompts.py:122](../../backend/src/gridwright/agents/prompts.py#L122)).
38. **`import_sld_sketch(ctx, SketchArgs)`** ([tools.py:1000](../../backend/src/gridwright/agents/tools.py#L1000)).
    Arguments: `attachment_id?`, `substation?`, `feeder_name?`, `voltage_kv?`.
    1. It collects the photos of the user messages in this thread. The model tends to invent ids such as `img-0`,
       so it accepts an id **or name** of one of those photos, and otherwise takes the latest photo. With no photo
       it returns `{"error": "No photo in this conversation: ask the user to attach the drawing"}`.
    2. It loads the bytes (`chat.attachments.get`). It resolves `substation`; an unknown one becomes a note, not
       an error.
    3. `sketches.create(..., attachment_id, actor="agent", thread_id=thread.id)`.
    4. `ctx.act({"type": "open_sketch", "sketch": job.id})` ([tools.py:1033](../../backend/src/gridwright/agents/tools.py#L1033))
       emits an SSE `action` event **before** reading. The browser's `ChatService` passes it to
       `WorkspaceStore.applyActions`, whose `open_sketch` case sets `sketchJob`
       ([workspace.store.ts:229](../../frontend/src/app/core/workspace.store.ts#L229)). The review panel opens and
       polls the live reading while the chat shows the progress lines.
    5. For a new job (`revision == 0`) it awaits `sketches.run(job.id, on_progress=...)` **inline**, not in a
       background task. For a job that was already read it only adds a progress line.
    6. A failed job returns `{"error": "The drawing could not be read: <reason>", "sketch": id}`. Otherwise it
       returns `{sketch, status, feeder_name, equipment, connections, summary, counts, can_approve, findings (≤ 12,
       errors first), more, notes, next}`.
39. The result is narrated by `narrate.summarise` ([narrate.py:137](../../backend/src/gridwright/agents/narrate.py#L137)):
    "Read N symbols; ... to resolve and ... to check in the review panel". The generative UI card
    `UiBuilder._import_sld_sketch` ([genui/__init__.py:184](../../backend/src/gridwright/agents/genui/__init__.py#L184))
    shows Symbols / Connections / To resolve / To check metrics, non-info findings and a callout. See
    [16-generative-ui-openui.md](16-generative-ui-openui.md).
40. **Without LLM keys** the rule-based planner cannot see photos. The chat replies with the generic
    `PHOTOS_NEED_LLM` text ([agents/service.py:43](../../backend/src/gridwright/agents/service.py#L43)); the tool is
    never called. A REST upload without keys fails during processing with the "needs the AI vision model" reason.

### 4.18 Review panel (frontend)

41. **Loading.** An `effect` in the constructor
    ([sketch-review.component.ts:233](../../frontend/src/app/features/sketch/sketch-review.component.ts#L233))
    watches `store.sketchJob`. On a new id it resets the selection, the warning acceptance and the reveal state,
    then calls `load(id, true)`. It also fetches the catalogue once. `load`
    ([L254](../../frontend/src/app/features/sketch/sketch-review.component.ts#L254)) gets the `SketchView`. It
    ignores responses for a job that is no longer selected. It re-polls after 700 ms while the status is in
    `WORKING`. When a reading it watched finishes with a preview, it starts `reveal()`: the system SLD "grows"
    outward from the source over `REVEAL_MS = 2600` ms by distance from the head node.
42. **Live view** ([sketch-review.component.html:39](../../frontend/src/app/features/sketch/sketch-review.component.html#L39)),
    shown while working, or when the job failed before an IR existed: the cleaned image in an SVG with the streamed
    symbol boxes and labels, a scan bar while `detect` runs, and animated wire polylines. Beside it, the stage
    checklist with details, durations and, on failure, the error with "Try again" and "Close".
43. **Review body** ([L104](../../frontend/src/app/features/sketch/sketch-review.component.html#L104)), in three
    panes (`pane` signal: drawing, side by side, system SLD):
    - **Drawing pane**: the cleaned or original image (`imageKind`). Overlays:
      - wires coloured per node (`nodeColour` hashes the node id to a hue);
      - connection lines terminal → node, styled by status (`conn confirmed|proposed|ambiguous`; rejected ones
        hidden);
      - equipment boxes coloured by their worst finding (`severityOf`, `boxClass`);
      - terminal dots, with `free` for terminals without an active connection;
      - node circles (`junction` class);
      - red or amber rings on nodes of open issues.

      Clicking a box, wire, node or terminal calls `select()`
      ([L342](../../frontend/src/app/features/sketch/sketch-review.component.ts#L342)). In connect mode (after
      "Connect..." on a terminal), clicking a node sends `connect {terminal_id, node_id}` and clicking a terminal
      sends `connect {terminal_id, other_terminal_id}`. Escape cancels connect mode, then the selection.
    - **System SLD pane**: a read-only `<sld-viewer>` (the SLD editor library's viewer, `@defer`-loaded,
      `data-testid=sketch-sld-viewer`) draws `view.sld` — an SLD document 2.0 ([24](24-sld-diagram.md)) whose
      `meta.gridplan.underlay` is the processed drawing, shown beneath it at 45 % opacity in the "System SLD" pane
      (30 % side by side). Clicking an element or wire calls `pickSld()`, which maps the item's `ref` (device uid,
      `section:` or `node:`) back to an IR id through `refToEquipment` (built from `element_map` and `node_map`);
      the viewer's `highlightIds` show the selected refs. Selecting IR equipment highlights its platform refs (`selectedRefs`), so the
      selection is linked between the panes.
    - **Inspector**:
      - *Equipment*: type `<select>` (`set_symbol`), name (`set_attribute name`), an attribute table with
        status badges (`read`/`suggested`/`user`/`missing`) and reasons. `setAttribute` turns numeric text into
        numbers and `normal_open` into a boolean. Below it: an Accept button per suggestion, terminal rows (node
        link, status and confidence, Confirm / Reject for proposed, Disconnect otherwise, the evidence, Connect...),
        the issues with "Mark reviewed", "Intentionally disconnected" (`mark_intended`) and "Remove from the
        sketch".
      - *Node*: its connections and issues. A multi-node issue offers "They are joined" / "Not joined"
        (`resolve_issue` with `join`).
      - *Nothing selected*: feeder name, substation and kV (`set_meta`), "Accept N suggestions" (shown only while
        `suggestionCount()` > 0, i.e. some attribute is `suggested` with a value; missing values must be typed), the findings list
        (errors first; info hidden; clicking jumps to `targetOf(f)`, which resolves `sketch:` refs to equipment,
        nodes, a connection's equipment or an issue's first element), assumptions, and the "Line crossings and
        loose ends" list.
    - **Footer**: CIM XML download link, the warning acceptance checkbox, Discard (hidden once
      approved), and Approve, labelled "Update feeder X" when the job already has a feeder.
44. **Pan and zoom.** `PanZoom` ([pan-zoom.ts:6](../../frontend/src/app/features/sketch/pan-zoom.ts#L6)) keeps an
    SVG `viewBox` signal per pane. `wheel` zooms around the pointer by e^(±0.15), limited between 1/40 and 4× the home
    width. `down`/`move`/`up` drag-pan once the pointer has moved 4 px. `dragged` makes `select()` ignore the click
    that ends a drag. `reset(box)` sets the home box (the image size, or the SLD bounds plus 6 % padding).

### 4.19 Evaluation (`evaluate.py`, `gridwright sketch eval`)

45. `load_dataset(folder)` ([evaluate.py:145](../../backend/src/gridwright/sketch/evaluate.py#L145)) pairs each
    `<name>.golden.json` with `<name>.png|jpg|jpeg|webp|pdf`. A `Golden` has symbols (`id`, `symbol`, `box` in
    *preprocessed* pixels) and `connections` (pairs of golden ids that are wired together).
46. `sketch_eval` ([cli.py:497](../../backend/src/gridwright/cli.py#L497)) builds the `VlmDetector` (it needs
    `GRIDWRIGHT_OPENROUTER_API_KEYS` or `GRIDWRIGHT_HUGGINGFACE_API_KEYS`). For each drawing it runs
    `prepare_drawing` + `recognise` (no library matching, nothing stored), then `score(golden, ir, name)`
    ([evaluate.py:124](../../backend/src/gridwright/sketch/evaluate.py#L124)):
    - `_match_symbols`: greedy one-to-one matching by IoU ≥ 0.5 with the same type;
    - `_connected_pairs`: pairs of equipment that share a connectivity node through their best active connections;
    - symbol precision = matched / found, recall = matched / true;
    - connection precision = matched pairs / found pairs among matched symbols, recall = matched / true;
    - counts of confirmed and proposed connections and of open issues.

    It prints one JSON line per drawing and a `total` line (`Score.add`). An empty ratio counts as 1.0.
    `gridwright sketch read FILE` prints the stats, equipment and open issues of one drawing, and with `--out` writes
    the IR as JSON.

## 5. Data contracts

### 5.1 `POST /api/v1/sketches` (multipart) → 202 `SketchJob`

Form fields: `file` (required), `substation`, `feeder_name`, `voltage_kv` (0 < kV ≤ 800), `page` (1–50).

```json
{
  "id": "3f7c2a9e5b1d4c0f8a6e2b7d9c1f4a3e",
  "status": "uploaded",
  "file_name": "feeder-07.jpg", "media_type": "image/jpeg", "size": 1834212,
  "sha256": "9a1e...c4", "page": 1, "pages": 1,
  "attachment_id": null, "substation_code": "SONIAVIHAR", "feeder_name": "Feeder 7", "voltage_kv": 11.0,
  "feeder_code": null, "actor": "user", "thread_id": null, "error": null,
  "detector": null, "model": null, "prompt_version": null, "usage": {}, "timings": {},
  "revision": 0, "review_policy": null,
  "created_at": "2026-10-19T09:12:03Z", "updated_at": "2026-10-19T09:12:03Z"
}
```

`POST /sketches/from-attachment` takes JSON `{attachment_id, substation?, feeder_name?, voltage_kv?, page?}` and
returns the same shape.

### 5.2 `GET /api/v1/sketches/{id}` → `SketchView`

While reading (cheap path):

```json
{
  "job": {"id": "3f7c...", "status": "recognising", "revision": 0, "...": "..."},
  "revision": 0, "ir": null, "findings": [], "counts": {}, "can_approve": false,
  "needs_warning_acceptance": false, "preview": null,
  "images": {"original": "/api/v1/sketches/3f7c.../files/original",
             "processed": "/api/v1/sketches/3f7c.../files/processed"},
  "live": {
    "stages": [
      {"key": "preprocess", "label": "Cleaning up the image", "status": "done",
       "detail": "1800 x 1240 px; lighting flattened; binarised (adaptive threshold, specks removed)", "seconds": 0.6},
      {"key": "detect", "label": "Reading symbols and handwriting", "status": "running",
       "detail": "7 found so far: 3 circuit breakers, 2 transformers, 1 busbar, 1 grid / source", "seconds": null},
      {"key": "wires", "label": "Tracing the wires", "status": "pending", "detail": null, "seconds": null}
    ],
    "width": 1800, "height": 1240,
    "symbols": [{"id": "t1.S1", "symbol": "breaker", "label": "CB1",
                 "bbox": {"x0": 210, "y0": 380, "x1": 252, "y1": 420}, "confidence": 0.9}],
    "wires": [],
    "started_at": 1792400000.1
  }
}
```

After reading: `ir` (5.3), `findings` (`Finding`: `rule_id`, `severity`, `title`, `message`, `feeder_code`,
`element_ids` such as `"sketch:C7"`, `suggestion`), `counts` `{"error": 2, "warning": 5, "info": 0}`,
`can_approve`, `needs_warning_acceptance`, `sld` + `sld_info` (SLD document over the processed image,
[24](24-sld-diagram.md)), `preview` (GeoJSON FeatureCollection in schematic degrees, see
[05-map-overview-and-feeder-loading.md](05-map-overview-and-feeder-loading.md)), `summary` (`FeederNetwork.summary()`),
`assumptions`, `bill_of_quantities`, `element_map` `{"E3": ["section:SKETCH-3F7C2A9E:S1", "breaker:SKETCH-3F7C2A9E:CB1"]}`,
`node_map` `{"CN2": "SKETCH-3F7C2A9E:CN2"}`. `?revision=N` shows an older revision.

### 5.3 The IR (`SketchIR`, [ir.py:245](../../backend/src/gridwright/sketch/ir.py#L245)) as stored in `sketch_revision.ir`

```json
{
  "ir_version": "1.0",
  "catalogue_version": "2026.10.2",
  "source": {"file_name": "feeder-07.jpg", "media_type": "image/jpeg", "sha256": "9a1e...", "page": 1, "pages": 1,
             "width": 1800, "height": 1240, "preprocessing": ["resized x0.75", "lighting flattened", "..."]},
  "meta": {"feeder_name": "Feeder 7", "substation_code": "SONIAVIHAR", "voltage_kv": 11.0, "notes": []},
  "equipment": [
    {"id": "E1", "symbol": "source", "cim_class": "EnergySource", "name": "GRID",
     "terminals": [{"id": "E1.T1", "equipment_id": "E1", "sequence": 1, "point": [118.0, 400.0]}],
     "attributes": {"kv": {"value": 11.0, "unit": "kV", "status": "suggested", "text": null,
                           "reason": "feeder voltage written on the sheet", "confidence": 0.6}},
     "detection_ids": ["D1"], "bbox": {"x0": 60, "y0": 370, "x1": 112, "y1": 430}, "confidence": 0.92,
     "intended_isolated": false},
    {"id": "E6", "symbol": "transformer", "cim_class": "PowerTransformer", "name": "DT-1",
     "terminals": [{"id": "E6.T1", "equipment_id": "E6", "sequence": 1, "point": [980.0, 400.0]},
                   {"id": "E6.T2", "equipment_id": "E6", "sequence": 2, "point": [1052.0, 400.0]}],
     "attributes": {
       "kva": {"value": 250.0, "unit": "kVA", "status": "read", "text": "DT-1 250 KVA", "reason": null, "confidence": 0.9},
       "equipment_id": {"value": "DT-250-3P", "unit": "", "status": "read",
                        "reason": "only library item matching '250 kVA'", "text": null, "confidence": 0.9}},
     "detection_ids": ["D6"], "bbox": {"x0": 984, "y0": 372, "x1": 1048, "y1": 428}, "confidence": 0.88,
     "intended_isolated": false}
  ],
  "nodes": [
    {"id": "CN1", "point": [150.5, 400.0], "junction": false, "label": null},
    {"id": "CN2", "point": [410.0, 402.3], "junction": true, "label": null}
  ],
  "connections": [
    {"id": "C1", "terminal_id": "E1.T1", "node_id": "CN1", "status": "confirmed", "confidence": 0.95,
     "evidence": ["wire end 4 px from the symbol", "the vision model sees this wire too"], "source": "geometry"},
    {"id": "C9", "terminal_id": "E9.T1", "node_id": "CN7", "status": "proposed", "confidence": 0.7,
     "evidence": ["wire end 21 px from the symbol"], "source": "geometry"}
  ],
  "issues": [
    {"id": "I3", "kind": "crossing", "severity": "info", "element_ids": ["CN5", "CN7"],
     "message": "Lines cross at (702, 610) without a junction dot: treated as not connected",
     "resolved": true, "resolution": "not connected (no junction mark)"},
    {"id": "I4", "kind": "missing_rating", "severity": "warning", "element_ids": ["E4"], "message": "...",
     "resolved": false, "resolution": null}
  ],
  "detections": [{"id": "D1", "symbol": "source", "bbox": {"x0": 60, "y0": 370, "x1": 112, "y1": 430},
                  "confidence": 0.92, "detector": "vlm", "label": "GRID", "text": "11 kV", "text_bbox": null}],
  "texts": [{"id": "X1", "text": "FEEDER 7", "bbox": {"x0": 40, "y0": 30, "x1": 260, "y1": 70},
             "confidence": 0.8, "source": "vlm", "equipment_id": null}],
  "wires": [{"id": "W12", "points": [[150.0, 400.0], [409.0, 401.0]], "node_id": "CN1"}],
  "recognition": {"detector": "vlm", "model": "<vision model id>", "prompt_version": "sld-vlm-2026.10.2",
                  "usage": {"prompt_tokens": 3100, "completion_tokens": 5400}, "geometry": true,
                  "timings": {"preprocess_s": 0.61, "detect_s": 21.4, "fuse_s": 1.9, "enrich_s": 0.02}}
}
```

Ids are assigned by fusion: `D<n>` detections, `E<n>` equipment, `E<n>.T<k>` terminals, `CN<n>` connectivity
nodes, `C<n>` connections, `I<n>` issues, `X<n>` texts, `W<segment>` wires. `SketchIR.next_id(prefix)`
([ir.py:294](../../backend/src/gridwright/sketch/ir.py#L294)) gives fresh ids for corrections. `model_config
extra="forbid"` rejects unknown top-level keys.

Key enums ([ir.py](../../backend/src/gridwright/sketch/ir.py)):

| Enum | Values |
|---|---|
| `ConnStatus` | `confirmed`, `proposed` (both *active*), `ambiguous`, `rejected` |
| `AttrStatus` | `read`, `suggested`, `user`, `missing` (`Attribute.known`: value set and not missing; `settled`: known and not suggested) |
| `IssueKind` | `ambiguous_crossing`, `crossing`, `ambiguous_terminal`, `dangling_terminal`, `dangling_wire`, `missing_rating`, `unknown_symbol`, `no_source`, `island`, `model_disagrees`, `not_modelled`, `review_note` |
| `IrIssue.severity` | `error`, `warning`, `info` |

`SketchIR.stats()` ([ir.py:309](../../backend/src/gridwright/sketch/ir.py#L309)) gives `{equipment, nodes,
connections: {status: n}, open_issues, blocking_issues}`. It is stored as the revision `summary`.

### 5.4 Corrections and approval

```json
POST /api/v1/sketches/3f7c.../corrections
{"corrections": [
  {"op": "resolve_issue", "issue_id": "I3", "join": true},
  {"op": "set_attribute", "equipment_id": "E9", "key": "length_m", "value": 450},
  {"op": "set_connection", "connection_id": "C9", "status": "confirmed"},
  {"op": "accept_suggestions"}
]}
```

Response: a `SketchView` of the new revision. `GET /corrections` returns
`[{"id": 1, "job_id": "...", "revision": 2, "corrections": [...], "actor": "user", "created_at": "..."}]`.

```json
POST /api/v1/sketches/3f7c.../approve   {"accept_warnings": true}
200 {"job": {"status": "approved", "feeder_code": "SONIAV-11KV-900001",
             "review_policy": {"accept_warnings": true, "warnings": 3, "errors": 0, "revision": 2,
                               "approved_by": "user", "rulebook_version": "2026.10.3",
                               "warning_rules": ["SKETCH-002", "SKETCH-003"]}, "...": "..."},
     "feeder": {"code": "SONIAV-11KV-900001", "name": "FEEDER 7", "mode": "schematic", "status": "draft", "...": "..."},
     "summary": {"nodes": 14, "sections": 12, "transformers": 1, "...": "..."},
     "validation": {"feeder": "SONIAV-11KV-900001", "passed": true, "counts": {"error": 0, "warning": 1, "info": 2}, "by_rule": {}, "rulebook_version": "2026.10.3"},
     "replaced": false}
```

(Codes follow `next_feeder_code`: `<prefix>-<kV>KV-<6 digits>`, numbering from 900001. Values above are illustrative.)

### 5.5 Detector contract

`DetectionResult` ([detect.py:63](../../backend/src/gridwright/sketch/detect.py#L63)): `symbols:
[DetectedSymbol{id, symbol, bbox (px), confidence, label, text}]`, `texts: [DetectedText{text, bbox?,
confidence}]`, `links: [DetectedLink{a, b, confidence}]`, `feeder_name`, `voltage_kv`, `notes`, `detector`,
`model`, `prompt_version`, `usage`. The VLM's raw reply uses `box: [x0, y0, x1, y1]` on a 0–1000 grid.

### 5.6 SSE events (chat path)

| Event | Payload | Emitted by |
|---|---|---|
| `action` | `{"type": "action", "action": {"type": "open_sketch", "sketch": "<job id>"}}` | `ctx.act` before reading |
| `progress` | `{"type": "progress", "tool": "import_sld_sketch", "agent": "...", "key": "detect", "text": "Reading symbols and handwriting: 12 found so far: ..."}` | `on_progress` → `ctx.progress` |
| `status` | `{"type": "status", "text": "Tracing the wires"}` | `on_progress` for running stages |

### 5.7 Database tables (migration `0004_sketch_import`)

[0004_sketch_import.py](../../backend/src/gridwright/db/migrations/versions/0004_sketch_import.py), ORM rows in
[db/models.py:644](../../backend/src/gridwright/db/models.py#L644):

| Table | Key | Columns | Written by |
|---|---|---|---|
| `sketch_job` | `id` (32-char hex) | `status` (indexed), `file_name`, `media_type`, `size`, `sha256` (indexed), `page`, `pages`, `attachment_id`, `substation_code`, `feeder_name`, `voltage_kv`, `feeder_code` (indexed, deliberately **not** a foreign key: the history outlives a deleted feeder), `actor`, `thread_id`, `error`, `detector`, `model`, `prompt_version`, `usage` JSONB, `timings` JSONB, `revision`, `review_policy` JSONB, `created_at`, `updated_at` | `save_job` (upsert) |
| `sketch_file` | (`job_id`, `kind`) | `media_type`, `data` (bytea); kinds `original`, `processed` | `put_file` |
| `sketch_revision` | (`job_id`, `number`) | `ir` JSONB, `created_by` (`system`\|`user`), `summary` JSONB, `created_at` | `add_revision` |
| `sketch_correction` | `id` bigserial | `job_id` (indexed), `revision`, `corrections` JSONB, `actor`, `created_at` | `add_corrections` |

All child tables cascade on delete of the job. Approval also writes the main tables (`feeder`, `node`, `section`,
`device`, `edit_command`, `validation_run`, `validation_finding`) through the main store.

## 6. State, persistence and side effects

| What | Where | Notes |
|---|---|---|
| Jobs, files, revisions, corrections (database mode) | `PostgresSketchStore` ([postgres_sketches.py:21](../../backend/src/gridwright/store/postgres_sketches.py#L21)) | Chosen in [extensions.py:55](../../backend/src/gridwright/services/extensions.py#L55) when the main store is PostgreSQL. Each method is its own transaction. `find_job` filters on `sha256`, `page` and status not in (`failed`, `rejected`), newest first. |
| Same (file mode) | `FileSketchStore` ([store.py:112](../../backend/src/gridwright/sketch/store.py#L112)) in `<workspace dir>/sketches/<job id>/` | `job.json`, `files/<kind>.bin` + `.type`, `revisions/<n>.json`, `corrections.jsonl`. Atomic writes (temp file + replace), lazy load of all `job.json` on first use, in-memory caches. Job ids must be 32 alphanumerics (path safety). With `root=None` everything stays in memory (tests). |
| Live progress | `SketchService._live` (OrderedDict, max 50) | In memory, per process, not persisted. |
| Background tasks | `SketchService._tasks` | Strong references so tasks are not garbage-collected. No cross-process coordination. |
| Approved feeder | main `Store` (`save_entity`, `save_network`) | Schematic mode, `draft` status (the previous status and name are kept on re-approval). Devices keep `attributes.sketch_ref` / `cim_type`. |
| History | `append_commands` → `edit_command` (or the workspace history) | One `import_sketch` record per approval; cannot be undone. |
| Validation run | `networks.validate(trigger="sketch")` | Recorded in `validation_run` / `validation_finding` (database mode). |
| Review policy | `sketch_job.review_policy` | Audit of which warnings were accepted, by whom, at which rule-book version. |
| Frontend | `WorkspaceStore.sketchJob`, `sketchUploadOpen`; component signals `view`, `selected`, `connecting`, `acceptWarnings`, `imageKind`, `pane` | Closing the panel only clears `sketchJob`; the job stays saved and can be reopened (for example by re-uploading the same file). |
| LLM usage | `llm_call` (via the gateway's usage sink) and `sketch_job.usage` | One vision call per tile, plus one for the check pass. |

## 7. Errors, edge cases and fallbacks

| Situation | Behaviour |
|---|---|
| Empty, oversize, unknown or mislabelled file | `ValidationFailedError` → 422 problem details; the upload dialog shows `detail`. The route also stops reading at `sketch_max_file_mb` + 1 byte. |
| PDF page out of range / unreadable PDF | 422 ("The file has N page(s) ...", "The PDF could not be read"). |
| Unknown `substation` on upload | `NotFoundError` → 404. In the chat tool it becomes a note instead. |
| Same file and page uploaded again | The existing job (not failed or rejected) is returned and **not** re-read. A failed or rejected job's file creates a new job. |
| No LLM configured | The job fails after preprocessing: "Reading a drawing needs the AI vision model; set GRIDWRIGHT_OPENROUTER_API_KEYS". The chat without keys never calls the tool (`PHOTOS_NEED_LLM`). |
| VLM reply cut off or malformed | `salvage` keeps complete symbols and adds a note. With no symbol at all → `DependencyUnavailableError` → job `failed` with that reason. |
| Any exception while reading | Caught in `run`; job `failed` with the reason; the running live stage marked `error`; stack trace logged for non-`GridPlanError`s. |
| Check pass fails | A note in `ir.meta.notes`; the job continues. |
| IR cannot be interpreted | `view` returns the IR with a `SKETCH-INTERPRET` error finding (never 422); `_preview_stages` marks `build` as error. |
| Approve with errors | 422 with `details.errors` (≤ 20). Approve with warnings and without `accept_warnings` → 422 with `details.warnings`. |
| Approve, correct or reject in the wrong state | 422 with the current status in the message. |
| A correction references a missing id or an unknown symbol | 422 "Correction <i> (<op>) failed: ..." with `details.index`; nothing from the batch is applied. |
| Re-approval after the feeder was deleted | `replaced` is false, so a new feeder code is allocated. |
| Undo of the import | Refused: "Undoing a feeder creation deletes it; delete the feeder instead". |
| Two-terminal device with both ends on one node | The second end gets its own node plus an assumption (no self-loop section). |
| No source drawn | SKETCH-006 error; interpretation still works from a provisional head (an assumption) so the preview renders. |
| Sketch extension not attached | 503 "Sketch import is not available". |
| `kind` not `original`/`processed` | 422. Files are served with `Cache-Control: private, max-age=3600` and `nosniff`. |
| Limits | 15 MB (setting); PDF ≤ 50 pages by form validation, rendered at 200 dpi capped at 3000 px; image resized to 1000–2400 px; ≤ 200 corrections per batch; job list ≤ 200; `≤ 12` findings in the chat tool result; ≤ 12000 characters of summary in the check pass. |

## 8. Configuration

| Setting (env) | Default | Effect |
|---|---|---|
| `GRIDWRIGHT_SKETCH_MAX_FILE_MB` (`sketch_max_file_mb`) | 15 | Upload size limit (route and `validate_upload`). The frontend has its own `MAX_MB = 15` constant. |
| `GRIDWRIGHT_SKETCH_VLM_TILE_PX` (`sketch_vlm_tile_px`) | 1200 | Sheets larger than this are read as overlapping tiles in parallel; 0 = always the whole page. |
| `GRIDWRIGHT_SKETCH_VLM_MAX_TOKENS` (`sketch_vlm_max_tokens`) | 16000 | Output cap per reading call (the reply is streamed). |
| `GRIDWRIGHT_SKETCH_VERIFY_PASS` (`sketch_verify_pass`) | false | Enables the second VLM "check pass" (stage `check`). |
| `GRIDWRIGHT_LLM_MODEL_VISION` (`llm_model_vision`) | unset → planner model | Model for role `vision` on OpenRouter. |
| `GRIDWRIGHT_HUGGINGFACE_MODEL_VISION` | `Qwen/Qwen3.5-397B-A17B` | Vision model on the Hugging Face provider. |
| `GRIDWRIGHT_OPENROUTER_API_KEYS` / `GRIDWRIGHT_HUGGINGFACE_API_KEYS` | — | Without keys there is no detector. |
| Rule parameter `sketch_min_confidence` | 0.6 | SKETCH-002 threshold (rule book parameters, editable like other rule parameters). |
| Rule book `SKETCH-001..006` enabled / severity | all enabled, `error` | Operator-editable in the stored rule book. |
| `symbols.yaml` `version` and `detect.PROMPT_VERSION` | `2026.10.2`, `sld-vlm-2026.10.2` | Recorded in every IR / job for traceability. |
| Code constants | `MIN_SIDE, MAX_SIDE = 1000, 2400`; `MAX_RATING_MISMATCH = 0.25`; `SCHEMATIC_PER_PX = 0.5`; fusion tolerances `2s+3` / `6s+8`; frontend poll 700 ms, `REVEAL_MS = 2600` | Change in code only. |

## 9. Tests

| File | Covers |
|---|---|
| [tests/unit/test_sketch.py](../../backend/tests/unit/test_sketch.py) | `parse_ratings`; `TestGeometry` (T joins, plain crossing does not, dot joins, near miss reported, stroke width); `TestInput` (type sniffing, PDF rasterisation, deskew); `TestFusion` (reference topology, ratings, model-only links proposed, disagreement issue, unknown symbols); `TestVlm` (grid → pixels, schema sent, tiles merged, duplicates and cut busbars merged); `TestBoards` (knot with a straight line, stray strokes, short gaps, wire under a label, busbar as traced line and coupler split, CT pass-through); `TestEquipmentAndRules`; `TestCorrections`; CYME interpretation, open second end, Disconnector `cim_type`, CIM RDF export; `TestService` (full lifecycle, no-vision failure, reprocess replay, CIM XML); file store restart; catalogue consistency; evaluation scoring. |
| [tests/unit/test_sketch_api.py](../../backend/tests/unit/test_sketch_api.py) | Upload → review → approve over HTTP; bad uploads; `from-attachment`; chat tool reading a photo (invented `img-0` id falls back to the latest photo, `open_sketch` action, generative UI card); chat tool without a photo. |
| [tests/unit/test_live_progress.py](../../backend/tests/unit/test_live_progress.py) | `ArrayItems` / `salvage`; streaming gateway; symbols reported one by one; cut-off reply; `tally`; live stages, symbols and wires; failed stage marked; chat opens the review at once and narrates the reading. |
| [tests/fixtures/sketches.py](../../backend/tests/fixtures/sketches.py) | `feeder_sketch(dot_at_crossing, gap_before_fuse, jitter)`: a synthetic drawing (GRID–CB–BUS–cable–FU–DT–LOAD, a NOP branch crossing a capacitor branch without a dot) as PNG bytes plus the perfect `DetectionResult`, used with `StaticDetector`. |
| [tests/integration/test_postgres.py](../../backend/tests/integration/test_postgres.py) | `test_sketch_import_in_database` (needs PostgreSQL). |
| [tests/e2e/test_ui.py](../../backend/tests/e2e/test_ui.py) | `test_hand_drawn_sld_review` (Playwright, `StaticDetector`). |
| [frontend/src/app/features/sketch/pan-zoom.spec.ts](../../frontend/src/app/features/sketch/pan-zoom.spec.ts) | `PanZoom` behaviour. |

Run them:

```bash
cd backend && uv run pytest tests/unit/test_sketch.py tests/unit/test_sketch_api.py tests/unit/test_live_progress.py
cd backend && uv run pytest tests/integration/test_postgres.py -k sketch   # needs a database
cd backend && uv run pytest tests/e2e/test_ui.py -k hand_drawn             # needs the built UI and Playwright
cd backend && uv run gridwright sketch read path/to/drawing.jpg --out ir.json  # real vision model, costs tokens
```

## 10. How to extend or change this flow

**Add a symbol type**
1. Add it to [symbols.yaml](../../backend/src/gridwright/sketch/symbols.yaml) (label, `cim_class`, `platform`,
   `terminals`, `required`, synonyms, description). Bump `version`.
2. If the platform is new, extend the `Platform` literal in [catalogue.py](../../backend/src/gridwright/sketch/catalogue.py),
   `PLATFORM_EQUIPMENT` in [equipment.py](../../backend/src/gridwright/sketch/equipment.py), and `_SERIES_TYPES` /
   `_PLATFORM_CIM` / `_PREFIX` or the shunt branch in [interpret.py](../../backend/src/gridwright/sketch/interpret.py).
3. Bump `PROMPT_VERSION` in [detect.py](../../backend/src/gridwright/sketch/detect.py); the schema enum and the
   prompt list pick the symbol up automatically.
4. Add icons in `frontend/src/app/core/symbols.ts` (`DEVICE_ICONS`) if a new device type appears in the preview.
5. Extend `test_symbol_catalogue_is_consistent` and add a fusion or interpretation test.

**Add a detector (e.g. a trained model)**
1. Implement `SymbolDetector` (`name`, `async detect(image, catalogue, on_symbol)`) returning pixel boxes on the
   preprocessed image.
2. Inject it as `SketchService(services, store, detector=...)` (instance or factory) or extend
   `SketchService.detector()`. Fusion treats it as evidence like the VLM.
3. Prove it with `gridwright sketch eval` against the VLM baseline before switching (ADR 0010).

**Add a correction op**
1. A new `_Op` subclass with a `Literal` `op`, added to the `Correction` union in
   [corrections.py](../../backend/src/gridwright/sketch/corrections.py) and handled in `_Applier.apply`. Add the id
   to `changed` if ratings must be re-matched.
2. Add the UI action in `sketch-review.component.html` through `correct([...])`.
3. Add a `TestCorrections` case. Remember that `reprocess` replays stored batches, so an op must fail cleanly
   (`ValidationFailedError`) when its ids no longer exist.

**Add or change a sketch rule**
1. Add the rule to [rulebook.yaml](../../backend/src/gridwright/rules/rulebook.yaml) (scope `sketch`), a check in
   `validate_sketch`'s table in [validate.py](../../backend/src/gridwright/sketch/validate.py), and any parameter to
   `RuleParams`.
2. Regenerate `docs/rulebook.md` (see [11-validation-and-rulebook.md](11-validation-and-rulebook.md)).

**Add a persisted job field or table**
1. Field on `SketchJob` ([store.py](../../backend/src/gridwright/sketch/store.py)). `SketchJobRow` in `db/models.py`
   plus a new Alembic migration (do not edit 0004). The Postgres store copies fields by name (`_JOB_FIELDS`).
2. Mirror it in the `SketchJob` TS interface in `core/models.ts`.

**Change a pipeline stage**
- Add or rename a stage in `live.STAGES` and call `progress.start/finish` in `SketchService`. The panel and the chat
  render whatever stages arrive.

Always: update this doc's diagrams and steps and its Change history, the [README](README.md) change log, and
[docs/sld-sketch-import.md](../sld-sketch-import.md) when the design changes.

## 11. Change history

| Date | Change | Files |
|---|---|---|
| 2026-10-15 | Feature implemented (ADR 0010): IR, catalogue, preprocessing, VLM detector, wire geometry, fusion, library matching, interpretation, SKETCH-001..006, migration 0004, API, chat tool, review panel, `gridwright sketch read\|eval` | `sketch/*`, `api/v1/sketches.py`, `store/postgres_sketches.py`, `features/sketch/*` |
| 2026-10-18 | Printed boards and photos: busbars not masked (traced line, coupler split), stray strokes dropped, knot / gap / label joins, CT pass-through, tracer 32 s → 1.8 s, parallel tiled VLM reading, catalogue `2026.10.2` (CT, arrester, VT), prompt `sld-vlm-2026.10.2` | `geometry.py`, `fuse.py`, `detect.py`, `symbols.yaml` |
| — | Live reading: eight stages, streamed symbols (`on_text` + `partial_json`), `live` in `GET /sketches/{id}`, chat `open_sketch` action and `progress` events (prompt.md §18 step 8; no date recorded) | `live.py`, `service.py`, `tools.py`, `sketch-review.component.*` |
| 2026-10-19 | Sample drawings and batch conversion: `gridwright sketch fetch-samples`, `gridwright sketch convert` (unreviewed `.nahb` per drawing for building a labelled set) | `cli.py`, `sketch/samples.py`, `sketch/batch.py` |
| 2026-10-19 | Flow documented | — |
| 2026-10-28 | Proposed and approved SLD is an SLD document over the processed image (`sketch/diagram.py`, `InterpretResult.positions` instead of node `schematic_xy`); `SketchView.sld`/`sld_info`; approval stores the diagram (`tidy_layout` = automatic layout); review pane uses the JointJS canvas; batch `.nahb` carries the diagram | `sketch/diagram.py`, `interpret.py`, `service.py`, `batch.py`, `features/sketch/*`, `features/sld/sld-canvas.component.ts` |
| 2026-11-02 | Auto-complete re-matches transformer items that were only accepted suggestions (reason "accepted suggestion ..."), so a repeat run applies the feeder-voltage check; typed items are kept | `corrections.py` |
| 2026-11-02 | Auto-complete completes substation diagrams by rule: feeder voltage from the busbars, a source added when none is drawn, the side above the feeder voltage left out, loops opened at a switch, transformers matched by primary voltage (enrich also prefers voltage-suited transformers outside auto-complete) | `corrections.py`, `equipment.py` |
| 2026-11-02 | Auto-complete also repairs devices read with both ends on one node (feeder breaker put in series), sets the source to the feeder voltage and adds a fuse ahead of unprotected transformers, so a typical drawing passes the feeder rules (CIM-008, PROT-001, PROT-002) | `corrections.py` |
| 2026-11-02 | Auto-complete: `auto_complete` correction, `POST /sketches/{id}/auto-complete`, "Auto-complete and create" in the review footer, "Build automatically" on upload (remembered per browser; the review opens only when errors remain), auto-complete notes under Assumptions | `corrections.py`, `equipment.py` (`assume`), `validate.py` (`unreached`), `service.py`, `api/v1/sketches.py`, `sketch-upload.component.ts`, `sketch-review.component.*`, `workspace.store.ts`, `api.service.ts`, `models.ts` |
| 2026-11-02 | "Accept all suggestions" replaced by "Accept N suggestions", shown only when there is something to accept (it looked broken when every open item was a missing value) | `sketch-review.component.ts/.html` |
| 2026-11-02 | Approval always stores the automatic layout as the feeder's SLD; the drawing and the SLD over it are shown only in the review. `tidy_layout` removed from approve / auto-complete and the "Tidy layout" checkbox from the footer | `service.py`, `api/v1/sketches.py`, `sketch-review.component.*`, `api.service.ts` |
| 2026-11-12 | Review's System SLD pane drawn with `<sld-viewer>` over the drawing (`meta.gridplan.underlay`); `sld_info` dropped; the proposal `sld` is an SLD document 2.0 | `sketch/diagram.py`, `sketch/service.py`, `features/sketch/sketch-review.component.*` |
| 2026-11-13 | Import covers any SLD (hand-drawn, printed or CAD drawing, photo, scan, PDF): dialog "Import an SLD"; without a name the feeder is named by the import's local date and time (`importName`, e.g. "SLD 13 Nov 2026 14:05"; backend fallback `SLD <UTC time>`); after approval or automatic build the new feeder is the only one ticked for the SLD view and opens there (`store.openOnlyOnSld`) | `features/sketch/sketch-upload.component.ts`, `sketch-review.component.*`, `core/workspace.store.ts`, `sketch/service.py` |
| 2026-11-15 | Exact import of platform drawings through the gridwright-vision service: `POST /sketches/exact` (`SketchService.import_exact`, `sketch/vision.py`, `GRIDWRIGHT_VISION_URL`), tried first by the upload panel (SVG accepted) and the chat tool; falls back to the sketch import on 422 `not_exact` / 503 | `sketch/{vision,service}.py`, `api/v1/sketches.py`, `agents/tools.py`, `config.py`, `features/sketch/sketch-upload.component.ts`, `core/api.service.ts` |
| 2026-12-27 | A drawing held up to the camera, by voice or with a button: a sharp still of up to 4096 px is uploaded like a file, never with "Build automatically" ([voice-agent.md](../voice-agent.md) §11). The review showed "Assign later" and the first symbol type until they were changed, although the drawing had others: the options are marked as selected now. Where the map column is narrower than 890 px, the left panel folds while the review is open, and the map's search and view switch no longer lie on the review's title (`App`) | `features/camera/*`, `sketch-review.component.html`, `app.ts` |
