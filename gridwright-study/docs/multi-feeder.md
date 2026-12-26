# Several feeders in one study (substation)

Roadmap phase 8. Code: [`src/gridwright_study/core/multifeeder.py`](../src/gridwright_study/core/multifeeder.py). Tests:
[`tests/test_phase8_multi.py`](../tests/test_phase8_multi.py).

A request can carry several feeders of one substation. They are merged into **one** platform network
(`network.schema.json` shape) that `build_feeder` and `export_feeder` take unchanged, so every study type runs on
the whole substation, and `contingency_n1` can restore a feeder through a tie switch to its neighbour.

## Method

```
                 source (substation data, else the strongest feeder source)
                   │
              [SUBSTATION bus]  ── new head node
             ╱        │        ╲
   LINK-<F1>     LINK-<F2>     LINK-<F3>      zero-impedance links (jumpers; a breaker if the feeder has none
       │              │              │        at its head, so N-1 can still trip the whole feeder)
   head of F1     head of F2     head of F3
       ⋮              ⋮              ⋮
       └──── N/O tie switch ────┘             a node both feeders list is one node: the tie connects them
```

1. **One source.** Each feeder's `source` is the equivalent of the same grid at the same bus, so all of them are
   dropped (one assumption each) and replaced by one:
   - `substation.impedance` (ohm at the bus), or `substation.mva_sc` (+ `mva_sc1`, `x_r`) turned into R1/X1 (and
     R0/X0 from `mva_sc1`: Z0 = 3 kV²/MVAsc1 - 2 Z1);
   - else the **strongest** feeder source (lowest |Z1|, from its impedance or the source item's
     `short_circuit_mva`), with its `operating_kv_ln`; recorded as an assumption that also says whether the
     feeders' source impedances differed;
   - else the defaults file applies (the exporter records it).
2. **Substation transformer** (`substation.transformer`: `kva`, `z_pct`, `x_r`, `hv_kv`, `count`):
   - default: **folded into the source** - Z1 = grid (kV²/`mva_sc`, referred to the bus) + transformer
     (`z_pct`·kV²/MVA); Z0 = the transformer's (the delta winding blocks the grid's zero sequence). Every study
     keeps working because the circuit stays at the feeders' voltage. Its loading is reported
     (`substation_transformer_loading_pct`, finding `STUDY-PF-004` over the limit); its own losses are not.
   - **On-load tap changer** (`transformer.tap_changer`, default true): the bus is held at its set point, which is
     `operating_kv_ln` or `pu` of the request, else the mean operating voltage of the feeders, within
     ±`tap_range_pct` (default 10 %) of the nominal ratio. After each solve the engine moves the source voltage
     until the bus is within 0.05 % of the set point (`Engine.hold_bus`), one to three short solves. Motor starts and
     faults keep the voltage they began with, because taps move in tens of seconds. `set_source {pu}` and the CVR
     study move the set point. `tap_changer: false` keeps a fixed ratio, and the bus sags with the load.
   - `as_element: true`: a real `Transformer` from an HV node `<bus>/HV` (the source at `hv_kv`, fault level
     `mva_sc`) to the bus, Dyn, nominal ratio. Its loading and losses are reported under `_substation`. Limit:
     `Feeder.kvll` is then the HV voltage, and studies that pick MV nodes by `feeder.kvll` (hosting capacity,
     capacitor placement, BESS siting, protection, `scenario.py` `add_*` on MV) would find none; use it for power
     flow, losses, load growth and N-1 only until `build_feeder` gets an MV base (see "Limits").
3. **Links.** A section `LINK-<feeder_code>` from the bus to each feeder's head node, phase ABC. With no series
   device the exporter makes it a `switch=yes` jumper (1 mΩ); when no closed switching device touches the feeder's
   head, the link carries a breaker `LINK-<feeder_code>` so the whole-feeder outage is an N-1 candidate. Two
   feeders that start at the same physical node share one link. Links go after the feeders' own sections, so when
   a feeder's head breaker and the link cut off the same load, N-1 reports the platform's breaker.
4. **Orientation** is the exporter's breadth-first walk from the bus. Open sections wait until every closed path is
   used up, so a normally-open point never decides which way power flows; what is energised follows the switches as
   they are.

## Id rules

Platform ids are kept so overlays join on the map. Keys in the id map use the overlay vocabulary: `node:<id>`,
`section:<id>`, `<type>:<id>` (device uid).

| Case | Rule |
|---|---|
| Node id in one feeder only | kept |
| Same node id, both have `lonlat` | the **same node** when within 5 m, else the later feeder's is renamed `<feeder_code>/<id>` |
| Same node id, no coordinates on one side | the same node when a section with the same id touches it in both feeders (a switch cabinet both exports list), else renamed |
| Same section id | the same section when its two (resolved) end nodes are the same pair (drawn either way round), else renamed |
| Same device (type, id) | the same device when it sits on the same (resolved) section, else renamed; a disagreement on `state` keeps the first and is reported in `conflicts` and `assumptions` |
| Same load (spot load, customer) | listed once; a customer id reused by another spot load is renamed |
| Equipment | one catalogue (platform ids are global) or one list per feeder; with per-feeder lists an item with the same id and other data is renamed `<feeder_code>/<id>` and the feeder's devices follow |
| New elements | bus node (`substation.id`/`name`, else `SUBSTATION`), `LINK-<code>` sections and breakers, `<bus>/HV`, `<bus>-TX`: listed in `synthetic`; overlays should drop them (they are not on the map) |

