# Roadmap

Each phase ends with working, tested software and updated docs (this folder, `prompts/`, and the main repo's
`prompt.md` section 23 and flow doc 27).

| Phase | Deliverables | Acceptance |
|---|---|---|
| 0. Design (done 2026-12-11) | Architecture, names, contracts, scenario DSL, study pages, prompts, `.claude/` agents and commands, ADRs | Reviewed by the user |
| 1. Core + what-if (done 2026-12-12) | Exporter with `--check`, engine wrapper, `powerflow`, `load_growth`, `der_impact`, scenario composer, violation checker, overlays `voltage/loading/delta_*`, results store, API + MCP, CLI. Main app: client, `run_study`/`what_if`/`study_status`/`get_study`/`show_study_overlay`/`compare_studies` tools, engineer specialist, rule-planner intents, study card, `show_overlay`/`clear_overlay` actions, study map layers and legend, test hook | Met: 12 real feeders export and solve (energy balance within 1 %); "+20 % load" and "1 MW PV at Meadow View" answered in chat (built-in planner) with an overlay, checked in a browser. Not done in phase 1: protection objects in the export, `set_profile`/`set_control`, a Study panel (violations use the findings panel), PostgreSQL result store (SQLite only) |
| 2. Placement and protection (done 2026-12-12) | `hosting_capacity`, `capacitor_placement`, `protection_adequacy`; study results table in the map legend (rows fly to the element); phase-2 cards; planner intents; director walkthroughs with screenshots | Met: capacitor recommendation re-runs with the same effect (within 0.02 kW); source fault current matches the hand calculation (0.2 %); hosting binding point verified one step either side; all three answered in chat on a real feeder and walked in a browser with no console errors. Not done: fan-out of candidate solves over worker processes (not needed: the largest feeder takes 1-9 s per study); TCC-based coordination (no curves in the data) |
| 3. Storage and time series (done 2026-12-12) | `bess_siting` (MILP with HiGHS, greedy fallback), `losses_energy`, `contingency_n1`, daily profiles (request or default shape), schedule line chart in the card, planner intents | Met: BESS schedule verified by 24 real solves (within 1 % of the optimiser); minimum container count reported with the curve for 1..N; energy balance over the day within 0.5 %; N-1 restoration through a tie tested. Not done: profiles from the platform database (none exist yet), yearly (8760) runs, multi-feeder ties |
| 4. Controls and quality (done 2026-12-12) | `voltage_regulation` (controls over a day, CVR), `unbalance` (VUF, lateral moves), `set_control` and `set_phase` scenario ops, compare card for several studies, apply-recommendation flow through approvals | Met: recommendations become platform edit commands only after approval, are re-validated and re-checked with a power flow, and undo restores the network (tested, and run live on a workspace copy) |
| 5. Power quality and reliability (done 2026-12-13) | `harmonics` (THD per node against IEEE 519, capacitor resonance), `reliability` (SAIFI/SAIDI/CAIDI/ENS, fuse/recloser placement), `add_protection` scenario op and its apply mapping, `thd` and `interruptions` overlays, cards and planner intents | Met: applying the reliability recommendation as a scenario gives the promised SAIDI (tested); harmonics runs on all 12 real feeders (NaN from 0 kW loads fixed; a non-converging feeder is reported as not assessed). Not done: measured spectra (none in the data), reliability with backfeed through ties, momentary interruptions (MAIFI) |
| 6. Profiles, economics, momentary (done 2026-12-13) | `set_profile` and `add_load.profile` (EV and other daily shapes), cost / benefit on every priced recommendation, MAIFI and fuse-saving, customer-weighted indices, harmonic spectra per class and per load | Met: EV home charging moves the fixture peak to 20:00 with the expected energy (within 2 %); economics arithmetic tested per effect kind; fuse-saving off lowers MAIFI and raises SAIFI; equal customer weights reproduce the supply-point indices |
| 7. Protection curves (done 2026-12-13) | `protection_coordination` (TCC library: IEC/IEEE relays, K/T fuses, recloser A/D; CTI; suggested dials), `arc_flash` (IEEE 1584-2018) | Met: Annex D.1 arcing currents reproduced; RVSD 7 miscoordinated pairs all fixed by the suggested dials |
| 8. Network scope (done 2026-12-13) | `yearly_energy` (representative days or 8760), `microgrid_island`, reliability islanding, several feeders (`networks`, `substation`, `by_feeder`) | Met: representative days equal the 8760 run on a synthesised year; merged Ashbourne pair balances within 0.001 kW; CIM9004/2083 restore 13 outages through their shared tie |
| 9. DER devices (done 2026-12-13) | `pv`, `bess`, `generator` device types in the platform; export like `add_der`; `add_der` applicable | Met: stored and what-if DER give equal results (6 cases) |
| 10. Dynamics (done 2026-12-13) | `motor_starting` (locked rotor + IndMach012 dynamics) | Met: dynamic and static dips agree within 0.1 point; transient stability left out (no exciter/governor models) |
| Later | Transient stability (second engine), ground/directional relays, real relay settings, pandapower cross-check | — |

