# `motor_starting`

Example prompts: "Can we start a 200 kW motor at N47 without the voltage dipping too much?", "Start a 200 kW
motor at the pump house", "What voltage dip do we get when the pump starts?", "Which starter does this motor
need?"

## Inputs (`options`)

| Option | Meaning | Default |
|---|---|---|
| `node` / `place` (`{lonlat, label}`, optional `level`) / `device` (a `spot_load` uid) | where the motor is; exactly one | — (required) |
| `kw` | motor rated (shaft) power | — (required) |
| `kv` | motor rated voltage (line-to-line); must be within 10 % of the node's nominal | the node's nominal |
| `efficiency`, `pf` | at rated load | 0.93, 0.88 |
| `lr_ratio`, `lr_pf` | locked-rotor current / rated current, power factor at locked rotor | 6, 0.2 |
| `lr_torque_pu` | locked-rotor torque / rated torque | 1.5 |
| `starter` | starting method assessed: `dol`, `star_delta`, `autotransformer`, `soft`, `vfd` | `dol` |
| `autotransformer_tap`, `soft_current_limit`, `vfd_current`, `vfd_pf`, `vfd_torque_pu` | starter settings | 0.65, 3x, 1.1x, 0.95, 1.5x |
| `load_type`, `load_torque_pu`, `breakaway_pu` | `quadratic` (pump, fan) or `constant` (conveyor, compressor); load torque at full speed and at breakaway (x rated) | quadratic, 1.0, 0.15 |
| `inertia_h` | inertia constant of motor and load (s, on the motor kVA) | 0.5 |
| `max_dip_motor_pct`, `min_start_voltage_pu`, `torque_margin` | limits at the motor | 15 %, 0.80 pu, 1.1 |
| `starts_per_hour`, `max_dip_others_pct` | starting frequency; the customer limit it selects (or given directly) | 1 → 4 % |
| `dynamics`, `max_time_s`, `step_s`, `sample_s` | method B on/off and its time settings | true, 10 s, 0.5 ms, 20 ms |
| `load_level` | load multiplier of the solve | 1.0 |

Defaults come from `motor` in `defaults/assumptions.yaml` (module `DEFAULTS` otherwise). Motor data that was not
given is reported as one assumption (`motor@<node>`, `motor_parameters`). A `place` resolves to the nearest
energised node with a map position: medium voltage when `kv` > 1 kV or the motor is over 400 kW, any level
otherwise. With `device` the motor belongs to that customer: its own load is not counted among the other customers.

## Method A: locked-rotor snapshot (always)

1. The feeder is solved at `load_level` without the motor (V before). Regulator taps and capacitor states are then
   frozen: a start lasts seconds and the controls act after 30 s or more.
2. Each starter is one more solve with the motor as a load drawing, at rated voltage:

   | Starter | Network sees | Load model | Torque at standstill |
   |---|---|---|---|
   | `dol` | `lr_ratio` x rated kVA at `lr_pf` | constant impedance | `lr_torque` x V² |
   | `star_delta` | 1/3 of DOL | constant impedance | `lr_torque` x V² / 3 |
   | `autotransformer` | tap² x DOL | constant impedance | `lr_torque` x (tap V)² |
   | `soft` | `soft_current_limit` x rated current at `lr_pf` | constant current | `lr_torque` x (limit / `lr_ratio`)² |
   | `vfd` | `vfd_current` x rated kVA at `vfd_pf` | constant power | `vfd_torque_pu` |

3. Dip per node = (V before − V during the start) / V before on its worst phase.
4. A starter meets the limits when: the motor bus dips no more than `max_dip_motor_pct` (15 %); the motor can
   accelerate (torque at standstill ≥ breakaway load torque x `torque_margin`; for DOL also the terminals at ≥
   `min_start_voltage_pu`, 0.80 pu); and no node with other customers dips more than the customer limit. The
   customer limit is a flicker-style planning value in the spirit of IEC 61000-3-3 d_max: 3 % for more than 2
   starts an hour, 4 % for up to 2 an hour (default, 1 start an hour), 6 % for 2 a day or fewer. Customers at the
   motor's own node count (it is their point of common coupling).
5. Starters are tried in the order DOL → star-delta → autotransformer → soft starter → VFD (star-delta and
   autotransformer only for three-phase motors). The first that meets every limit (and comes up to speed in
   method B, when simulated) is recommended.
6. If DOL fails, a switched starting capacitor at the motor bus is tried (0.25, 0.5, 0.75 x the locked-rotor kvar,
   rounded up to 50 kvar on LV, 150 kvar on MV). It is kept only when the start with it meets every limit and the
   bank left in service with no start keeps every node at or below `vmax_pu`.

## Method B: OpenDSS dynamics with `IndMach012`

For three-phase motors and the DOL, star-delta, autotransformer and soft starters: the assessed starter and the
recommended one (at most two runs).

- The machine: rated kVA = kW / (efficiency x pf); locked-rotor impedance 1 / `lr_ratio` at `lr_pf`; rotor
  resistance from `lr_torque_pu` (air-gap torque at standstill = I² Rr), at most 90 % of the locked-rotor
  resistance, the rest in the stator; leakage reactance split equally; magnetising reactance 3 pu; H = `inertia_h`.