The id map returned with the network:

| Key | Content |
|---|---|
| `code`, `feeders`, `bus`, `head`, `links` | merged feeder code (substation `code`/`name`, else `F1+F2`), feeder codes, bus node, circuit head, feeder -> link section |
| `feeder_of` | every element key -> the feeder whose head supplies it with switches as they are (multi-source walk from the links); not supplied -> the feeder that lists it; bus/transformer -> `_substation` |
| `renamed`, `original` | feeder -> {platform key: merged key}; merged key -> [feeder, platform key] (`original_id()` reads it) |
| `shared` | elements merged once because several feeders list them |
| `ties` | switching device id -> {uid, section, state, feeders [a, b]} for devices whose two ends are supplied by different feeders (stubs to feeders not in the request are not ties) |
| `equipment` | the catalogue to send with the merged network (includes the substation transformer item) |
| `assumptions`, `conflicts` | entries for `result.assumptions` (element, field, value, source, reason) |

## Results per feeder

- `feeder_figures(engine, snap, feeder_of)` - call right after the solve of `snap`: per feeder `nodes`,
  `min_voltage_pu/_node`, `max_voltage_pu/_node`, `max_line_loading_pct/_section`,
  `max_transformer_loading_pct/_device`, `losses_kw` (its sections), `load_kw`, `dead_nodes`.
- `split_result(result, feeder_of, figures=None, ties=None)` -> `result["by_feeder"]`: the figures plus
  `violations` and `violations_by_rule` (a finding counts on the feeder of its first element id),
  and with `contingency_n1`: `contingencies`, `worst_unserved_kw` and `backfed_by` [{outage, tie, from_feeder,
  restored_kw, unserved_kw}] - the answer to "can feeder X backfeed feeder Y".

## What the platform data shows (12 exported feeders, 2026-12-13)

- Platform equipment ids are a global catalogue: no (type, id) has different data in two feeders.
- **Ashbourne** (`ASHB-11KV-008261`, `ASHB-11KV-014619`): both sources are `ASHBOURNE_GRID_S/STN` with the same
  impedance; heads are nodes named after the feeder with a breaker on the busbar section. No ids in common and no
  tie between them in the data (014619's one open switch goes to a leaf node). 008261 carries no load (three
  loads of 0 kVA). Merged: 95 nodes, solves in 4 ms, energy balance to 0.001 kW, figures per feeder equal to the
  feeders alone (4031.8 kW load, 36.1 kW losses against 36.0 alone: the shared source now carries both).
- **CIM 17.28 kV** (`CIM9004-…-001140`, `CIM9083-…-011935`): same source item and impedance; both exports contain
  the switch cabinet GS5788 (8 nodes, 7 sections, 7 switches with identical ids, some sections drawn the other way
  round). Normally-open `5436424:GS5788-4` is the real tie: merged, tripping CIM9083's head restores all of it from
  CIM9004 through it (and the other way round): 13 of 40 outages restorable across feeders. The CIM importer adds
  open boundary switches to stub nodes `-777777<node id>` at the boundary (87 in the 12 feeders); they are not
  ties. CIM9083 alone does not converge (aggregated loads on tiny transformers), so neither does the merged pair.
- The other open switches of the CIM feeders end on leaf nodes that no other exported feeder lists: their
  neighbours are not in `var/platform`.

## Limits

- Feeders must be at the same voltage (1 %); otherwise `InvalidRequest`.
- The tap changer is continuous (no steps, no line-drop compensation) and only exists for a folded transformer.
- `as_element` has no tap changer and breaks MV-node discovery (above). Exact change that
  would lift it (not made): `build_feeder` sets `Feeder.kvll` from `source.get("study_kvll") or kvll` while the
  head bus keeps `node_kv_ln[head] = kvll / sqrt(3)`; `export._Builder.source` uses `src["kvll"]` (not `f.kvll`)
  for `basekv`, the `pu` base and the head bus base; `merge` then writes `study_kvll` = bus kV in `as_element`
  mode.
- `contingency_n1` tries every open switch for every outage: on the CIM pair (886 nodes, 45 open switches)
  the default 40 outages take about 70 s. Restricting the ties to `id_map["ties"]` (an `options.ties` list in the
  study) would make "can X backfeed Y" a few seconds.
- Node identity without coordinates relies on a shared section; two feeders that name the same physical node but
  share no section are kept apart (safe: no false tie).
- Synthetic elements appear in overlays (`node:<bus>`, `section:LINK-…`); the runner should drop them and count
  them in `diagnostics.unmapped`.

## Change history

| Date | Change |
|---|---|
| 2026-12-13 | First version: `merge`, `feeder_figures`, `split_result`, `original_id`; id rules; findings on the platform data |
