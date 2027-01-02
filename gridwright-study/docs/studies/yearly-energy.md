# `yearly_energy`

Example prompts: "What are the yearly losses on this feeder?", "Annual energy and losses with this 8760 profile",
"How many hours a year is the voltage too low?", "What does 300 kW of PV do to the feeder over a year?"

## Method

1. **Profile** (`core/yearly.py`). A given year: `options.profile` (8760 values), `profiles.yearly`, or
   `options.profile` naming an 8760-value entry of `profiles`; PV may follow `profiles.pv_yearly` (8760). Otherwise
   the year is synthesised: daily shape (`load_shape`: the request's 24 values, a named profile or
   `load.daily_default`) x a monthly factor x a weekend factor, from a climate preset: `options.climate`, else that of
   the feeder's region (`tropical_south` in Brazil), else `india` (summer peak, Sunday off); `temperate` has a winter
   peak with Saturday and Sunday off. The calendar is
   `options.year` (2026) with 29 February dropped. Monthly and weekend factors, PV monthly yield and ambient
   temperature are reported as assumptions (`yearly.climates.<climate>.*`) unless given (`monthly_factors`,
   `weekend_factor`, `weekend_days`, `pv_monthly`, `ambient_c`). The connected load is the yearly peak (factor 1.0).
2. **Solves.** `method: representative_days` (default for a synthesised year): 12 months x {weekday, weekend} x
   24 h = 576 snapshot solves, each hour weighted by the days it stands for. A synthesised year is built exactly that
   way, so the totals equal 8760 solves. `method: hourly`: 8760 chronological solves; `auto` picks it for a given
   8760 profile on a circuit of at most `hourly_max_buses` (2,500) buses, otherwise each month and day type of the
   given profile is averaged (peaks smoothed). OpenDSS's own yearly mode (LoadShapes + EnergyMeter, 14 s for 8760
   hours on the largest feeder) only gives meter totals, not hours outside limits per node, so it is not used.
3. **Each hour.** Loads at the multiplier (loads with their own 24-hour profile follow it x the month and day-type
   factor), PV at the hour's irradiance (clear-day `pv.irradiance_daily` x monthly yield: India about
   1,600 kWh/kWp, temperate about 1,000), batteries (scenario `add_der` bess) on the `schedule` the edit gives, otherwise on a daily peak-shaving schedule
   (discharge their usable energy in the hours of highest net demand, recharge in the lowest, round-trip efficiency
   from `bess.container`), generators at their scenario output. Controls start from the compiled state. Reads are
   vectorised: all bus voltages, PD-element % of rating, element losses (about 4 ms an hour on 2,000 buses).
4. **Figures.** Energy = Σ power x weight. Load = source + DER - losses (battery charging is not load). An hour
   counts as under/over voltage when any energised node is outside `vmin_pu`/`vmax_pu`, overloaded when any
   conductor or transformer is over its limit. **Transformer loss of life** (proxy): IEEE C57.91 steady-state hot
   spot per hour from loading and ambient (monthly mean ± 5 K daily swing), `F_AA = exp(15000/383 -
   15000/(θ_H + 273))`, `F_EQA` its yearly mean (1.0 = normal ageing at 110 °C), loss of life = F_EQA x 8760 h. ONAN
   defaults (`yearly.transformer_thermal`: top-oil rise 55 K, hot spot 25 K, R = 4.5, n = m = 0.8) are an
   assumption. No thermal time constants: a ranking aid, not a thermal study.

## Outputs

`summary`: `method`, `solves`, `energy_load_mwh`, `energy_source_mwh`, `energy_losses_mwh`, `losses_pct` (of
load energy), `peak_kw` + `peak_when` / `peak_month` / `peak_hour`, `peak_losses_kw`, `load_factor`,
`hours_undervoltage`, `hours_overvoltage`, `hours_overload`, `lowest_voltage_pu` + node + when, `profile_source`,
`climate`; with DER `der_energy_mwh`, `pv_energy_mwh`, `export_energy_mwh`, `battery_discharged_mwh` /
`battery_charged_mwh`, `generator_energy_mwh`; with transformers `transformer_max_aging_factor` + device,
`transformer_loss_of_life_h`, `transformers_aging_over_1`; `hours_not_converged` when some hours fail.
`details.yearly_energy`: `monthly` (12 rows for a bar chart), `hourly_average` (24 rows for a line chart),
`profile`, `der`, `peak`, `sections_mwh` (top 200), `undervoltage_hours_by_node`, `overvoltage_hours_by_node`,
`overload_hours_by_section`, `transformers` (50 worst F_EQA), `method_note`, `run_s`. Table: energy by month.
Overlay `yearly_losses` (sections, MWh/yr; marker on the section losing most and on the lowest node when there are
undervoltage hours). No recommendation edits.

## Results

- RVSD-11KV-013272 (2,060 buses, 334 transformers, synthesised India year): 25,757 MWh load, 366.6 MWh losses
  (1.42 %), peak 4,692 kW on a May weekday at 18:00, load factor 0.64, no hours outside limits, worst transformer
  DT-11634 F_EQA 0.034. Representative days 2.6-2.9 s; the same year given as 8760 values (hourly method)
  33.6 s with identical totals. With 1 MW PV + a 500 kW / 1,000 kWh battery: PV 1,609 MWh, peak 4,295 kW,
  losses 353.3 MWh; 2.7 s (representative days), 31.9 s (hourly).
- Small test feeder: 2,752 MWh load, 0.37 % losses; 300 kW PV gives 1,609 kWh/kWp; the battery discharges its
  usable 320 kWh every day (116.8 MWh/yr).

## Change history

| Date | Change |
|---|---|
| 2026-12-13 | Implemented (phase 8): representative days / 8760 hourly solves, synthesised India and temperate years, DER and battery schedule, hours outside limits, transformer ageing proxy, `yearly_losses` overlay |
| 2027-01-02 | A battery with its own `schedule` follows it |