- It runs at its load in a snapshot, then `Set mode=dynamics stepsize=0.0005 number=40` and slip = 1. Every 20 ms
  the motor-bus voltage, the motor voltage, speed and line current are read. Reduced-voltage starters sit behind an
  ideal starting transformer whose tap is the starter voltage: star-delta 1/√3 and the autotransformer tap switch
  to full voltage at `transfer_speed` (90 %); the soft starter's tap is corrected every sample to hold the current
  limit.
- Up to speed: slip at or below max(1.5 x running slip, running slip + 0.01); the acceleration time is the first
  such sample. Stalled: speed gains less than 0.2 % in a second, or the motor turns backwards. Otherwise the run
  stops at `max_time_s`. A motor that does not come up to speed is STUDY-MS-001.

What this OpenDSS build (DSS C-API 0.14.5) can and cannot do, found while building the study:

- The integration is explicit: a 0.5 ms step is stable, 1 ms becomes unstable after about 1.5 s, 2 ms diverges at
  once (NaN). Computing costs about 1 ms per step on a 1,400-node feeder, so a 5 s start takes about 10 s.
- The shaft load (`Pshaft`) is fixed at the machine's electrical input when dynamics mode starts and can neither be
  edited (`kW`) nor set (`Set_Variable`) during the run. A constant-torque load is therefore exact; a pump or fan
  (torque ∝ speed²) is modelled as a constant torque of a third of its full-speed torque (its average over the
  speed range), reported as `equivalent_load_torque_pu`.
- The swing equation uses terminal power, so stator copper losses count as accelerating power: the torque at
  standstill is overstated by Rs / Rr (`standstill_torque_overstated_pct`, 11 % with the defaults). With a low
  `lr_torque_pu` this grows and the machine can creep instead of stalling; method A's torque check still flags it.
- A VFD changes the frequency, which IndMach012 cannot model: not simulated.
- The dynamic locked-rotor dip agrees with method A within a few tenths of a per cent (tested).

## Outputs

`summary`: `motor_node`, `motor_kw`, `motor_kva`, `motor_kv`, `starter`, `starting_kva`, `dip_motor_pct` +
`dip_motor_limit_pct`, `motor_voltage_start_pu`, `max_dip_others_pct` + `max_dip_others_node` +
`dip_others_limit_pct`, `customer_nodes_over_limit`, `can_start`, `meets_limits`, `recommended_starter`,
`recommended_dip_motor_pct`, `recommended_dip_others_pct`, `starting_capacitor_kvar`, `acceleration_time_s`,
`dynamics` ("simulated" or why not), `place_distance_m` (with a place).
`details.motor_starting`: `motor`, `limits`, `voltage_before_pu`, `starters` (per starter: starting kVA, line
current, dip at the motor, motor voltage, torque at standstill, worst customer dip, issues, a dynamics brief),
`recommended_starter`, `starting_capacitor`, `dynamics` (per run: acceleration time, minimum voltages, peak current,
parameters and the series `t_s`, `v_bus_pu`, `v_motor_pu`, `speed_pu`, `current_pu`), `worst_by_node`, `timings`.

Findings: STUDY-MS-001 (error) when the motor bus dips more than its limit, when the motor cannot accelerate
(method A) or does not come up to speed (method B), or when the start collapses the voltage; STUDY-MS-002 (warning)
for each node of other customers dipping more than the customer limit (200 at most).

Table: the 20 nodes with the deepest dip (level, voltage before and during, dip, customers). Overlay `voltage_dip`
(%, nodes and sections) for the assessed starter, a connection marker at the motor and a marker on the worst
customer node.

Recommendations: the starter is equipment at the motor, not a network edit, so the recommendation's scenario adds
the motor's running load (`add_load` at the node, rated kVA and pf, labelled with the starter); the effect is the
change in dip against the assessed starter. A verified starting capacitor is a second recommendation with an
`add_capacitor` edit (switched in for the start; safe left in service).

## Results

- Small test feeder: 200 kW DOL on the 433 V side of a 250 kVA transformer dips the bus 22 % and leaves the
  terminals at 0.77 pu (cannot accelerate); star-delta, autotransformer and soft starter still dip the shared bus
  over 4 %; a VFD is recommended (2.8 %). 1 MW DOL at an 11 kV node: 4.3 % (over the 4 % customer limit),
  star-delta recommended (1.5 %, 3.8 s to full speed; DOL 0.74 s).
- RVSD-11KV-013272: 200 kW DOL at an LV node: 14.4 % at the motor bus (within 15 %), 14.5 % at the neighbouring
  customers, up to speed in 0.96 s; VFD recommended (1.5 %); 2.5 s. 1 MW DOL at the far end of the 11 kV: 3.6 %
  at the motor, 3.7 % at customers: DOL is acceptable, up to speed in 0.74 s; 2.0 s.

## Change history

| Date | Change |
|---|---|
| 2026-12-13 | Implemented (phase 10): locked-rotor snapshot per starter, starter ladder and starting capacitor (verified), IndMach012 dynamics, `voltage_dip` overlay, STUDY-MS-001/002 |
