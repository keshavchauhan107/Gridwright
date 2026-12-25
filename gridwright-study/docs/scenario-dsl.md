# Scenario DSL (what-if language)

A **scenario** is an ordered list of edits applied to a feeder in memory before studies run. It is JSON (or
YAML in files), validated by [`contracts/scenario.schema.json`](contracts/scenario.schema.json). Decision record:
[ADR 0002](adr/0002-scenario-dsl.md).

```json
{
  "name": "Load +20 % and 1 MW PV at Meadow View",
  "edits": [
    {"op": "scale_load", "target": {"feeder": true}, "factor": 1.2},
    {"op": "add_der", "kind": "pv", "kw": 1000, "pf": 1.0,
     "at": {"place": {"lonlat": [73.8567, 18.5204], "label": "Meadow View"}},
     "control": {"mode": "volt_var", "curve": "ieee1547_default"}}
  ],
  "load_levels": [1.0, 0.1],
  "sweep": null
}
```

## Targets

| Key | Meaning | Resolution |
|---|---|---|
| `node`, `section`, `device` | explicit platform ids | must exist, else 422 `unknown_id` |
| `place: {lonlat, label}` | a point on the map | nearest **energised** node of the feeder (great-circle); recorded as `resolved[].node`, `distance_m` |
| `zone: {downstream_of: <device or node>}` | everything fed through that element | BFS over the radial tree, open switches cut |
| `consumer_class: "..."` | loads of that class | `CustomerLoad.consumer_class` |
| `feeder: true` | the whole feeder | — |
| `section_ids: [...]` | a set of sections | all must exist |

Exactly one target key per edit (`place` and `node` together is an error). A target may also carry `level`
(`auto` | `mv` | `lv` | `any`): `auto` sends a place to medium-voltage nodes when the edit is 200 kW or more, so
1 MW of PV never lands on a 415 V bus.

## Operations

| `op` | Fields | DSS effect | Notes |
|---|---|---|---|
| `scale_load` | `target`, `factor` | `Load.x.kW *= factor` (and kvar) | `factor` > 0; whole-feeder scaling uses `Set loadmult` |
| `add_load` | `at`, `kva`, `pf`, `phases?`, `consumer_class?`, `profile?` | `New Load` on the node or the DT LV bus; with `profile` it follows that daily shape in daily studies | large loads, EV chargers (`profile: ev_home / ev_workplace / ev_depot / ev_public`) |
| `add_der` | `kind: pv|bess|generator`, `at`, `kw`, `kwh?` (bess), `pf?`, `kva?`, `control?`, `schedule?` | `PVSystem` + `InvControl`, `Storage` + `StorageController` or dispatch shape, `Generator` | `control.mode`: `fixed_pf`, `volt_var`, `volt_watt`; `schedule`: 24 values in kW (+ discharge, − charge) |
| `add_capacitor` | `at`, `kvar`, `switched?: {on_pu, off_pu}` | `New Capacitor` (+ `CapControl` when switched) | three-phase nodes only unless `phases` given |
| `set_switch` | `device`, `state: open|closed` | `enabled` on the device's switch line | records a topology change |
| `replace_conductor` | `target` (`section` or `section_ids`), `equipment_id` | new `LineCode` (needs the item in `equipment`) | reconductoring |
| `replace_transformer` | `device`, `equipment_id` | new kVA / impedance | uprating |
| `disable_element` | `section` or `device` | series elements opened (`Open … term=1`); a capacitor and its controller `enabled=no` | N-1 contingency, bank out of service |
| `set_source` | `kvll?`, `pu?`, `mva_sc3?`, `mva_sc1?`, `r1?`, `x1?` | `Edit Vsource.source` | source strength what-ifs |
| `set_profile` | `target` (feeder, node, zone, consumer_class, device), `profile`: a name (request `profiles`, or the defaults: flat, domestic, commercial, industrial_2shift, agricultural_pump, streetlight, ev_*) or 24 values | the loads become fixed loads that take that hour's value in daily runs (losses_energy, bess_siting, voltage_regulation); single solves scale them with the load level | 24 multipliers of each load's kW (1.0 = as connected) |
| `set_control` | `device`, `params`: regulator `vreg`, `band` (V on 120 V); capacitor `on_pu`, `off_pu`, `state` (on/off) | `Edit RegControl` / `CapControl`, capacitor state | protection pickups are read from device attributes, not set here |
| `set_phase` | `section` (start of a single-phase lateral), `phases` (the new phase) | the network is rewritten (lateral, devices, loads) and compiled again | used by the `unbalance` study's recommendations |
| `add_protection` | `section`, `protection: fuse|recloser|breaker|sectionalizer` (default fuse) | nothing electrical (a closed device); the `reliability` study splits its protection zones there | used by the `reliability` study's recommendations; applied in the main app as a new device at the start of the section |

## Ordering

The composer sorts edits into phases before emitting DSS: topology (`set_switch`, `disable_element`) →
equipment (`replace_*`, `set_source`) → loads (`scale_load`, `add_load`, `set_profile`) → DER and capacitors →
controls. Inside a phase, the author's order is kept. The sorted list is returned in `resolved` so the user can
see what was applied.

## Load levels and sweeps

- `load_levels` (default `[1.0]`): every study runs once per level with `Set loadmult`; DER what-ifs default to
  `[1.0, 0.1]` because reverse flow and overvoltage appear at minimum load.
- `sweep: {edit: <index>, field: "kw", values: [100, 200, ...]}` runs the scenario once per value and reports the
  first value at which each limit binds (used by `hosting_capacity` and growth curves).

## Comparison

`compare_with: "base"` (default) solves the untouched feeder with the same studies and levels and fills
`result.base`, `result.scenario`, `result.delta`. `compare_with: "<study_id>"` compares with a stored result
instead (same feeder, same study types required).

## Recommendations are scenarios

Optimisers return their proposals as `edits` (`add_capacitor`, `add_der kind=bess`, `replace_conductor`) under
`result.recommendations[].scenario`, so any recommendation can be re-run, modified or applied in the main app
through its own edit commands without a new vocabulary.

## Change history

| Date | Change |
|---|---|
| 2026-12-11 | First version: 11 operations, 6 target kinds, load levels, sweeps, comparison |
| 2026-12-12 | Phase 4: `set_control` (regulators, capacitors) and `set_phase` (rebuilds the circuit) |
| 2026-12-12 | Implemented 9 ops; target `level`; a battery in a snapshot dispatches at `kw` (negative = charging); volt-var uses the IEEE 1547 category B curve; `sweep` and `compare_with: <study_id>` not implemented yet |
