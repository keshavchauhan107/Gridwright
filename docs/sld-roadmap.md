# SLD roadmap: from the trial editor to a network-aware single-line diagram

Date: 2026-11-12. Owner: Gridwright team.
Related: [contract](sld-document.md) · [ADR 0012](adr/0012-sld-editor-document-and-equipment-properties.md) ·
flows [24](flows/24-sld-diagram.md), [26](flows/26-sld-editor-angular.md), [23](flows/23-gridwright-vision-standalone.md) ·
[gridwright-vision accuracy](../gridwright-vision/ACCURACY.md)

This document says where the SLD work stands, how to use and roll out what is built, and what comes next, in order.
Each step has a "done when" so progress can be checked.

---

## 1. Where we are (done and verified, 2026-11-12)

| Area | State |
|---|---|
| Editor | The Schematic view is the SLD editor (`ngx-sldeditor`, inside `frontend/projects/`). The trial folder `sld-editor/` is removed. |
| One drawing format | Backend, app and gridwright-vision all use the editor's JSON (`DiagramFile`) with links (`ref`) to network devices, nodes and sections, and the equipment key of each device. |
| Drawing ↔ network | Moving or styling only changes the drawing. Renaming, opening/closing, deleting, dropping a breaker onto a line, drawing a new branch or a load change the network, with audit, undo and validation. |
| Equipment properties | Symbols carry no properties. Selecting a device shows its library record: **Nameplate** (read-only) and **Settings** (editable, with defaults and limits, e.g. transformer taps). |
| Existing data | Stored diagrams in the database and in `.nahb` 1.1 files convert to the new format the first time they are read. The round trip (draw a network, read it back) changes nothing on all 63 training feeders. |
| gridwright-vision | Writes the same document over the drawing, including CT, PT, arrester, earth, meter and relay symbols. Local accuracy (no API key) measured on synthetic drawings: 32/40 exact (mixed), 16/20 (hand-style). |
| Tests | Backend 411 passed (1 failure that predates this work, from `backend/.env`), Postgres 10, browser 4; app 30; editor library 750 + 18; gridwright-vision 118. |

Not yet verified: the migration against the shared Azure database, and reading accuracy on real drawings (no gold
answers exist yet).

---

## 2. How planners use it

1. **Open a feeder.** Network Hierarchy → tick a feeder for the SLD, or press **Schematic**. The active feeder opens
   in the editor; other ticked feeders appear as read-only panes on the right — click one to edit it.
2. **Look and arrange.** Drag, rotate, re-route and colour freely; add notes, boxes and tables. This never changes
   the network. **Auto layout** redraws the feeder from scratch (notes and drawing-only symbols are kept).
3. **Edit the network by drawing.**
   - Rename a device or flip it open/closed in the right-hand panel.
   - Delete a symbol to remove the device.
   - Pick a breaker, switch, fuse, recloser, sectionalizer, regulator or transformer in the Library and click **on a
     line**: it is inserted into that line.
   - Draw a new branch from a busbar or node, or put a load or capacitor on a node.
   - The status line shows what changed in the network ("Added breaker … on section …"). **Undo** undoes it.
   - A new symbol not wired to anything stays on the drawing and is added once it is wired.
4. **Equipment and settings.** Select a device. Choose its **Library item** (equipment) at the top. The
   **Nameplate** values come from that record and cannot be edited here. **Settings** belong to this one device
   (taps, pickup currents, capacitor steps …); **Reset** returns a setting to its default. Values outside the
   allowed range are refused.
5. **Drawing-only symbols.** CTs, PTs, arresters, earths, meters and relays can be placed for completeness; they are
   not part of the network model.

---

## 3. Rolling it out

| Step | Action | Done when |
|---|---|---|
| 3.1 Back up | Take a backup (or snapshot) of the database schema the server uses, before the first start of the new version. Migration **0007** runs automatically at startup: it adds a column and changes no existing data, and every diagram converts the first time it is opened. | Backup exists and is restorable. |
| 3.2 Build | In `frontend/`: `npm install`, then `npm run build`. The backend serves `frontend/dist/gridwright/browser`. | Build finishes without errors. |
| 3.3 Start and spot-check | Start the backend (`gridwright serve`). Open 5–10 feeders of different sizes (incl. the largest and a CIM feeder) in the Schematic view. | Every feeder opens; no error toasts; a rename and an undo work on one test feeder. |
| 3.4 Check old placements | Open a feeder whose SLD was hand-arranged before 2026-11-12. | Its symbols are where the planner put them. |
| 3.5 Exchange files | Export one feeder as `.nahb`, import it into a test schema. | The diagram comes back identical. |

