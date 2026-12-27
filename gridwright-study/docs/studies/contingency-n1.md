# `contingency_n1`

Example prompts: "Run an N-1 contingency study", "What happens if section S4 trips? Can we backfeed?"

## Method

- Outages: sections carrying a closed switching or protective device (the points where a fault can be isolated), or
  `options.elements`. Ranked by the load they cut off; switches in series that cut off the same set of loads count
  as one outage (`same_effect_outages`). At most `max_contingencies` (40).
- For each outage, the section's elements are opened and the feeder is solved at `load_level` (1.0). Lost load =
  load on nodes that should be energised but have no voltage.
- Each normally-open switch between the part without supply and a live part is closed in turn; the tie that restores the most load wins (fewer new
  undervoltage/overload findings break ties). Only ties inside this feeder's data can be tried.

## Outputs

Per outage: `lost_kw`, best `tie`, `restored_kw`, `unserved_kw`, backfeed `problems`. Findings: STUDY-REL-001 when
load stays unserved, STUDY-PF-003 when the backfeed overloads or drops voltage. `summary`: `contingencies`, `ties`,
`restorable`, `with_unserved_load`, `worst_unserved_kw`, `worst_outage`. Overlay `n1_unserved`.

## Notes

RVSD-11KV-013272 has one open tie in the data, which does not restore any of its 40 tested outages: the ties to
neighbouring feeders are not in the feeder's own data. Multi-feeder restoration is a later step.

## Change history

| Date | Change |
|---|---|
| 2026-12-12 | First version, implemented |
