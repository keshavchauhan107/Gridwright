# `reliability`

Example prompts: "What are SAIFI and SAIDI on this feeder?", "How many hours a year are customers without
supply?", "Where should we add fuses or reclosers to improve reliability?"

## Method

Analytic radial model on the energised tree (switches as they are). No OpenDSS solve is needed beyond reading the
loads.

1. **Failure rates.** Each section fails at the sum of its parts: conductors per km, transformers and switching
   devices per unit, each with a repair time (`defaults/assumptions.yaml#reliability.rates`: overhead line
   0.1 /km/yr and 4 h, cable 0.05 /km/yr and 8 h, transformer 0.015 /yr and 10 h, switching device 0.005 /yr and
   4 h). These are an assumption unless `options.rates` is given.
2. **Interruptions.** A fault on a section is cleared by the nearest closed protective device (breaker, recloser,
   fuse) at or above it. Every supply point below that device is interrupted once.
3. **Restoration.** The fault is isolated at the nearest switching device between that protective device and the
   fault. Supply points above it are back after `switching_time_h` (1 h); those below wait for the repair.
4. **Indices.** Supply points are the loads in the data (usually distribution transformers). SAIFI and SAIDI are
   per supply point, CAIDI = SAIDI / SAIFI, ASAI = 1 − SAIDI / 8760. ENS weighs each point by its average load
   (peak × `load_factor`, 0.6). Ties to other feeders are not used: the result is the radial worst case.
5. **Recommendation.** The candidates are lateral starts and the sections leaving the head, up to
   `max_candidates` (60, ranked by supply points below). The study greedily adds the one that lowers SAIDI most,
   up to `max_devices` (2), and stops when the gain is below `min_gain_pct` (2 %) of SAIDI. A device covering more
   than a third of the supply points is a recloser, otherwise a fuse (`options.protection_kind` forces one kind).
   The recommendation is `add_protection` edits. Running the study again with them gives the promised figures
   (tested), and the main app can add them to the stored network after approval.

## Momentary interruptions and customers (phase 6, 2026-12-13)

- Temporary faults: `temporary_share` of each part's failures (overhead line 0.7, others 0). With a reclosing
  device (recloser, or a breaker whose `reclosing` attribute is set) at or above the fault they become momentary
  (MAIFI) for everyone below it, if it protects the zone itself or `fuse_saving` is on (default); with fuse-saving
  off the fuse below blows (sustained, `switching_time_h`). With no reclosing device they are sustained for the
  zone for `switching_time_h`.
- Customers: `options.customers` by device id, else each load record's own `customers`, else the load device's
  `customers` attribute (a device total, counted once), else estimated as kVA / `kva_per_customer` of the class (domestic 4, commercial 12, industrial 150, agricultural 10, default 6), at least 1.
  `options.basis = "supply_points"` counts each load once. The summary says which basis was used.
- New outputs: `maifi` (`maifi_after`), `customers`, `basis`, `reclosing_devices`, `fuse_saving`; a `Temporary/yr`
  column in the table; recommendations carry `economics` ([economics.md](../economics.md)).
- RVSD-11KV-013272: 764 customers (estimated), 8 reclosing breakers, SAIFI 0.37, SAIDI 2.15 h, MAIFI 0.006 (mostly
  cable); two fuses -> SAIDI 1.83 h, INR 90,920/yr of avoided energy not supplied for INR 50,000.

## Outputs

`summary`: `supply_points`, `saifi`, `saidi_h`, `caidi_h`, `ens_kwh`, `asai`, `protective_devices`,
`sections_with_rates` and, with a recommendation, `saifi_after`, `saidi_after_h`, `ens_after_kwh`.
`details.reliability`: `chosen`, `per_node` (interruptions and hours per year of the 200 worst nodes). Table:
the 20 sections that cause the most customer-hours (failure rate, repair time, share, proposed). Overlay
`interruptions` (h/yr per node and section), markers on the proposed devices and the worst node.

## Results

- RVSD-11KV-013272 (334 supply points): SAIFI 0.44 /yr, SAIDI 2.62 h/yr, CAIDI 5.9 h, ENS 6,006 kWh/yr. Fuses at
  the start of HTC-2192 and HTC-7472 bring SAIDI to 2.14 h/yr (0.5 s).
- CIM9582-17.28KV-011479 (161 supply points, 134 protective devices): SAIDI 4.73 → 3.46 h/yr with two fuses.

## Change history

| Date | Change |
|---|---|
| 2026-12-11 | Planned (phase 5) |
| 2026-12-13 | Phase 6: temporary faults, MAIFI, fuse-saving, customer weighting, economics |
| 2026-12-13 | Implemented: zone-based SAIFI/SAIDI/CAIDI/ENS, greedy fuse/recloser placement, `add_protection` op, `interruptions` overlay |
