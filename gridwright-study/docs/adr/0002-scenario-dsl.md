# ADR 0002 — What-if scenarios as a small declarative edit language

Date: 2026-12-11. Status: accepted.

## Context

Users ask open questions ("increase load 20 %", "add 1 MW PV at Meadow View", "if S4 trips"). Letting the
LLM write raw OpenDSS commands would be fragile, unsafe to validate and impossible to show back to the user.

## Decision

- A scenario is JSON: an ordered list of edits from a closed set of 11 operations, each with one target kind
  (ids, place, zone, consumer class, feeder). Schema: `docs/contracts/scenario.schema.json`.
- The service resolves targets (place → nearest energised node), sorts edits into phases, and returns what it
  resolved and applied.
- Optimisers return recommendations in the same language, so any recommendation can be re-run or applied.
- Raw DSS commands are not accepted from clients.

## Consequences

- New kinds of what-if need a schema change, a doc section, a test and an example. That cost is intended.
- The same scenario can be shown as a card, stored, compared and replayed.
