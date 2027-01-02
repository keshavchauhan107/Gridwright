---
name: what-if
description: "Turn a plain-language what-if question into a scenario, run it against the base case, and explain the difference."
---

# what-if

Usage: `$what-if <feeder> <question>`

Read gridwright-study/AGENTS.md from the repository root. Run commands and resolve relative paths in gridwright-study/.

Steps:

1. Read `prompts/examples.md` and find the closest example. Write the `Scenario` (`docs/contracts/scenario.schema.json`)
   with the fewest edits that express the question. Show the scenario JSON to the user before running it when
   any target had to be guessed (a place name, "the trunk", "the far end").
2. Place names: resolve with the `gridwright` MCP tools (`hierarchy_search`, geo) to a lon/lat **before** calling
   the service; pass `place: {lonlat, label}`. The service does not geocode.
3. Choose the studies the question implies (default `powerflow` + violations; add `losses_energy` when a profile
   exists, `protection_adequacy` when a DER or a source change is involved, because fault levels change).
4. Call `gridwright-study` MCP `what_if` with `{feeder, scenario, studies}`. Several sizes of one thing ("1, 2 or
   3 MW") are one call with `scenario.sweep`; "better than the last one?" adds `compare_with: <study_id>`.
5. Explain the result as a comparison: for each metric base → scenario (delta), new violations with their
   location, violations that disappeared, and what the user could do next (each as a scenario edit they can
   run). Keep opinions out; say what changed and by how much. Name the values the scenario left open and every
   entry of `diagnostics.warnings`. For a ranking, a count or a named element ("which transformers", "voltage at N47")
   call `get_elements` with the study id: the summary has the worst element only.
6. Offer the overlay: `delta_voltage` and `delta_loading` through `$ui-walkthrough <study_id> delta_voltage`.
