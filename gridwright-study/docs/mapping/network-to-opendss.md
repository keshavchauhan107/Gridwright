# Mapping: `network.schema.json` + equipment → OpenDSS

Owner: the `dss-exporter` agent and `src/gridwright_study/export`. Input types are those of the vendored
[`schema/network.schema.json`](../../schema/network.schema.json): `feeder_code`, `head_node_id`, `source`,
`nodes[]`, `sections[]`, `devices[]`, `loads[]`, with `DeviceType` ∈ {cable, overhead_line, transformer, breaker,
switch, fuse, recloser, sectionalizer, shunt_capacitor, regulator, spot_load, pv, bess, generator}. Equipment items come from
`equipment.schema.json` (`id`, `type`, `rated_current_a`, `params{}`).

## Naming

- Bus = node id, sanitised (`[^A-Za-z0-9_]` → `_`), lower-case in the engine. A `NameMap` keeps
  `platform_id ↔ dss_name` both ways; every result and overlay goes back through it.
- Phases: `Section.phase` letters A/B/C → terminals `.1 .2 .3`. Node phases = feeding section phases ∩ upstream
  node phases (same rule as the platform's own load flow).

## Circuit and source

```
Clear
New Circuit.<feeder_code> basekv=<source.kvll> pu=1.0 phases=3 bus1=<head_node>
~ Z1=[<r1> <x1>] Z0=[<r0> <x0>]            ! when source.impedance exists
~ MVAsc3=<default> MVAsc1=<default>         ! else: defaults/assumptions.yaml#source.mva_sc (assumption)
```

`operating_kv_ln` (3 values) → `pu` per phase is not supported by Vsource; the mean is used and the spread is
reported as an assumption.

## Conductors (`cable`, `overhead_line`)

```
New LineCode.<equipment_id> nphases=3 units=km r1=<params.r1_ohm_per_km> x1=<params.x1_ohm_per_km>
~ r0=<params.r0_ohm_per_km | 3*r1> x0=<params.x0_ohm_per_km | 3*x1> normamps=<rated_current_a>
New Line.<section_id> bus1=<from>.1.2.3 bus2=<to>.1.2.3 linecode=<equipment_id> length=<length_m> units=m phases=<n>
```

- Several conductor devices on one section: series lines through junction buses `<section>_j1`, `_j2` in device
  order; the overlay maps all of them back to `section:<id>` (worst value wins).
- `attributes.parallel_cables = n`: `n` identical lines in parallel (`_p2`, `_p3`); loading is reported per
  cable.
- Missing `r1/x1`: `defaults/assumptions.yaml#conductor.<type>` by cross-section if the id carries one
  (`300_AL_XLPE` → 300 mm² Al), else the generic default. Assumption recorded per section.
- `vertices` are not needed by OpenDSS; `nodes[].lonlat` → `BusCoords` for distance and plots.

## Switching devices (`breaker`, `switch`, `fuse`, `recloser`, `sectionalizer`)

```
New Line.<device_id>_sw bus1=<a>.1.2.3 bus2=<b>.1.2.3 length=0.001 units=m r1=1e-4 x1=0 r0=1e-4 x0=0
~ enabled=<yes|no from state>
```

The device location splits the section: `from` → between the from-node and a bus `<section>_f`; `to` → between
`<section>_t` and the to-node; `body` → mid-section. Protection objects monitor that short line:

| Device | DSS object | Settings |
|---|---|---|
| `breaker` | `Relay.<id> type=current monitoredobj=Line.<id>_sw switchedobj=same phasetrip=<rated_current_a*1.25> groundtrip=<0.5*phasetrip>` | interrupting kA from `params.breaking_ka` (assumption if absent) |
| `recloser` | `Recloser.<id> ... phasetrip=... numfast=1 shots=3` | curves from `params` or defaults |
| `fuse` | `Fuse.<id> monitoredobj=Line.<id>_sw fusecurve=<params.fuse_curve | K> ratedcurrent=<rated_current_a>` | |
| `sectionalizer` | counted as a switch; its count setting is reported, not simulated | |
| `switch` | switch line only | |

## Transformers (`transformer`)

```
New Transformer.<id> phases=<n> windings=2 buses=[<node>.1.2.3 <node>_lv.1.2.3.0]
~ conns=[delta wye] kVs=[<primary_kv> <secondary_kv>] kVAs=[<kva> <kva>]
~ XHL=<params.x_pct | default by kVA band> %loadloss=<params.load_loss_pct | default> %noloadloss=<params.no_load_loss_pct | default>
```

Voltages and kVA are parsed from `params` first, then from the equipment id (`1P_6.35/0.24KV_25KVA`). Single-phase
DTs: `phases=1`, HV terminal on the section's phase, LV `_lv.1.0`. `normal_feeding_node` decides the HV side when
both ends are at the same voltage.

## Loads (`spot_load` + `CustomerLoad`)

```
New LoadShape.daily_default npts=24 interval=1 mult=[...]      ! only when profiles are requested
New Load.<customer_id> bus1=<lv bus or node>.<phases> phases=<n> conn=wye model=1
~ kV=<ln or ll by phases> kVA=<kva> pf=<power_factor_pct/100> daily=daily_default
```

Placement: if the `spot_load` device's section carries a transformer, the load sits on that DT's `_lv` bus;
otherwise on the section's downstream node (the platform's own convention). `consumer_class` and `load_year` are
kept as properties for `scale_load` targeting.

