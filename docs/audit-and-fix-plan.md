# Gridwright audit and fix plan

**30 December 2026 · Baseline b9fd5cd · codex/development**

## 1. Start with the wrong-feeder bug

A planner can select ALPHA and still see warnings from FEEDER ONE. Fix this first because the displayed findings can lead someone to investigate or edit the wrong equipment. The next priorities are making outages visible and restoring access to the drawing tools.

### Proposed work order

| Priority | Task | Suggested owner | Finish line |
|---|---|---|---|
| P0 | A1 · Bind validation to its feeder | Frontend | Late results cannot cross feeders |
| P1 | A2 · Handle hierarchy outages | Frontend | Retry works without losing context |
| P1 | B1 · Separate overlapping tools | UI | The original 1600 px click works |
| P1 | B2 · Adapt panels to canvas width | UI | Map and chat work at 390–1440 px |
| P1 | B3 · Repair browser tests | QA | Original workflows pass and chat, uploads and history run independently |
| P1 | C1 · Clarify actions and units | UI + backend | Labels and quantities agree |
| P2 | C2 · Expose engineering margins | Study + UI | Users can see near-limit equipment |
| P2 | D1–D3 · Improve reliability | Platform | Repeatable tests and measurable performance |

**Scheduling suggestion.** Start A1 immediately. A2 and B1 can proceed independently. B3 needs B1 for a clean run at the original viewport. Begin the larger revision-history work after the small A1 fix is verified. Assign owners and dates when capacity is known.

### How to use this plan

Each checkbox below represents a proposed change. Keep it open until the reproduction fails on the old version, passes on the fix, and the relevant checks pass. Record the pull request and verification date beside the checkbox. The final section records the original baseline so future runs can be compared fairly.

The original illustrated report is stored locally at `.run/audit/Gridwright-audit.pdf`. Screenshots and logs in that directory are ignored by Git. The steps and expected results here can be used without them.

## 2. Protect the active network

- [x] **A1 · Reject results for another feeder or revision.** Verified locally on 30 December 2026.

**Verification.** Seven regression tests cover feeder changes, late responses, edits, undo, deselection and study findings. All 1,057 frontend tests and the production build passed. Chrome confirmed A → B, A → B → A, a delayed response in 3D and switching to a new schematic. The existing browser suite still has the separate B1 toolbar failure. See `.run/audit/a1-browser.log` for the targeted run. The current guard covers changes observed by the workspace. Persistent server-side revisions remain in D2.

**Reproduce.** Select FEEDER ONE in the synthetic workspace. Hold its validation request in Playwright. Select ALPHA and confirm the status bar says ALPHA. Release the previous request. The panel shows three GEO-002 warnings and a DT-3 loading finding for FEEDER ONE. The old findings also survived a switch to a newly created schematic.

**First change.** In [WorkspaceStore](../frontend/src/app/core/workspace.store.ts), capture the feeder, network version and request sequence when validation starts. Invalidate the sequence on selection changes, edits and undo. Check it before publishing results or notifications. Clear or visibly archive the previous report. Include the feeder name in the panel.

**Verify.** Switch A → B and A → B → A with responses deliberately out of order. Edit A while validation is pending. Repeat in Map, Schematic and 3D. Only the latest matching report may be shown as current. Test study overlays separately because they also write findings.

**Evidence.** `race.log`, `delayed.jpg`, `clearances.jpg` and `showmap.jpg`.

- [x] **A2 · Distinguish an unavailable hierarchy from an empty workspace.** Verified locally on 30 December 2026.

**Verification.** Six regression tests cover first-load failure and retry, stale data, out-of-order responses, timeout, overview recovery and removed feeders. All 1,063 frontend tests and the production build passed. Chrome confirmed that a 503 preserves the last successful list on refresh, that Retry restores the network and that a missing layer can be retried independently. Only a successful empty response showed “No feeders yet.” See `.run/audit/a2-browser.log` and `.run/audit/a2-stale.jpg`.

**Reproduce.** Keep the metadata endpoint healthy, return HTTP 503 for `/api/v1/hierarchy/tree` and reload. “No feeders yet” appears beside a populated diagram.

**First change.** Give `refreshTree` explicit loading, ready, empty, stale and failed states. Preserve the last successful tree if available. Show a retry action and indicate when data was last refreshed. Handle overview errors independently.

