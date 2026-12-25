# `bess_siting`

Example prompt: "Identify the optimal BESS locations and minimum number of containers, optimising battery sizing
and charging/discharging schedules to maximise peak-load reduction and improve network performance while
satisfying power, energy and state-of-charge constraints."

## Purpose

Choose nodes, the number of standard containers, their kW/kWh and a 24-hour charge/discharge schedule that cut
the feeder (or a substation transformer's) peak as much as possible while keeping voltages, loading and battery
constraints within limits.

## Inputs (`options`)

| Option | Default | Meaning |
|---|---|---|
| `container` | `{kw: 500, kwh: 1000, soc_min: 0.1, soc_max: 0.9, eff_roundtrip: 0.88}` | one standard unit |
| `max_containers` | 4 | upper bound of the search |
| `target_peak_reduction_pct` | none | if set, find the **minimum** containers reaching it |
| `candidate_nodes` | `three_phase_only` | or explicit ids |
| `profile` | `daily_default` | 24 load multipliers; a named profile from the request or the default shape |
| `objective` | `peak_reduction` | or `peak_then_losses` |
| `constraints` | `{vmin_pu, vmax_pu, line_loading_max_pct, daily_cycles_max: 1, soc_end_equals_start: true}` | |
| `measure_at` | `head` | or a device id (a substation transformer) |

## Method

1. Daily base run (`mode=daily stepsize=1h number=24`) → hourly load at `measure_at`, hourly min voltage,
   hourly losses.
2. **Candidate ranking:** at the peak hour, sensitivity of head power and of the worst voltage to 1 kW injected
   at each candidate; keep the top 10.
3. **Sizing and schedule (per container count n = 1..max):**
   - With `highspy`/`pulp` installed: a 24-step MILP, variables charge/discharge kW per container per hour,
     SoC, binary site selection; objective minimise peak (and losses proxy); constraints: power ≤ kw, energy
     bounds via SoC, efficiency, one cycle per day, SoC end = start; network constraints as linearised
     voltage/loading sensitivities from step 2.
   - Without a solver: greedy peak shaving (discharge the top hours, charge the valley hours) with the same
     constraints checked after the fact.
4. **Verification:** apply the schedule as `Storage` elements with a dispatch `LoadShape` and re-run the daily
   solve in OpenDSS; recompute peak, min voltage, loading and losses from the real solve. A schedule that
   violates a limit in the real solve is tightened (power scaled down) and re-verified.
5. Pick the smallest n that meets `target_peak_reduction_pct` if given, else the n with the best objective per
   container (diminishing returns cut-off 3 %).

## Outputs

- `containers[]`: node, kw, kwh, schedule[24] (+ discharge, − charge), soc[25].
- `peak_before_kw`, `peak_after_kw`, `peak_reduction_pct`, `losses_before_kwh`, `losses_after_kwh`,
  `min_voltage_before/after`.
- `per_count[]`: peak reduction for n = 1..max (shows diminishing returns).
- `recommendations[]` as `add_der kind=bess` edits with `schedule`.

## Overlays and cards

- `placements`: container markers sized by kWh, labelled "2 × 500 kW / 1 MWh".
- `loading` on the trunk at the peak hour after BESS; `delta_loading` vs base.
- Card: 24-hour chart with load before/after and SoC; table per container.

## Limits and notes

- Degradation, tariffs and capex are not modelled; the choice is engineering benefit per container.
- The linearised network constraints are verified by a real solve; the reported numbers always come from the
  verified solve.
- A profile is required; with none, `daily_default` is used and listed as an assumption.

## As implemented (2026-12-12)

- The day is 24 snapshot solves with the load scaled by the hourly shape (request `profiles.load`, `options.profile`,
  else `load.daily_default`, an assumption). Batteries are fixed loads (`status=fixed`, negative kW = discharge), so
  the shape does not scale them.
- Candidates: up to `max_candidates` (30) three-phase MV nodes; each is scored by the head reduction per kW of one
  container discharging at the peak hour (this ratio carries the loss savings into the optimisation); the best
  `shortlist` (6) go to the MILP.
- MILP (PuLP 4 + HiGHS) per container count N = 1..`max_containers`: integer containers per site (`max_per_site`),
  charge/discharge <= containers x kW, state of charge within soc_min..soc_max x kWh with sqrt(round-trip)
  efficiency each way, end = start, discharge energy <= `daily_cycles_max` x usable energy, no export unless
  `allow_export`; minimise the day's peak at the head (tiny penalty on throughput). Voltage and loading are not in
  the MILP: the chosen schedule is re-solved hour by hour and any new violation is reported (findings,
  `hours_with_new_violations`), not silently tightened.
- Choice of N: the smallest meeting `target_peak_reduction_pct`, else the smallest after which one more container
  adds less than `min_gain_pct` (3 %) of the base peak. `per_count` lists the peak for every N.
- Without PuLP/HiGHS: `solver: greedy` (all containers at the best site, shave the highest hours down to a common
  level, recharge in the lowest).
- Test feeder: 1 container cuts the peak 24.75 % (MILP 24.77 %). RVSD-11KV-013272: 3 containers at one site,
  4,686 -> 3,912 kW (-16.5 %), 6 s; 1/2/3/4 containers give 8.8/13.1/16.5/18.3 %.

## Change history

| Date | Change |
|---|---|
| 2026-12-11 | First version |
| 2026-12-12 | Implemented; see "As implemented" |
