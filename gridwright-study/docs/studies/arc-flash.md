# `arc_flash`

Example prompts: "What is the arc flash energy at the breaker?", "Where on this feeder is arc flash dangerous?",
"Which PPE category do crews need at the transformer terminals?"

## Purpose

Incident energy (cal/cm²), arc-flash boundary (mm) and the NFPA 70E PPE category at every energised node of the
feeder (medium voltage, and low voltage behind the distribution transformers) and at every protective device
location, with IEEE 1584-2018.

## Method

1. **Bolted fault current** `Ibf`: the three-phase fault from the fault study (`protection.bus_faults`). A bus with
   two phases uses its line-to-line current; a single-phase bus uses its line-to-ground current with the
   three-phase model (IEEE 1584 accepts this as conservative), at the system voltage on a medium-voltage lateral
   and at the winding voltage behind a single-phase transformer.
2. **Equipment** (not in the data, reported as assumptions per voltage class used): electrode configuration VCB,
   typical IEEE 1584-2018 gap, working distance and enclosure.

   | Class | System kV | Equipment | Gap mm | Working distance mm | Enclosure H x W x D mm |
   |---|---|---|---|---|---|
   | `lv` | ≤ 0.6 | LV switchgear | 32 | 609.6 | 508 x 508 x 508 |
   | `mv5` | ≤ 5 | 5 kV switchgear | 104 | 914.4 | 914.4 x 914.4 x 914.4 |
   | `mv15` | above | 15 kV switchgear | 152 | 914.4 | 1143 x 762 x 762 |

   `options.gap_mm` and `options.working_distance_mm` override every class.
3. **IEEE 1584-2018, VCB**: intermediate average arcing currents at 600 V, 2.7 kV and 14.3 kV (Eq. 1, Table 1);
   final arcing current by interpolation (Eq. 16-18) above 600 V, by Eq. 25 at or below; arcing-current variation
   factor (Eq. 2, Table 2) for the reduced arcing current `Iarc (1 - 0.5 VarCf)`; enclosure correction factor for a
   typical enclosure (Tables 6-7); incident energy (Eq. 3-6, Table 3) and arc-flash boundary at 1.2 cal/cm² (Eq.
   7-10), interpolated in voltage (Eq. 19-24). Checked against Annex D.1 (4.16 kV, 15 kA, 104 mm): Iarc_600
   11.117 kA, Iarc_2700 12.816 kA, Iarc 12.979 kA.
4. **Arc duration** = the clearing time of the device that clears a fault at the location: the nearest protective
   device upstream on the energised tree (at a device's own location, the device above it), on the curves of
   `protection_coordination` (relay + breaker time, fuse total clearing, recloser delayed curve), at the arcing
   current referred to that device's voltage. Above the first device of the feeder the source-side protection is not
   in the data: the first device is assumed to clear (an assumption). Full and reduced arcing currents are each
   evaluated with their own clearing time; the larger energy is kept.
5. **2-second rule** (IEEE 1584-2018 B.1.2): a clearing time above `max_arc_duration_s` (2 s), or a device that does
   not see the arc, is capped at 2 s; counted in `summary.two_second_rule` and `summary.not_cleared`.
6. **PPE** (NFPA 70E arc ratings): 0 ≤ 1.2, 1 ≤ 4, 2 ≤ 8, 3 ≤ 25, 4 ≤ 40 cal/cm², `danger` above.
   **STUDY-AF-001** (`error`) above `danger_cal_cm2` 40: no PPE category applies, work de-energised.
   **STUDY-AF-002** (`warning`) above `ppe_cal_cm2` 8: category 3 or 4 needed.

Options (also `defaults/assumptions.yaml#arc_flash`): `electrode`, `classes`, `max_arc_duration_s`,
`danger_cal_cm2`, `ppe_cal_cm2`, `include_lv` (true), `min_kv` (0.208), `gap_mm`, `working_distance_mm`, and every
`protection_coordination` option (device `settings`, relay defaults) since the clearing times come from there.

## Outputs

- `summary`: `locations`, `max_incident_energy_cal_cm2`, `max_location`, `max_cleared_by`, `max_clearing_s`,
  `locations_over_40`, `locations_over_8` (includes those over 40), `max_boundary_mm`, `mv_max_cal_cm2`,
  `lv_max_cal_cm2`, `two_second_rule`, `not_cleared`, `out_of_model_range`, `ppe_counts`, `model`.
- `details.arc_flash`: `locations[]` (200 worst: node, kV, `ibf_ka`, `iarc_ka`, `iarc_used_ka`, case full/reduced,
  `cleared_by`, `clearing_s`, `two_second_rule`, `not_cleared`, `incident_energy_cal_cm2`, `boundary_mm`,
  `ppe_category`, `single_phase`, `out_of_range`, `class`), `devices{uid -> the same at its location}`, `classes`,
  `thresholds_cal_cm2`.
- Table: 30 worst locations (Location, kV, Bolted kA, Arcing kA, Cleared by, Time s, Energy cal/cm², Boundary mm,
  PPE).
- Overlay `arc_flash` (cal/cm²) on nodes, sections (their downstream node) and protective devices (their location);
  markers on the worst location (`worst`) and on every location over 40 cal/cm² (`failing_device`). Worse is high.
  No recommendation edits: faster clearing (a lower upstream dial, an instantaneous element, a maintenance switch)
  is a finding suggestion.

## Limits and notes

- Simplification: only the VCB electrode configuration and typical enclosures; open-air equipment (overhead
  cut-outs: VOA/HOA) is not modelled, which overstates energy outdoors.
- Model range 208 V-15 kV, Ibf 0.5-106 kA (≤ 600 V) or 0.2-65 kA. Outside it the inputs are clamped and the location
  is marked `out_of_range`; above 15 kV (17.28 kV feeders) the 15 kV result is reported.
- Clearing times rest on assumed curves unless settings are given; the energy is proportional to the time.
- Motor and DER contribution to the arc, and arc current limitation by the downstream fuse, are not included.

## Results

- Small test feeder: worst 15.2 cal/cm² on the 433 V side of the 250 kVA transformer behind the 40K fuse (2-second
  rule, PPE 3); 4.9 cal/cm² at the 11 kV source bus (CB1, 0.28 s).
- RVSD-11KV-013272: 1,381 locations in 0.65 s including compile. Worst 10.0 cal/cm² (PPE 3) on a 415 V bus cleared by
  breaker CB-19711 in 0.35 s; 4 locations over 8 cal/cm², none over 40; medium-voltage worst 8.0 cal/cm² at the
  head (26.3 kA, CB-13664, 0.28 s). 660 low-voltage 240 V locations use the 2-second rule (their transformer fuse does
  not clear the LV arc within 2 s), 18 are not seen at all.
- CIM9004-17.28KV-001140: worst 71.9 cal/cm², 17 locations over 40; 289 locations above 15 kV are extrapolated
  (`out_of_range`).

## Change history

| Date | Change |
|---|---|
| 2026-12-13 | First version: IEEE 1584-2018 VCB, clearing times from `protection_coordination`, 2-second rule, PPE, `arc_flash` overlay |
