# Agent tools and specialists

> Part of the [flow docs](README.md). Last verified against the code: 2026-10-19.

## 1. What it does

Every action the chat agents take on the network goes through a **typed tool**: a Pydantic argument model plus an
async handler registered in [tools.py](../../backend/src/gridwright/agents/tools.py). The same 27 tools are used by
the LLM supervisor and its four specialist sub-agents (hierarchy, designer, validator, analyst), by the
deterministic rule planner (no LLM), by approved pending actions, and by the external MCP server. Tools return
compact JSON digests (never whole networks), queue **UI actions** for the client (focus a feeder, show a route,
refresh the tree), feed the **generative UI** cards, and route destructive operations through a user approval.
This is the "LLM plans, code builds" principle of [ADR 0003](../adr/0003-llm-plans-code-builds.md); cards from tool
results follow [ADR 0006](../adr/0006-openui-generative-ui.md).

How the turn that hosts these tools runs (LangGraph, SSE) is in [chat turn](12-chat-turn-end-to-end.md); approvals
are in [approvals, threads and attachments](13-approvals-threads-and-attachments.md); the model calls are in
[LLM gateway](15-llm-gateway.md); the cards in [generative UI](16-generative-ui-openui.md).

## 2. Entry points

| Trigger | Where | Calls |
|---|---|---|
| LLM supervisor/specialist emits a tool call | [runtime.py:82](../../backend/src/gridwright/agents/runtime.py#L82) (`AgentRunner.loop`) | `run_step` → `execute(ctx, name, args)` |
| LLM supervisor emits `delegate` | [runtime.py:80](../../backend/src/gridwright/agents/runtime.py#L80) | `AgentRunner._delegate` → nested `loop` with the specialist's allow-list |
| Rule planner parses a command | [rules_planner.py:205](../../backend/src/gridwright/agents/rules_planner.py#L205) (`call(...)`) | `run_step` → `execute` |
| User approves a pending action (`POST /api/v1/chat/threads/{id}/actions/{action_id}`) | [service.py:299](../../backend/src/gridwright/agents/service.py#L299) (`ChatService.decide`) | `run_step` → `execute` with `ToolContext(approved=True)` |
| External MCP client (`uv run gridwright mcp`) | [mcp_server.py:29](../../backend/src/gridwright/mcp_server.py#L29) (`_wrap`) | `execute` with a session-wide `ToolContext` |
| Module import | [tools.py:112](../../backend/src/gridwright/agents/tools.py#L112) (`@tool` decorator) | fills the `TOOLS` registry |

## 3. Flow at a glance

```mermaid
sequenceDiagram
    participant Sup as AgentRunner.loop (supervisor)
    participant LLM as LLMGateway.chat
    participant Spec as AgentRunner.loop (specialist)
    participant RS as narrate.run_step
    participant EX as tools.execute
    participant H as tool handler
    participant SVC as Services (hierarchy / networks / knowledge / geo)
    participant UI as ToolContext.ui (UiBuilder)
    participant Q as emit → SSE queue

    Sup->>LLM: chat(transcript, tools=SUPERVISOR_TOOLS + delegate, role="planner")
    LLM-->>Sup: tool_calls [delegate(agent="designer", task)]
    Sup->>RS: run_step(ctx, "supervisor", "delegate", args, run)
    RS->>Q: {"type":"tool","status":"running","title":...}
    RS->>Spec: _delegate → loop(designer prompt + working context, designer tools, depth=1)
    Spec->>LLM: chat(..., tools=designer allow-list)
    LLM-->>Spec: tool_calls [create_feeder(...)]
    Spec->>RS: run_step(ctx, "designer", "create_feeder", args, run)
    RS->>EX: execute(ctx, "create_feeder", raw_args)
    EX->>EX: args model_validate; needs_approval?
    EX->>H: handler(ctx, args)
    H->>SVC: networks.create_feeder(spec, actor="agent", thread_id)
    SVC-->>H: CreateFeederResult
    H->>H: ctx.focus(), ctx.actions.append(refresh_hierarchy), changed_feeders.add
    H-->>EX: digest dict
    EX->>UI: ui.from_tool("create_feeder", result)
    EX-->>RS: result
    RS->>Q: {"type":"tool","status":"done","summary":...}
    RS-->>Spec: (output, step)
    Spec->>Spec: transcript += {"role":"tool", content: compact(output)}
    Spec->>LLM: chat(...) → final text (report)
    Spec-->>Sup: {"agent","report","tool_calls","steps"}
    Sup->>LLM: chat(... + compact(delegate result)) → final answer
```

## 4. Step-by-step walkthrough

### 4.1 Registry: how a tool is defined

1. **Argument model.** Each tool has a Pydantic model deriving from `_Args`
   ([tools.py:127](../../backend/src/gridwright/agents/tools.py#L127)), which sets `extra="ignore"`: unknown arguments
   invented by a model are dropped silently, not rejected. `Field(description=...)` text becomes the JSON-schema
   description the LLM reads.
2. **Decorator.** `@tool(name, description, ArgsModel, mutating=..., needs_approval=...)`
   ([tools.py:112](../../backend/src/gridwright/agents/tools.py#L112)) stores a frozen `Tool` dataclass
   ([tools.py:92](../../backend/src/gridwright/agents/tools.py#L92)) in the module-level dict `TOOLS` and returns the
   handler unchanged. Registration happens at import time, so importing `gridwright.agents.tools` is enough.
3. **Schema.** `Tool.schema()` ([tools.py:100](../../backend/src/gridwright/agents/tools.py#L100)) returns the
   OpenAI function-calling shape `{"type":"function","function":{"name","description","parameters"}}`, where
   `parameters` is `args.model_json_schema()` without its `title`. `runtime.tool_schemas(names, extra)`
   ([runtime.py:29](../../backend/src/gridwright/agents/runtime.py#L29)) builds the list for one agent from its
   allow-list (silently skipping unknown names) and appends `DELEGATE_SCHEMA`
   ([runtime.py:33](../../backend/src/gridwright/agents/runtime.py#L33)) for the supervisor.
4. **Flags.** `mutating=True` documents that the tool changes data (it is informational; nothing branches on it
   today). `needs_approval=True` (only `delete_feeder`) makes `execute` park the call as a pending action.

### 4.2 `ToolContext`: the per-turn state

`ToolContext` ([tools.py:44](../../backend/src/gridwright/agents/tools.py#L44)) is created once per chat turn in
`ChatService._run_turn` ([service.py:261](../../backend/src/gridwright/agents/service.py#L261)), once per approval in
`decide`, and once per MCP server process. Fields:

| Field | Type | Purpose |
|---|---|---|
| `services` | `Services` | hierarchy, networks, equipment, store, settings, `extras` (chat, sketches, llm...) |
| `geo` | `GeoService` | geocoding and road routing ([geo flow](09-geo-routing-and-geocoding.md)) |
| `knowledge` | `KnowledgeService` | Graph RAG search, memories, archetypes ([knowledge](17-knowledge-graph-rag-and-memory.md)) |
| `thread` | `Thread` | the conversation; tools read/write `thread.entities` and append to `thread.pending` |
| `emit` | `async (dict) -> None` | pushes an SSE event onto the turn's queue (no-op in MCP) |
| `routes` | `dict[str, Route]` | planned road routes of this turn, keyed by `route_ref` (`route1`, `route2`...) |
| `actions` | `list[dict]` | UI actions sent with the final assistant message |
| `changed_feeders` | `set[str]` | feeders modified this turn; non-empty triggers a background knowledge rebuild in `_finalize` |
| `todos` | `list[dict]` | the plan written by `write_todos` |
| `approved` | `bool` | `True` only when `decide` executes an approved pending action |
| `screen` | `str` | this turn's `Screen: {...}` line (`ScreenContext.summary()`, what the user sees); `""` without a context; never stored ([28](28-voice-control.md)) |
| `ui` | `UiBuilder` | generative-UI blocks built from tool results ([doc 16](16-generative-ui-openui.md)) |
| `_steps` | `list[(tool, agent, details)]` | stack of running steps for `progress` lines |

Helper methods:

- `begin_step` / `end_step` ([tools.py:60](../../backend/src/gridwright/agents/tools.py#L60)) push and pop the step
  stack; `end_step` returns the progress lines collected for that step (stored as the step's `details`).
- `progress(text, key)` ([tools.py:66](../../backend/src/gridwright/agents/tools.py#L66)) emits
  `{"type":"progress","tool","agent","key","text"}` for the innermost running step; the same `key` replaces a line.
- `act(action)` ([tools.py:75](../../backend/src/gridwright/agents/tools.py#L75)) appends a UI action **and** emits it
  at once as `{"type":"action"}` (used by `import_sld_sketch` to open the review panel while the drawing is read).
  Plain `ctx.actions.append(...)` is not streamed; those actions reach the client only with the final `message`
  event.
- `focus(feeder, view)` ([tools.py:80](../../backend/src/gridwright/agents/tools.py#L80)) sets
  `thread.entities["active_feeder"]` and keeps exactly one `focus_feeder` action (a later focus replaces the
  earlier one).

### 4.3 `execute`: validation, approval, errors, cards

`execute(ctx, name, raw_args)` ([tools.py:138](../../backend/src/gridwright/agents/tools.py#L138)) is the only way a
tool runs:

1. Unknown name → `{"error": "Unknown tool 'x'", "available": [...]}`.
2. `spec.args.model_validate(raw_args)`; a `ValidationError` → `{"error": "Invalid arguments", "details": [first 5 errors]}`.
   The LLM sees this and can retry with corrected arguments.
3. **Approval gate.** If `spec.needs_approval and not ctx.approved`: build a `PendingAction`
   ([threads.py:40](../../backend/src/gridwright/agents/threads.py#L40)) with `tool`, JSON-dumped `arguments` and a
   plain-language `description` from `narrate.describe`, append it to `ctx.thread.pending`, emit
   `{"type":"approval","action":{...}}`, and return
   `{"status":"awaiting_approval","action_id":..., "message":"Ask the user to approve..."}`. Nothing is deleted.
   The thread (with its pending list) is saved in `_finalize`; the user's decision later calls
   `ChatService.decide`, which reruns `execute` with `approved=True`.
4. Run the handler. A `GridPlanError` (including `NotFoundError`, `ValidationFailedError`, `ConflictError`,
   `DependencyUnavailableError`) becomes `{"error": exc.message, "details"?: ...}`. Other exceptions are not caught
   and fail the whole turn (the SSE stream ends with an `error` event).
5. `ctx.ui.from_tool(name, result)` adds a card when a builder exists for that tool; any exception there is logged
   and swallowed ("a view must never break a tool").

### 4.4 `run_step`: narration around every call

`narrate.run_step(ctx, agent, tool, args, run)` ([narrate.py:182](../../backend/src/gridwright/agents/narrate.py#L182))
wraps every call from the LLM loops, the rule planner and `decide`:

1. `describe(tool, args)` ([narrate.py:26](../../backend/src/gridwright/agents/narrate.py#L26)) builds a title such as
   "Validating RVSD-11KV-013272 against the planning rules".
2. `ctx.begin_step`, emit `{"type":"tool","status":"running","agent","name","tool","args","title"}`.
3. Await `run()` (which calls `execute` or `_delegate`), then `ctx.end_step()` in a `finally`.
4. Build the stored step `{"agent","tool","args","status":"error"|"done","title","summary","details"}`, where
   `summary` comes from `summarise(tool, output)` ([narrate.py:118](../../backend/src/gridwright/agents/narrate.py#L118))
   ("Failed: ...", "Waiting for your approval", "Created X: 12 DTs, ..."). Emit it as the `done` `tool` event.
5. Return `(output, step)`. Steps are stored in `ChatMessage.steps` and drive the "What I did" timeline.

### 4.5 The agent loop and digest capping

`AgentRunner.loop` ([runtime.py:48](../../backend/src/gridwright/agents/runtime.py#L48)):

1. Builds `schemas = tool_schemas(tool_names, [DELEGATE_SCHEMA] if allow_delegate)` and a transcript
   `[system, *messages]`.
2. For up to `max_steps` turns (`GRIDWRIGHT_LLM_MAX_AGENT_STEPS`, default 12, per agent loop): emit a `status`
   ("Designer specialist: working on it" / "deciding the next step"), call
   `llm.chat(transcript, tools=schemas, role="planner")`, append `response.as_message()`.
3. No tool calls → the content is the agent's final answer; return `LoopResult(content, steps, tool_calls)`.
4. Otherwise, emit the model's own words before the call as a `status` (first 200 chars), then run each tool call
   **sequentially** through `run_step`. Inside `run`:
   - `delegate` (only when `allow_delegate`) → `_delegate`.
   - a name in this agent's allow-list → `execute`.
   - anything else → `{"error": "Tool 'x' is not available to the <agent> agent"}` (the allow-list is enforced
     here, not only by the schema list).
5. Append `{"role":"tool","tool_call_id":..., "content": compact(output)}`.
   `compact` ([tools.py:131](../../backend/src/gridwright/agents/tools.py#L131)) JSON-dumps the result
   (`default=str`, `ensure_ascii=False`) and, above `MAX_RESULT_CHARS = 6000`
   ([tools.py:40](../../backend/src/gridwright/agents/tools.py#L40)), cuts it to 6,000 characters and appends
   `..."(truncated)"}`. The result is then not valid JSON; models read it as text. Only the LLM transcript is
   capped: SSE events, steps and cards see the full result.
6. After `max_steps` the loop returns "I stopped after the maximum number of steps; here is what was done so far."

### 4.6 Delegation

`delegate` is not in `TOOLS`; it exists only as `DELEGATE_SCHEMA` with `DelegateArgs(agent, task)`
([runtime.py:24](../../backend/src/gridwright/agents/runtime.py#L24)). `_delegate`
([runtime.py:91](../../backend/src/gridwright/agents/runtime.py#L91)):

1. Validates the arguments; an unknown `agent` returns `{"error", "agents": [...]}`.
2. `depth > 0` → "Specialists cannot delegate further" (specialists never get the schema anyway).
3. Takes `(system, tools)` from `SPECIALISTS[agent]`, appends `_entity_context(ctx)`
   ([runtime.py:123](../../backend/src/gridwright/agents/runtime.py#L123)): `"Working context: {json}"` of
   `thread.entities` with `last_route` replaced by `last_route_ref` (coordinates never reach the model), then the
   turn's `Screen: {...}` line (`ctx.screen`) when the message carried a screen context.
4. Runs a fresh `loop` whose only user message is the `task` text. The specialist does **not** see the chat
   history; the supervisor must write a self-contained task.
5. Returns `{"agent", "report": sub.content, "tool_calls", "steps": [{tool, status, summary}]}`, which goes
   (compacted) into the supervisor's transcript. The specialist's own calls were streamed live as `tool` events
   with `agent=<specialist>`, but they are kept only in the sub-loop's `LoopResult`: the supervisor's
   `result.steps` (stored in `ChatMessage.steps`) holds the `delegate` step, and the sub-steps survive only as the
   `steps` summary inside the delegate output.

The supervisor entry point is `AgentRunner.supervise` ([runtime.py:117](../../backend/src/gridwright/agents/runtime.py#L117)):
`loop(ctx, "supervisor", SUPERVISOR + context, history, SUPERVISOR_TOOLS, allow_delegate=True)`.

### 4.7 `write_todos`

`write_todos` ([tools.py:1085](../../backend/src/gridwright/agents/tools.py#L1085)) takes
`todos: [{task, status: pending|in_progress|done}]`, replaces `ctx.todos` and emits `{"type":"plan","todos":[...]}`.
The frontend `ChatService.onEvent` stores it in the `todos` signal and shows the plan above the live timeline. The
supervisor prompt tells the model to write the plan first and update it as steps finish. Todos are not persisted in
the thread; they only live for the turn.

### 4.8 Skills and `load_skill`

Skills are Markdown files at `agents/skills/<name>/SKILL.md` with YAML front matter (`name`, `description`,
`tools`). `load_skill(name)` ([tools.py:1105](../../backend/src/gridwright/agents/tools.py#L1105)) strips the name to
`[a-z0-9-]`, reads the file and returns `{"skill", "instructions": <whole file>}`; an unknown name returns the list
of skill directories. The front-matter `tools:` line is guidance only; it is not enforced.

| Skill | Purpose | Front-matter tools |
|---|---|---|
| [create-feeder](../../backend/src/gridwright/agents/skills/create-feeder/SKILL.md) | Feeder from a brief (geo or schematic) | hierarchy_search, plan_route, create_feeder, validate_feeder, change_view |
| [extend-feeder](../../backend/src/gridwright/agents/skills/extend-feeder/SKILL.md) | Add DTs/taps via `edit_feeder` batches | feeder_summary, edit_feeder, search_equipment, validate_feeder |
| [tie-feeders](../../backend/src/gridwright/agents/skills/tie-feeders/SKILL.md) | Normally-open tie between two feeders | feeder_summary, edit_feeder, validate_feeder |
| [size-protection](../../backend/src/gridwright/agents/skills/size-protection/SKILL.md) | Fuse/breaker sizing (PROT-001..003) | search_equipment, recommend_equipment, validate_feeder, auto_fix |
| [explain-validation](../../backend/src/gridwright/agents/skills/explain-validation/SKILL.md) | Explain findings, fix | validate_feeder, auto_fix, run_load_flow, search_knowledge |
| [reuse-design](../../backend/src/gridwright/agents/skills/reuse-design/SKILL.md) | "Like feeder X" via `like_feeder` | similar_feeders, feeder_summary, create_feeder |

`load_skill` is in the hierarchy, designer and validator allow-lists, not in the supervisor's or analyst's. Skills
are also indexed in the knowledge corpus (kind `skill`).

### 4.9 Resolvers shared by the tools

- `resolve_feeder(ctx, text)` ([tools.py:172](../../backend/src/gridwright/agents/tools.py#L172)): empty text falls
  back to `thread.entities["active_feeder"]` (the feeder on the user's screen, sent as `context.active_feeder`);
  then exact code (upper-cased) or alias; then the first fuzzy `hierarchy.search(text, FEEDER, 3)` hit. Raises
  `ValidationFailedError("Which feeder?...")` or `NotFoundError`.
- `resolve_substation` ([tools.py:188](../../backend/src/gridwright/agents/tools.py#L188)): same with
  `active_substation`.
- `find_places(ctx, query, near)` ([tools.py:212](../../backend/src/gridwright/agents/tools.py#L212)): geocodes biased
  to `near` or `service_centre` (mean of substation locations) and drops places more than
  `MAX_PLACE_DISTANCE_M = 150_000` m away.

### 4.10 `route_ref`: keeping coordinates out of the model

`plan_route` ([tools.py:496](../../backend/src/gridwright/agents/tools.py#L496)) calls `geo.route([start, end])`, stores
the `Route` in `ctx.routes["routeN"]`, saves `thread.entities["last_route"] = {ref, coordinates[:2000], distance_m}`,
queues `show_route` with the full coordinates, and returns only `{route_ref, to, distance_m, source, warning}`.
`create_feeder(route_ref=...)` ([tools.py:642](../../backend/src/gridwright/agents/tools.py#L642)) looks the ref up in
`ctx.routes`, falls back to `last_route` when the ref matches (a route planned in an earlier turn), and otherwise
returns "Unknown route_ref ...; call plan_route first". `_prepare` and `_entity_context` strip `last_route` from
the context text given to the LLM.

## 5. Data contracts

### 5.1 Tool catalogue

Agents: **S** supervisor, **H** hierarchy, **D** designer, **V** validator, **A** analyst. **RP** = called by the
rule planner. **MCP** = exposed by the MCP server (all except `delete_feeder` and `write_todos`). "Card" is the
`UiBuilder` block added from the result ([doc 16](16-generative-ui-openui.md)).

| Tool (line) | Agents | Arguments | Service calls | Result / side effects | Card |
|---|---|---|---|---|---|
| [`hierarchy_search`](../../backend/src/gridwright/agents/tools.py#L230) | S H D A | `query`, `level?` | `hierarchy.search(query, level, limit=8)` | `{matches: [SearchHit]}` | — |
| [`hierarchy_overview`](../../backend/src/gridwright/agents/tools.py#L244) | H A | none | `hierarchy.get()` | regions, sub-regions, substations (feeder count, has_location), feeder count | "Network hierarchy" (key `hierarchy_overview`) |
| [`create_hierarchy_element`](../../backend/src/gridwright/agents/tools.py#L290) | H; RP | `level` (not feeder), `name?`, `code?`, `parent_code?`, `lon?`, `lat?`, `location_query?`, `voltage_primary_kv?`, `capacity_mva?` | `find_places`, `store.library()` (matches an 11 kV source by name), `hierarchy.create`; on `ConflictError` `hierarchy.find` (+ `update` to add a missing location) | `{created, existed, notes}`; sets `active_substation`; actions `fly_to` (substation with location), `refresh_hierarchy` | — |
| [`update_hierarchy_element`](../../backend/src/gridwright/agents/tools.py#L390) | H; RP | `level`, `code`, `parent_code?`, `name?`, `lon?`, `lat?`, `location_query?` | `hierarchy.items/search` (fuzzy code and parent), `find_places`, `hierarchy.update` | `{updated}`; action `refresh_hierarchy` | — |
| [`list_feeders`](../../backend/src/gridwright/agents/tools.py#L444) | A; RP | `substation?`, `sub_region?`, `min_transformers?`, `max_results` (≤100, default 20) | `hierarchy.get`, `resolve_substation`, `hierarchy.search(SUB_REGION)`, `networks.get(code).summary()` per feeder | `{count, feeders: [{code,name,substation,status,transformers,load_kva,length_km}]}` sorted by DTs | "N feeder(s)" table + bar chart (key `list_feeders`) |
| [`feeder_summary`](../../backend/src/gridwright/agents/tools.py#L483) | S D V A; RP | `feeder?` | `networks.get(code).summary()` | `{feeder, summary}`; `focus` | feeder card (key `feeder:<code>`) |
| [`plan_route`](../../backend/src/gridwright/agents/tools.py#L504) | D | `from_substation?`, `from_query?`, `to_query?`, `to_lon?`, `to_lat?` | `resolve_substation` / `find_places`, `geo.route` | `{route_ref, to, distance_m, source, warning}`; `ctx.routes`, `last_route`; action `show_route` | — |
| [`create_feeder`](../../backend/src/gridwright/agents/tools.py#L588) | D; RP | `name`, `substation?`, `start_query?`, `start_lon/lat?`, `mode` (geo), `route_ref?`, `destination_query?`, `trunk_length_m?`, `dt_count` (20), `dt_strategy` (hvds_1p), `dt_kva?`, `rmu_count` (3), `target_load_kva?`, `construction` (underground), `tie_to_feeder?`, `like_feeder?`, `trunk_equipment?`, `dt_equipment?` | `hierarchy.ensure_placeholder` (UNASSIGNED), `find_places`, `knowledge.spec_like`, `geo.route`, `networks.create_feeder(FeederDesignSpec, actor="agent", thread_id)` | `{feeder, name, status, mode, summary, validation, bill_of_quantities, warnings, route}`; `changed_feeders`; `active_substation`; `focus(code, mode)`; actions `show_route`?, `refresh_hierarchy` | feeder card with BoQ (key `feeder:<code>`) |
| [`edit_feeder`](../../backend/src/gridwright/agents/tools.py#L711) | D V | `feeder?`, `commands: [dict]`, `summary` | `networks.apply(code, commands, actor="agent", thread_id, summary)` | `ChangeResult` dump; `changed_feeders`; `focus` | — |
| [`set_switch`](../../backend/src/gridwright/agents/tools.py#L729) | D; RP | `feeder?`, `device_id` (id or label), `state` open/closed, `device_type` switch/breaker/fuse | `networks.get`, `networks.apply([update_device ...])` (phase `NONE` when open, the section's phase when closed) | `ChangeResult`; `changed_feeders`; `focus` | — |
| [`undo_last_change`](../../backend/src/gridwright/agents/tools.py#L761) | S; RP | `feeder?` | `networks.undo(code, actor="agent")` | `ChangeResult`; `changed_feeders`; `focus` | — |
| [`set_feeder_status`](../../backend/src/gridwright/agents/tools.py#L775) | S | `feeder?`, `status` draft/approved | `networks.set_status` | `{feeder, status}`; `refresh_hierarchy` | — |
| [`delete_feeder`](../../backend/src/gridwright/agents/tools.py#L789) | S; RP; **needs approval**; not MCP | `feeder?` | `hierarchy.delete(FEEDER, code)` (after approval) | first `{status: awaiting_approval, action_id}`; after approval `{deleted}`, pops `active_feeder`, `refresh_hierarchy` | — |
| [`validate_feeder`](../../backend/src/gridwright/agents/tools.py#L801) | V; RP | `feeder?` | `networks.validate(code, trigger="agent", actor="agent", thread_id)` | `{feeder, passed, counts, findings: top 12 (rule, severity, message, fixable), more}`; `focus`; action `show_findings` (top 50, without `fix`) | validation card (key `feeder:<code>`) |
| [`auto_fix`](../../backend/src/gridwright/agents/tools.py#L839) | V; RP | `feeder?`, `rule_ids?` | `networks.auto_fix(code, rule_ids, actor="agent", thread_id)` | `{feeder, applied: True, ...ChangeResult}` or `{applied: 0, message}`; `changed_feeders` when applied; `focus` | — |
| [`run_load_flow`](../../backend/src/gridwright/agents/tools.py#L852) | V A; RP | `feeder?` | `networks.load_flow(code).summary()` | `{feeder, converged, iterations, min_voltage_pu, max_voltage_drop_pct, max_current_a, losses_kw, losses_pct, load_kw, ...}`; `focus` | load-flow card (key `loadflow:<code>`) |
| [`check_clearances`](../../backend/src/gridwright/agents/tools.py) | S V; RP | `feeder?` | `SceneClient.around`, `SceneClient.clearances` ([29](29-3d-view.md)) | `{feeder, spans_checked, findings, rules: [{rule, findings, doubtful, worst: 2}], streets_and_buildings_known, notes}`; `focus(code, "3d")`; action `show_clearances` | "Clearances" (key `clearances:<code>`) |
| [`search_equipment`](../../backend/src/gridwright/agents/tools.py#L872) | D | `type`, `query?`, `kv?`, `phases?` | `equipment.search(..., limit=15)` | `{items: [{id, kv, phases, amps, kva}]}` | "Equipment" table (key `equipment`) |
| [`recommend_equipment`](../../backend/src/gridwright/agents/tools.py#L893) | D | `type`, `load_kva?`, `phases?` | `equipment.recommend` | `{recommendations: [{id, reason}]}` | "Recommended equipment" (key `recommend`) |
| [`search_knowledge`](../../backend/src/gridwright/agents/tools.py#L912) | S D V A; RP | `query`, `kinds?` (rule, cim, equipment, practice, feeder, skill, substation, memory) | `knowledge.search(query, k=5, kinds)` | `{results: [{id, kind, title, text[:600], score}]}` | — |
| [`similar_feeders`](../../backend/src/gridwright/agents/tools.py#L985) | D A | `description` | `knowledge.similar_feeders` | `{feeders: [{feeder, title, text[:400]}]}` | "Similar feeders" (key `similar`) |
| [`remember`](../../backend/src/gridwright/agents/tools.py#L1000) | S; RP | `fact`, `feeder?` | `knowledge.remember(fact, thread_id, feeder)` | `{remembered: id}` | — |
| [`recall`](../../backend/src/gridwright/agents/tools.py#L1010) | S | `query` | `knowledge.recall` | `{memories: [text]}` | — |
| [`change_view`](../../backend/src/gridwright/agents/tools.py#L1021) | S D; RP | `view` geo/schematic/3d, `feeder?` | `resolve_feeder` only | `{feeder, view}`; `focus(code, view)` | — |
| [`export_nahb`](../../backend/src/gridwright/agents/tools.py#L1033) | S A; RP | `feeders?`, `substation?` | resolvers only | `{download_url: "/api/v1/files/nahb/export?..."}`; action `download` | — |
| [`import_sld_sketch`](../../backend/src/gridwright/agents/tools.py#L1064) | S | `attachment_id?`, `substation?`, `feeder_name?`, `voltage_kv?` | `extras["chat"].attachments.get`, `extras["sketches"].create/run/view` | `{sketch, status, feeder_name, equipment, connections, summary, counts, can_approve, findings[:12], more, notes, next}`; live `open_sketch` via `ctx.act`; `progress` lines per stage | "Hand-drawn SLD" card (key `sketch:<id>`) |
| [`write_todos`](../../backend/src/gridwright/agents/tools.py#L1169) | S; not MCP | `todos: [{task, status}]` | none | `{ok: true}`; emits `plan` | — |
| [`load_skill`](../../backend/src/gridwright/agents/tools.py#L1188) | H D V | `name` | reads `skills/<name>/SKILL.md` | `{skill, instructions}` | — |
| `delegate` ([runtime.py:33](../../backend/src/gridwright/agents/runtime.py#L33)) | S only | `agent`, `task` | nested `AgentRunner.loop` | `{agent, report, tool_calls, steps}` | — |

### 5.2 Specialists and prompts

All prompts live in [prompts.py](../../backend/src/gridwright/agents/prompts.py). `COMMON`
([prompts.py:7](../../backend/src/gridwright/agents/prompts.py#L7)) states the non-negotiable rules (never invent ids or
coordinates, parents are optional, networks change only through tools, typical utility practice, IEC CIM, units,
short answers, ask one clarifying question only when a required input is missing, and the `Screen:` line is what the
user sees now, so "this", "it", "here" and "the selected ..." refer to it).

| Agent | Prompt | Allow-list |
|---|---|---|
| supervisor | `SUPERVISOR` ([prompts.py:24](../../backend/src/gridwright/agents/prompts.py#L24)): `COMMON` + plan with `write_todos`, delegate each step, answer simple lookups, approvals for deletes, call `import_sld_sketch` itself for photos. When `genui/system_prompt.txt` exists, `GENUI` ([prompts.py:42](../../backend/src/gridwright/agents/prompts.py#L42)) and the OpenUI component reference are appended | `SUPERVISOR_TOOLS` ([prompts.py:120](../../backend/src/gridwright/agents/prompts.py#L120)): write_todos, import_sld_sketch, hierarchy_search, feeder_summary, search_knowledge, remember, recall, delete_feeder, set_feeder_status, undo_last_change, change_view, export_nahb, + `delegate` |
| hierarchy | find before create; parents optional; substations need locations for map feeders ([prompts.py:55](../../backend/src/gridwright/agents/prompts.py#L55)) | hierarchy_search, hierarchy_overview, create_hierarchy_element, update_hierarchy_element, load_skill |
| designer | geo: `plan_route` then `create_feeder(route_ref)`; schematic for connectivity-only; `start_query`/coordinates without a substation; `like_feeder`; report code, size, validation, warnings ([prompts.py:68](../../backend/src/gridwright/agents/prompts.py#L68)) | hierarchy_search, feeder_summary, plan_route, create_feeder, edit_feeder, set_switch, similar_feeders, search_equipment, recommend_equipment, search_knowledge, change_view, load_skill |
| validator | validate, explain errors with rule ids, auto_fix, re-validate, load flow when loading/voltage drop matters ([prompts.py:89](../../backend/src/gridwright/agents/prompts.py#L89)) | validate_feeder, auto_fix, run_load_flow, check_clearances, feeder_summary, edit_feeder, search_knowledge, load_skill |
| analyst | answer with tool facts, cite codes and numbers ([prompts.py:104](../../backend/src/gridwright/agents/prompts.py#L104)) | list_feeders, feeder_summary, run_load_flow, search_knowledge, similar_feeders, hierarchy_overview, hierarchy_search, export_nahb |

The supervisor system prompt also gets the turn context from `_prepare` (rolling summary, working entities, the
`Screen:` line, recalled memories); each specialist gets only `_entity_context` (working entities and the `Screen:`
line).

### 5.3 SSE events produced by tools

| Event | Emitted by | Payload |
|---|---|---|
| `tool` (running / done / error) | `run_step` | `agent, tool, name?, status, args, title, summary?, details?` |
| `progress` | `ToolContext.progress` | `tool, agent, key, text` |
| `action` | `ToolContext.act` | `action: {type: "open_sketch", sketch}` |
| `approval` | `execute` | `action: PendingAction` |
| `plan` | `write_todos` | `todos` |
| `status` | `AgentRunner.loop`, `import_sld_sketch` | `text` |

Example pending action (emitted, then stored in `thread.pending`):

```json
{"type": "approval", "action": {"id": "3f9c0a1b2d", "tool": "delete_feeder",
  "arguments": {"feeder": "RVSD-11KV-000001"}, "description": "Deleting RVSD-11KV-000001",
  "created_at": "2026-10-19T09:12:03Z"}}
```

### 5.4 UI action types

Defined by usage in tools and handled by `WorkspaceStore.applyActions`
([workspace.store.ts:207](../../frontend/src/app/core/workspace.store.ts#L207)); TS type `UiAction` in
[models.ts:65](../../frontend/src/app/core/models.ts#L65):
`focus_feeder {feeder, view?}`, `refresh_hierarchy`, `fly_to {lonlat, zoom}`, `show_route {coordinates}`,
`show_findings {feeder, findings}`, `download {url}`, `open_sketch {sketch}`, `show_clearances {feeder}`
([29](29-3d-view.md)).

Since 2026-12-20 the list is also kept in the backend as `gridwright.voice.actions.UI_ACTION_TYPES` (a test compares it
with `models.ts`). Voice control added six types, which tools may emit too and director mode (`?uiHook=1`) accepts:
`set_view {view}`, `zoom {zoom: "in" | "out" | "fit" | number}`, `open_panel {panel}`, `close_panel {panel | "all"}`,
`clear_selection`, `clear_route` ([28](28-voice-control.md)). No tool emits them yet; the voice router does.

## 6. State, persistence and side effects

- **Per turn (memory only):** `ctx.routes`, `ctx.todos`, `ctx.ui`, `ctx._steps`.
- **Thread (persisted by `_finalize` / `decide` via the `ThreadStore`):** `thread.entities`
  (`active_feeder`, `active_substation`, `last_route`), `thread.pending`, and the assistant `ChatMessage` with
  `steps`, `actions` and `ui`. Storage is `chat_thread`/`chat_message` with a database, `var/threads.json` without
  ([doc 13](13-approvals-threads-and-attachments.md)).
- **Network data:** mutating tools go through `NetworkService` (edit commands, undo history, audit, validation runs)
  or `HierarchyService`; see [network editing](06-network-editing-and-undo.md),
  [feeder design](08-feeder-design-and-builder.md), [validation](11-validation-and-rulebook.md),
  [hierarchy](04-hierarchy-management.md).
- **Knowledge:** a non-empty `ctx.changed_feeders` starts `knowledge.build()` as a background task after the turn.
  `remember` writes a memory immediately. `delete_feeder` and approved actions in `decide` do not trigger the rebuild.
- **MCP:** one `ToolContext` and one `Thread("MCP session")` live for the whole server process, so entities
  (`active_feeder`, `last_route`) carry over between MCP calls; actions and events are discarded.

## 7. Errors, edge cases and fallbacks

| Case | Behaviour |
|---|---|
| Unknown tool / bad arguments | Error dict returned to the model (with the available tools or the first 5 validation errors) |
| Tool not in the agent's allow-list | `{"error": "Tool 'x' is not available to the <agent> agent"}`; step status `error` |
| `GridPlanError` in a handler | Error dict; step summary "Failed: ..." |
| Other exception in a handler | Propagates; the turn ends with an SSE `error` event ("Something went wrong: ...") then `done` |
| Generative UI builder fails | Logged, swallowed |
| Result over 6,000 chars | Truncated in the LLM transcript only |
| Feeder not given | `active_feeder` from the UI context or previous focus; otherwise "Which feeder? Give its code or name." |
| Substation unknown in `create_feeder` | Feeder kept under the `UNASSIGNED` placeholder; the text is used as `start_query` |
| Geo feeder without any start | Error asking for a start or `mode=schematic` |
| Destination not found | Straight trunk of `trunk_length_m` (default 3 km) with a warning note |
| `create_hierarchy_element` on an existing code | Reuses it (`existed: true`), adds a missing location |
| Place > 150 km from the network | Dropped by `find_places` |
| Specialist tries to delegate | "Specialists cannot delegate further" |
| Max steps reached | Partial answer text |
| LLM unavailable mid-turn | `ChatService._llm_agent` catches `DependencyUnavailableError` and reruns the turn with the rule planner; tools already executed by the LLM stay executed (the rule planner may repeat a mutation) |

## 8. Configuration

| Setting | Default | Effect |
|---|---|---|
| `GRIDWRIGHT_LLM_MAX_AGENT_STEPS` | 12 | LLM calls per agent loop (supervisor and each specialist separately) |
| `GRIDWRIGHT_OPENROUTER_API_KEYS` / `GRIDWRIGHT_HUGGINGFACE_API_KEYS` (+ `_FILE`) | empty | No keys → no `AgentRunner`; every turn uses the rule planner with the same tools |
| Code constant `MAX_RESULT_CHARS` | 6000 | Tool digest cap in the LLM transcript |
| Code constant `MAX_PLACE_DISTANCE_M` | 150,000 | Geocoding plausibility radius |
| Code constant `SKILLS_DIR` | `agents/skills` | Where `load_skill` reads |

## 9. Tests

- [test_agents.py](../../backend/tests/unit/test_agents.py): `TestLLMChat.test_supervisor_delegates_to_designer`
  (write_todos → delegate → create_feeder with `ScriptedLLM`, designer prompt check),
  `test_specialist_cannot_use_foreign_tools`, `test_falls_back_to_rules_when_llm_unavailable`,
  `test_mcp_server` (delete_feeder hidden), `TestOptionalParents`, `test_creating_an_existing_substation_reuses_it`,
  `test_far_away_places_are_rejected`, the rule-planner conversations in `TestRuleChat`.
- [test_genui.py](../../backend/tests/unit/test_genui.py): cards from tool results.
- [test_live_progress.py](../../backend/tests/unit/test_live_progress.py): progress events.
- [tests/evals/test_agent_evals.py](../../backend/tests/evals/test_agent_evals.py): golden prompts (`CASES`) checked by
  outcome; rule planner by default, LLM agents with `GRIDWRIGHT_EVAL_LLM=1` and keys.

```bash
cd backend && uv run pytest tests/unit/test_agents.py tests/unit/test_genui.py
cd backend && uv run pytest tests/evals
```

### Engineering studies (2026-12-12)

A fifth specialist, `engineer`, runs OpenDSS studies in the Gridwright Study service with six tools: `run_study`
(`powerflow`, `load_growth`), `what_if` (scenario edits; place names geocoded by the tool), `study_status`,
`get_study`, `show_study_overlay` and `compare_studies`. `rerun_study` (2027-01-02) runs an earlier study on the
network as it is now, and `study_table` reads single elements of a study: rankings, counts, a named transformer or
node. They do not change the network and need no approval. The supervisor can also call `show_study_overlay`,
`study_table`, `study_status`, `rerun_study` and `compare_studies`. A result carries `network_state`; when the network
was changed since, the tool adds a note so that the answer does not present it as today's. Results reach the model as a
digest; the card and the map get the full result. Details: [27](27-gridwright-study-standalone.md).

## 10. How to extend or change this flow

**Add a new tool**

1. In [tools.py](../../backend/src/gridwright/agents/tools.py), add an `_Args` subclass with `Field(description=...)`
   on every argument the model must understand, and a handler decorated with
   `@tool("name", "one-line description", Args, mutating=..., needs_approval=...)`. Call services, never the store
   directly for mutations; pass `actor="agent", thread_id=ctx.thread.id` to network-service writes.
2. Return a compact digest (counts, ids, top N), not whole objects. Raise `GridPlanError` subclasses or return
   `{"error": ...}` for user-facing failures. Use `resolve_feeder`/`resolve_substation` for names.
3. Side effects: `ctx.focus(code)` for the feeder in question, `ctx.actions.append({...})` for client actions
   (`ctx.act` if the client must react before the turn ends), `ctx.changed_feeders.add(code)` when the network
   changes. A new action type also needs a case in `WorkspaceStore.applyActions` and in the `UiAction` type.
4. Add the name to the right allow-lists in [prompts.py](../../backend/src/gridwright/agents/prompts.py)
   (`SPECIALISTS[...]` and/or `SUPERVISOR_TOOLS`) and mention it in that agent's prompt if the model needs guidance.
   A tool in no allow-list is reachable only by the rule planner and MCP.
5. Narration: add a `describe` case (title) and, if useful, a `summarise` case in
   [narrate.py](../../backend/src/gridwright/agents/narrate.py).
6. Card (optional): add `_<tool_name>(self, r)` to `UiBuilder` in
   [genui/\_\_init\_\_.py](../../backend/src/gridwright/agents/genui/__init__.py); see
   [doc 16](16-generative-ui-openui.md). Update the `GENUI` text in prompts.py if the model should stop repeating
   those numbers.
7. Rule planner (optional): add a regex branch in `RulePlanner.reply`
   ([rules_planner.py](../../backend/src/gridwright/agents/rules_planner.py)) that calls `await call("name", ...)`.
8. MCP: exposed automatically; add the name to the skip condition in
   [mcp_server.py:63](../../backend/src/gridwright/mcp_server.py#L63) if it only makes sense in chat.
9. Skill (optional): add `agents/skills/<name>/SKILL.md` and list it in `load_skill`'s description.
10. Tests: a `ScriptedLLM` test with `tool_call("name", ...)` in test_agents.py, and an eval `Case` in
    tests/evals/test_agent_evals.py if a golden prompt covers it.

**Add a specialist:** add an entry to `SPECIALISTS`, list it in the supervisor prompt and in
`DelegateArgs.agent`'s description, add a label in the frontend `agentLabel`.

Afterwards update this doc's catalogue and diagrams, its change history, the README change log,
[docs/agents.md](../agents.md).

## 11. Change history

| Date | Change | Files |
|---|---|---|
| 2026-12-20 | Screen context in every turn: `ToolContext.screen` holds the `Screen: {...}` line, `_entity_context` gives it to specialists, `COMMON` explains it; `UI_ACTION_TYPES` in the backend with six new UI actions for voice control (`set_view`, `zoom`, `open_panel`, `close_panel`, `clear_selection`, `clear_route`) | backend/src/gridwright/agents/tools.py, agents/runtime.py, agents/prompts.py, voice/actions.py |
| 2026-12-17 | The stored delegation step carries the specialist's full steps (`steps`), so the chat shows them nested under it after the turn too; the model still sees only the short step list (`_steps` is popped before `compact`) | backend/src/gridwright/agents/runtime.py, tests/unit/test_agents.py |
| 2026-10-11 | Agents act only through typed tools; the LLM plans, code builds (ADR 0003) | agents/tools.py, agents/runtime.py |
| 2026-10-12 | Generative UI cards built from tool results in `execute` (ADR 0006) | agents/tools.py, agents/genui |
| 2026-10-14 | Photos in chat, sent to the planner model (ADR 0008) | agents/service.py |
| 2026-10-15 | `import_sld_sketch` tool reads a hand-drawn SLD photo (ADR 0010) | agents/tools.py, agents/prompts.py |
| 2026-10-19 | Flow documented | — |
| 2026-12-13 | `what_if.studies` accepts every study type; the planner adds the study a DER / load question names (`_EXTRA_STUDIES`); place names stop before "- are", "what", "check" ... | agents/tools.py, agents/rules_planner.py, agents/prompts.py |
| 2026-12-13 | `run_study` covers harmonics and reliability; `add_protection` recommendations can be applied; planner intents (reliability before N-1) | agents/tools.py, agents/prompts.py, agents/rules_planner.py, agents/genui/__init__.py, services/study_apply.py, services/gridwright_study_client.py |
| 2026-12-12 | `apply_study_recommendation` (needs approval) and phase-4 study types; `compare_studies` and the apply tool also available to the supervisor | agents/tools.py, agents/prompts.py, agents/narrate.py, services/study_apply.py |
| 2026-12-12 | `run_study` covers BESS siting, daily energy losses and N-1; planner intents for them | agents/tools.py, agents/prompts.py, agents/rules_planner.py, agents/genui/__init__.py |
| 2026-12-12 | `run_study` covers protection adequacy, capacitor placement and hosting capacity; `_feeder_ref` ignores "this/that/the feeder <word>" | agents/tools.py, agents/prompts.py, agents/rules_planner.py, agents/genui/__init__.py |
| 2026-12-12 | `engineer` specialist and six study tools (Gridwright Study service) | agents/tools.py, agents/prompts.py, agents/rules_planner.py, agents/genui/__init__.py |
| 2026-12-13 | `run_study` covers protection_coordination, arc_flash, motor_starting (options kw + node/place, place geocoded), yearly_energy, microgrid_island; `run_study`/`what_if` take `substation` (all feeders together); planner intents for EV chargers, MAIFI / fuse-saving, coordination, arc flash, motor starting, yearly energy, microgrids, substations; answers carry payback; `apply_study_recommendation` applies `add_der` and refuses several-feeder results | agents/tools.py, agents/prompts.py, agents/rules_planner.py, services/gridwright_study_client.py |
| 2026-12-13 | Slash-command registry (`agents/commands.py`) mapping /commands to tools or planner sentences; the supervisor prompt lists them; `_after_study` stores a study brief in the thread for follow-ups | agents/commands.py, agents/prompts.py, agents/tools.py |
| 2026-12-27 | `check_clearances` (supervisor and validator), `change_view` and `show_study_overlay` with `3d`, `/clearances`, `/overlay … 3d` | agents/tools.py, agents/commands.py, agents/prompts.py, agents/rules_planner.py |
| 2026-12-26 | Hierarchy tools use region and sub-region; new elements take the utility's own voltage | agents/tools.py, agents/prompts.py |
| 2027-01-02 | `study_table` (rows of a study's results table); `what_if` takes `compare_with`, `scenario.sweep` and equipment the feeder does not use yet; planner routing of questions about single elements | agents/study_table.py, agents/tools.py, agents/rules_planner.py, agents/prompts.py, agents/genui/__init__.py |
