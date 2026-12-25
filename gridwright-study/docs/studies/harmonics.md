# `harmonics`

Example prompts: "What is the THD on this feeder?", "Is there a harmonic resonance risk with the capacitor banks?",
"Check power quality against IEEE 519."

## Method

1. **Resonance.** One fault study gives each capacitor bus its short-circuit level. The parallel resonance order is
   h_r = sqrt(MVAsc / Mvar). A bank in service (not opened, at least one step on) whose h_r lies within
   `resonance_band` (0.5) of a characteristic order (3, 5, 7, 11, 13) is a risk: STUDY-PQ-003.
2. **Spectra.** The data has no harmonic emission, so every load gets a typical current spectrum of non-linear
   equipment (`defaults/assumptions.yaml#harmonics.spectrum_pct`: 3rd 20 %, 5th 12 %, 7th 6 %, 9th 3 %, 11th 3 %,
   13th 2 %), scaled by the non-linear share of its consumer class (`nonlinear_share`: domestic 0.4, commercial 0.5,
   industrial 0.3, …). Both are reported as an assumption and can be given in `options.spectrum` and
   `options.nonlinear_share`. PV keeps OpenDSS's inverter spectrum.
3. **Distortion.** The fundamental is solved at `load_level` (1.0). Then each order in `harmonics` (3-13) is
   solved on its own (`Set harmonics=[h]`, `Solve mode=harmonics`) and the phase voltages are read. Per node:
   THD = sqrt(Σ (Vh / V1)²) on the worst phase, and the largest single harmonic. Neutral conductors and phases
   below 20 % of nominal are not counted.
4. **Limits.** IEEE 519-2022 voltage distortion: medium voltage THD 5 %, single harmonic 3 % (STUDY-PQ-001 /
   STUDY-PQ-002); low voltage (≤ 1 kV) 8 % / 5 %. Override with `options.thd_limit_pct`,
   `options.individual_limit_pct`.

Loads of 0 kW are switched off for the harmonic solves: OpenDSS turns them into an infinite impedance and every
voltage would become NaN. A feeder whose fundamental power flow does not converge is reported as not assessed
(`summary.assessed: false`, `reason`), with the resonance check still done.

## Spectra per class and per load (phase 6, 2026-12-13)

Each load's spectrum: its own (`options.spectrum_by_load` by device id, or the `harmonic_spectrum` attribute of its
device, used as given), else its class's spectrum (`options.spectrum_by_class`, `options.spectrum` for all classes,
else `defaults/assumptions.yaml#harmonics.spectrum_pct_by_class`: domestic single-phase rectifiers with a strong 3rd,
commercial mixed, industrial and agricultural six-pulse drives with 5th/7th/11th/13th, EV chargers low) x the class's
non-linear share. `details.harmonics.spectrum_source` counts loads with their own and with class spectra.

## Outputs

`summary`: `max_thd_pct` + `max_thd_node`, `nodes_over_thd`, `nodes_over_individual`, `highest_order`,
`capacitors`, `resonance_risks`. `details.harmonics`: `capacitors` (bank, node, kvar, MVAsc, resonance order,
nearest characteristic order, risk), `worst_by_node` (THD and worst order of the 100 worst nodes), `orders`,
`spectrum_pct`, `nonlinear_share`. Table: the 20 most distorted nodes. Overlay `thd` (nodes and sections, %),
markers on the worst node and on banks at risk. No recommendation edits: the remedies (filters, detuning
reactors, a different bank size) are given as finding suggestions.

## Results

- RVSD-11KV-013272 (Meadow View): highest THD 1.5 % on the low-voltage side, no node over the limits, no
  capacitors (0.4-0.6 s).
- CIM9004-17.28KV-001140: the 1,800 kvar bank resonates at h = 7.0 (flagged). With the three banks in service
  200 nodes exceed the THD limit; with them out of service (`disable_element`) 8 do. The remaining hot spots sit
  behind transformers the data loads to several thousand per cent, so they are data problems rather than
  harmonics.
- Fixed while building this study: `disable_element` on a capacitor now disables the bank and its controller. An
  opened capacitor terminal was reclosed when the control state was restored before every solve.

## Change history

| Date | Change |
|---|---|
| 2026-12-11 | Planned (phase 5) |
| 2026-12-13 | Phase 6: spectra per consumer class and per load; a scenario with PV works (power flow before the fault study) |
| 2026-12-13 | Implemented: per-order harmonic solves, IEEE 519 limits, capacitor resonance, `thd` overlay |
