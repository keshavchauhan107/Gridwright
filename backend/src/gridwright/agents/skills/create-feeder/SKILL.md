---
name: create-feeder
description: Design a new 11 kV feeder from a brief (geo or schematic).
tools: hierarchy_search, plan_route, create_feeder, validate_feeder, change_view
---
# Create a feeder

1. Resolve the substation with `hierarchy_search` (level substation). If it is missing, ask the user or hand
   over to the hierarchy specialist. Geo feeders need the substation location.
2. Decide the mode: `schematic` when the user says connectivity only, single-line or SLD; otherwise `geo`.
3. Geo: call `plan_route` from the substation to the destination and keep the `route_ref`.
4. Fill `create_feeder`:
   - `dt_strategy`: `hvds_1p` (default, single-phase 25 kVA DTs on taps) or `three_phase` (3P DTs from RMUs).
   - `dt_count`, `rmu_count` (default 3), `target_load_kva` when the user gives MW/kW (1 MW = 1000 kW ~ kVA).
   - `tie_to_feeder` when the user wants a normally-open tie.
   - Leave equipment ids empty unless the user names them; the builder uses the utility's typical items.
5. Report: feeder code, transformers, conductor lengths, validation counts, warnings. Offer validation details
   and the schematic view.
