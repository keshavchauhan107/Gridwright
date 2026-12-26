# Study catalogue

Every study has an id (`study_type`), a module `gridwright_study.studies.<id>`, a page here, an entry in
[`prompts/examples.md`](../../prompts/examples.md) and a primary overlay. `what_if` is not a study: it is a
scenario applied before any of these run ([scenario-dsl.md](../scenario-dsl.md)).

| `study_type` | Question it answers | OpenDSS mode | Primary overlay | Rule ids | Phase |
|---|---|---|---|---|---|
| `powerflow` | Is the feeder within voltage and loading limits now? | snapshot (per load level) | `voltage`, `loading` | STUDY-PF-001..006 | 1 (done) |
| `load_growth` | What happens at +x % load, and at which growth do limits bind? | snapshot sweep on `loadmult` (`options.factors`, default 1.0-2.0) | `loading` at the first factor with a violation | PF | 1 (done) |
| `der_impact` | What does PV / BESS / a generator at X do? ([page](what-if-der.md)) | snapshot at peak and 10 % load (daily in phase 3) | `delta_voltage`, `delta_loading` | PF, DER-002 reverse flow | 1 (done) |
| `hosting_capacity` | How much DER can a node or the feeder take? ([page](hosting-capacity.md)) | bisection on PV size per node, light and peak load | `hosting_kw` | — (reported per node) | 2 (done) |
| `capacitor_placement` | Where and how big should capacitor banks be? ([page](capacitor-placement.md)) | snapshot x candidates x levels | `placements` | — (recommendation) | 2 (done) |
| `protection_adequacy` | Are devices rated for fault duty and do they see end-of-zone faults? ([page](protection-adequacy.md)) | `faultstudy` (sequence impedances per bus) | `fault_margin`, `fault_current` | STUDY-SC-001..004 | 2 (done) |
| `bess_siting` | Where, how many, how big, and on what schedule should batteries run? ([page](bess-siting.md)) | 24 hourly solves, candidates, MILP (HiGHS) per container count, verified by 24 solves | `placements` + schedule chart | PF (new violations with the schedule) | 3 (done) |
| `contingency_n1` | If an element trips, what is overloaded and what can be backfed? ([page](contingency-n1.md)) | peak snapshot per outage, each tie closed in turn | `n1_unserved` | STUDY-REL-001, STUDY-PF-003 (backfeed) | 3 (done) |
| `losses_energy` | Energy losses over a day; where are they? ([page](losses-energy.md)) | 24 hourly solves, losses read per section | `losses` | — | 3 (done) |
| `voltage_regulation` | Regulator and capacitor control settings; CVR effect ([page](voltage-regulation.md)) | 24 hourly solves keeping control state; CVR set-point search with voltage-dependent loads | `delta_voltage` | STUDY-REG-001/002 | 4 (done) |
| `unbalance` | Phase unbalance and single-phase load distribution ([page](unbalance.md)) | peak snapshot, greedy lateral moves verified on the rebuilt network | `unbalance` | STUDY-PF-006 (VUF) | 4 (done) |
| `harmonics` | Voltage distortion (THD) from non-linear loads and inverters; capacitor resonance ([page](harmonics.md)) | fault study for resonance, then `Solve mode=harmonics` per order (3-13) | `thd` | STUDY-PQ-001..003 | 5 (done) |
| `protection_coordination` | Do series fuses / relays / reclosers operate in order with enough margin? ([page](protection-coordination.md)) | fault study + standard TCC curves | `coordination` | STUDY-TCC-001/002 | 7 (done) |
| `arc_flash` | Incident energy and PPE category at each location ([page](arc-flash.md)) | fault study + IEEE 1584-2018 + clearing times from the curves | `arc_flash` | STUDY-AF-001/002 | 7 (done) |
| `yearly_energy` | A year of energy, losses, hours outside limits, transformer ageing ([page](yearly-energy.md)) | representative days or 8760 hourly solves | `yearly_losses` | — | 8 (done) |
| `microgrid_island` | Can the area below a point run on its DER during an outage? ([page](microgrid-island.md)) | hourly balance + island power flow with a grid-forming unit | `island` | — | 8 (done) |
| `motor_starting` | Voltage dip and starter needed when a motor starts ([page](motor-starting.md)) | locked-rotor solves per starter + IndMach012 dynamics | `voltage_dip` | STUDY-MS-001/002 | 10 (done) |
| `reliability` | SAIFI/SAIDI/CAIDI/ENS from failure rates and protection zones; where to add a fuse or recloser ([page](reliability.md)) | analytic (radial zones), no solve | `interruptions` | — (indices and recommendation) | 5 (done) |

Question catalogue: [what-if-question-catalogue.xlsx](../what-if-question-catalogue.xlsx) lists 229 questions
by study type and for several study types at once, with the tool call, the scenario edits and how each answer is
shown. A scenario can be combined with any study type (`studies`); the study then runs on the changed network.

