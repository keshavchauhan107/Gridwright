# `voltage_regulation`

Example prompts: "Can we use CVR to save energy?", "How often do the regulators change taps?"

## Method

1. **Controls.** Every regulator (one RegControl per phase) and switched capacitor (CapControl) with its settings.
   The day (24 hourly solves on the load shape) keeps the control state from hour to hour, so tap steps (5/8 %)
   and capacitor switchings are counted as they would happen. Too many: STUDY-REG-001 (> `max_tap_ops_per_day`,
   30) and STUDY-REG-002 (> `max_cap_ops_per_day`, 4).
2. **CVR.** Loads become voltage-dependent (OpenDSS load model 4, P ~ V^0.8, Q ~ V^3 unless `cvr_watts` /
   `cvr_vars` are given: an assumption). The source set point is lowered in `cvr_step_pu` (0.005) steps, regulator
   set points with it, while the lowest voltage of the day stays at or above `vmin_pu`. The lowest acceptable set
   point is compared with today's: energy per day, peak, lowest voltage.

## Outputs

`summary`: `regulators`, `switched_capacitors`, `tap_ops_per_day`, `capacitor_switchings_per_day`,
`cvr_setpoint_today_pu`, `cvr_setpoint_pu`, `cvr_energy_saving_kwh` / `_pct`, `cvr_peak_reduction_kw`,
`cvr_lowest_voltage_pu`, `cvr_note` when no lower set point is possible. `details`: controls with operations,
`cvr_curve`, `hourly`. Recommendation: `set_source pu` (+ `set_control vreg` per regulator).

## Results

RVSD-11KV-013272 (no regulators): 1.00 -> 0.98 pu saves 1,284 kWh/day (1.6 %) and 74 kW at peak (workspace
data; 0.975 pu and 2.0 % on the database copy). CIM9586 (3 regulator units, 2 switched capacitors): no CVR, the
lowest voltage of the day is already below 0.95 pu.

## Change history

| Date | Change |
|---|---|
| 2026-12-12 | First version, implemented |
