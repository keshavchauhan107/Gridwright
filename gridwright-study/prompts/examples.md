# Examples: question → request → answer shape

Few-shot material for the engineer specialist and the test suite (`tests/test_examples.py` replays each request
against the five-bus fixture once the code exists). Feeder codes are placeholders; `lonlat` values are the result
of the main app's geocoding step, never typed by the model.

## 1. "What if I add 1 MW PV generation at Meadow View?"

Tool: `what_if`

```json
{
  "feeder": "RVSD-11KV-013272",
  "scenario": {
    "name": "PV 1 MW at Meadow View",
    "edits": [
      {"op": "add_der", "kind": "pv", "kw": 1000, "pf": 1.0,
       "at": {"place": {"lonlat": [73.8567, 18.5204], "label": "Meadow View"}},
       "control": {"mode": "volt_var", "curve": "ieee1547_default"}}
    ]
  },
  "studies": ["powerflow", "protection_adequacy"],
  "compare_with": "base"
}
```

Answer shape: "At peak load the PV raises the voltage at N47 (nearest node, 35 m from the point) from 0.962 to
0.991 pu and cuts losses from 41 kW to 29 kW. At minimum load (10 %) the same bus reaches 1.054 pu, above the
1.05 limit: 1 overvoltage violation (STUDY-PF-002). Reverse flow of 620 kW through S3 at minimum load. Fault
current at the DT fuse F12 rises 4 %; margins stay above 20 %. Recommendations: volt-var already on; limit export
to 800 kW or move the connection to N45 (trunk). Overlay: delta_voltage."

## 2. "What happens to the network if we increase load by 20 %? Where do violations occur?"

Tool: `what_if`

```json
{
  "feeder": "RVSD-11KV-013272",
  "scenario": {"name": "Load +20 %", "edits": [{"op": "scale_load", "target": {"feeder": true}, "factor": 1.2}]},
  "studies": ["powerflow"],
  "compare_with": "base"
}
```

Answer shape: table base → +20 % for min voltage (node), max loading (section), losses; list of new
violations (undervoltage nodes beyond N31, S2 at 108 % of rating); overlay `delta_voltage` then `loading`.

## 3. "Where are the best locations for capacitor banks on this feeder, and how much will each improve voltage and reduce losses?"

Tool: `run_study`

```json
{
  "feeder": "RVSD-11KV-013272",
  "study_type": "capacitor_placement",
  "options": {"bank_sizes_kvar": [150, 300, 450, 600], "max_banks": 3, "objective": "losses_then_voltage",
              "candidate_nodes": "three_phase_only", "load_levels": [1.0, 0.5]}
}
```

Answer shape: ranked table (node, kvar, ΔVmin pu, Δlosses kW and %, payback note absent), the chosen set with
combined effect, a warning if any level overcompensates (voltage above 1.05 at 50 % load). Overlay `placements`.
Recommendations are `add_capacitor` edits.

## 4. "Are our protective devices adequately rated for fault conditions? Where could a breaker fail to clear a short circuit?"

Tool: `run_study`

```json
{
  "feeder": "RVSD-11KV-013272",
  "study_type": "protection_adequacy",
  "options": {"fault_types": ["3ph", "slg", "ll"], "fault_resistance_ohm": [0, 20], "margin_min_pct": 20}
}
```

Answer shape: per device (breaker, recloser, fuse): max fault current seen, interrupting rating, margin %,
PASS/FAIL (STUDY-SC-001); per protected zone: minimum end-of-zone fault current vs pickup, reach PASS/FAIL
(STUDY-SC-002, "fails to see a 20 Ω fault at the end of S9"); sections with no device able to clear → listed and
hatched (STUDY-SC-003). Overlay `fault_margin`, secondary `fault_current`.

## 5. "Analyse the network to identify the optimal BESS locations and the minimum number of containers, with sizing and charge/discharge schedules to maximise peak-load reduction while satisfying power, energy and SoC constraints."

Tool: `run_study`

```json
{
  "feeder": "RVSD-11KV-013272",
  "study_type": "bess_siting",
  "options": {
    "container": {"kw": 500, "kwh": 1000, "soc_min": 0.1, "soc_max": 0.9, "eff_roundtrip": 0.88},
    "max_containers": 4, "candidate_nodes": "three_phase_only",
    "profile": "daily_default", "objective": "peak_reduction",
    "constraints": {"vmin_pu": 0.95, "vmax_pu": 1.05, "line_loading_max_pct": 100, "daily_cycles_max": 1}
  }
}
```

Answer shape: containers needed (minimum that meets the target or the best achievable with `max_containers`),
node per container, kW/kWh, the 24-hour schedule (charge hours, discharge hours, SoC trace), peak before → after
(kW and %), losses before → after, constraint check. Overlay `placements`; card with the schedule chart.
Recommendations are `add_der kind=bess` edits with `schedule`.

## 6. "Is this feeder OK?" (no change)

