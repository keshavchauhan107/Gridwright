# `unbalance`

Example prompts: "Is the feeder unbalanced?", "Which laterals should move to balance the phases?"

## Method

1. At `load_level` (1.0): the IEC voltage unbalance factor (negative / positive sequence voltage) at every
   three-phase node (limit `unbalance_max_pct`, 2 %), the phase currents at the source and the load per phase.
2. Single-phase laterals (a section with one phase hanging from a node with more) are candidates. Greedily, the
   move from the heaviest to the lightest phase that lowers the largest deviation of the phase loads most is taken,
   up to `max_moves` (5); stops when no move gains 1 % of the average phase load.
3. The moves are verified by rewriting the network (`set_phase`: lateral sections, device phases, load phases),
   compiling it again and solving: head-current unbalance, worst VUF and losses after.

## Outputs

`summary`: `max_vuf_pct` + node, `nodes_over_limit`, `head_current_a`, `head_current_unbalance_pct`, `phase_kw`,
`single_phase_laterals`, `moves`, and after the moves `max_vuf_after_pct`, `head_current_unbalance_after_pct`,
`losses_kw_after`. Recommendation: `set_phase` edits (appliable to the stored network after approval).

## Results

RVSD-11KV-013272: head currents 262 / 260 / 229 A (8.6 % unbalance); moving two laterals (73 kW A -> C, 56 kW
B -> C) gives 0.2 %, worst VUF 0.08 -> 0.03 %.

## Change history

| Date | Change |
|---|---|
| 2026-12-12 | First version, implemented |