## Capacitors and regulators

```
New Capacitor.<id> bus1=<node>.1.2.3 phases=3 kvar=<params.kvar | from id> kv=<kvll>
New Transformer.<id>_reg phases=3 windings=2 buses=[<a> <b>] kVs=[kv kv] kVAs=[kva kva] XHL=0.5
New RegControl.<id> transformer=<id>_reg winding=2 vreg=<params.vreg | 122> band=<params.band | 2> ptratio=<kv_ln*1000/120>
```

## DER (`pv`, `bess`, `generator`)

Shunt elements at the node of their location (normally the `to` end of a short section of their own), ratings
from the device attributes (platform convention `gridwright.domain.der`), written exactly as a what-if `add_der`
edit writes them (`core/scenario.py`), so a stored DER and the same DER added by a what-if solve the same
(`tests/test_der_devices.py`; the only difference is the stored DER's 1 milliohm jumper):

```
New PVSystem.pv_<id> phases=<n> bus1=<node>.<ph> kV=<kv> kVA=<kva | kw x pv.kva_over_kw> Pmpp=<kw> irradiance=1 pf=<pf | 1> %cutin=0.1 %cutout=0.1 conn=wye
  + XYCurve + InvControl (VOLTVAR, IEEE 1547 cat. B curve | VOLTWATT) when control_mode is volt_var | volt_watt
New Storage.bess_<id> ... kWrated=<kw> kVA=<kva | 1.1 kw> kWhrated=<kwh> %stored=<soc_initial_pct | 50> %reserve=<soc_min_pct | 10>
  State=<DISCHARGING | CHARGING | IDLING by dispatch_mode> %Discharge=100 %Charge=100 pf=<pf | 1> [%EffCharge/%EffDischarge = sqrt(efficiency_pct)]
New Generator.gen_<id> ... kW=<kw> pf=<pf | 1> model=1 conn=wye [kVA=<kva>]
```

- Element kind `der` in the name map, with the section and device uid, so overlays and results join on the device.
- A DER with no kW rating is not modelled (assumption recorded); a battery without kWh gets 2 hours at its kW rating
  (assumption); a battery with `dispatch_mode: schedule` is idle in a snapshot (assumption).
- Phases: the device's `phase` within the node's phases, else the node's phases.

## Finishing

```
Set voltagebases=[<kvll> <lv kvs...>]
CalcVoltageBases
Set maxiterations=100 maxcontroliter=50 tolerance=1e-6
```

## Compile check (`gridwright-study export --check`)

Fails on: isolated buses (`Topology`), elements with zero impedance other than switch lines, buses with no base
voltage, loads with `kV` inconsistent with their bus, and any DSS error text. Reports element counts per class
and the assumptions list grouped by field.

## As implemented (2026-12-12)

The code (`src/gridwright_study/core/feeder.py`, `export.py`) differs from the plan above in these points:

- **Section chains.** Each section is a chain from its upstream node to its downstream node (the order found by a
  breadth-first walk from the head, so sections drawn backwards are handled). Devices are taken in location order
  (`from`, `body`, `to`), reversed for a backwards section. A section without a series device becomes a jumper.
- **Switching devices** are `Line ... switch=yes` with the item's rating as `normamps`; an open one is
  `Open Line.<x> term=1`, so a scenario can close it again. Fuse, relay and recloser objects are **not** exported
  yet (phase 2, protection adequacy).
- **Voltage levels** come from the topology: crossing a transformer sets the downstream base voltage from its
  secondary (params, else the id such as `1P_6.35/0.24KV_25KVA`, else 0.433 kV as an assumption). A single-phase
  unit's secondary is its winding voltage (line-to-neutral); a polyphase one is line-to-line. Every bus gets
  `SetkVBase` explicitly, so per-unit values never depend on OpenDSS guessing a base.
- **Transformer phases** are the item's `phases` (or `1P`/`3P` in the id), never more than the section has; the
  downstream node keeps only those phases. Windings use the bus voltages (nominal ratio). The low-voltage side is
  always wye with neutral; the high-voltage side is delta for three-phase units unless `hv_connection` says Y.
  `%R` per winding is half the total resistance from `z1_pct` and `xr_ratio` (or `r1_pct`).
- **Regulators** are one 1:1 single-phase transformer plus `RegControl` per phase (vreg 122 on 120 V, band 2 unless
  attributes say otherwise; an assumption).
- **Capacitors** sit at the node of their location; switched ones (`control_mode: switched`) get a voltage
  `CapControl` on the section's first element.
- **Loads** are constant power (`model=1`) with `vminpu=0.7`, so they stay constant power across the range a study
  looks at; single-phase loads use the line-to-neutral voltage.
- **Source** `pu` comes from `operating_kv_ln`; zero sequence defaults to 3 x positive; without impedance,
  `short_circuit_mva` of the source item, else the defaults file.
- **Frequency** is the request's `frequency_hz`, else the network's `source.frequency_hz`, else 50 Hz; cable
  charging uses it.
- **Orientation** walks the closed sections first and open ones last, so the open point of a loop never decides
  which end of a section is upstream.
- **Stored PV with a time**: `attributes.snapshot_irradiance` (0-1) is the sun at the moment the loads are given for
  (0 on a feeder that peaks in the evening). A daily run uses the hour's sun, a light-load level (below 0.5) full sun,
  any other level the stored value. PV without it runs at full sun, as before.
- **Customers** per load record (`loads[].customers`) are used by the reliability study; a device total
  (`attributes.customers` or `options.customers`) covers all records of that device and is counted once.
- **Region** (`defaults/assumptions.yaml#regions`, by the position of the feeder's head): climate preset of the
  yearly study and prices of the cost / benefit figures. Values in the request win.
- **Substation tap changer**: `source.tap_changer {range_pct, kva}`, written by the multi-feeder merge
  ([multi-feeder.md](../multi-feeder.md)); the source voltage follows the load so the bus keeps `operating_kv_ln`.
- **Fuse links** of a type without a published curve here (for example H) use the EEI-NEMA K curve of the nearest
  standard rating, and the assumption names the type.

## Change history

| Date | Change |
|---|---|
| 2026-12-11 | First version of the mapping |
| 2026-12-12 | Implemented; differences listed under "As implemented" |
| 2026-12-25 | Network frequency, orientation past open points, sun at the time of the loads, customers per record, regional defaults, substation tap changer |
| 2026-12-13 | Stored DER device types `pv`, `bess`, `generator` (PVSystem + InvControl, Storage, Generator), as `add_der` |