**Verify.** Exercise first-load failure, refresh failure, timeout, successful empty response and recovery. Only a successful empty response should show the empty-workspace message. Retry should preserve the active selection if it still exists.

**Evidence.** `browser.log` and `failure.jpg`.

## 3. Make every control reachable

- [x] **B1 · Prevent toolbar collisions.** Verified locally on 30 December 2026.

**Reproduce on the original build.** At 1280 × 720, the editing and view controls overlapped. At 1600 × 800 the View toolbar intercepted the Hide toolbar click on two runs. At 1440 × 900 the outer schematic controls were cropped.

**Change.** The [map toolbars](../frontend/src/app/features/map/map-view.component.css) share a wrapping row. Compact buttons keep editing actions directly accessible. The schematic toolbar wraps and retains its More and View menus. Focus temporarily hides both panels and restores their previous arrangement on exit.

**Verification.** Chrome checked enabled button centers at 1024, 1200, 1280, 1440, 1600 and 1920 px and at an emulated 125% zoom. At 1280 × 720, Playwright checked click readiness across panel arrangements. Hide and Show worked without forced clicks. Enter and Space operated Focus, and Space still activated canvas panning. A selected transformer's label was legible after zooming in. See [the browser regression](../backend/tests/e2e/test_ui.py) and the local screenshot `.run/audit/b1-selected.jpg`.

- [x] **B2 · Give the canvas priority on small screens.** Verified locally on 30 December 2026.

**Reproduce on the original build.** At 768 px, the two sidebars left 48 px for the map. At 390 px the assistant was clipped and the map disappeared.

**Change.** Below 1260 px, the [application shell](../frontend/src/app/app.ts) keeps the drawing at full width. The bottom bar opens one panel at a time. Up to 600 px, each panel fills the screen above the bar. Wider layouts reserve at least 450 px for the canvas when resizing the side panel. Desktop panel preferences survive a switch to compact mode.

**Verification.** In Chrome at 390, 768, 1024, 1280, 1440 and 1600 px, the measured canvas widths were 390, 768, 1024, 470, 630 and 790 px respectively. At each size, FEEDER ONE remained active after inspecting a schematic element, sending a chat message and returning to Map. The phone status bar showed the feeder name and save state. See the local log `.run/audit/b2-vprobe.log` and screenshots `.run/audit/b2-sld.jpg` and `.run/audit/b2-chat390.jpg`.

- [x] **B3 · Restore browser coverage.** Verified locally on 1 January 2027.

**Original failure.** The toolbar blocked the browser run. Widening the viewport exposed an obsolete `app-assistant-message .text` selector. Because these steps shared a single test, either failure also prevented the upload and history checks from running.

**Change.** The [browser suite](../backend/tests/e2e/test_ui.py) now tests the map toolbar, chat-created schematics, photo uploads and saved conversations independently. The history test creates its own conversation through the local API. Panel switching waits for the visible panel and checks the restored draft.

**Verification.** All 15 Chrome cases passed with the built frontend and an in-memory backend. The three chat workflows each passed at 1600 × 800, 768 × 1024 and 390 × 844. Run `uv run python -m pytest tests/e2e -v -rs` from `backend` with Chrome, Playwright and the frontend build available. See the local log `.run/audit/b3-verified.log`.

**Evidence.** `1280.jpg`, `768.jpg`, `390.jpg`, `chat.jpg`, `e2e.log`, `wide.log` and `semantic.log`.

## 4. Make engineering results easier to interpret

- [x] **C1 · Match actions and numbers to the actual result.** Verified locally on 1 January 2027.

**Reproduced.** A connectivity-only draft with six transformers offered Show on map. Its built-in load-flow card showed 0 kW and 4 A while the activity log showed 0.01% losses and 3.9 A.

**Change.** The [generated cards](../backend/src/gridwright/agents/genui/__init__.py) use the hierarchy’s view rules. The [load-flow summary](../backend/src/gridwright/analysis/loadflow.py) retains small positive losses for the API. The activity log, planner and card display sub-kilowatt losses in watts and use the same maximum current. Exact zero remains 0 kW.

**Verification.** Chrome showed 3.9 A and 6.618 W for the same draft, matching the API’s 0.006618 kW. The percentage was below 0.01%. Clicking Show schematic from Map reopened the drawing. Tests also cover a feeder with coordinates, zero losses and sub-watt losses. See the local logs `.run/audit/c1-before.log` and `.run/audit/c1-check.log`.

