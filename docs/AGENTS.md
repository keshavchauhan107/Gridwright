# Agents

## Family

| Agent | Role | Tools |
|---|---|---|
| Supervisor | Plans multi-step requests (todo list), delegates, answers simple lookups, asks for approval, reads hand-drawn SLDs from photos | `write_todos`, `delegate`, `import_sld_sketch`, `hierarchy_search`, `feeder_summary`, `check_clearances`, `search_knowledge`, `remember`, `recall`, `delete_feeder`, `set_feeder_status`, `undo_last_change`, `change_view`, `export_nahb` |
| Hierarchy | Regions, sub-regions, substations with locations | `hierarchy_search`, `hierarchy_overview`, `create_hierarchy_element`, `update_hierarchy_element`, `load_skill` |
| Designer | New feeders (geo or schematic), edits, equipment, reuse of existing designs | `hierarchy_search`, `feeder_summary`, `plan_route`, `create_feeder`, `edit_feeder`, `set_switch`, `similar_feeders`, `search_equipment`, `recommend_equipment`, `search_knowledge`, `change_view`, `load_skill` |
| Validator | Findings in plain words, automatic fixes, load flow, clearances of the conductors | `validate_feeder`, `auto_fix`, `run_load_flow`, `check_clearances`, `feeder_summary`, `edit_feeder`, `search_knowledge`, `load_skill` |
| Analyst | Questions about existing networks, exports | `list_feeders`, `feeder_summary`, `run_load_flow`, `search_knowledge`, `similar_feeders`, `hierarchy_overview`, `hierarchy_search`, `export_nahb` |
| Rule planner | No-LLM fallback and evaluation baseline | same tools, called from parsed commands |

Specialists cannot delegate and cannot call tools outside their allow-list.

## Context engineering

- Tool results are compact digests, capped at 6,000 characters.
- Road routes stay in the turn context and are referenced by `route_ref`; coordinates never pass through the model.
- The browser sends a structured **screen context** with every message, typed or spoken (view, active feeder,
  selection, open panels, map camera, SLD state, study overlay; [voice-control.md §4](voice-control.md)). The
  agents see it as one `Screen: {...}` line of at most 600 characters after the working context (specialists too),
  so "this feeder", "it" and "the selected breaker" resolve. Only the active feeder is stored in the thread and
  becomes the active entity ("validate it"); the rest is per turn. The voice router uses the same context to fill
  command slots before anything reaches an agent ([flow 28](flows/28-voice-control.md)).
- Threads keep a rolling summary; only the last 12 messages are sent with it.
- Skills (`agents/skills/*/SKILL.md`) are loaded on demand with `load_skill`.

## Generative UI

Answers carry OpenUI Lang programs (`ChatMessage.ui`) that the chat panel renders as cards: metrics,
tables, findings, bar charts, buttons, map buttons and a feeder planning form. Cards for `create_feeder`,
`validate_feeder`, `run_load_flow`, `check_clearances`, `list_feeders`, `feeder_summary`, `hierarchy_overview`,
`similar_feeders`, `import_sld_sketch` and the equipment tools are built from tool results by code, so they work without an
LLM. The supervisor's prompt includes the generated OpenUI component reference; it adds its own block only
for other views (comparisons, follow-up buttons, a form when inputs are missing). See ADR 0006.

## Memory

| Scope | Where |
|---|---|
| Turn | `ToolContext` (routes, actions, todos) |
| Thread | `chat_thread` / `chat_message` tables with a database, else `var/threads.json`: messages, summary, entities, pending approvals |
| Long-term | `memory_item` table with a database, else `var/memories.json`; indexed with the knowledge corpus (`remember`, `recall`) |

## Retrieval (Graph RAG)

The corpus holds rules, utility practice from the design profile, equipment, substations, every feeder
as an archetype, skills and memories. Each chunk references knowledge-graph entities (equipment types,
substations, sub-regions). A query takes the vector top-k, expands one hop through non-hub entities,
re-ranks with a graph bonus, and limits graph hits and any single kind for diversity.

## Evaluation

`tests/evals/test_agent_evals.py` runs golden prompts from `prompt.md` section 1.1 and checks outcomes
(elements created, validation passed, open tie present, UI actions). It uses the rule planner in CI;
`GRIDWRIGHT_EVAL_LLM=1` with OpenRouter keys runs the same cases against the LLM agents.
