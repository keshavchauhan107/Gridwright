# `der_impact` and load what-ifs

Example prompts: "What if I add 1 MW PV at Meadow View?", "What happens if load grows 20 %? Where do
violations occur?"

## Purpose

Quantify what a change does to voltages, loading, losses and protection, compared with the base case, and show
where new violations appear. This is the general what-if path: a [scenario](../scenario-dsl.md) plus
`powerflow` (and `protection_adequacy` when generation or the source changes).

## Inputs

- Scenario edits (`add_der`, `scale_load`, `add_load`, ...). A `place` target is resolved to the nearest
  energised node and reported with its distance.
- `load_levels`: default `[1.0]`; when any `add_der` is present, default `[1.0, 0.1]` so minimum-load
  overvoltage and reverse flow are caught.
- Optional `profile` for a 24-hour run (needed for energy and for BESS schedules).
- DER control: `fixed_pf` (default pf 1.0), `volt_var` (IEEE 1547 default curve), `volt_watt`.

## Method

1. Compile base, solve per level, collect `base` metrics.
2. Apply the scenario (sorted edits), solve per level, collect `scenario` metrics. For PV, `PVSystem` with
   `irradiance=1`, `Pmpp=kw`, `kVA=kw/0.9` and an `InvControl` when `control.mode` ≠ `fixed_pf`.
3. `delta` = scenario − base for every metric and per element (node voltages, section loading).
4. Violation checker on both; `violations_new` and `violations_cleared` are the set differences.
5. Reverse flow: source kW < 0 or negative flow through any regulator → STUDY-DER-002.
6. If `protection_adequacy` was requested, run it after the scenario and diff the device margins.

## Outputs

`summary`, `base`, `scenario`, `delta`; `violations`, `violations_new`, `violations_cleared`; `resolved`
(targets); recommendations when a simple remedy exists: cap export (`add_der` with lower `kw`), enable
`volt_var`, move to the nearest trunk node, add a capacitor at the worst node for load growth.

## Overlays

- `delta_voltage` (nodes, diverging around 0, pu), `delta_loading` (sections, diverging, %).
- `voltage`, `loading` of the scenario state for context.
- Markers: new violations (red), cleared (green), the DER connection node (labelled with kW).

## Limits and notes

- Snapshot at two load levels is not a time-series study; with a profile the daily run adds energy and the hour
  of the worst voltage.
- Single-phase PV is placed on the section's phase; the phase can be forced with `phases`.
- Fault contribution of inverter DER is modelled as 1.2 × rated current (assumption, listed).

## Capacity and isolation

For a converged single-feeder comparison, `capacity.base` and `capacity.scenario` describe the first requested load level. Thermal margins use percentage points below the configured loading limit. Voltage margins use pu above the lower limit or below the upper limit. Negative margins indicate exceeded limits. The open-boundary list identifies modeled isolation and connected load in nameplate kVA. Compare the feeder code and `input_revision` with the DSS export to identify the source network and equipment.

## Change history

| Date | Change |
|---|---|
| 2027-01-02 | Added capacity margins, open-switch isolation and input identity to comparisons. |
| 2026-12-11 | First version |
| 2026-12-12 | Implemented. Recommendations so far only for PV overvoltage: volt-var, and the largest verified export at the same node. A place resolves to the nearest energised MV node for 200 kW or more |
| 2027-01-02 | Places away from the network get a new line; `sweep`, `compare_with` and battery `schedule` ([scenario DSL](../scenario-dsl.md)) |