- [x] **C2 · Show remaining capacity alongside violations.** Verified on the synthetic 11 kV feeder. The card shows thermal and voltage margins for each available case, and the closest thermal constraint links to its schematic element.

| Measurement | Base | Load increased by 20% |
|---|---:|---:|
| Supply / load (kW) | 495.933 / 494 | 595.373 / 592.8 |
| Losses (kW) | 1.933 | 2.573 |
| Minimum voltage at N3L (pu) | 0.98028 | 0.97596 |
| S1 loading | 8.11% | 9.88% |
| T5 loading | 81.58% | 98.20% |
| Reported violations | 0 | 0 |

Both runs converged in four iterations and balanced to the displayed precision. T5 had **1.80 percentage points of margin** in the second case. Keep the violation count separate from any advisory threshold. Surface the closest constraint and identify isolated nodes N5 and N6 behind open switch S7, including the 50 kVA load at N6.

**Verification.** The repeated 20% scenario on TEST-11KV-000001 reproduced the figures above. Both cases use input revision `d3554202d9cf`. SW7 is the switch on section S7. The isolation report records the connected load at N6. Full result and input are saved under `.run/audit/c2-result.json` and `.run/audit/c2-network.json`.

**Evidence.** `studies.json`, `what-if.json`, `export.json` and `showmap.jpg`.

## 5. Strengthen the system after the immediate fixes

- [x] **D1 · Make automated checks repeatable.** Verified on GitHub Actions on 2 January 2027.

**Change.** [CI](../.github/workflows/ci.yml) now has jobs for Study, Vision, Voice and Relay. The frontend job runs the package scripts, including all three test suites and the type checks. A browser job then tests that build in Chrome. It sets `GRIDWRIGHT_E2E_REQUIRED=1`, so a missing Chrome, Playwright or build fails the job. Local runs still skip. The Study helper moved to `tests/contract_checks.py`, which both pytest entry points can import. Python jobs install with `--locked` and fail on an outdated lock file.

**Verification.** All nine jobs passed on commit 6a08a7c. Study's two entry points collect the same 141 tests, with 137 passed and 4 skipped locally. With the build or Chrome made unavailable, the browser tests failed in required mode and skipped otherwise. Study has no type check yet: `mypy src` reports 111 errors. Vision has no linter configured.

- [x] **D2 · Make results traceable.** Verified locally on 2 January 2027.

**Change.** Each Study result now carries its run ID, time, input revision, solver and service version and assumptions. The app compares that revision with the stored network and labels the result current, changed or unknown. Only a current result becomes the current study and writes the findings panel. Any other opens over it as an earlier result with **Run again** and **Back to current result**. A rerun is a new study on the network as it is now. Every run is kept and listed per feeder. Study state, findings order and the geometry cache moved out of `WorkspaceStore` into their own classes. Selection is still in the store.

**Verification.** In the old store, opening an old result replaced the current findings. The regression test fails there and passes now. A Chrome test at 1366 × 633 edits the network after a study, opens the old result over a newer one, goes back, and runs the old one again. It passed with the real solver and with the stand-in that CI uses. Passed locally: backend 1,885 with 11 skipped, Study 144 with 4 skipped, frontend 379, schematic 22 and 757, browser 16.

**Also fixed.** The A1 check refused to draw studies of a whole substation, because those results are named after the substation. They are shown on the open feeder again. **Limit.** Load curves are not part of the input revision, so importing other curves does not mark a result as changed. **Found, not fixed.** OpenDSS writes its harmonics voltages to a file in the working folder. Two harmonics studies of one feeder at the same time can therefore fail with errors 711 or 713.

**Original task.** Extend A1 with a persistent network revision or input hash, run ID, solver version, assumptions and timestamp. Preserve older runs as history. Separate selection, geometry caching, validation and study state incrementally. Verify that opening an old result after editing offers a rerun and cannot overwrite the current result.

- [ ] **D3 · Measure performance and recovery.** The build produced a 1.28 MB initial bundle against a 700 kB warning threshold, with 279.49 kB estimated transfer. Sketch review CSS exceeded its 8 kB warning budget by 332 bytes. Inspect the largest 592.46 kB chunk before moving optional imports. Compare first usable map, redraw, memory and selection latency across small, medium and large synthetic networks on an idle machine.

