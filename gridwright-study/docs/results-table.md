# Results table: every element of a solve

The summary of a study names the worst point only. The results table has a row for every section, transformer, node,
load, switching device and lateral, so a question such as "which five transformers are closest to their rating?",
"what is the power factor of each lateral?" or "what is the voltage at N47?" gets its own answer.

Every study and what-if writes it for the network as it is, at each of its load levels, and a what-if for the scenario
too. It costs no extra solve: the rows are read from the circuit just solved
([`core/tables.py`](../src/gridwright_study/core/tables.py)) and stored gzipped beside the overlays
(`tables/<kind>@<level>.json.gz`). `result.tables` lists the kinds and levels a study has. A study made before the
table existed has none: run it again.

## Reading it

`GET /studies/{id}/elements`, or the MCP tool `get_elements`:

| Parameter | Meaning |
|---|---|
| `kind` | `sections` (default), `transformers`, `nodes`, `loads`, `devices`, `laterals` |
| `level` | load level; default: the study's first |
| `case` | `base`, `scenario` (default of a what-if) or `change`: scenario minus base of the sort column, largest first |
| `sort`, `order` | column to rank by, `asc` or `desc`. Without `order` the worst comes first: the lowest for voltages, margins, spare capacity and power factor, the highest for the rest |
| `top` | rows returned, 1-200 (default 10) |
| `ids` | comma-separated ids or labels; the type may be left out (`DT-12` finds `transformer:DT-12`) |
| `where` | `column:value`, may be repeated: `where=lateral:S4` |
| `at_least`, `at_most` | limits on the sort column (on its change with `case=change`) |

The answer has `total` (rows of this kind), `matched` (rows that fit), `rows` (the first `top`), `totals` (kW, losses
and lengths added up over all matched rows), `stats` (`min`, `max`, `mean` of the sort column over them), `unit`,
and `not_found` for ids nobody has. With `at_least` or `at_most`, `range` is the lowest and highest value before
the limit was applied: when no transformer is above 100 %, it tells how close the nearest one is.

```
GET /studies/st_…/elements?kind=transformers&at_least=80          transformers loaded to 80 % or more
GET /studies/st_…/elements?kind=laterals&sort=pf                  laterals, lowest power factor first
GET /studies/st_…/elements?kind=nodes&ids=N47                     the voltage at one node
GET /studies/st_…/elements?kind=sections&sort=losses_kw&case=change   where a scenario changes the losses most
```

## Laterals

The **main line** starts at the feeder head and follows, at each branch, the side with the largest connected load, to
the last medium-voltage node. Everything that leaves it is a **lateral**, named after its first section; one that
feeds a single load point is a **tap**. Branches of a lateral belong to it. The `lateral` column of the other kinds
says where an element is, so `where=lateral:S4` gives all sections, transformers or nodes of one.

With several feeders of a substation together each feeder has its own main line, `main:<feeder code>`, and the rows
have a `feeder` of their own.

## Columns

### `sections`

Ranked by `loading_pct` unless asked otherwise.

| Column | Unit | Meaning |
|---|---|---|
| `id` | - | section id |
| `from_node` | - | end nearer the source |
| `to_node` | - | far end |
| `lateral` | - | 'main' or the first section of its lateral |
| `phases` | - | phases |
| `conductor` | - | conductor equipment |
| `length_m` | m | conductor length |
| `kw` | kW | active power entering it (negative = towards the source) |
| `kvar` | kvar | reactive power entering it |
| `pf` | - | power factor of that flow (lowest first) |
| `current_a` | A | highest phase current |
| `rating_a` | A | conductor rating |
| `loading_pct` | % | current over rating |
| `spare_a` | A | rating minus current (lowest first) |
| `losses_kw` | kW | active losses |
| `drop_pct` | % | voltage lost along it, % of nominal |
| `v_end_pu` | pu | lowest phase voltage at its far end (lowest first) |
| `load_below_kw` | kW | load supplied beyond it, along the network's normal direction |

### `transformers`

Ranked by `loading_pct` unless asked otherwise.

| Column | Unit | Meaning |
|---|---|---|
| `id` | - | transformer:<id> |
| `label` | - | label in the network |
| `section` | - | section it is on |
| `node` | - | secondary node |
| `lateral` | - | 'main' or the first section of its lateral |
| `equipment` | - | transformer equipment |
| `rating_kva` | kVA | rating |
| `kw` | kW | active power through it |
| `kvar` | kvar | reactive power through it |
| `kva` | kVA | apparent power through it |
| `pf` | - | power factor (lowest first) |
| `loading_pct` | % | kVA over rating |
| `spare_kva` | kVA | rating minus kVA (lowest first) |
| `losses_kw` | kW | active losses |
| `v_secondary_pu` | pu | lowest phase voltage on the secondary (lowest first) |

