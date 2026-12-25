# `capacitor_placement`

Example prompt: "Where are the best locations to install capacitor banks on this feeder, and how much will each
improve voltage and reduce losses?"

## Purpose

Rank candidate nodes for shunt capacitor banks and choose a set (size and location) that reduces losses and
lifts the minimum voltage without overvoltage at light load.

## Inputs (`options`)

| Option | Default | Meaning |
|---|---|---|
| `bank_sizes_kvar` | `[150, 300, 450, 600]` | discrete sizes available |
| `max_banks` | 3 | at most this many new banks |
| `candidate_nodes` | `three_phase_only` | or an explicit list of node ids |
| `load_levels` | `[1.0, 0.5]` | peak and light load; light load guards against overcompensation |
| `objective` | `losses_then_voltage` | or `voltage_then_losses`, `losses_only` |
| `switched` | `false` | propose `CapControl` (voltage-switched) banks when light load would overcompensate |
| `pf_target` | `0.98` | reactive compensation cap at the head |

## Method

1. Base solve at each level; record losses, min voltage, head kvar.
2. **Sensitivity ranking:** for each candidate node, inject 1 kvar (linearised) and read the loss change
   (`∂losses/∂Q`) and the voltage change at the worst node. Keep the top 15 candidates.
3. **Greedy:** repeatedly add the (node, size) pair with the best objective improvement at peak that does not
   violate `vmax` at light load or push head kvar beyond `pf_target`; stop at `max_banks` or when the improvement
   is under 0.5 % of base losses.
4. **1-swap local search:** try moving each chosen bank to a neighbouring candidate or changing its size; accept
   improvements.
5. Each candidate in the final ranked table is evaluated **alone** (ΔVmin, Δlosses) and the chosen set
   **together**.

## Outputs

- `ranking[]`: node, kvar, ΔVmin pu, Δlosses kW and %, Δhead kvar, overvoltage at light load (yes/no).
- `chosen[]` with combined effect and `recommendations[]` as `add_capacitor` edits (with `switched` thresholds
  when needed).
- `summary.base` / `summary.scenario` (chosen set applied) / `delta`.

## Overlays

- `placements`: markers at ranked candidates, size by kvar, colour by rank; chosen set outlined.
- `voltage` after the chosen set; `delta_voltage` vs base.

## Limits and notes

- Discrete sizes and a greedy search give a good, not provably optimal, set; the page says "lowest-loss set
  found".
- Costs are not modelled; the ranking is engineering benefit only.
- Candidates exclude single-phase laterals unless listed explicitly.

## As implemented (2026-12-12)

- Candidates: three-phase medium-voltage nodes, at most `max_candidates` (80) spread over the feeder; each gets a
  trial bank of the smallest size at peak; the best `shortlist` (8) go to the search.
- `objective`: `auto` (default) picks `voltage_then_losses` when the feeder is below `vmin_pu`, else
  `losses_then_voltage` (losses lead, voltage breaks ties); `losses_only` also exists.
- A set is rejected for overvoltage (peak or light load) or a leading head below `pf_target` (0.98). With
  `switched: auto` a bank that only fails at light load is proposed as switched (off at light load).
- Greedy until `max_banks` (3) or a gain below `min_gain_pct` (0.5 % of base losses), then one pass of local search.
  When nothing qualifies, `summary.no_bank_reason` says why (for example "the head is already leading").
- Regulator taps and capacitor states are reset before every solve, so results do not depend on solve order.
- On RVSD-11KV-013272 (5-6 s): one 600 kvar bank cuts losses 68.6 -> 67.9 kW and lifts the lowest voltage
  0.971 -> 0.974 pu; the recommendation re-runs as a what-if with the same effect (tested).

## Change history

| Date | Change |
|---|---|
| 2026-12-11 | First version |
| 2026-12-12 | Implemented; see "As implemented" |