**Progress, 2 January 2027. Open until the timings are repeated on an idle machine.**

| | Before | Now |
|---|---|---|
| Initial bundle, raw / estimated transfer | 1.29 MB / 282 kB | 688 kB / 168 kB |
| JavaScript and CSS until the map is drawn, compressed | 929 kB | 790 kB |
| Budget warnings | 2 | 0 (the build now fails at 800 kB) |
| JavaScript memory with 330 / 7,980 / 48,900 sections | 13 / 16 / 32 MB | 13 / 15 / 31 MB |
| Overview request without a database, 48,900 sections (old and new code in turns, busy computer) | 4.2-4.7 s each time | 0.7-1.0 s, about 5 ms on a reload |

- **Largest chunk.** 434 kB of the 592 kB chunk was zod with all its languages. One constant imported from `chat-library.ts` had pulled it into startup.
- **Server.** Without a database, the map overview was rebuilt for every request and nothing else was answered meanwhile. It is now cached per feeder. Building the knowledge index blocked the server in the same way after a start. Both now let other requests in between feeders. With 48,900 sections, doing so in the index build cut the longest wait for a page just after a start from 6-9 s to 2-3 s.
- **Recovery.** When the map tools, the drawing import or the drawing review cannot be loaded, a message says so, the map keeps working, and a reload fixes it. `test_a_part_that_fails_to_load_says_so` covers the tools and the import in Chrome.
- **Still to measure.** Other work kept the computer busy, and its timings doubled within the hour. No difference in first paint, selection or redraw between the two builds stood out from that noise. Repeat on an idle machine: in `frontend` run `npm run build`, then in `backend` run `uv run python -m tests.e2e.measure_ui`. To compare with an older build add `--build before=<folder> --build after=../frontend/dist/gridwright/browser`. Every run is saved in `.run/audit/d3-measure.json`. Recovery from a stopped server is not covered yet.

### Follow-up experiments

| Area | Evidence and next check |
|---|---|
| Voice | 10/10 synthesized English commands matched. Median final response took 2.452 s with no partials. Test immediate listening feedback, cancellation and natural speech in noise. |
| Vision | The live vector conversion produced six elements without schema errors. Evaluate real photos separately and expose uncertain detections for review. |
| 3D | Geometry and clearances loaded. Test progress, cancellation, service failure and retry while switching feeders. |
| AI workflow | The rules-based planner created a draft immediately. Clarify which actions require approval and test draft, save and undo behavior in each mode. |

Defer larger investments in cost comparisons, collaboration and automated optimization until the result identity and layout checks pass. Choose the next feature based on planner feedback.

## 6. Baseline and release checklist

| Suite | Passed | Skipped | Failed |
|---|---:|---:|---:|
| Backend | 1,718 | 11 | 0 |
| Angular application | 271 | 0 | 0 |
| Schematic editor | 779 | 0 | 0 |
| Study | 135 | 4 | 0 |
| Voice | 206 | 4 | 0 |
| Vision | 255 | 1 | 0 |
| ETL | 58 | 0 | 0 |
| 3D | 286 | 0 | 0 |
| Chrome end to end | 3 | 0 | 1 |
| **Total** | **3,711** | **20** | **1** |

Counts use the final run of each suite. Study used `python -m pytest`. Direct pytest failed one import. The diagnostic browser copy is excluded from the totals. The production build succeeded with the warnings recorded in D3.

### Before closing a fix

1. Save a failing regression test with synthetic data. Record browser size, selected feeder and response order where relevant.
2. Run the affected component checks in [CONTRIBUTING.md](../CONTRIBUTING.md). In the frontend run `npm run test:all` and `npm run build`. From the backend run `uv run python -m pytest tests/e2e -q -rs` against the built frontend.
3. Compare results with this baseline. Record failures and skips separately. Include before-and-after evidence and the verification date in the pull request.
4. Update the relevant [feature flow](flows/README.md) and user guide. Check off the task once its acceptance checks pass.

### Scope of the original audit

All five service health checks passed. Browser tests used an isolated in-memory workspace, synthetic data and the built-in planner. Drawing review used a simulated detector. The live Study API was tested separately from the browser.

Live LLM evaluation, PostgreSQL integration, private utility imports, physical camera and microphone capture, multilingual recognition, production-scale performance and the complete solver matrix remain unverified.
