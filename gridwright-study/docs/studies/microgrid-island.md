# `microgrid_island`

Example prompts: "Can the area below switch SW-12 run as a microgrid?", "Can this lateral run islanded on its
battery?", "How big a battery do we need to keep this area running during a 6-hour outage?"

## Method

1. **Island.** `options.boundary`: a section id, a node id (the section feeding it) or a device uid / id (its
   section). A switching device is opened itself; otherwise the section's first element is opened. The island is
   every energised node below the boundary. DER in it: PVSystem, Storage and Generator elements of the circuit,
   i.e. the network's and the scenario's `add_der` edits (the scenario is applied before the study runs).
2. **Hourly balance for a day.** Island load per hour from the day's load shape (`load_shape`; loads with their own
   profile follow it), PV on a clear day (`pv.irradiance_daily` x `pv_factor`, an assumption), generators
   dispatchable up to their kW, batteries pooled. Island losses from the island power flow (step 3) are added to the
   load. For an outage of `duration_h` (24 h) starting at every hour (or `start_hour`), the battery starts at
   `initial_soc` (`bess.container.soc_max`, an assumption) and is simulated hour by hour (one-way efficiency
   √round-trip, energy down to `soc_min`). An hour whose deficit exceeds the battery's kW or its stored energy trips
   the island: that hour's whole demand is unserved. Surplus PV recharges the battery. The worst start is reported,
   with `battery_kwh_needed` (nameplate, starting at `initial_soc`) and `battery_kw_needed` that carry every start.
3. **Island power flow** at the hour of highest net demand. The boundary is opened; the grid-forming unit (the
   largest battery, else the largest generator; `options.grid_forming` names one) is replaced by a stiff voltage
   source at its bus (`vset_pu` 1.0) that supplies the balance; other batteries share the deficit pro rata. A unit
   behind a delta-wye transformer leaves the island's medium voltage ungrounded (single-phase laterals would float),
   so a wye-grounded / delta grounding bank is assumed at the island's first node (`microgrid.grounding_bank`,
   reported; `options.grounding_bank: false` turns it off). Steady state at nominal frequency only: frequency
   response, island-mode protection and stability are not assessed.
4. **Verdict.** The island **holds** when the flow converges with every island node supplied, voltages and loading
   are within limits, the grid-forming unit is within its kVA (battery kVA 1.1 x kW, generator `kva` or 1.25 x kW),
   a generator former is not pushed backwards by surplus PV, and the worst start has no unserved energy. Otherwise
   the reasons are listed and, when energy or power is short (or no unit can form the island), an `add_der` battery
   sized for the gap (kW rounded up to 10, kWh to 50, at most 4 h per kW) is recommended at the grid-forming unit's
   node (or the island's first node).

## Outputs

`summary`: `holds`, `reason`, `boundary_section`, `island_nodes`, `island_loads`, `island_peak_load_kw`,
`island_energy_kwh_day`, `pv_kw`, `battery_kw`, `battery_kwh`, `generator_kw`, `grid_forming`, `worst_hour`,
`duration_h`, `worst_start_hour`, `hours_supplied`, `unserved_kwh`, `battery_kwh_needed`, `battery_kw_needed`,
`island_losses_pct`; after the flow `island_min_voltage_pu` (+ node), `island_max_voltage_pu`, `grid_former_kw`,
`grid_former_kvar`, `grid_former_loading_pct`, `island_max_loading_pct`. `details.microgrid_island`: `reasons`,
`boundary`, `der`, `hourly` (24 h load, demand with losses, PV), `outage` (the worst start hour by hour),
`by_start` (unserved per start hour), `island_flow`, `battery`, `note`. Table: the worst outage hour by hour.
Overlay `island`: island nodes and sections coloured by voltage (pu), everything else at 0.85 = grey ("outside the
island"), island nodes without supply at 0.9; markers on the boundary (`placement`), each DER (`connection`, the
grid-forming one tagged) and the lowest island voltage (`worst`).

## Reliability with islands (`islanding.py`)

Pure helper for the reliability study: `find_islands(tree, isolating, node_kw, der_by_node(...))` lists the
subtrees below isolating sections whose battery + generator kW covers their load; `Island.ride_through_h()` is
battery energy / (load - generator); `relieved_islands(tree, islands, fault_section, iso_root, outage_h)` returns,
for one fault, the outermost islands below the isolating point that do not contain the fault and can ride through
the repair: their supply points are interrupted for the switching time only. `served_by_island` maps nodes to the
island that serves them.

## Results

- Small test feeder, island below S2 (N2, N2L, N3, N3L; 154 kW evening peak) with 100 kW PV and a 200 kW /
  800 kWh battery at N2L: a 4 h outage holds at any start (island voltages 0.977-1.001 pu, battery at 76 % of its
  kVA); a 24 h outage does not (battery 2,413 kWh needed); the recommended extra battery makes it hold.
- RVSD-11KV-013272, island below BS-162851-1 (39 nodes, 1,592 kW peak) with 1 MW / 4 MWh battery and 500 kW PV:
  a 4 h outage fails (battery at 146 % of its kVA at 19:00, 7,829 kWh needed); with the recommended
  970 kW / 3,850 kWh added it holds. 0.03 s per run.

## Change history

| Date | Change |
|---|---|
| 2026-12-13 | Implemented (phase 8): island hourly balance and outage simulation, island power flow with a grid-forming source and grounding bank, battery recommendation, `island` overlay, `islanding.py` helper for reliability |