## Common contract

Every study takes a `StudyRequest` ([contract](../contracts/study-request.schema.json)) and returns a
`StudyResult` ([contract](../contracts/study-result.schema.json)) with:

- `summary` (and `base` / `scenario` / `delta` when a scenario was applied) with: `min_voltage_pu` + node,
  `max_voltage_pu` + node, `max_line_loading_pct` + section, `max_transformer_loading_pct` + device,
  `substation_transformer_loading_pct` (when the substation transformer is part of the request), `losses_kw`, `losses_pct`, `load_kw`, `load_kvar`, `source_kw`, `reverse_flow_kw`, per load level.
- `violations[]` in the main app's `Finding` shape (`rule_id`, `severity`, `title`, `message`, `feeder_code`,
  `element_ids`, `suggestion`, plus `value`, `limit`, `level`), so the findings panel shows them unchanged.
- `recommendations[]`, each with `title`, `effect` (metrics delta), `scenario` (edits to apply).
- `overlays{name → path}` and `legends{name → legend}`.
- `assumptions[]`, `diagnostics`, `engine`, `timings`.

## Violation rule ids

| Rule | Check | Default limit |
|---|---|---|
| STUDY-PF-001 | undervoltage at a node | < 0.95 pu |
| STUDY-PF-002 | overvoltage at a node | > 1.05 pu |
| STUDY-PF-003 | line loading | > 100 % of `normamps` |
| STUDY-PF-004 | transformer loading | > 100 % of kVA |
| STUDY-PF-005 | not converged | — |
| STUDY-PF-006 | voltage unbalance factor V2/V1 (IEC) | > 2 % |
| STUDY-REG-001 | regulator tap changes per day | > 30 |
| STUDY-REG-002 | capacitor switchings per day | > 4 |
| STUDY-DER-001 | hosting limit reached | first binding limit |
| STUDY-DER-002 | reverse power flow at the head or through a regulator | > 0 kW at min load |
| STUDY-SC-001 | fault current above device interrupting rating (with margin) | margin < 20 % |
| STUDY-SC-002 | device does not see the minimum end-of-zone fault | Isc_min < pickup × 1.5 (fuse: × 2) |
| STUDY-SC-003 | section with no device able to clear a fault on it | — |
| STUDY-SC-004 | miscoordination (downstream slower than upstream at a shared fault level) | — |
| STUDY-REL-001 | unserved load after an outage with no backfeed path | > 0 kW |
| STUDY-TCC-001 | miscoordinated pair (upstream not slower by the CTI) | CTI 0.3 s relay-relay, 0.2 s fuse-relay |
| STUDY-TCC-002 | device slower than the limit at the smallest fault | > 2 s |
| STUDY-AF-001 | arc-flash incident energy above any PPE | > 40 cal/cm² |
| STUDY-AF-002 | arc-flash incident energy needing PPE 3+ | > 8 cal/cm² |
| STUDY-MS-001 | dip at the motor above the limit / motor cannot accelerate | > 15 % |
| STUDY-MS-002 | dip at other customers above the flicker limit | 3 / 4 / 6 % by starts per hour |
| STUDY-PQ-001 | voltage THD (IEEE 519) | > 5 % MV, > 8 % LV |
| STUDY-PQ-002 | single harmonic voltage (IEEE 519) | > 3 % MV, > 5 % LV |
| STUDY-PQ-003 | capacitor parallel resonance near a characteristic harmonic | within 0.5 of 3, 5, 7, 11, 13 |

Phase-2 results also carry `table` (the study's main table: title, columns, rows with `ref` and `lonlat`), shown
in the card and in the map legend, and `overlay_levels_by_name`.

Limits are the service defaults (`GRIDWRIGHT_STUDY_*`) and can be overridden per request under `limits`. Findings are
capped at 200 per rule and level. STUDY-REL-001 counts only nodes that should be energised; nodes behind a
normally open switch are reported as `deenergised_nodes`, not as lost load.

## Code layout

Each study type has a folder `src/gridwright_study/studies/<study_type>/` (an `__init__.py` exporting `run`);
`studies/runner.py` runs the base case and what-ifs and dispatches to the folders; shared machinery is in
`src/gridwright_study/core/`.

## Adding a study

1. Pick the id and add it to the `study_type` enum in both contracts and this table.
2. `src/gridwright_study/studies/<id>/` with a module and an `__init__.py` exporting `run`; a branch in `runner._phase2`.
3. Page here with the same sections as the four detailed pages (purpose, inputs, method, outputs, overlay,
   limits, example prompts).
4. Example in `prompts/examples.md`; cue in `prompts/study-planner.system.md`.
5. Main-app integration doc: which card and which overlay the tool emits.
6. Tests per `.claude/CLAUDE.md`.