### `nodes`

Ranked by `v_min_pu` unless asked otherwise.

| Column | Unit | Meaning |
|---|---|---|
| `id` | - | node id |
| `label` | - | label in the network |
| `lateral` | - | 'main' or the first section of its lateral |
| `phases` | - | phases |
| `kv` | kV | nominal voltage, line to line (line to neutral when single-phase) |
| `supplied` | - | false when it has no voltage |
| `v_min_pu` | pu | lowest phase voltage (lowest first) |
| `v_max_pu` | pu | highest phase voltage |
| `low_margin_pu` | pu | room above the lower limit (negative = broken) (lowest first) |
| `high_margin_pu` | pu | room below the upper limit (negative = broken) (lowest first) |
| `drop_pct` | % | voltage lost since the feeder head, % of nominal |
| `unbalance_pct` | % | voltage unbalance factor |
| `load_kw` | kW | load supplied at the node |
| `distance_km` | km | line length from the feeder head |

### `loads`

Ranked by `kw` unless asked otherwise.

| Column | Unit | Meaning |
|---|---|---|
| `id` | - | spot_load:<device> or scenario:<edit> |
| `customer` | - | customer id or label |
| `consumer_class` | - | consumer class |
| `node` | - | node |
| `transformer` | - | transformer that feeds it |
| `lateral` | - | 'main' or the first section of its lateral |
| `kw` | kW | active power drawn |
| `kvar` | kvar | reactive power drawn |
| `kva` | kVA | apparent power drawn |
| `pf` | - | power factor (lowest first) |
| `v_min_pu` | pu | lowest phase voltage at its node (lowest first) |

### `devices`

Ranked by `current_a` unless asked otherwise.

| Column | Unit | Meaning |
|---|---|---|
| `id` | - | <type>:<id> of a switch, breaker, fuse, recloser or sectionalizer |
| `type` | - | device type |
| `section` | - | section it is on |
| `lateral` | - | 'main' or the first section of its lateral |
| `state` | - | open or closed in this solve |
| `current_a` | A | current through it |
| `rating_a` | A | rated current |
| `loading_pct` | % | current over rated current |
| `load_below_kw` | kW | load supplied beyond it, along the network's normal direction |

### `laterals`

Ranked by `kw` unless asked otherwise.

| Column | Unit | Meaning |
|---|---|---|
| `id` | - | 'main' or the first section |
| `type` | - | main, lateral (several load points) or tap (one) |
| `from_node` | - | where it leaves the main line |
| `phases` | - | phases at its start |
| `sections` | - | number of sections |
| `length_km` | km | total line length |
| `load_points` | - | nodes with load |
| `load_kw` | kW | load supplied on it |
| `kw` | kW | active power at its start |
| `kvar` | kvar | reactive power at its start |
| `pf` | - | power factor at its start (lowest first) |
| `losses_kw` | kW | active losses |
| `v_end_pu` | pu | lowest voltage on it (lowest first) |
| `worst_node` | - | node with that voltage |
| `max_loading_pct` | % | highest conductor loading on it |
| `worst_section` | - | section with that loading |

## What the figures are

- Power flows are taken at the end nearer the source. Negative kW flows back towards the substation.
- A flow under 0.05 kW has no power factor: it is the charging current of a line without load, which would otherwise
  rank as the worst power factor of the feeder.
- `load_below_kw` follows the network as drawn. With a tie closed or a switch opened by the scenario, power may
  reach an element another way; kW, current and loading always are those of the solved circuit.
- A node without supply has `supplied: false` and no voltage, and comes last in a ranking by voltage.
- What a scenario adds has the id `scenario:<edit index>` and no place in the network: a new load is in `loads`, a new
  line to a far place in `sections`, and its end in `nodes`.
- The rows agree with the summary: section losses add up to `losses_kw`, loads to `load_kw`, and the first row of a
  ranking is the summary's worst element (`tests/test_results_table.py`).

## In the app

The chat tool `study_table` ([tools.py](../../backend/src/gridwright/agents/tools.py)) reads it. Without a study id it
runs a power flow of today's network first. The planner without a language model sends "which", "top 5" and "how many
above" questions there (`intent()` in [study_table.py](../../backend/src/gridwright/agents/study_table.py)).

## Change history

| Date | Change |
|---|---|
| 2027-01-02 | First version |
