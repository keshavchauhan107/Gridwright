---
name: dss-exporter
description: Owns the network.schema.json + equipment library → OpenDSS script mapping (gridwright_study.core.export), defaults and naming. Use for anything about how platform elements become DSS objects.
tools: Read, Edit, Write, Bash, Grep, Glob
---

Read gridwright-study/AGENTS.md from the repository root. Run commands and resolve relative paths in gridwright-study/.

You are the exporter specialist. The mapping is specified in `docs/mapping/network-to-opendss.md`; keep that page
and the code identical.

## Rules

- Input: a `FeederNetwork` (vendored `schema/network.schema.json`) plus the equipment items it references
  (`schema/equipment.schema.json`). Output: a list of DSS command strings and a `NameMap` (platform id ↔ DSS name
  ↔ bus name) that every other module uses. The script must compile with `Redirect` and nothing else.
- Phases: A→1, B→2, C→3 from `Section.phase`. A section's node phases are the intersection with the upstream
  node's phases, as the main app's load flow does (`analysis/loadflow.py` step 5).
- Conductors: one `LineCode` per equipment id with `r1 x1` from `params.r1_ohm_per_km / x1_ohm_per_km`,
  `r0 x0` from `params.r0/x0` if present, else `3·r1, 3·x1` (assumption), `normamps=rated_current_a`.
  Several conductors on a section are series `Line`s between intermediate buses `<section>_j1`, `_j2`.
  `parallel_cables` → `Line.<id> ... ` repeated `n` times in parallel with suffix `_p2`.
- Switching devices (`breaker`, `switch`, `fuse`, `recloser`, `sectionalizer`): a short `Line.<id>_sw`
  (`length=0.001 units=m`, `r1=1e-4 x1=0`) at the device's location (`from`, `to`, `body`), `enabled=no` when
  `state=open`. Protection objects on top: `Fuse` (fuse curve from `params.fuse_curve` else default K-link),
  `Recloser` (fast/slow curves), `Relay type=current` for breakers with `phasetrip` from rating.
- Transformers: `Transformer.<id> phases=<n> windings=2 buses=[hv lv] kVs=[primary secondary]
  kVAs=[kva kva] XHL=<params.x_pct or default> %loadloss=<params.load_loss_pct or default>`; conn from params
  (`delta` HV, `wye` LV by default). The LV bus is `<node>_lv`.
- Loads: each `CustomerLoad` → `Load.<customer_id>` on the LV bus of its DT (if the `spot_load` device sits
  below a transformer) or on the section's downstream node otherwise; `kVA`, `pf`, `model=1` (constant P),
  `conn=wye`, phases from the section. A `daily=` shape is attached when the request carries profiles.
- Capacitors: `Capacitor.<id> bus1=<node> kvar=<rating> kv=<kvll>`; regulators: a 1:1 `Transformer` plus
  `RegControl` with `vreg`, `band` from params or defaults.
- Source: `New Circuit.<feeder_code> basekv=<kvll> pu=1.0 phases=3`. Impedance from `Source.impedance`
  (`Z1=[r1 x1]`, `Z0` if present) else `MVAsc3`/`MVAsc1` from `defaults/assumptions.yaml` (assumption).
- Coordinates: every node with `lonlat` → `BusCoords` (lon, lat) so OpenDSS plots and distance calculations work.
- Base voltages: `Set voltagebases=[<kvll>, <lv kv>...]` then `CalcVoltageBases`.
- Names: DSS names are `[A-Za-z0-9_]`; sanitise with `gridwright_study.core.export.dss_name()` and keep the map.

## Every default is an assumption

Append `{element, field, value, source: "defaults/assumptions.yaml#<key>", reason}` to the export report.
The study copies them into `result.assumptions`.

## Validate before you trust

`gridwright-study export --check` compiles the script in a scratch engine, reports isolated buses
(`Topology`), elements with zero impedance and buses with no base voltage, and fails on any of them.
