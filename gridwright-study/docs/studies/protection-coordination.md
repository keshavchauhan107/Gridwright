# `protection_coordination`

Example prompts: "Are the fuses coordinated with the feeder breaker?", "Which protection pairs miscoordinate?",
"Show me the time-current curves of the worst pair.", "What time dial does the substation relay need?"

## Purpose

For every pair of series protective devices (a breaker, recloser or fuse and the next protective device upstream of
it on the energised radial tree): do they operate in the right order, with enough time between them, from the
largest to the smallest fault at the downstream device? And does every device clear the weakest fault in its zone
in reasonable time? `protection_adequacy` checks ratings and reach; this study checks time.

## Curves (`src/gridwright_study/core/tcc.py`)

| Device | Curve | Source |
|---|---|---|
| Breaker (its relay) | IEC 60255-151 `t = TMS k / (M^a - 1)`: standard (0.14, 0.02), very (13.5, 1), extremely (80, 2), long-time inverse (120, 1); IEEE C37.112 `t = TD (A / (M^p - 1) + B)`: moderately (0.0515, 0.114, 0.02), very (19.61, 0.491, 2), extremely (28.2, 0.1217, 2) inverse | formulas; flat above `max_multiple` (20) x pickup; optional instantaneous element |
| Recloser | fast `A` and delayed `D` (multiples of minimum trip) | OpenDSS built-in `TCC_Curve.a` / `.d`, log-log interpolation; the delayed curve never runs below the fast one |
| Fuse | EEI-NEMA K and T links, 6-200 A | ANSI C37.43 melting-current bands at 300 s (600 s above 100 A), 10 s, 0.1 s; low edge = minimum melt, high edge = maximum melt; log-log between the points, constant I²t above 0.1 s; total clearing = maximum melt + `fuse_arcing_s` (0.013 s) |

`tcc.points(fn, i_from, i_to, n)` gives `n` log-spaced (A, s) points of any curve for a chart.

## Choosing a curve per device

The data carries no curves (`attributes.tcc_setting` is `"0"` or `"DEFAULT"`). In order of precedence:
`options.settings["<type>:<id>"]` (or by id) > device `attributes` > equipment `params`, keys `curve` /
`tcc_curve` (`"IEC SI"`, `"very inverse"`, `"ieee_vi"`, `"U3"`, `"A"`, `"D"`, `"K"`, `"T"`), `tms` / `time_dial` /
`dial`, `pickup_a`, `instantaneous_a`, `fast_curve` (recloser), `link` / `fuse_type` and `rated_current_a` (fuse).
Otherwise, each reported in `result.assumptions`:

- **Fuse:** the `protection.fuse_curve` link type (K) of the smallest standard size at or above `rated_current_a`
  (the default `protection.fuse_rated_a`, 100 A, when there is none). A 10 A fuse is a 10K link.
- **Breaker:** IEC standard inverse, pickup by the protection study's rule (1.5 x peak load current through the
  device, at least 50 A), TMS `relay_dial` (0.1), plus the breaker interrupting time (`params.interrupting_time_s`;
  CYME's 50 is read as 50 ms; default `breaker_interrupting_s` 0.05 s).
- **Recloser:** same pickup as minimum trip, fast `A` then delayed `D`; coordination uses the delayed curve.

## Method

1. One power flow (peak current through each device) and one `Solve mode=faultstudy`. Fault currents come from
   `protection_adequacy.protection.bus_faults` (imported, not copied).
2. The radial tree: the feeding section of each energised node is the one from the earliest node in breadth-first
   order (loop-closing sections are ignored). A device's parent is the protective device that covers its upstream
   node (or the previous device in the same section).
3. Each pair at the largest bolted fault (`max(I3, ILL, ILG)`) and the smallest (`min` of the non-zero ones) at the
   downstream device's bus. When the pair spans a transformer the current is referred by the voltage ratio.
   - Upstream relay or recloser: `margin = t_up - t_down - CTI`, CTI `cti_relay_relay_s` 0.3 s (relay or recloser
     below) or `cti_fuse_relay_s` 0.2 s (fuse below, its total clearing time). Relay times exclude the breaker.
   - Upstream fuse: `margin = fuse_fuse_ratio (0.75) x t_minmelt_up - t_clear_down`.
   - The pair's margin is the worse of the two currents. Below 0 -> **STUDY-TCC-001** (`error` when the upstream
     device operates first, `warning` when the order is right but the interval is short). A downstream device that
     does not see the fault while the upstream one does counts as miscoordinated.