Rollback: stop the server, restore the backup and start the previous build. (`alembic downgrade 0006_sld_diagram`
also works, but it deletes diagrams saved in the new format — those feeders are laid out automatically again.)

---

## 4. Next steps (in order)

### Phase A — Settle in (next 2 weeks)

| # | Step | Why | Done when |
|---|---|---|---|
| A1 | Run steps 3.1–3.5 on the shared database | Not yet done on real data | All checks in §3 pass |
| A2 | Collect planner feedback on the editor (palette, inspector, panes) | First real use | Feedback list triaged into B/E |
| A3 | Fix the test that fails because of `backend/.env` (local LLM vision routing) | Keep CI green | Full backend suite passes on any machine |

### Phase B — Equipment and properties

| # | Step | Done when |
|---|---|---|
| B1 | **Default equipment for new symbols**: a dropped breaker gets the typical library item for the feeder's voltage instead of none | A new device has an equipment record; the planner can change it |
| B2 | **Conductors from the drawing**: link a wire to its cable/overhead line so clicking a line opens the conductor (length, type) | Selecting a line shows its conductor properties |
| B3 | **Settings used in calculations**: transformer tap position and regulator settings feed the load flow; breaker/recloser pickups feed the protection rules | Changing a tap changes the computed voltage; a rule flags a pickup below load current |
| B4 | **Settings in exports**: write settings to CIM (tap changer step, relay settings) and CSV | Exported files carry the settings |
| B5 | Review the property registry with a protection/planning engineer (names, units, defaults, limits) | Registry signed off |

### Phase C — Reading drawings (gridwright-vision)

| # | Step | Done when |
|---|---|---|
| C1 | **Gold set**: correct 30+ of the utility's own drawings into `<name>.gold.network.json` (engineer-checked), keeping symbol boxes | 30 gold files in the repo |
| C2 | Measure the local reader on the gold set with `gridwright-vision eval` | First real accuracy figures in `ACCURACY.md` |
| C3 | **Train a symbol detector** on the gold boxes plus synthetic sheets (GPU recommended; CPU takes ~5 min/epoch) | Detector beats shape rules on C2's set |
| C4 | Fix the one known synthetic failure (a capacitor touching a transformer label read as one transformer) via the detector or stroke analysis | 40/40 on the synthetic mixed set |
| C5 | Optional: compare with a vision model when API credit is available | Figures side by side in `ACCURACY.md` |

### Phase D — Clean-up

| # | Step | Done when |
|---|---|---|
| D1 | When every stored diagram has been converted, a migration drops the old `sld_diagram` part columns | Migration 0008 in place; Postgres tests pass |
| D2 | Run the round-trip check on the CIM training feeders (`training data/CIM` data is not present on this machine) | Invariant test passes on CIM feeders |
| D3 | Keep edits made while a network-changing save is running (today they are discarded with a message) | No edit lost in a fast-editing test |
| D4 | Decide whether to publish `ngx-sldeditor` to an npm registry | Decision recorded |

### Phase E — New editor features (your list)

The library is now part of the app, so features go straight into `frontend/projects/ngx-sldeditor` (rules:
`docs/porting-guide.md` in that folder) and the app. Candidates raised so far: palette favourites per utility,
templates for standard bays, printing sheets with the utility title block, live values (the viewer already supports
tag bindings).

---

## 5. Who to ask / where things are

| Topic | Look in |
|---|---|
| The document format and save rules | `docs/sld-document.md` |
| How the view works | `docs/flows/24-sld-diagram.md` |
| The editor library | `frontend/projects/ngx-sldeditor/` (`docs/`, `CHANGELOG.md`), `docs/flows/26-sld-editor-angular.md` |
| Properties per equipment type | `backend/src/gridwright/domain/properties.py`, `docs/nahb-schema/equipment-properties.json` |
| Reading drawings | `gridwright-vision/README.md`, `gridwright-vision/ACCURACY.md`, `docs/flows/23-gridwright-vision-standalone.md` |