Tool: `run_study` `powerflow`. Answer: min voltage, max loading, losses, violations, overlay `voltage`.

## 7. "If S4 trips, can we backfeed from the tie at D88?"

Tool: `what_if` with `disable_element {section: "S4"}` and `set_switch {device: "D88", state: "closed"}`,
studies `powerflow`. Answer: served load %, worst voltage on the backfed part, overloads on the tie path.

## 8. "How much more PV can N47 take?"

Tool: `run_study` `hosting_capacity` with `options.nodes: ["N47"]`, `step_kw: 100`, `limit: ["vmax", "loading",
"reverse_flow"]`. Answer: kW at which each limit binds, and which binds first. Overlay `hosting_kw`.

## 9. "What is the THD on this feeder? Any resonance with the capacitors?"

Tool: `run_study` `harmonics` (options `nonlinear_share` / `spectrum` if the user gives them). Answer: highest THD
and where, nodes over the IEEE 519 limits (5 % / 3 % MV, 8 % / 5 % LV), banks near resonance with their order, and
one line that the load spectra are typical values. Overlay `thd`.

## 10. "What are SAIFI and SAIDI here, and where should we add fuses?"

Tool: `run_study` `reliability` (options `max_devices`, `protection_kind`, `rates` if given). Answer: SAIFI, SAIDI,
CAIDI, ENS; the proposed fuses/reclosers and SAIDI before → after; one line that failure rates are typical values.
"Apply it" -> `apply_study_recommendation` (adds the devices after approval). Overlay `interruptions`.
Not to be confused with N-1 ("if S4 trips"), which is one outage at a time.

## 11. "Are the fuses coordinated? What arc flash energy at the breaker?"

Tools: `run_study` `protection_coordination` (pairs, miscoordinated, worst margin, suggested time dials) and
`run_study` `arc_flash` (worst cal/cm², PPE category counts). Say the curves are chosen from ratings unless settings
are given.

## 12. "Can we start a 200 kW motor at the pump house?"

Tool: `run_study` `motor_starting` with `options {kw: 200, place: {label: "pump house"}}` (the app geocodes it).
Answer: dip at the motor and at customers vs limits, can it start, the starter needed, time to speed.

## 13. "What are the annual losses? Can the area below SW-12 run as a microgrid for 4 hours?"

Tools: `run_study` `yearly_energy`; `run_study` `microgrid_island` with `options {boundary: "SW-12", duration_h: 4}`
(with new DER: `what_if` add_der + studies [microgrid_island]). Answer: MWh and hours outside limits; holds or not,
battery needed.

## 14. "Add 50 EV chargers of 7 kW at Meadow View" / "what is the payback?"

Tool: `what_if` add_load {kva 368, pf 0.95, consumer_class EV, profile ev_home} with studies [powerflow,
losses_energy]. Payback questions read `recommendations[].economics` (typical tariffs unless given).

## 15. "Run a load flow on both feeders of Ashbourne"

Tool: `run_study` powerflow with `substation: "Ashbourne"`. Answer from `by_feeder`; for "can X backfeed Y" use
contingency_n1 and `by_feeder[Y].backfed_by`.

## 16. Which limit is closest after a 20% load increase?

Use the load scaling example above with `studies: ["powerflow"]`. Report the limiting thermal element and its loading margin in percentage points at the first load level. Use pu for the closest voltage bound. Give the violation count, isolated nodes, open boundaries and connected load from the corresponding case. Compare the input revision with the export when reporting a saved comparison.

## 17. "Which transformers are loaded above 80 %?" / "What is the power factor of each lateral?"

Tool: `study_table` `{kind: "transformers", sort: "loading_pct", at_least: 80}`, or `{kind: "laterals", sort: "pf"}`.
Answer: how many of how many, then the first few with their value; the card holds the table. For "after the change" run
the `what_if` first and pass its `study_id` (with `case: "change"`: what it changed most).

## 18. "How big can a PV plant at N47 be: 500 kW, 1, 2 or 3 MW?"

Tool: one `what_if` with the field left out of the edit and stepped through:

```json
{
  "feeder": "RVSD-11KV-013272",
  "scenario": {
    "edits": [{"op": "add_der", "kind": "pv", "at": {"node": "N47"}}],
    "sweep": {"edit": 0, "field": "kw", "values": [500, 1000, 2000, 3000]}
  }
}
```

Answer: the largest value without a new violation, and which limit breaks at which value. Without values in the question,
`hosting_capacity` answers instead.

## 19. "And with 1 MW instead? Is that better than the last one?"

Tool: `what_if` with the new scenario and `compare_with` = the previous study id. Answer from `compared_with`: lowest
voltage, loading and losses of both, and violations new or cleared against the earlier scenario.

| Date | Change |
|---|---|
| 2027-01-02 | Added load-growth margin and isolation reporting. |
| 2027-01-02 | Examples 17-19: results table, sweep, comparison with an earlier study. |

