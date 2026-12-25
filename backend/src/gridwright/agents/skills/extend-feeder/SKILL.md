---
name: extend-feeder
description: Add transformers, taps or laterals to an existing feeder.
tools: feeder_summary, edit_feeder, search_equipment, validate_feeder
---
# Extend a feeder

Use `edit_feeder` with an atomic batch:
1. `add_node` for each new node (with `lonlat` in geo mode).
2. `add_section` from an existing energised node (phase subset of the feeding section, PH-001).
3. `add_device` for the conductor (`cable` with `length_m` and `equipment_id`), the fuse (`location: from`)
   and the transformer (`location: to`).
4. `add_section` + `add_device` (`spot_load`) + `add_load` for the customer load.
Single-phase taps rotate A, B, C to keep PH-002 balanced. Validate after the batch.