4. **STUDY-TCC-002:** the smallest bolted fault in a device's zone (down to the next device, same voltage level)
   cleared slower than `max_clearing_s` (2 s), or not at all.
5. **Grading:** bottom up, the smallest dial (step 0.01, at least 0.05) of each relay that coordinates with all the
   (already graded) devices below it. `details.suggested_settings` lists the relays whose dial would change and
   whether it stays within range (TMS 1.0, TD 15); `summary.miscoordinated_after_grading` counts what grading cannot
   fix. Relay settings have no scenario edit, so they appear as finding suggestions, not recommendation edits. An
   upstream fuse that miscoordinates gets the smallest larger link that would coordinate.

Options (also `defaults/assumptions.yaml#tcc`): `relay_curve`, `relay_dial`, `ieee_dial`, `breaker_interrupting_s`,
`recloser_fast`, `recloser_slow`, `fuse_arcing_s`, `max_multiple`, `cti_relay_relay_s`, `cti_fuse_relay_s`,
`fuse_fuse_ratio`, `max_clearing_s`, `dial_min`, `dial_step`, `dial_max_iec`, `dial_max_ieee`, `curve_points`,
`chart_pairs`, plus `settings` (per device) and `load_level`.

## Outputs

- `summary`: `devices`, `pairs`, `miscoordinated`, `pairs_ok`, `worst_margin_s`, `worst_pair`, `slow_clearing`,
  `curves_assumed`, `relays_to_regrade`, `miscoordinated_after_grading`, `max_dial_suggested`.
- `details.protection_coordination`: `pairs[]` (downstream, upstream, kind `fuse-relay` / `relay-relay` /
  `fuse-fuse` / `fuse-recloser` / `recloser-relay` …, `i_max_a`, `i_min_a`, `current_ratio`, `at_max` and `at_min`
  with `t_down_s`, `t_up_s`, `margin_s`, `worst_at`, `needs`, `status` ok / miscoordinated / no_trip), `devices{}`
  (curve label, assumed, upstream, kV, `zone_min_fault_a`, `t_at_zone_min_s`), `suggested_settings[]`, `curves[]`
  (the `chart_pairs` worst pairs: each with `series[]` of `{device, label, kind (min_melt, total_clear, operate,
  fast), points [[A, s] x 30]}` on the downstream device's voltage base; draw on log-log axes), `criteria`.
- Table: pairs worst first (Downstream, Upstream, Fault kA, t down, t up, Margin s, Needs, Status).
- Overlay `coordination` on device uids: the pair margin in s (clipped to ±2), markers (`failing_device`) on the
  downstream device of each miscoordinated pair. Worse is low.

## Limits and notes

- Phase elements only; ground relays, directional elements, sympathetic tripping and DER infeed are not modelled.
- Curves are assumed unless settings are given; with assumed curves the result is a screening, never a setting study.
- The fuse curves interpolate three standard points; real manufacturers' curves differ by a few per cent.
- Reclosers: no fuse-saving sequence analysis beyond showing the fast curve; the delayed curve is coordinated.

## Results

- Small test feeder: one pair (40K fuse F3 under breaker CB1, assumed 50 A pickup, TMS 0.1): margin +0.008 s at
  the 2.95 kA minimum fault, coordinated.
- RVSD-11KV-013272: 330 devices, 329 pairs (322 fuse-relay with 10K links, 7 relay-relay), 0.5-0.6 s including
  compile. All fuse-relay pairs coordinate (tightest +0.014 s); all 7 relay-relay pairs miscoordinate (margin
  -0.30 s: identical assumed settings make series relays operate together above 20 x pickup). Grading CB-19038 to
  TMS 0.24 and the head breaker CB-13664 to 0.38 clears them (`miscoordinated_after_grading` 0).
- CIM9586-4.16KV-010620: 3 of 89 pairs miscoordinate (200K fuses under a breaker relay, -1.9 s), 3 slow-clearing.
- Found while building: device ids are unique per type only (a fuse and a cable share an id on RVSD);
  `feeder.devices` is keyed by id, so this study looks devices up by (type, id).

## Change history

| Date | Change |
|---|---|
| 2026-12-13 | First version: IEC/IEEE relay formulas, K/T fuse links, recloser A/D, pair margins, grading, `coordination` overlay |