## Open questions for the user

- Source fault levels (MVAsc) per substation: is there a table, or should defaults be used?
- Load profiles: are there metered daily shapes per feeder or consumer class?
- Device interrupting ratings: are they in the equipment library (`breaking_ka`), or do they need to be added?
- Standard BESS container size used by the utility (default assumed 500 kW / 1 MWh).
- Should results be stored in the platform PostgreSQL (schema `gridwright_study`) or locally only?

## Phase 5 notes (2026-12-13)

- A what-if can run any study type on the changed network (the app's `what_if` used to allow only powerflow,
  der_impact and load_growth). Harmonics now solves the power flow before its fault study: an added PV made the
  fault study fail.

- `disable_element` on a capacitor used to open its terminal, and the control-state restore before every solve
  closed it again. Capacitors and their CapControl are now `enabled=no`.
- Harmonic emission is not in the data: the load spectra and non-linear shares are assumptions and are reported.
- Reliability supply points are the platform loads (mostly distribution transformers); with customer counts per
  load the indices would become per customer.

## Phase 4 notes (2026-12-12)

- Unbalance is now the IEC voltage unbalance factor (V2/V1, limit 2 %) everywhere, replacing the earlier
  deviation-from-average measure.
- Applying a recommendation maps: set_switch, replace_conductor, replace_transformer, add_capacitor (a short new
  section with a shunt capacitor), set_control, set_source, set_phase. PV, batteries, load growth and outages cannot
  be applied (no device type, or not a network change) and are reported as skipped.
- `src/gridwright_study` is arranged by study type: `core/` and `studies/<study_type>/` (user request).
- Found on the way: "which laterals should move?" was caught by the planner's "move feeder" rule; study intents
  now run first.

## Phase 3 notes (2026-12-12)

- PuLP 4 changed its API (variables from the problem, `var == var` is a Python comparison, solve returns statistics):
  the code supports both.
- Many DTs in the CYME data carry identical loads, so outages are grouped by the set of loads they cut, not by kW.
- Daily studies use a typical shape unless a profile is given; real metered profiles would sharpen BESS and losses.

## Phase 2 notes (2026-12-12)

- Fault study results depend on the source impedance in the data; RVSD's gives 26.3 kA at the 11 kV head.
- CYME fuse `interrupting_ka` (600) is not a usable rating; defaults are used and every such finding says so.
- Regulator taps and capacitor states are now reset before every solve (they used to carry over between solves).
- Fixed in the main app on the way: "this feeder take?" was read as a feeder named "take".

## Phase 1 notes (2026-12-12)

- The PV what-if adds verified recommendations when it causes overvoltage: volt-var on the inverter, and the
  largest export at the same node that stays within limits (binary search, each step a real solve).
- Real data issues found and reported, not hidden: `interrupting_ka` holds amps (29000 = 29 kA), `rated_kv` of some
  transformer items holds the kVA, some loads have 0 kVA, and CIM reference feeders hang MVA loads on 10-25 kVA units.
- Frequency is 50 Hz unless the request says otherwise; the US CIM feeders need `frequency_hz: 60`.
