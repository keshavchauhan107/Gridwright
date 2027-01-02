# Generative UI (OpenUI)

> Part of the [flow docs](README.md). Last verified against the code: 2026-10-19.

## 1. What it does

Assistant answers can carry rich UI under the text: cards with key figures, tables, validation findings, bar charts,
callouts, follow-up buttons, map buttons and a feeder planning form. The UI is written in **OpenUI Lang**, a compact
line-based language from [OpenUI](https://github.com/thesysdev/openui), stored as strings in `ChatMessage.ui` and
rendered in Angular by `@openuidev/angular-lang` with the Gridwright component library. There are two
sources: **cards built by code from tool results** (so numbers are exactly the tool output, and the rule planner gets
rich answers without an LLM), and **optional blocks the LLM writes** in a fenced `openui-lang` block. Buttons send a
follow-up chat message; map buttons and feeder links move the map without a turn. Decisions:
[ADR 0006](../adr/0006-openui-generative-ui.md) (generative UI) and
[ADR 0008](../adr/0008-openui-chat-interface-and-photos.md) (the surrounding chat layout).

## 2. Entry points

| Trigger | Where | Calls |
|---|---|---|
| Any successful tool call | [tools.py:165](../../backend/src/gridwright/agents/tools.py#L165) (`execute`) | `ctx.ui.from_tool(name, result)` |
| Rule planner greets or needs a feeder location | [rules_planner.py:216](../../backend/src/gridwright/agents/rules_planner.py#L216), [:282](../../backend/src/gridwright/agents/rules_planner.py#L296) | `ctx.ui.feeder_form()` |
| `/examples [topic]` | [command_info.py](../../backend/src/gridwright/agents/command_info.py) (`render`, topic `examples`) | `ctx.ui.examples(groups)`: one `Card` per topic, each question a `Button` that sends it; the text is one line (since 2026-12-17) |
| `/usage [period]` | [command_info.py](../../backend/src/gridwright/agents/command_info.py) (`render`, topic `usage`) | `ctx.ui.usage(period)`: `UsagePanel(period)`, a component of `CHAT_SCHEMAS` (not offered to the LLM) that reads its figures from `GET /chat/usage` while it is on screen |
| LLM answer with a fenced block | [service.py:150](../../backend/src/gridwright/agents/service.py#L150) (`_llm_agent`) | `split_fenced(result.content)` |
| End of turn | [service.py:177](../../backend/src/gridwright/agents/service.py#L177) (`_finalize`) | `ctx.ui.program()` → `ChatMessage.ui` |
| Approved pending action | [service.py:328](../../backend/src/gridwright/agents/service.py#L328) (`decide`) | `ctx.ui.program()` |
| Supervisor prompt built at import | [prompts.py:51](../../backend/src/gridwright/agents/prompts.py#L51) | `genui.system_prompt()` appended to `SUPERVISOR` |
| Assistant message rendered | [assistant-message.component.ts:22](../../frontend/src/app/features/chat/thread/assistant-message.component.ts#L22) | `@defer` → `<app-genui-message>` → `<openui-renderer>` |
| Click on a button / map button / table link | [chat.service.ts:137](../../frontend/src/app/core/chat.service.ts#L137) (`handleUiAction`) | `store.focusFeeder` or `send(message)` |
| Developer changes component schemas | `npm run genui:prompt` ([genui-prompt.mts](../../frontend/scripts/genui-prompt.mts)) | writes `system_prompt.txt` and `spec.json` |

## 3. Flow at a glance

```mermaid
sequenceDiagram
    participant EX as tools.execute
    participant UB as UiBuilder (ctx.ui)
    participant LLM as Supervisor LLM
    participant CS as ChatService
    participant SSE as SSE "message" event
    participant AM as AssistantMessageComponent
    participant GM as GenUiMessageComponent
    participant R as openui-renderer + gridLibrary
    participant FCS as ChatService (frontend)
    participant WS as WorkspaceStore

    EX->>UB: from_tool("validate_feeder", result)
    UB->>UB: _validate_feeder → node()... block("feeder:CODE")
    LLM-->>CS: final text with ```openui-lang ...```
    CS->>CS: split_fenced(text) → (text, [program])
    CS->>UB: program() → "root = Stack([gp7])\ngp1 = Metrics(...)..."
    CS->>CS: ChatMessage(ui=[tool program, *llm programs])
    CS->>SSE: {"type":"message","message":{...,"ui":[...]}}
    SSE->>AM: message appended to messages signal
    AM->>GM: @defer (on immediate) programs = message.ui
    GM->>R: one renderer per program (isStreaming=false)
    R-->>GM: (action) ActionEvent on click
    GM->>AM: action.emit → uiAction
    AM->>FCS: chat.handleUiAction(event)
    alt type focus_feeder
        FCS->>WS: focusFeeder(feeder, view)
    else Button / FeederForm
        FCS->>FCS: send(humanFriendlyMessage) → new chat turn
    end
```

## 4. Step-by-step walkthrough

### 4.1 Component schemas: the single source

[schema.ts](../../frontend/src/app/features/genui/schema.ts) defines, framework-free with Zod, the props of 11
components in `SCHEMAS` ([schema.ts:66](../../frontend/src/app/features/genui/schema.ts#L66)): Stack, Card, Metrics,
Table, Findings, BarChart, Callout, Actions, Button, MapButton, FeederForm, each with a description. **The Zod key
order is the positional argument order in OpenUI Lang** (`Table(columns, rows, feederColumn?)`), so the Python
builder must pass arguments in the same order. Nesting is constrained by the schemas: `Stack` children may be any
of Card, Metrics, Table, Findings, BarChart, Callout, Actions, FeederForm; `Card` children are the leaf set (no
nested Card or FeederForm); `Actions` holds Button or MapButton.

`PROMPT_OPTIONS` ([schema.ts:82](../../frontend/src/app/features/genui/schema.ts#L82)) sets the preamble, four extra
rules (each fenced block is a complete program starting with `root = Stack(...)`; only tool facts; one Card per
feeder; buttons carry messages the user could have typed), `inlineMode: true`, `toolCalls: false`, `bindings: false`.

### 4.2 Generating the backend prompt and spec

`npm run genui:prompt` (package.json: `node --no-warnings scripts/genui-prompt.mts`) runs
[genui-prompt.mts](../../frontend/scripts/genui-prompt.mts):

1. Builds a library from `SCHEMAS` with `@openuidev/lang-core`'s `createLibrary`/`defineComponent`
   (`component: null`, no Angular needed).
2. `library.toSpec()` and `generateSystemPrompt({library: spec, promptOptions: PROMPT_OPTIONS})`.
3. Writes `backend/src/gridwright/agents/genui/system_prompt.txt` (syntax rules, component signatures, hoisting and
   streaming advice, inline mode, the extra rules) and `spec.json` (`{root, components: {Name: {signature,
   description}}}`).

Both files are generated: never edit them by hand. The backend reads only `system_prompt.txt`; `spec.json` is a
reference copy that no Python code loads.

### 4.3 The LLM learns the language

`genui.system_prompt()` ([genui/\_\_init\_\_.py:37](../../backend/src/gridwright/agents/genui/__init__.py#L37), cached)
returns the file text or `""` when missing. At import of [prompts.py](../../backend/src/gridwright/agents/prompts.py#L51),
if it is non-empty, `SUPERVISOR += GENUI + system_prompt()`. `GENUI`
([prompts.py:42](../../backend/src/gridwright/agents/prompts.py#L42)) tells the supervisor that results of
`create_feeder`, `validate_feeder`, `run_load_flow`, `list_feeders` and `feeder_summary` already appear as cards
(so it should not repeat their numbers as lists) and to add an `openui-lang` block only for comparisons or charts
across feeders, follow-up buttons, or a `FeederForm` when key feeder inputs are missing. Specialists do not get the
OpenUI prompt; only the supervisor's final text reaches the user.

### 4.4 Cards from tool results (`UiBuilder`)

`ToolContext.ui` is a fresh `UiBuilder` ([genui/\_\_init\_\_.py:81](../../backend/src/gridwright/agents/genui/__init__.py#L81))
per turn. After each successful handler, `execute` calls `from_tool(name, result)`
([:133](../../backend/src/gridwright/agents/genui/__init__.py#L133)):

1. Results with `error` or `status == "awaiting_approval"` are ignored.
2. The builder method `_<tool name>` is looked up with `getattr`; tools without one add nothing.
3. After the builder, `_pending` is cleared, so statements of a builder that returned early (e.g. an empty list)
   are dropped.

Low-level API:

- `node(component, *args)` ([:89](../../backend/src/gridwright/agents/genui/__init__.py#L89)) drops trailing `None`
  arguments (optional props), allocates a ref `gpN` (counter shared by the whole message), appends the statement
  `gpN = Component(lit(arg), ...)` to `_pending`, and returns `Ref("gpN")`.
- `lit(value)` ([:54](../../backend/src/gridwright/agents/genui/__init__.py#L54)) serialises Python values: `Ref` →
  bare name, `None` → `null`, bools → `true/false`, floats rounded to 3 decimals, strings JSON-quoted (non-ASCII
  kept), dicts as `{key: value}` with `None` values omitted, lists as `[...]`.
- `block(key, root)` ([:99](../../backend/src/gridwright/agents/genui/__init__.py#L99)) closes the pending statements
  as one top-level block. A block with the same key replaces the earlier one (and moves to the end), and only the
  last `MAX_BLOCKS = 4` blocks are kept.
- `program()` ([:107](../../backend/src/gridwright/agents/genui/__init__.py#L107)) returns `None` without blocks, else
  `root = Stack([<block roots>])` followed by every block's statements (root first, for OpenUI's streaming order).
- Helpers `card`, `actions` (dropped when no buttons), `button(label, message, primary)`,
  `map_button(label, feeder, view)`, `feeder_form(substation, destination)`.

Builders and block keys:

| Tool | Builder | Block key | Card content |
|---|---|---|---|
| `create_feeder` | [`_create_feeder`](../../backend/src/gridwright/agents/genui/__init__.py#L185) | `feeder:<code>` | Metrics (DTs, connected kVA, conductor km, route km if routed, validation tone), bill-of-quantities Table, up to 3 warning Callouts, Actions: Show on map or Show schematic, Validate (primary when failing), Load flow |
| `validate_feeder` | [`_validate_feeder`](../../backend/src/gridwright/agents/genui/__init__.py#L266) | `feeder:<code>` | Metrics (errors, warnings, notes), Findings (top 12, `more`), Actions: Apply automatic fixes (only if fixable) → "Fix CODE", Show on map or Show schematic, Load flow |
| `feeder_summary` | [`_feeder_summary`](../../backend/src/gridwright/agents/genui/__init__.py#L1053) | `feeder:<code>` | Metrics (DTs, kVA, km, open points), device count Table, Actions: Map and Single-line when available, Validate, Load flow |
| `run_load_flow` | [`_run_load_flow`](../../backend/src/gridwright/agents/genui/__init__.py#L301) | `loadflow:<code>` | Metrics (lowest pu, max drop % red above 5, max A, losses in W or kW, load kW), BarChart vs 5 % limit, "did not converge" Callout, Actions |
| `check_clearances` | [`_check_clearances`](../../backend/src/gridwright/agents/genui/__init__.py) | `clearances:<code>` | Metrics (spans checked, too close, doubtful), Table of rules with the number of places and the worst, Callout when streets and buildings are not known, Actions: Show in 3D |
| `list_feeders` | [`_list_feeders`](../../backend/src/gridwright/agents/genui/__init__.py#L1030) | `list_feeders` | Table of up to 15 feeders with `feederColumn = 0` (codes are map links), BarChart of connected load for the top 8 when more than one |
| `hierarchy_overview` | [`_hierarchy_overview`](../../backend/src/gridwright/agents/genui/__init__.py#L1081) | `hierarchy_overview` | Metrics (sub-regions, substations, feeders), top 10 substations by feeders |
| `similar_feeders` | [`_similar_feeders`](../../backend/src/gridwright/agents/genui/__init__.py#L1102) | `similar` | Feeder/design Table with map links |
| `search_equipment` | [`_search_equipment`](../../backend/src/gridwright/agents/genui/__init__.py#L1109) | `equipment` | Equipment Table (kV, phases, A, kVA) |
| `recommend_equipment` | [`_recommend_equipment`](../../backend/src/gridwright/agents/genui/__init__.py#L1119) | `recommend` | Equipment / Why Table |
| `import_sld_sketch` | [`_import_sld_sketch`](../../backend/src/gridwright/agents/genui/__init__.py#L227) | `sketch:<id>` | Metrics (symbols, connections, to resolve, to check), non-info Findings, Callout pointing to the review panel |
| rule planner | `feeder_form()` | `feeder_form` | `FeederForm()` |

Because `create_feeder`, `validate_feeder` and `feeder_summary` share the key `feeder:<code>`, "create then
validate" in one turn shows only the validation card for that feeder.

### 4.5 LLM-written blocks (`split_fenced`)

`split_fenced(text)` ([:43](../../backend/src/gridwright/agents/genui/__init__.py#L43)) uses
`_FENCE = r"```openui-lang[ \t]*\n(.*?)(?:```|\Z)"` (DOTALL): every fenced block, including an unterminated one at
the very end, becomes a program (stripped, empty ones skipped) and is removed from the text. `_llm_agent` stores the
remaining text as the reply (`"Done."` if nothing is left) and the programs as `reply["ui"]`. LLM programs are not
parsed or validated on the server; invalid statements are handled by the OpenUI parser in the browser.

### 4.6 Assembling `ChatMessage.ui`

`_finalize` ([service.py:175](../../backend/src/gridwright/agents/service.py#L175)) sets
`ui = ([ctx.ui.program()] if any) + reply.get("ui", [])`: the code-built program first, then the LLM's blocks in
order. The rule planner path has no LLM blocks. `decide` builds the same way for an approved action (no LLM). The
message is saved with the thread and sent as the SSE `message` event; `ChatMessage.ui` defaults to `[]`, so old
threads load unchanged. In Postgres it is a column of `chat_message` (see [doc 13](13-approvals-threads-and-attachments.md)).

### 4.7 Rendering in Angular

1. `AssistantMessageComponent` ([assistant-message.component.ts:22](../../frontend/src/app/features/chat/thread/assistant-message.component.ts#L22))
   renders markdown text, then, if `message().ui?.length`, a `@defer (on immediate)` block with a grey placeholder.
   The defer keeps OpenUI and Zod in a lazy chunk loaded the first time an answer carries UI.
2. `GenUiMessageComponent` ([genui-message.component.ts](../../frontend/src/app/features/genui/genui-message.component.ts))
   loops over `programs()` and renders one `<openui-renderer class="gp-genui" [response]="program"
   [library]="gridLibrary" [isStreaming]="false" (action)="action.emit($event)">` per program. Programs arrive
   complete, never streamed.
3. `gridLibrary` ([library.ts:281](../../frontend/src/app/features/genui/library.ts#L281)) is
   `createLibrary({root: "Stack", components})`, one `defineComponent` per `SCHEMAS` entry, mapped to the Angular
   component in `COMPONENTS` ([library.ts:267](../../frontend/src/app/features/genui/library.ts#L267)).
4. Each component extends `GenUiBase` ([library.ts:25](../../frontend/src/app/features/genui/library.ts#L25)) with
   the three inputs the renderer sets: `props` (parsed arguments), `renderNode`, `statementId`. Containers (Stack,
   Card, Actions) render children with `<openui-render-node [value]=... [library]="ctx.library" [context]="ctx">`
   using `injectOpenUiContext()`.
5. Styles are global in [genui.css](../../frontend/src/app/features/genui/genui.css) (listed in angular.json `styles`)
   because the renderer creates components dynamically: `.gp-card`, `.gp-metrics` (`dd.ok/warn/bad`), `.gp-table`
   (`td.num`, `.gp-link`), `.gp-findings` (`li.error/warning/ok`), `.gp-bars` (`.fill.over` red above the limit,
   `.limit` line), `.gp-callout` tones, `.gp-btn` (`.primary`, `.map` with a ◎ prefix), `.gp-form`.

Component behaviour worth knowing: `Metrics` formats numbers with `en-IN` locale (max 3 decimals); `BarChart` scales
bars to `max(values, limit)`; `Findings` shows "No findings." when empty and "and N more" from `more`; `FeederForm`
prefills substation/destination from props with `linkedSignal`, defaults to 20 single-phase DTs and 2 RMUs, and
disables submit until a substation (and, unless "connectivity only", a destination) is entered.

### 4.8 Clicks: follow-up messages and map moves

All interactive components call OpenUI's `injectTriggerAction()`:

| Component | Call | Resulting `ActionEvent` |
|---|---|---|
| `Button` ([library.ts:198](../../frontend/src/app/features/genui/library.ts#L198)) | `trigger(message)` | `humanFriendlyMessage = message` |
| `FeederForm` ([library.ts:258](../../frontend/src/app/features/genui/library.ts#L258)) | `trigger("Create a feeder from X to Y with 20 single-phase DTs and 2 RMUs")` (or "Create a connectivity-only feeder ...") | `humanFriendlyMessage` |
| `MapButton` ([library.ts:211](../../frontend/src/app/features/genui/library.ts#L211)) | `trigger(label, undefined, {type: "focus_feeder", params: {feeder, view}})` | `type = "focus_feeder"` |
| `Table` cell in `feederColumn` ([library.ts:111](../../frontend/src/app/features/genui/library.ts#L111)) | `trigger("Show feeder X", undefined, {type: "focus_feeder", params: {feeder}})` | `type = "focus_feeder"` |

The event bubbles `openui-renderer (action)` → `GenUiMessageComponent.action` → `AssistantMessageComponent.uiAction`
→ `chat-panel.component.html` `(uiAction)="chat.handleUiAction($event)"`.
`ChatService.handleUiAction` ([chat.service.ts:137](../../frontend/src/app/core/chat.service.ts#L137)):

- `type === "focus_feeder"` with a string `feeder` → `WorkspaceStore.focusFeeder(feeder, view)`: loads the feeder
  and moves the map or switches to the single-line view; **no chat turn**.
- `type === "open_url"` with `url` → `window.open(url, "_blank", "noopener")` (no component emits this today).
- otherwise, if `humanFriendlyMessage` → `send(message)`: a normal chat turn, exactly as if the user typed it
  (`POST /api/v1/chat/threads/{id}/messages` with the active feeder in `context`). Button messages are phrased so
  the rule planner understands them too ("Validate feeder X", "Fix X", "Run load flow on X").

## 5. Data contracts

Validation card program produced by `UiBuilder` for one failing feeder (one long line shortened):

```text
root = Stack([gp7])
gp1 = Metrics([{label: "Errors", value: 1, tone: "bad"}, {label: "Warnings", value: 2, tone: "warn"}, {label: "Notes", value: 0}])
gp2 = Findings([{rule: "PROT-003", severity: "error", message: "Fuse FU-12 is too small for DT-12", fixable: true}], "RVSD-11KV-000001")
gp3 = Button("Apply automatic fixes", "Fix RVSD-11KV-000001", "primary")
gp4 = MapButton("Show on map", "RVSD-11KV-000001", "geo")
gp5 = Button("Load flow", "Run load flow on RVSD-11KV-000001")
gp6 = Actions([gp3, gp4, gp5])
gp7 = Card("Validation · RVSD-11KV-000001", [gp1, gp2, gp6], "fails")
```

Assistant message as sent in the SSE `message` event and stored in the thread:

```json
{"id": "a1b2c3d4e5f6", "role": "assistant", "content": "Summary below.", "agent": "supervisor",
 "steps": [{"tool": "feeder_summary", "status": "done", "title": "Summarising RVSD-11KV-000001", "summary": "..."}],
 "actions": [{"type": "focus_feeder", "feeder": "RVSD-11KV-000001"}], "suggestions": [],
 "ui": ["root = Stack([gp6])\ngp1 = Metrics(...)\n...", "root = Stack([c])\nc = Callout(\"Looks fine\", \"ok\")"]}
```

Types: `ChatMessage.ui: list[str]` ([threads.py:36](../../backend/src/gridwright/agents/threads.py#L36)); TS
`ChatMessage.ui?: string[]` ([models.ts:88](../../frontend/src/app/core/models.ts#L88)); `ActionEvent` from
`@openuidev/angular-lang`; component props in [schema.ts](../../frontend/src/app/features/genui/schema.ts) and the
signatures in [system_prompt.txt](../../backend/src/gridwright/agents/genui/system_prompt.txt).

## 6. State, persistence and side effects

- Per turn: `ctx.ui` (blocks, counter) in memory.
- Persistent: `ChatMessage.ui` in the thread store (`chat_message` row or `var/threads.json`).
- Frontend: messages live in `ChatService.messages`; components hold only local form state (`FeederForm` signals).
- Generated files in the repo: `backend/src/gridwright/agents/genui/system_prompt.txt`, `spec.json`.
- Install: `@openuidev/angular-lang` 0.4 declares Angular ^22.1 as a peer; the app is on Angular 21, so
  `frontend/.npmrc` sets `legacy-peer-deps=true`. CI sets `OPENUI_TELEMETRY_DISABLED=1` for the install script.

## 7. Errors, edge cases and fallbacks

| Case | Behaviour |
|---|---|
| Builder raises | Logged in `execute`; the tool result is unaffected and no card is added |
| Builder returns early | Its pending statements are discarded |
| More than 4 blocks in one turn | Oldest dropped |
| Same feeder card twice | Latest wins, moved to the end |
| `system_prompt.txt` missing | Supervisor runs without the OpenUI section; code-built cards still work |
| LLM writes invalid OpenUI Lang | Not checked on the server; the browser parser drops unresolved or orphaned statements |
| LLM writes a partial-update block | Rendered on its own (the extra rule asks for complete programs; the generated "inline mode" text mentions changed statements only) |
| Tool failed or awaiting approval | No card |
| OpenUI chunk not loaded yet | `@placeholder` grey box |

## 8. Configuration

No `GRIDWRIGHT_*` setting controls generative UI. Constants: `MAX_BLOCKS = 4` (genui/\_\_init\_\_.py), the components
and prompt rules in schema.ts, `FOCUS_FEEDER = "focus_feeder"` (library.ts). Without LLM keys only code-built
cards appear.

## 9. Tests

- [test_genui.py](../../backend/tests/unit/test_genui.py): `test_literals`,
  `test_program_drops_trailing_none_and_keeps_latest_block_per_key`, `test_empty_and_failed_tools_give_no_ui`,
  `test_split_fenced`, `test_supervisor_prompt_includes_component_library`,
  `TestChatUi.test_rule_planner_answers_carry_cards` (validate, list and hello → FeederForm),
  `test_llm_block_is_moved_out_of_the_text` (tool card first, LLM block second).
- Parsing backend output with OpenUI's real parser: write programs to a JSON object or array and run
  `node --no-warnings scripts/genui-check.mts programs.json` in `frontend/`
  ([genui-check.mts](../../frontend/scripts/genui-check.mts)); it prints `ok`/`FAIL` per program (errors,
  unresolved refs, orphaned statements, missing root) and exits 1 on any failure. It is not wired into npm scripts
  or CI.

```bash
cd backend && uv run pytest tests/unit/test_genui.py
cd frontend && npm run genui:prompt
```

## 10. How to extend or change this flow

**Add a card for a tool:** add `_<tool_name>(self, r)` to `UiBuilder`, build children with `self.node(...)` in the
schema's argument order, finish with `self.block(key, self.card(title, children, subtitle))`, choose a key that
replaces what it should (e.g. `feeder:<code>`), add a test in test_genui.py, and update the `GENUI` text in
prompts.py so the model does not repeat the card's numbers.

**Add or change a component:**

1. Add the Zod props and description to `SCHEMAS` in schema.ts (key order = positional order).
2. Implement the Angular component in library.ts (extend `GenUiBase<'Name'>`, use `injectTriggerAction` for
   clicks), register it in `COMPONENTS`, add styles to genui.css.
3. If it is allowed inside Stack or Card, add it to the `Stack`/`leaf` unions.
4. Run `npm run genui:prompt` and commit the regenerated `system_prompt.txt` and `spec.json`.
5. Use it from Python only through `node("Name", ...)` with matching argument order.
6. A new action type needs a branch in `ChatService.handleUiAction`.

Update this doc, its change history, the README change log, [docs/agents.md](../agents.md).

## 11. Change history

| Date | Change | Files |
|---|---|---|
| 2026-12-17 | `Findings` with a `feeder`: "and N more" is now a "Show N more" link that re-validates the feeder (`POST /feeders/{code}/validate`, records a manual run) and lists all current findings in the card (errors first, scrolls past 360 px, "Show fewer"); without a feeder (sketch review) it says "and N more in the review panel" | frontend/src/app/features/genui/library.ts, genui.css, core/models.ts (`Finding.fix`) |
| 2026-12-17 | Everything in the chat renders through OpenUI: new browser-built components `Message`, `Text`, `Steps`, `FollowUps`, `Meta`, `Todos`, `Activity` (`genui/chat-library.ts`, `CHAT_SCHEMAS` in `schema.ts`, kept out of the LLM prompt); `genui/chat-program.ts` writes each message's programs (steps + text, the server's cards, planner note + footer + follow-ups) and the running turn's (activity, plan, live steps). Steps look like Claude Code: status mark, type tag (Lookup, Study, Rules, Edit, Specialist...), one-line title, summary; a click opens IN (arguments) / OUT (result, "N more lines" past 6); errors start open; more than 6 steps start collapsed. A specialist's steps sit under its delegation step (live: by order; stored: `steps` on the delegation step, backend `runtime.py`) | frontend/src/app/features/genui/{chat-library,chat-program,schema,library}.ts, genui.css, features/chat/thread/{assistant-message,message-loading}.component.ts, core/models.ts, core/chat.service.ts, backend/src/gridwright/agents/runtime.py |
| 2026-12-17 | `/examples` answers with OpenUI: one card per topic whose buttons send the example question (`UiBuilder.examples`; `block(..., limit=)` lets this static reply keep all 7 topic cards past `MAX_BLOCKS`). The text shrank to one line, so the list is no longer shown twice, and the broken markdown (topic headings folded into the previous list) is gone | backend/src/gridwright/agents/genui/__init__.py, command_info.py, tests/unit/test_commands.py |
| 2026-12-13 | A what-if result that ran engineering studies shows the what-if card and then one study card per study (keys `study:<id>:<kind>`, subtitle "with <scenario>"); the study table and recommendations sit on the last card | backend/src/gridwright/agents/genui/__init__.py |
| 2026-12-12 | New component `LineChart(title, labels, series[{name, values, axis?}], unit?, unit2?)` (SVG, second axis optional) for 24-hour study curves; `npm run genui:prompt` regenerated `spec.json` and `system_prompt.txt` | frontend/src/app/features/genui/schema.ts, library.ts, genui.css |
| 2026-10-12 | Generative UI with OpenUI: `ChatMessage.ui`, code-built cards, LLM blocks, schema-generated prompt (ADR 0006) | agents/genui, frontend/src/app/features/genui, frontend/scripts |
| 2026-10-14 | Chat rebuilt on OpenUI's AgentInterface structure; `AssistantMessageComponent` hosts the renderer (ADR 0008) | frontend/src/app/features/chat |
| 2026-10-15 | Hand-drawn SLD card (`_import_sld_sketch`) (ADR 0010) | agents/genui/\_\_init\_\_.py |
| 2026-10-19 | Flow documented | — |
| 2026-12-27 | Clearances card; study cards offer "See in 3D" when there is a 3D view (`UiBuilder.in_3d`) | agents/genui/\_\_init\_\_.py |
| 2026-12-26 | Hierarchy card counts sub-regions; the study card shows the loading of the substation transformer | agents/genui/\_\_init\_\_.py |
| 2026-12-28 | Live `UsagePanel` for `/usage` | agents/genui/\_\_init\_\_.py, frontend/src/app/features/genui/{usage-panel.component,schema,chat-library}.ts, genui.css |
