# Cost / benefit of recommendations

Every recommendation a study verifies gets an `economics` block when its effect has a price
([core/economics.py](../src/gridwright_study/core/economics.py)). It is a screening figure, not a business case.

| Effect (from the study) | Yearly benefit |
|---|---|
| `losses_kw` (peak losses, capacitor / unbalance) | kW x `loss_load_factor` (0.35) x 8760 h x `energy_price_per_kwh` |
| `energy_kwh_per_day` (CVR) | kWh/day x 365 x `energy_price_per_kwh` |
| `losses_kwh` per day (BESS) | kWh/day x 365 x `energy_price_per_kwh` |
| `peak_kw` (CVR, BESS) | kW x `demand_charge_per_kw_month` x 12 |
| `ens_kwh` per year (reliability) | kWh/yr x `voll_per_kwh` (value of lost load) |

Installed cost from the edits: capacitor kvar x `capacitor_per_kvar` (+ `switched_capacitor_extra`), battery kWh x
`bess_per_kwh`, one `fuse` / `recloser` / `breaker` / `sectionalizer` per `add_protection`, `phase_move` per lateral,
`set_point_change` (0) for set points. Output: `currency`, `annual_benefit`, `benefit_by_kind`, `capex`,
`simple_payback_years` (0 = no investment), `npv` over `lifetime_years` at `discount_rate`, and `basis` (the
arithmetic in words).

Defaults in `defaults/assumptions.yaml#economics` (INR), or `#regions.<region>.economics` where the feeder lies in a
region with its own prices (Brazil: BRL, orders of magnitude). They are reported as an assumption; give your own per
request:

```json
"options": {"economics": {"energy_price_per_kwh": 8.2, "demand_charge_per_kw_month": 350, "voll_per_kwh": 150,
                          "discount_rate": 0.09, "lifetime_years": 20, "currency": "INR",
                          "costs": {"capacitor_per_kvar": 1000, "fuse": 30000}}}
```

CVR is valued as energy and demand the utility does not have to buy; whether that is a gain depends on the tariff
(it also lowers sales). PV siting and volt-var recommendations carry no economics.

On RVSD-11KV-013272 with the defaults: 600 kvar bank INR 15,154/yr for INR 720,000 (payback 47.5 years); CVR to
0.98 pu INR 3.78 M/yr, no investment; two fuses INR 90,920/yr for INR 50,000 (0.5 years); 3 BESS containers INR
2.79 M/yr for INR 66 M (23.7 years); two lateral moves INR 299/yr (not worth it on losses alone).

## Change history

| Date | Change |
|---|---|
| 2026-12-13 | First version (phase 6) |
