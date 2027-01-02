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
| `place: {lonlat, label}` | a point on the map | nearest **energised** node of the feeder (great-circle); recorded as `resolved[].nodes`, `distance_m`. Away from the network a new line is added, see [below](#places-away-from-the-network) |
| `zone: {downstream_of: <device or node>}` | everything fed through that element | BFS over the radial tree, open switches cut |
| `consumer_class: "..."` | loads of that class | `CustomerLoad.consumer_class` |
| `feeder: true` | the whole feeder | — |
| `section_ids: [...]` | a set of sections | all must exist |

Exactly one target key per edit (`place` and `node` together is an error). A target may also carry `level`
(`auto` | `mv` | `lv` | `any`): `auto` sends a place to medium-voltage nodes when the edit is 200 kW or more, so
1 MW of PV never lands on a 415 V bus.

### Places away from the network

A load, DER or capacitor at a `place` is connected according to its distance from the nearest node:

| Distance | What happens |
|---|---|
| up to 100 m | connected at the node itself |
| 100 m to 20 km | a straight new line from the node, with the default conductor (`conductor.default`). Its length is reported as an assumption, and `resolved[].connection` has its voltage at the far end, loading and losses per load level. A limit broken there is a finding with `place`. A real route is longer |
| over 20 km | refused with `place_unresolved`: the feeder does not serve that place |

The distances are `connection.direct_m` and `connection.max_km` in `defaults/assumptions.yaml`. With `level: auto` a
place that needs a new line goes to a medium-voltage node. A motor start (`motor_starting`) and an island
(`microgrid_island`) still use the nearest node and report the distance as an assumption.

## Operations

| `op` | Fields | DSS effect | Notes |
|---|---|---|---|
| `scale_load` | `target`, `factor` | `Load.x.kW *= factor` (and kvar) | `factor` > 0; whole-feeder scaling uses `Set loadmult` |
| `add_load` | `at`, `kva`, `pf?`, `phases?`, `consumer_class?`, `profile?` | `New Load` on the node or the DT LV bus; with `profile` it follows that daily shape in daily studies | large loads, EV chargers (`profile: ev_home / ev_workplace / ev_depot / ev_public`) |
| `add_der` | `kind: pv|bess|generator`, `at`, `kw`, `kwh?` (bess), `pf?`, `kva?`, `control?`, `schedule?` | `PVSystem` + `InvControl`, `Storage` + `StorageController` or dispatch shape, `Generator` | `control.mode`: `fixed_pf`, `volt_var`, `volt_watt` (PV); `schedule` (battery): 24 values in kW (+ discharge, − charge), see [below](#battery-schedules) |
| `add_capacitor` | `at`, `kvar`, `switched?: {on_pu, off_pu}` | `New Capacitor` (+ `CapControl` when switched) | three-phase nodes only unless `phases` given; `switched: {}` takes the default voltages (on below 0.98 pu, off above 1.03 pu); `resolved[].state_by_level` tells whether it is on at each load level |
| `set_switch` | `device`, `state: open|closed` | `enabled` on the device's switch line | records a topology change |
| `replace_conductor` | `target` (`section` or `section_ids`), `equipment_id` | new `LineCode` (needs the item in `equipment`, in use on the feeder or not) | reconductoring; a cable may be replaced by an overhead line and the other way round |
| `replace_transformer` | `device`, `equipment_id` | new kVA / impedance | uprating |
| `disable_element` | `section` or `device` | series elements opened (`Open … term=1`); a capacitor and its controller `enabled=no` | N-1 contingency, bank out of service |
| `set_source` | `pu?`, `mva_sc3?`, `mva_sc1?`, `r1?`, `x1?` | `Edit Vsource.source` | source strength what-ifs |
| `set_profile` | `target` (feeder, node, zone, consumer_class, device), `profile`: a name (request `profiles`, or the defaults: flat, domestic, commercial, industrial_2shift, agricultural_pump, streetlight, ev_*) or 24 values | the loads become fixed loads that take that hour's value in daily runs (losses_energy, bess_siting, voltage_regulation); single solves scale them with the load level | 24 multipliers of each load's kW (1.0 = as connected) |
| `set_control` | `device`, `params`: regulator `vreg`, `band` (V on 120 V); capacitor `on_pu`, `off_pu`, `state` (on/off) | `Edit RegControl` / `CapControl`, capacitor state | protection pickups are read from device attributes, not set here |
| `set_phase` | `section` (start of a single-phase lateral), `phases` (the new phase) | the network is rewritten (lateral, devices, loads) and compiled again | used by the `unbalance` study's recommendations |
| `add_protection` | `section`, `protection: fuse|recloser|breaker|sectionalizer` (default fuse) | nothing electrical (a closed device); the `reliability` study splits its protection zones there | used by the `reliability` study's recommendations; applied in the main app as a new device at the start of the section |

A field an operation does not use (`kvll` on `set_source`, `schedule` on a PV system, a `curve` the service does not
have) changes nothing. It is listed in `resolved[].ignored` and as a sentence in `diagnostics.warnings`. An edit at a
node without supply gets a warning too. Values left open (`pf`, `kwh`, the inverter's kVA, the voltages of a switched
bank) take the defaults and are reported in `assumptions` with `element: "scenario:<edit index>"`.

### Battery schedules

`schedule` holds the battery's kW for each hour of the day. It must stay within `kw`, and the energy it moves within
`kwh` between the charge limits; without `kwh` the battery gets enough for the schedule, reported as an assumption.
`losses_energy`, `yearly_energy` and the other daily studies follow it hour by hour. A single power flow has no hour
and keeps the battery at `kw`, which `resolved[].note` says.

## Ordering

The composer sorts edits into phases before emitting DSS: topology (`set_switch`, `disable_element`) →
equipment (`replace_*`, `set_source`) → loads (`scale_load`, `add_load`, `set_profile`) → DER and capacitors →
controls. Inside a phase, the author's order is kept. The sorted list is returned in `resolved` so the user can
see what was applied.

## Load levels and sweeps

- `load_levels` (default `[1.0]`): every study runs once per level with `Set loadmult`; DER what-ifs default to
  `[1.0, 0.1]` because reverse flow and overvoltage appear at minimum load.
- `sweep: {edit: <index>, field: "kw", values: [100, 200, ...]}` runs the scenario once per value (up to 30) and
  reports the first value at which each limit is newly broken. `field` is one number the edit uses: `factor`, `kw`,
  `kwh`, `kva`, `kvar`, `pf`, `pu`, `mva_sc3` or `mva_sc1`; `edit` is 0 when left out. The field may be missing from the
  edit: the scenario's own result is then the last value.
- `result.details.sweep` has a row per value (`min_voltage_pu`, `max_voltage_pu`, loadings, losses, new violations by
  rule), `first_break` (rule -> value), `titles` (rule -> title) and `largest_without_new_violation`. The same rows are
  the study's `table`. Only the power flow is swept; other `studies` run on the scenario itself.

## Comparison

Every what-if solves the untouched feeder with the same levels and fills `result.base`, `result.scenario`,
`result.delta`. `compare_with: "<study_id>"` compares with a stored study of the same feeder **as well**:
`result.compared_with` has, for each load level both were solved at, the other study's figures (`other`), this study minus
it (`delta`), the violations new and cleared against it, and `same_network: false` when the network or equipment has
changed since. Without a common load level the request fails and names both lists.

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
| 2027-01-02 | `sweep`, `compare_with: <study_id>`, `switched` and `schedule` implemented; a new line to places away from the network, refusal beyond 20 km; fields without effect are reported; conductors need not be in use on the feeder |
