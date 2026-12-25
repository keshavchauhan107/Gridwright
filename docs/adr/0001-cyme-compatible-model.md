# ADR 0001: Keep the CYME section/device model

Status: accepted (2026-10-11)

## Context
The utility's networks and equipment live in CYME 9.0 databases. Planners think in CYME terms:
sections between nodes, devices placed at a section's body or ends, equipment ids from a library.

## Decision
The Gridwright domain model mirrors CYME: `Section` (edge with phase), `Device` (type, location, equipment id,
state), `Node`, `Source`, `CustomerLoad`. Enumerations keep the CYME integer code alongside a readable value.

## Consequences
- Imports are lossless and a CYME export path stays open.
- Graph algorithms work on sections as edges; devices are attributes of edges.
- Some CYME tables (harmonics, DER, protection curves) are not modelled yet; their equipment rows are kept in `raw`.
