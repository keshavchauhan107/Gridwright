---
name: run-study
description: "Run one study on a feeder through the gridwright-study service and review the result."
---

# run-study

Usage: `/run-study <study_type> <feeder code or network.json> [key=value options]`

Read gridwright-study/AGENTS.md from the repository root. Run commands and resolve relative paths in gridwright-study/.

Run a study end to end and report it like an engineer would.

Study types are the ids in
`docs/studies/README.md` (`powerflow`, `load_growth`, `hosting_capacity`, `capacitor_placement`,
`protection_adequacy`, `bess_siting`, `contingency_n1`, `losses_energy`, `voltage_regulation`, `unbalance`).

Steps:

1. Get the feeder. If `<feeder>` is a file, read it. Otherwise call the `gridwright` MCP tool `export_nahb` or
   `feeder_summary` to confirm the code exists, then fetch the network and its equipment through the main app
   (`GET /api/v1/feeders/{code}/network` and `/equipment?ids=`) as documented in
   `docs/integration/main-app.md`.
2. Build a `StudyRequest` (see `docs/contracts/study-request.schema.json`) with the options given. Unknown
   options are an error, not ignored.
3. Call the `gridwright-study` MCP tool `run_study` (or `uv run gridwright-study run request.json --out var/result.json` if MCP is not connected).
   For pending MCP runs, poll `study_status` until `done` or `failed`.
4. Hand the result file and the network to the `results-reviewer` agent. Include its PASS/FAIL list in your
   report.
5. Report: headline numbers (min voltage pu and where, max loading and where, losses kW and %), violations by
   rule id, recommendations, assumptions count, and the overlay names available. Numbers go in a table.
6. If the user asked to see it, hand the result to the `ui-director` agent with `/ui-walkthrough <study_id>`.
