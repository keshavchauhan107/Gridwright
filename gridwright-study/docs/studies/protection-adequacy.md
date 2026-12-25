# `protection_adequacy`

Example prompt: "Are our protective devices adequately rated for fault conditions, and are there any locations
where a breaker could fail to safely clear a short circuit?"

## Purpose

For every breaker, recloser and fuse: compare the largest fault current it can see with its interrupting rating
(duty), and check it detects the smallest fault at the end of its zone (reach). Find sections no device can
clear, and obvious miscoordination.

## Inputs (`options`)

| Option | Default | Meaning |
|---|---|---|
| `fault_types` | `["3ph", "slg", "ll"]` | three-phase, single-line-to-ground, line-to-line |
| `fault_resistance_ohm` | `[0, 20]` | bolted and resistive faults (reach uses the resistive case) |
| `margin_min_pct` | 20 | required margin of interrupting rating over max fault current |
| `der_contribution` | `true` | include inverter DER at 1.2 × rated current (assumption) |

Device ratings come from `equipment.params.breaking_ka` (breaker/recloser) or `params.interrupting_ka` (fuse);
missing values fall back to defaults by voltage class and are listed as assumptions. Pickups: relay
`phasetrip`, recloser phase trip, fuse minimum melt from the curve at 2 × rated current.

## Method

1. `Set mode=faultstudy` → `Isc` at every bus for 3ph and slg; line-to-line from the sequence impedances.
2. **Duty:** for each device, max `Isc` at its own bus (just downstream) across fault types → margin =
   (rating − Isc) / Isc. Margin < `margin_min_pct` → STUDY-SC-001.
3. **Zones:** BFS from each device to the next downstream device (open switches cut) defines its zone.
4. **Reach:** minimum fault current in the zone (slg with `fault_resistance_ohm` max, at the zone's furthest bus,
   via explicit `Fault` objects). Isc_min < pickup × 1.5 (fuse × 2) → STUDY-SC-002 with the furthest section.
5. **Unprotected sections:** any section whose upstream path has no device with reach over it → STUDY-SC-003.
6. **Coordination (first pass):** at the downstream device's max fault, compare operating times from the
   time-current curves; upstream faster than downstream → STUDY-SC-004.

## Outputs

- `devices[]`: id, type, bus, rating kA, Isc_max kA (type), margin %, pickup A, Isc_min_zone A, reach pass,
  zone end section.
- `fault_levels{bus → {3ph, slg, ll}}`.
- `unprotected_sections[]`, `coordination_pairs[]`.
- `recommendations[]`: uprate device (`replace` edit with a suggested equipment class), lower pickup
  (`set_control`), add a fuse at the start of an unprotected lateral.

## Overlays

- `fault_margin` on devices (categorical: fail / marginal / pass), `fault_current` on nodes (sequential, kA),
  unprotected sections hatched in the `fault_margin` overlay (`properties.hatch=true`).

## Limits and notes

- Source strength is the biggest uncertainty; when `source.impedance` is absent, the result says so first.
- Arc-flash, transient recovery voltage and detailed curve libraries are out of scope; curves beyond the DSS
  built-ins must be supplied in `equipment.params`.
- Never phrased as "safe"; always margin and limit.

## As implemented (2026-12-12)

- Fault currents come from one `Solve mode=faultstudy`: per bus Z1/Z0 give I3 = V/|Z1|, Ill = sqrt(3)V/|2Z1|,
  Ilg = 3V/|2Z1+Z0+3Rf| (a single-phase bus reports its loop impedance). Checked against a hand calculation at the
  source (15.75 kA on the test feeder).
- **Duty:** largest fault at the device bus vs `interrupting_ka`. CYME stores amps there (29000 = 29 kA). A value
  below 2 kA on a medium-voltage device is treated as a data error (`plausible_min_ka`) and replaced by the default
  (breaker 25, recloser 12.5, fuse 8 kA), and the finding says "rating assumed".
- **Reach:** the zone runs to the next protective device and, for reach, stays at the device's voltage level (it ends
  at the distribution transformers). Fuses need the bolted fault to reach 2 x rating; relays need the bolted
  line-to-line fault and the ground fault through Rf (default 20 ohm) to reach 1.5 x their pickups.
- **Pickups** are estimated when the data has none: phase 1.5 x peak load current through the device (min 50 A),
  ground 30 % of phase (min 20 A). Every estimate is an assumption in the result.
- **Coordination (SC-004)** compares operating currents only; time-current curves are not in the data.
- Summary: `devices`, `devices_failing_duty`, `devices_failing_reach`, `ratings_assumed`, `ratings_implausible`,
  `sections_not_cleared`, `max_fault_ka` (medium-voltage buses), `head_fault_3ph_ka`.
- On RVSD-11KV-013272 (330 devices, 0.4 s): 26.3 kA at the head; breaker CB-13664 rated 29 kA has a 10 % margin;
  the CYME fuse rating (600) is implausible, so fuses use 8 kA defaults and 322 fail duty against 14-19 kA, flagged
  as resting on assumed ratings.

## Change history

| Date | Change |
|---|---|
| 2026-12-11 | First version |
| 2026-12-12 | Implemented; see "As implemented" |
