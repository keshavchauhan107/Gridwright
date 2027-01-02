---
name: verify-study
description: "Independent sanity review of a stored study result (energy balance, voltage profile, fault levels, recommendations reproducibility)."
---

# verify-study

Usage: `/verify-study <study_id or result.json>`

Read gridwright-study/AGENTS.md from the repository root. Run commands and resolve relative paths in gridwright-study/.

1. Load the result (`gridwright-study` MCP `get_study` with `full=true` or the file) and the input network it references
   (`result.request.network` or the stored artifact `var/results/<study_id>/network.json`).
2. Delegate to the `results-reviewer` agent with both files. Do not summarise them first.
3. For every recommendation in the result, re-run it as a scenario (`what_if`) and compare the claimed delta with
   the measured one. More than 2 % apart is a FAIL for check 7.
4. Return the reviewer's PASS/FAIL table unchanged, followed by at most three lines on what to do next.
