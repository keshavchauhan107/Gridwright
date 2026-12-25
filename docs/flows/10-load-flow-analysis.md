# Load flow analysis and bill of quantities

> Part of the [flow docs](README.md). Last verified against the code: 2026-10-19.

## 1. What it does

A load flow answers "is this feeder electrically OK?": the voltage at every node, the current in every section, and the losses. Gridwright runs its own **unbalanced radial load flow by backward/forward sweep** in pure Python ([loadflow.py](../../backend/src/gridwright/analysis/loadflow.py)); there is no pandapower or other external solver. It runs on demand (chat "run load flow", REST `GET /feeders/{code}/loadflow`) and automatically inside every validation, where it feeds rule `VD-001` (voltage drop) and `LOAD-001` (conductor ampacity). The result reaches the user as a generative-UI card with metrics and a bar chart; there is no map colouring by voltage or loading. The bill of quantities (BoQ) is a separate, purely counting report computed from the network (`design/builder.py`).

## 2. Entry points

| Trigger | Where | Calls |
|---|---|---|
| Chat "run load flow on X" (LLM) | `run_load_flow` tool, [tools.py:848](../../backend/src/gridwright/agents/tools.py#L848) | `NetworkService.load_flow()` |
| Chat without LLM ("load flow", "voltage drop", "losses", "loading") | [rules_planner.py:327](../../backend/src/gridwright/agents/rules_planner.py#L327) | `run_load_flow` tool |
| "Load flow" button on the create-feeder card | [genui/__init__.py:177](../../backend/src/gridwright/agents/genui/__init__.py#L177) | Sends the chat message "Run load flow on <code>" |
| REST `GET /api/v1/feeders/{code}/loadflow?detail=false` | [feeders.py:210](../../backend/src/gridwright/api/v1/feeders.py#L210) | `NetworkService.load_flow()` |
| Any validation (`create`, `edit`, `agent`, REST `POST /feeders/{code}/validate`) | [network_service.py:248](../../backend/src/gridwright/services/network_service.py#L248) | `run_load_flow()` when the feeder has loads |
| MCP tool `run_load_flow` | [mcp_server.py](../../backend/src/gridwright/mcp_server.py) | Same tool handler |
| REST `GET /api/v1/feeders/{code}/boq` | [feeders.py:220](../../backend/src/gridwright/api/v1/feeders.py#L220) | `NetworkService.bill_of_quantities()` → `bill_of_quantities(net)` |
| `create_feeder` (tool or REST) | [builder.py:296](../../backend/src/gridwright/design/builder.py#L296) | `bill_of_quantities(network)` inside `BuildResult` |

## 3. Flow at a glance

```mermaid
sequenceDiagram
    participant UI as Chat panel
    participant Tool as tools.run_load_flow
    participant NS as NetworkService
    participant St as Store
    participant LF as analysis.loadflow
    participant G as domain.graph.NetworkGraph
    participant RB as rules (VD-001, LOAD-001)
    participant GU as UiBuilder

    UI->>Tool: execute(ctx, "run_load_flow", {feeder})
    Tool->>Tool: resolve_feeder()
    Tool->>NS: load_flow(code)
    NS->>St: get_network(code), library()
    NS->>LF: run_load_flow(net, library, nominal_kv)
    LF->>G: NetworkGraph(net)  (radial tree, open switches cut)
    LF->>LF: section impedances, node phases, node loads
    loop until max dV < 1e-6 pu (max 50)
        LF->>LF: backward sweep (currents) / forward sweep (voltages)
    end
    LF-->>NS: LoadFlowResult
    NS-->>Tool: LoadFlowResult
    Tool-->>GU: {feeder, ...summary()} -> Load flow card
    Tool-->>UI: SSE message (card + focus_feeder action)

    Note over NS,RB: validate(): flows = run_load_flow(...) -> RuleContext.load_flow -> VD-001 / LOAD-001
```

## 4. Step-by-step walkthrough

### 4.1 Callers

1. **Tool** [`run_load_flow`](../../backend/src/gridwright/agents/tools.py#L849) (`FeederArgs{feeder?}`, read-only, no approval): `resolve_feeder()` (code, alias, fuzzy search, or `thread.entities["active_feeder"]`) → `services.networks.load_flow(code)` → `ctx.focus(code)` (queues `focus_feeder`) → returns `{"feeder": code, **result.summary()}`. `execute()` then calls `ctx.ui.from_tool()`, which builds the card (4.5).
2. **REST** [`loadflow()`](../../backend/src/gridwright/api/v1/feeders.py#L211): `{"summary": result.summary()}`; with `detail=true` also `voltage_pu` (minimum phase voltage per node) and `current_a` (maximum phase current per section, 2 decimals). The frontend does not call this route today.
3. **Service** [`NetworkService.load_flow(code, net=None)`](../../backend/src/gridwright/services/network_service.py#L222): loads the network (unless given) and the equipment library and calls `run_load_flow(net, library, nominal_kv=self.params.nominal_kv)`.
4. **Validation** [`NetworkService.validate()`](../../backend/src/gridwright/services/network_service.py#L226): when `with_load_flow` (default true), the network has a head node and at least one load, it runs `run_load_flow(net, library, nominal_kv=params.nominal_kv)` where `params.nominal_kv` is the **feeder's** `voltage_kv`, and stores the result in `RuleContext.load_flow`.

### 4.2 The algorithm — `run_load_flow()` ([loadflow.py:90](../../backend/src/gridwright/analysis/loadflow.py#L90))

Inputs: `FeederNetwork`, `EquipmentLibrary`, `nominal_kv=11.0`, `tolerance_pu=1e-6`, `max_iterations=50`.

Model assumptions (module docstring, [loadflow.py:1](../../backend/src/gridwright/analysis/loadflow.py#L1)): each phase is solved separately with positive-sequence impedance (no mutual coupling); loads are constant power, split evenly over the phases they connect to, placed at the downstream node of their section; transformer impedance is neglected (LV loads are referred to the DT's primary node); the source is a fixed voltage behind its Thevenin impedance when known.

1. **Topology.** `NetworkGraph(net)` ([graph.py:28](../../backend/src/gridwright/domain/graph.py#L28)) does a breadth-first search from `head_node_id` over closed sections. A section carrying an open switching device does not conduct, so normally-open ties are cut; sections that would close a loop are recorded in `loop_sections` and ignored. Result: `order` (BFS order of energised nodes) and `parent[node] = TreeEdge(section_id, upstream, downstream)`. De-energised nodes are not solved.
2. **Base voltage.** `kv_ll = net.source.kvll` if set, else `nominal_kv`. Phase base `V_base = kv_ll · 1000 / √3` volts.
3. **Section impedance** — [`_section_impedance()`](../../backend/src/gridwright/analysis/loadflow.py#L71): for every conductor device (`cable`, `overhead_line`, ...) with `length_m` and a library item that has numeric `params.r1_ohm_per_km` and `params.x1_ohm_per_km`: `Z += (r1 + j·x1) · length_m / 1000 / parallel_cables` (from `device.attributes`). Several conductors on one section add up. A section without impedance data has `Z = 0` (no drop, no losses).
4. **Source impedance.** `Z_src = r1 + j·x1` from `net.source.impedance` (ohms), else `0`. Feeders built by the builder have no source impedance.
5. **Node phases.** The head node has A, B, C. Every other node gets the phases of its feeding section (`Section.phase.conductors`) that also exist upstream. A single-phase tap on phase B therefore makes the DT and load nodes B-only.
6. **Loads.** For each `CustomerLoad`, `P = kVA · pf/100`, `Q = √(kVA² − P²)` (always lagging). The load's `spot_load` device locates its section; the power is placed at the section's downstream node and split evenly over that node's phases (`S_node[node][ph] += (P + jQ)·1000 / n_phases`). Loads on de-energised or phase-less sections are skipped and not counted in `load_kw`. `CustomerLoad.phase` is not used: the phase comes from the section.
7. **Initial voltages.** Every node phase starts at `V_base` at its nominal angle (A 0°, B −120°, C +120°).
8. **Iteration** ([loadflow.py:146](../../backend/src/gridwright/analysis/loadflow.py#L146)), for `k = 1..max_iterations`:
   - **Backward sweep:** node injection `I = conj(S / V)` per phase; walking `order` in reverse, each section's current is the downstream node's accumulated current, which is then added to the upstream node.
   - **Forward sweep:** head voltage `V_head = V_nominal − Z_src · I_head`; walking `order` forwards, `V_node = V_upstream − Z_section · I_section` per phase.
   - **Convergence:** `max_delta` = largest change of any node-phase voltage divided by `V_base`. Stop when `< tolerance_pu` (`converged = True`).
9. **Outputs.** `losses_kw = Σ |I|² · Re(Z) / 1000` over all sections and phases; `voltage_pu[node][phase] = |V| / V_base`; `current_a[section][phase] = |I|`; `load_kw = ΣP`, `load_kvar = ΣQ`; `iterations` = last iteration run.

### 4.3 `LoadFlowResult` ([loadflow.py:31](../../backend/src/gridwright/analysis/loadflow.py#L31))

- `min_voltage_pu` (property): lowest phase voltage per node.
- `section_current_a(section_id)`: highest phase current of a section (0 when unknown).
- `summary()` ([loadflow.py:48](../../backend/src/gridwright/analysis/loadflow.py#L48)): the worst node (`min_voltage_pu`, `min_voltage_node`), `max_voltage_drop_pct = (1 − min pu) · 100`, the most loaded section (`max_current_a`, `max_current_section`), `losses_kw`, `load_kw`, `load_kvar`, `losses_pct = losses / load · 100`, `converged`, `iterations`. The drop is measured against nominal voltage, so source impedance drop is included.

### 4.4 Rules that consume the result

The validation flow is described in [validation and rule book](11-validation-and-rulebook.md). Here only the load-flow parts:

- **`VD-001` Voltage drop** (default severity warning, [checks.py:479](../../backend/src/gridwright/rules/checks.py#L479)): skipped when `ctx.load_flow is None`. Limit `1 − max_voltage_drop_pct/100` (default 5 % → 0.95 pu; the rule book can override the parameter). One finding lists the number of nodes below the limit, the lowest voltage and node, references up to `MAX_LISTED` nodes, and suggests "Reinforce the trunk or transfer load". No automatic fix.
- **`LOAD-001` Conductor ampacity** (error, [checks.py:397](../../backend/src/gridwright/rules/checks.py#L397)): for each conductor with a non-placeholder rated current, rating = `rated_current_a × parallel_cables`; current = `load_flow.section_current_a(section)` when a load flow exists, else the estimate `RuleContext.section_current_a()` ([base.py:133](../../backend/src/gridwright/rules/base.py#L133): downstream kVA × `demand_factor` / (√3·kV) for 3-phase, / (kV/√3) for 1-phase). Current > rating → finding with "Use a larger conductor or split the feeder".
- `LOAD-002` (DT loading) and `LOAD-003` (capacity envelope) use connected kVA, not the load flow.

### 4.5 How results reach the UI

- **Generative UI card** — [`UiBuilder._run_load_flow()`](../../backend/src/gridwright/agents/genui/__init__.py#L258): title "Load flow · <code>", subtitle "converged in N iterations" or "not converged"; `Metrics` (lowest voltage pu, max drop % with tone `bad` above 5, max current A, losses kW, load kW); a `BarChart` "Worst voltage drop vs 5 % limit"; a `Callout` when not converged; buttons "Validate" and "Show on map". The card travels as an OpenUI program in the final chat message (see [generative UI](16-generative-ui-openui.md)).
- **Narration** — the live step line ([narrate.py:159](../../backend/src/gridwright/agents/narrate.py#L159)): "Max voltage drop X%, max current Y A, losses Z%"; the rule planner writes a one-paragraph answer ([rules_planner.py:329](../../backend/src/gridwright/agents/rules_planner.py#L329)).
- **Map** — the `focus_feeder` action opens the feeder; there is no voltage/loading colouring. Load-flow problems appear on the map only as `VD-001`/`LOAD-001` findings after validation (`show_findings` action → findings panel; clicking a finding highlights its elements on the map, [findings-panel.component.ts:57](../../frontend/src/app/features/map/findings-panel.component.ts#L57)).
- **Feeder creation** — the create-feeder card shows the validation result (which already includes the load-flow rules) and the BoQ table; see [feeder design](08-feeder-design-and-builder.md#46-back-to-the-ui).

### 4.6 Bill of quantities — [`bill_of_quantities(net)`](../../backend/src/gridwright/design/builder.py#L494)

Pure counting over the network, no library lookups:

- `items`: count of every device that is neither a conductor nor a `spot_load`, keyed `"<device type>:<equipment id>"` (e.g. `"fuse:11KV_3P_10A"`), sorted.
- `conductor_m`: total `length_m` per conductor equipment id (unknown id → `"?"`), rounded to 0.1 m.
- `connected_kva`: sum of all customer loads, rounded to 0.1.

Computed by the builder for every new feeder (`BuildResult.bill_of_quantities`, returned by `create_feeder` and `/feeders/preview`) and on demand by [`NetworkService.bill_of_quantities(code)`](../../backend/src/gridwright/services/network_service.py#L290) for `GET /feeders/{code}/boq`. There is no agent tool for the BoQ of an existing feeder.

## 5. Data contracts

`GET /api/v1/feeders/RVSD-11KV-000001/loadflow?detail=true`:

```json
{"summary": {"converged": true, "iterations": 3, "min_voltage_pu": 0.9987, "min_voltage_node": "N12",
             "max_voltage_drop_pct": 0.13, "max_current_a": 1.2, "max_current_section": "S1",
             "losses_kw": 0.0, "load_kw": 21.1, "load_kvar": 4.3, "losses_pct": 0.01},
 "voltage_pu": {"SRC": 1.0, "N12": 0.9987},
 "current_a": {"S1": 1.2, "S7": 3.4}}
```

`run_load_flow` tool result = `{"feeder": "<code>", ...summary}` (same keys as `summary` above).

`GET /api/v1/feeders/{code}/boq`:

```json
{"items": {"breaker:11KV_3P_1250A": 1, "switch:11KV_3P_400A": 2, "fuse:11KV_3P_10A": 1,
           "transformer:1P_6.35/0.24KV_25KVA": 1},
 "conductor_m": {"11KV_3P_300_AL_XLPE": 120.5, "6.35KV_1P_1C X 95 SQ.MM": 35.0},
 "connected_kva": 21.5}
```

Inputs read from the model:

| Data | Field |
|---|---|
| Conductor impedance | `Equipment.params["r1_ohm_per_km"]`, `["x1_ohm_per_km"]` |
| Conductor rating (`LOAD-001`) | `Equipment.rated_current_a` |
| Length, parallel cables | `Device.length_m`, `Device.attributes["parallel_cables"]` |
| Phases | `Section.phase` |
| Open points | switching devices with `state=open` |
| Loads | `CustomerLoad.kva`, `.power_factor_pct`, located by `device_id` |
| Source | `Source.kvll`, `Source.impedance.r1/x1` |

## 6. State, persistence and side effects

The load flow is stateless: nothing is cached or stored. Each call reloads the network and library from the store. Inside validation, findings derived from it are persisted with the validation run when `validate()` is called with a `trigger` (history in `RulebookService`). The tool sets `thread.entities["active_feeder"]` via `ctx.focus()`. The BoQ is also computed on the fly and never stored (the `build_feeder` command record stores the spec, not the BoQ).

## 7. Errors, edge cases and fallbacks

| Situation | Behaviour |
|---|---|
| Unknown feeder | `NotFoundError` → 404 (REST) or tool `{"error": ...}` |
| No loads | REST/tool still run: zero currents, 1.0 pu, `losses_pct = 0`; validation skips the load flow (`VD-001` silent, `LOAD-001` uses the estimate) |
| Not converged after 50 iterations | `converged=false`; the card shows "The load flow did not converge" |
| Conductor without R/X data or unknown equipment | Treated as zero impedance (optimistic voltages) |
| Meshed (closed loop) section | Ignored by the sweep (`loop_sections`); currents may be underestimated |
| Loads beyond an open point | Not energised, not solved, not in `load_kw` |
| No `Source.kvll` | `nominal_kv` (REST/tool: `RuleParams.nominal_kv` = 11 kV; validation: the feeder's `voltage_kv`) |
| BoQ of a feeder with unset `equipment_id` | Keys like `"switch:None"` / conductor `"?"` |

## 8. Configuration

No `GRIDWRIGHT_*` setting changes the solver. Limits come from `RuleParams` ([base.py:44](../../backend/src/gridwright/rules/base.py#L44)), overridable through the rule book (see [validation](11-validation-and-rulebook.md)):

| Parameter | Default | Effect |
|---|---|---|
| `max_voltage_drop_pct` | 5.0 | `VD-001` limit |
| `nominal_kv` | 11.0 | Base voltage when the source has no `kvll` |
| `demand_factor` | 1.0 | Only for the `LOAD-001` estimate without a load flow (and `LOAD-002`) |
| `tolerance_pu`, `max_iterations` (function args) | 1e-6, 50 | Convergence; not configurable from outside |

The generative-UI card's 5 % tone and bar-chart limit are hard-coded and do not follow `max_voltage_drop_pct`.

## 9. Tests

- [test_builder_loadflow.py](../../backend/tests/unit/test_builder_loadflow.py) `TestLoadFlow`: `test_matches_hand_calculation` (one 3 MW load over 1 km of 0.1+j0.1 Ω/km: voltage, current, losses, load), `test_single_phase_load_only_on_its_phase`, `test_generated_feeder` (builder output converges, drop 0–5 %, `load_kw = target × pf`).
- [test_rules.py](../../backend/tests/unit/test_rules.py) `test_overloads` (`LOAD-001` with and without a load flow), `test_voltage_drop` (`VD-001` needs a load flow).
- [test_services.py](../../backend/tests/unit/test_services.py) `test_status_mode_loadflow_boq`.
- [test_api.py](../../backend/tests/unit/test_api.py) `test_feeder_lifecycle` (`/loadflow?detail=true`, `/boq`).

```bash
cd backend && uv run pytest tests/unit/test_builder_loadflow.py tests/unit/test_rules.py -q
```

## 10. How to extend or change this flow

- **Transformer impedance or LV loads**: add a DT impedance term in `_section_impedance()` (look up `EquipmentType.TRANSFORMER` params) and extend the hand-calculation test.
- **Voltage-dependent loads** (constant current/impedance): change the injection in the backward sweep; keep `summary()` keys stable (UI, narration and rule planner read them).
- **New result field** (e.g. per-phase imbalance): add it to `LoadFlowResult` and `summary()`, then to `UiBuilder._run_load_flow()`, `narrate.py`, and the REST `detail` body if needed.
- **New rule using flows**: read `ctx.load_flow` (may be `None`), register it in `rules/checks.py` and `rules/rulebook.yaml`, and regenerate `docs/rulebook.md` (see [validation](11-validation-and-rulebook.md)).
- **Map colouring**: return per-node/section values (`detail=true` already does) and add a MapLibre data-driven layer in `map-view.component.ts`.
- **BoQ with costs**: extend `bill_of_quantities()` with library prices; it is shared by creation and `/boq`.
- Always: update this doc's diagram and steps, its Change history, the README change log.

## 11. Change history

| Date | Change | Files |
|---|---|---|
| 2026-10-19 | Flow documented | — |
