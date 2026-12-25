# `hosting_capacity`

Example prompts: "How much solar can this feeder take?", "How much more PV can node N47 take?"

## Purpose

The largest PV system each node can take before a limit is newly broken, and which limit binds first.

## Inputs (`options`)

| Option | Default | Meaning |
|---|---|---|
| `nodes` | automatic | node ids to test; otherwise `max_nodes` three-phase MV nodes spread from the head to the far ends |
| `max_nodes` | 20 | automatic sample size |
| `max_kw` | 10000 | upper end of the search |
| `step_kw` | 50 (10 when `max_kw` <= 1000) | resolution |
| `limits` | `vmax`, `line_loading`, `transformer_loading` | add `reverse_flow` to forbid export to the source |
| `load_levels` | `[0.1, 1.0]` | every size is checked at each level |

## Method

One `PVSystem` (unity power factor, kVA = 1.1 x kW) is moved node to node; its size is found by bisection. A size is
acceptable when no element newly breaks a limit. An element already beyond its limit in the base case only counts
when the PV makes it worse by more than 1 percentage point (0.002 pu for voltage), so one overloaded transformer does
not make the whole feeder host nothing. A feeder whose base case does not converge is not assessed
(`summary.not_assessed_reason`).

## Outputs

`summary`: `nodes_tested`, `min_hosting_kw` + node, `median_hosting_kw`, `max_hosting_kw` + node,
`binding_limits` (count per limit). `details.nodes`: per node `hosting_kw`, `binding`, `at_least` (true when even
`max_kw` breaks nothing). `table`: lowest first. Recommendation: connect large PV at the node with the highest
hosting (an `add_der` edit).

## Overlay

`hosting_kw` on the tested nodes (red low, green high), markers on the lowest and highest node, at the first load
level (light load).

## Limits and notes

- A sample of nodes, not every node; pass `nodes` for specific points.
- One PV at a time: the hosting of two sites together is not their sum.
- On RVSD-11KV-013272 (20 nodes, 8-9 s): 4.35-9.6 MW, line loading binds everywhere. The test feeder's binding point
  (5.85 MW at N2, 300 A line) is checked by re-running the PV one step above and below.

## Change history

| Date | Change |
|---|---|
| 2026-12-12 | First version, implemented |
