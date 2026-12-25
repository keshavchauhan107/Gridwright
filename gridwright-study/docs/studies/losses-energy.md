# `losses_energy`

Example prompts: "What are the energy losses over the day?", "Where are the losses on this feeder?"

## Method

24 snapshot solves with the load scaled by the hourly shape (request `profiles.load`, `options.profile` as 24 values
or a profile name, else `load.daily_default`, reported as an assumption). After each solve the active losses of every
section's elements (lines, switch lines, transformers, regulators) are read and summed per section: kW for one hour =
kWh.

## Outputs

`summary`: `energy_load_kwh`, `energy_losses_kwh`, `losses_pct_energy`, `peak_hour`, `peak_kw`, `min_hour`, `min_kw`,
`load_factor`, `peak_losses_kw`, `lowest_voltage_pu` and its hour, `annual_losses_mwh_estimate` (the day x 365,
labelled as an estimate). `details`: `hourly` (load, source, losses, lowest voltage per hour), `shape`,
`sections_kwh` (top 200). `table`: sections with the most losses. Overlay `losses` (kWh/day per section).

## Checks

The 24-hour source energy equals load plus losses (test, 0.5 %); the per-section kWh add up to the total (2 %).
RVSD-11KV-013272: 1,041-1,130 kWh/day (1.3-1.4 %), 2-4 s; the largest single loss is a distribution transformer.

## Change history

| Date | Change |
|---|---|
| 2026-12-12 | First version, implemented |
