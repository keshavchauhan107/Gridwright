# Chat turn, end to end

> Part of the [flow docs](README.md). Last verified against the code: 2026-10-19.

## 1. What it does

The chat panel is the main way to plan a network. The user types a request (or dictates it, or adds photos) and
presses Enter. The backend runs one **turn**. A LangGraph graph prepares the context, then runs either the LLM
supervisor with its specialist sub-agents or, without a working LLM, the deterministic rule planner. Both call the
same typed tools. While the turn runs, the server streams Server-Sent Events (SSE): status lines, the to-do plan,
tool steps with live progress, UI actions and approval requests. At the end it sends the stored assistant message.
The browser renders the answer as Markdown plus generative-UI cards. It also applies the UI actions to the map:
focus a feeder, draw a route, show findings, refresh the tree.

Design decisions:

- [ADR 0003](../adr/0003-llm-plans-code-builds.md): the LLM plans and deterministic code builds. Agents only act
  through typed tools.
- [ADR 0006](../adr/0006-openui-generative-ui.md): OpenUI cards under answers.
- [ADR 0008](../adr/0008-openui-chat-interface-and-photos.md): the chat layout is ported from OpenUI's
  AgentInterface, and photos are vision input.

Related docs:

- Threads, approvals and photo uploads: [13-approvals-threads-and-attachments.md](13-approvals-threads-and-attachments.md)
- Per-tool catalogue: [14-agent-tools-and-specialists.md](14-agent-tools-and-specialists.md)
- Model calls: [15-llm-gateway.md](15-llm-gateway.md)
- Cards: [16-generative-ui-openui.md](16-generative-ui-openui.md)
- Memory recall: [17-knowledge-graph-rag-and-memory.md](17-knowledge-graph-rag-and-memory.md)

## 2. Entry points

| Trigger | Where | Calls |
|---|---|---|
| Enter key or Send button | [composer.component.ts:163](../../frontend/src/app/features/chat/composer/composer.component.ts#L163) `onEnter` / `submit` | `send` output to `ChatPanelComponent.submit`, then `ChatService.send` |
| Follow-up suggestion button | [assistant-message.component.ts:50](../../frontend/src/app/features/chat/thread/assistant-message.component.ts#L50) | `ChatPanelComponent.send(text)`, then `ChatService.send` |
| Generative-UI button (Button / FeederForm) | [chat.service.ts:137](../../frontend/src/app/core/chat.service.ts#L137) `handleUiAction` | `ChatService.send(event.humanFriendlyMessage)` |
| Welcome-screen starter | [welcome-screen.component.ts:26](../../frontend/src/app/features/chat/thread/welcome-screen.component.ts#L26) | `ComposerComponent.prefill`. It only pre-fills the text; nothing is sent. |
| Stop button | [composer.component.ts:80](../../frontend/src/app/features/chat/composer/composer.component.ts#L80) | `ChatService.stop()`, which aborts the fetch |
| REST, streaming | `POST /api/v1/chat/threads/{thread_id\|new}/messages` ([chat.py:108](../../backend/src/gridwright/api/v1/chat.py#L108)) | `ChatService.stream` |
| REST, non-streaming | same route with `?stream=false` | `ChatService.send` returns `{thread_id, message, events}` |
| Mode check | `GET /api/v1/chat/status` ([chat.py:130](../../backend/src/gridwright/api/v1/chat.py#L130)) | Returns `mode` (`openrouter+huggingface` or `rule-based`), key stats and usage |
| Tests and evals | `ChatService.send(...)` directly | Same graph without HTTP |

`ChatService` is built at startup in
[extensions.py:67](../../backend/src/gridwright/services/extensions.py#L67) (`attach_extensions`) and stored in
`services.extras["chat"]`. The route helper `_chat` ([chat.py:44](../../backend/src/gridwright/api/v1/chat.py#L44))
reads it from there and raises `DependencyUnavailableError` (503) if it is missing.

## 3. Flow at a glance

```mermaid
sequenceDiagram
    autonumber
    participant C as ComposerComponent
    participant P as ChatPanelComponent
    participant CS as ChatService (Angular)
    participant API as ApiService.streamMessage
    participant R as chat.py post_message
    participant S as agents/service.py ChatService
    participant G as LangGraph (prepare/llm_agent/rule_agent/finalize)
    participant AR as AgentRunner (runtime.py)
    participant LLM as LLMGateway
    participant T as tools.execute + run_step
    participant TS as ThreadStore
    participant WS as WorkspaceStore

    C->>P: send {text, attachments}
    P->>CS: send(text, attachments)
    CS->>CS: append optimistic user message, streaming=true
    CS->>API: streamMessage(threadId, body, onEvent, abort.signal)
    API->>R: POST /chat/threads/{id|new}/messages (JSON)
    R->>S: stream(target, content, context, attachment ids)
    S->>TS: get(thread_id) or create()
    S->>S: attachments.link(ids, thread.id)
    R-->>API: 200 text/event-stream
    S-->>CS: event thread
    S->>G: graph.ainvoke({thread_id, text, attachments, ctx}) in background task
    G->>G: prepare: append user msg, summary + entities + knowledge.recall()
    G-->>CS: event status ("Thinking")
    alt LLM configured
        G->>AR: supervise(ctx, history, context)
        loop up to llm_max_agent_steps
            AR->>LLM: chat(transcript, tools, role="planner")
            AR->>T: run_step(execute(tool)) or _delegate(specialist loop)
            T-->>CS: events tool(running) / progress / plan / action / approval / tool(done)
        end
        AR-->>G: LoopResult(content, steps)
        Note over G: DependencyUnavailableError, then rule_agent
    else no LLM
        G->>T: RulePlanner.reply: regex parse, then call(tool)
        T-->>CS: tool events
    end
    G->>G: finalize: ChatMessage(steps, actions, ui), maybe summarise
    G->>TS: save(thread)
    G-->>S: (background) knowledge.build() if feeders changed
    G-->>CS: event message
    S-->>CS: event done
    CS->>WS: applyActions(message.actions)
    CS->>P: messages signal updated, Markdown + OpenUI render
```

## 4. Step-by-step walkthrough

### 4.1 Frontend: composing the message

1. **Typing and dictation.** `ComposerComponent`
   ([composer.component.ts:89](../../frontend/src/app/features/chat/composer/composer.component.ts#L89)) keeps
   the text in the `draft` signal. `onInput` and `setDraft` (L184) update it and grow the textarea up to 160 px.
   The mic button is **voice control** (`VoiceService.toggle()`, [22 §4.8](22-frontend-architecture.md),
   [28](28-voice-control.md), docs/voice-control.md). In **Command mode** (the default) each utterance is routed
   through `/api/v1/voice` (the Gridwright Voice stream, or Web Speech + `POST /voice/route`) and applied as a UI action, a
   chat message (sent through this very flow with the decision's `model`, e.g. `builtin::planner`) or a control;
   nothing is typed, and the words being recognised show in the voice line above the text box. In **Dictate mode**
   (the Command / Dictate toggle, remembered) the words appear in the draft **as you speak** through `LiveDraft`
   ([live-draft.ts](../../frontend/src/app/features/voice/live-draft.ts)): the draft is what was typed + the settled
   phrases awaiting their route decision + the words still being recognised, and the user's edits win; every settled
   phrase is still routed so "stop dictation" and "stop listening" act (their words are removed) while everything
   else stays as text. The browser engine (`VoiceInput`,
   [voice-input.ts](../../frontend/src/app/features/chat/composer/voice-input.ts): `SpeechRecognition` /
   `webkitSpeechRecognition`, the browser's English locale else `en-IN`, `continuous` with interim results, restarted
   after pauses) and Gridwright Voice behave the same in both modes. Microphone errors (`not-allowed`, `audio-capture`,
   `network`, …) stop listening and show as an error toast; silence (`no-speech`) is ignored. The mic button is
   always shown: without the API (Firefox) and without Gridwright Voice, clicking it explains that Chrome or Edge is needed.
   Sending a message ends dictation: the draft as shown goes out, the live state is forgotten, the engine is stopped
   (Gridwright Voice `reset` + `stop`, browser speech aborted) and late results never refill the cleared draft.
   **Composer bar** (left to right): + (photos), mic, the **agents chip** (`agent-graph.component.ts`), a timer
   while an answer runs, then the **model chip** (`model-menu.component.ts`) and Send. The agents chip ("N agents")
   opens the **agent graph**: the supervisor (or "Planner" when the built-in rule planner answered) above the four
   specialists (Hierarchy, Designer, Validator, Analyst); while a turn runs the working agents pulse and their edges
   flow (from `ChatService.liveSteps`, `delegate` steps' `args.agent`), afterwards it shows the latest answer's agents
   with their tool-call counts and last step.
   **Model.** The model chip opens a menu upwards (`data-testid=chat-model`): **Auto** plus every configured
   provider's models from `GET /api/v1/chat/models`, grouped under a coloured provider badge with readable names
   (`prettyModel`: "gemini-3.8-flash" → "Gemini 3.8 Flash", vendor underneath; the local server's `auto` model is
   "Default model"), a search box, a tick on the current pick and ↑ ↓ Enter Esc. The choice is `ChatService.model` (persisted as `gridplan.chatModel`, reset to Auto when no
   longer offered) and goes with each message as `model: "<provider>::<model>"` (`null` for Auto). The backend sets
   `PREFERRED_MODEL` for that turn; the gateway tries that model first and falls back to the usual order
   ([doc 15](15-llm-gateway.md#7a-the-users-model-choice)).
2. **Photos.** You can pick, paste (`onPaste`, L170) or drop photos anywhere on the panel
   (`ChatPanelComponent.onDrop`, [chat-panel.component.ts:176](../../frontend/src/app/features/chat/chat-panel.component.ts#L176)).
   All three paths call `addFiles` (L131). Each photo is resized by `prepareImage` and uploaded at once. The
   upload flow is in [doc 13](13-approvals-threads-and-attachments.md#43-photo-attachments). The composer keeps a
   `PendingPhoto` per image with status `uploading | ready | error`.
3. **Send.** `onEnter` (L163) ignores Shift+Enter and IME composition, then calls `submit` (L144). `canSend`
   (L105) is false while any photo is uploading. Otherwise it is true when there is text or at least one `ready`
   photo. `submit` emits `{text: draft.trim(), attachments: readyAttachments}`, stops dictation, clears the draft
   and revokes the preview object URLs.
4. **Panel.** `ChatPanelComponent.submit`
   ([chat-panel.component.ts:122](../../frontend/src/app/features/chat/chat-panel.component.ts#L122)) sets
   `atBottom` and calls `chat.send(...)`. When `send` resolves, it calls `chat.loadThreads()` so the history
   drawer shows the new or updated thread. It also scrolls to the latest message. A `MutationObserver` set up in
   the constructor (L98) keeps the view pinned to the bottom while content grows, including genUI chunks that
   load lazily.

### 4.2 Frontend: `ChatService.send` and the SSE reader

5. **`ChatService.send`** ([chat.service.ts:87](../../frontend/src/app/core/chat.service.ts#L87)):
   - It returns early if the message is empty or a turn is already streaming.
   - It appends an optimistic user `ChatMessage` with id `local-<timestamp>` and the uploaded `Attachment`s.
   - It sets `streaming = true` and `status = 'Looking at the photo'` or `'Thinking'`. It resets `liveSteps` and
     `todos` and creates an `AbortController`.
   - It builds the body `{content, attachments: ids, context: buildScreenContext(store), model}`. Since 2026-12-20
     the context is the whole **screen context** (`features/voice/screen-context.ts`, docs/voice-control.md section
     4): view, active feeder, selection, the device whose properties are open, open panels, map centre and zoom, SLD
     state, active tool, study overlay. So "validate it" and "the selected breaker" work, typed or spoken. A voice
     command may pass its own `model` (e.g. `builtin::planner`) for that one message ([28](28-voice-control.md)).
   - It calls `ApiService.streamMessage(threadId, body, onEvent, signal)`.
   - In `finally` it resets `streaming`, `status` and the controller.
   - A non-abort error becomes a local assistant bubble: "Sorry, the request failed: ...".
6. **`ApiService.streamMessage`** ([api.service.ts:146](../../frontend/src/app/core/api.service.ts#L146)):
   - It uses `fetch`, not `HttpClient`, so it can read a `ReadableStream` and abort. It POSTs to
     `/api/v1/chat/threads/{threadId ?? 'new'}/messages` with `Accept: text/event-stream`.
   - A non-2xx status throws `Chat request failed (<status>)`. That happens for unknown threads or attachments
     (404) and for an empty body (422).
   - Otherwise it decodes chunks into a buffer and splits on blank lines (`\n\n`). It joins the `data: ` lines of
     each block, parses the JSON and calls `onEvent`. The `event:` line is ignored, because the JSON carries
     `type` too.

### 4.3 Backend: the route

7. **`post_message`** ([chat.py:108](../../backend/src/gridwright/api/v1/chat.py#L108)):
   - FastAPI validates `MessageIn` (L28):
     - `content` is at most 4000 characters.
     - `attachments` holds at most `MAX_PER_MESSAGE` (4) ids.
     - `context` is a `ScreenContext` ([voice/context.py](../../backend/src/gridwright/voice/context.py), replaces the
       old `UiContext` and keeps its `active_feeder` (at most 64 characters) and `view` (at most 16)). Every field
       is optional, unknown fields are dropped at every level, and `selection` is cut to 50 items.
     - `_not_empty` (L33) rejects a message with no text and no photo (422).
   - `thread_id == "new"` becomes `None`. `context` is dumped without `None` fields.
   - With `stream=false` it awaits `chat.send(...)` and returns JSON.
   - Otherwise it awaits `chat.stream(...)` **before** it builds the `StreamingResponse`. A missing thread or
     attachment therefore raises `NotFoundError` and returns a normal 404 problem response. It does not fail
     inside the stream.
   - Response headers: `text/event-stream`, `Cache-Control: no-cache`, `X-Accel-Buffering: no`. The second one
     stops proxies from buffering. The GZip middleware leaves `text/event-stream` uncompressed
     ([main.py:84](../../backend/src/gridwright/main.py#L84)).
8. **`_sse`** (L103) serialises each event dict as `event: <type>\ndata: <json>\n\n` with `json.dumps(default=str)`.

### 4.4 Backend: starting the turn (`ChatService.stream` and `_run_turn`)

9. **`ChatService.stream`** ([service.py:226](../../backend/src/gridwright/agents/service.py#L226)):
   - It loads the thread (`threads.get`) or creates one (`threads.create()`, which persists an empty "New chat").
   - It calls `attachments.link(ids, thread.id)`. This checks that every id exists and, with PostgreSQL, sets
     `chat_attachment.thread_id`.
   - If an attachment is missing and the thread was just created, it deletes that thread again and re-raises,
     so no empty thread is left behind.
   - It returns the async generator `_run_turn(...)`.
10. **`_run_turn`** (L247):
    - It parses the context (`parse_context`). If `active_feeder` is set, it overwrites
      `thread.entities["active_feeder"]`. What the user is looking at wins over what the agent focused before.
      Nothing else of the screen is stored: `ScreenContext.summary()` (the `Screen: {...}` line, at most 600
      characters) goes on this turn's `ToolContext.screen` only.
    - It creates an `asyncio.Queue` and an `emit` coroutine that puts events on the queue.
    - It builds the per-turn `ToolContext` ([tools.py:44](../../backend/src/gridwright/agents/tools.py#L44)) with
      `services`, `geo`, `knowledge`, `thread`, `emit`, and empty `routes`, `actions`, `changed_feeders`, `todos`,
      `ui` (a `UiBuilder`) and `approved=False`.
    - It emits `{"type": "thread", "thread": thread.brief()}` first.
    - It starts `graph.ainvoke(...)` in a background `asyncio.Task` (`run`, L266). Any exception becomes an
      `error` event. The `finally` block always queues `{"type":"done","thread_id":...}` and then the `None`
      sentinel.
    - The generator yields queue items until the sentinel. If the consumer goes away (client disconnect or
      Stop), the generator's `finally` cancels the task (L282).

### 4.5 The LangGraph graph

11. **Graph shape** (`_build_graph`, [service.py:81](../../backend/src/gridwright/agents/service.py#L81)). The state
    is `TurnState` (L49): `thread_id, text, attachments, images, ctx, context, reply`.

    ```mermaid
    flowchart LR
      START --> prepare
      prepare -- "_route: runner set" --> llm_agent
      prepare -- "no LLM" --> rule_agent
      llm_agent -- "reply set" --> finalize
      llm_agent -- "{} (LLM unavailable)" --> rule_agent
      rule_agent --> finalize --> END
    ```

    `_route` picks `rules` when the user chose **Built-in planner** in the composer (`PREFERRED_MODEL ==
    "builtin::planner"`, `BUILTIN_PLANNER` in `agents/service.py`): no AI model is asked, the answer carries
    `model: "planner"` and no `fallback`, so the UI shows no warning; thread summaries then use the extractive
    fallback instead of the `fast` model. Otherwise it picks `llm` when `self.runner` exists. The runner exists when `ChatService` received an `llm`,
    which happens when `GRIDWRIGHT_OPENROUTER_API_KEYS` or `GRIDWRIGHT_HUGGINGFACE_API_KEYS` is set
    (`Settings.llm_enabled`).

12. **`_prepare`** (L101):
    - It appends `ChatMessage(role="user", content=text, attachments=...)` to `thread.messages`.
    - If the thread is still called "New chat", it becomes the first 60 characters of the text. With no text, the
      first photo's name is used.
    - It builds the extra system context from these parts:
      - `Conversation so far:\n<thread.summary>`, when a rolling summary exists.
      - `Working context: {json entities}`, without `last_route`, which is large.
      - `Screen: {...}` (`ctx.screen`), when the message carried a screen context: one line of JSON keys in a fixed
        order, empty values and `map.bbox` dropped, at most 10 selected ids as `type:id`. The common prompt says
        that "this", "it", "here" and "the selected ..." refer to it ([prompts.py](../../backend/src/gridwright/agents/prompts.py)).
      - `Relevant long-term memories:` from `knowledge.recall(text)`. This returns the top 3 `memory` chunks with
        score ≥ 0.15 ([knowledge/service.py:371](../../backend/src/gridwright/knowledge/service.py#L371)). A recall
        failure is swallowed. See [doc 17](17-knowledge-graph-rag-and-memory.md).
    - It emits `status` "Thinking" or "Looking at the photo".
    - It loads each attachment's bytes and turns them into `data:` URLs (`data_url`). These go into
      `state["images"]`.

13. **`_history`** (L124) is the context-window rule:
    - It takes `thread.messages[summarised_until:][-HISTORY_TURNS:]`, which is at most the last **12** messages.
    - Each message becomes `{role, content}`.
    - Older messages that carried photos get `\n[Photos: a.png, b.jpg]` appended.
    - Only the latest message, when this turn has images, becomes a multi-part content list:
      `[{type:"text", text}, {type:"image_url", image_url:{url:"data:..."}}...]`.
    - Tool calls of earlier turns are **not** replayed. Only the text answers are.

14. **`_llm_agent`** (L140):
    - It calls `runner.supervise(ctx, history, context)`.
    - On `DependencyUnavailableError` (no key works, all rate-limited, provider outage) it logs, emits `status`
      "AI model unavailable; using the built-in planner" and returns `{}`. The conditional edge then sends the
      turn to `rule_agent`. Tool calls that already ran stay done, and their UI actions stay in `ctx.actions`.
    - On success, `split_fenced(result.content)`
      ([genui/\_\_init\_\_.py:43](../../backend/src/gridwright/agents/genui/__init__.py#L43)) moves any
      ` ```openui-lang ` fenced blocks out of the text into `ui` programs.
    - The reply is `{"text": text or "Done.", "steps", "agent": "supervisor", "suggestions": [], "ui": programs}`.
      `_finalize` fills empty suggestions with `agents/followups.suggest(question, steps, active_feeder)`: up to
      three follow-ups from the last tools used (load flow → overloaded lines, voltage drop, fixes; validation →
      auto-fix, load flow, …), the question's topic and the feeder it names. No model call, and never the question
      itself. The rule planner keeps its own.
    - Timing: `_finalize` stores `duration_ms`, `model` (`<provider>::<model>` that answered last, or `planner`) and,
      when the built-in planner answered, `fallback` (`why_no_llm`: one short reason per provider, e.g. "Local server
      not reachable · Gemini rate-limited · OpenRouter out of credit"), and logs `chat turn` (ms, route, model,
      llm_calls, steps, fallback). The answer shows "4.2 s · Gemini 3.8 Flash · Gemini" under it, and an amber note
      when the built-in planner answered (it only understands fixed phrases). Postgres threads do not store these
      three fields yet (they show on the live answer).
    - A specialist's step summary is its report as **plain text** (`narrate._plain`: markdown marks removed, cut at
      a word near 160 characters), so the step list never shows `**` or `###`. The answer shows its steps
      **before** the text. Since 2026-12-17 the whole answer renders through OpenUI (`genui/chat-program.ts`):
      steps Claude Code style (type tag, one-line title, click for IN / OUT), a specialist's steps nested under its
      delegation step, repeated planning steps shown once; then the text, the cards, the footer and follow-ups.

15. **`AgentRunner`** ([runtime.py:43](../../backend/src/gridwright/agents/runtime.py#L43)) runs the
    supervisor and specialists. See [doc 14](14-agent-tools-and-specialists.md) for the tool lists.
    - `supervise` (L117) calls `loop(ctx, "supervisor", SUPERVISOR + context, history, SUPERVISOR_TOOLS, allow_delegate=True)`.
    - `loop` (L48) works like this:
      - It builds the tool JSON schemas (`tool_schemas`, plus `DELEGATE_SCHEMA` for the supervisor).
      - The transcript is `[system, *messages]`.
      - It runs at most `max_steps` iterations. This is `GRIDWRIGHT_LLM_MAX_AGENT_STEPS`, default 12, and the cap
        applies to each agent loop separately.
      - Before every model call after the first, it emits `status` "deciding the next step". Specialists get a
        "\<Agent\> specialist: " prefix, and their first call says "working on it".
      - It calls `llm.chat(transcript, tools=schemas, role="planner")`. See [doc 15](15-llm-gateway.md).
      - With no tool calls, the trimmed content is the result and the loop ends.
      - If the model also wrote text alongside tool calls, that text (first 200 characters) is emitted as a
        `status` line.
      - Each tool call goes through `run_step` (below). The tool output is appended as
        `{"role":"tool","tool_call_id", "content": compact(output)}`. `compact` caps it at 6000 characters
        ([tools.py:131](../../backend/src/gridwright/agents/tools.py#L131)).
      - A tool that is not in this agent's allow-list returns `{"error": "Tool 'x' is not available to the <agent> agent"}`.
      - When the step cap is hit, the content is "I stopped after the maximum number of steps; here is what was
        done so far."
    - `_delegate` (L91):
      - It validates `DelegateArgs {agent, task}`. The agent must be one of `hierarchy | designer | validator | analyst`
        ([prompts.py:54](../../backend/src/gridwright/agents/prompts.py#L54)).
      - Specialists cannot delegate further (`depth > 0` returns an error).
      - It runs a nested `loop` with the specialist's system prompt plus `_entity_context`. That is the working
        entities, with `last_route` reduced to `last_route_ref`, and the turn's `Screen:` line.
      - The specialist gets one user message: the task.
      - It returns `{agent, report, tool_calls, steps:[{tool,status,summary}]}` as the delegate tool's output.
    - **To-do list:** the supervisor prompt asks it to call `write_todos` first for multi-step requests
      ([tools.py:1085](../../backend/src/gridwright/agents/tools.py#L1085)). That tool stores `ctx.todos` and emits a
      `plan` event. Todos are not stored in the thread.
    - **Prompts** ([prompts.py](../../backend/src/gridwright/agents/prompts.py)):
      - `COMMON` (L7) holds domain rules: never invent ids, parents optional, CIM, units.
      - `SUPERVISOR` (L22) holds the delegation and approval instructions.
      - `GENUI` plus the generated OpenUI reference is appended when `genui/system_prompt.txt` exists (L49).
      - `SPECIALISTS` (L52) holds the specialists' prompts and tool lists. `SUPERVISOR_TOOLS` is at L118.

16. **`run_step`** ([narrate.py:182](../../backend/src/gridwright/agents/narrate.py#L182)) is the single place
    where a tool call becomes chat events and a stored step. LLM agents, the rule planner and approvals all use it.
    - It gets a plain-language `title` from `describe(tool, args)` (L26), for example "Validating RVSD-11KV-013272
      against the planning rules".
    - `ctx.begin_step` pushes a details slot.
    - It emits `tool` with `status:"running"` and awaits the tool. `ctx.end_step()` collects the progress lines.
    - It builds the step `{agent, tool, args, status: "error" if "error" in output else "done", title, summary: summarise(tool, output), details}`
      and emits it as a second `tool` event.
    - While a tool runs, it can call `ctx.progress(text, key)` ([tools.py:66](../../backend/src/gridwright/agents/tools.py#L66)).
      That emits `progress` events and keeps the latest text per key, which ends up in `details`.
      `import_sld_sketch` uses this.

17. **`execute`** ([tools.py:138](../../backend/src/gridwright/agents/tools.py#L138)):
    - It looks up the `Tool` in `TOOLS` and validates the arguments with the tool's Pydantic model. Invalid
      arguments return `{"error":"Invalid arguments", details}`.
    - If `needs_approval` is set and `ctx.approved` is false, it creates a `PendingAction` and emits `approval`.
      See [doc 13](13-approvals-threads-and-attachments.md#42-approval-of-destructive-tools).
    - Otherwise it runs the handler. A `GridPlanError` becomes `{"error": message, details?}`, so tool errors
      never raise.
    - On success, `ctx.ui.from_tool(name, result)` adds a generative-UI block. Failures there are logged and
      ignored.
    - Handlers record UI side effects on the context:
      - `ctx.focus(code, view)` ([tools.py:80](../../backend/src/gridwright/agents/tools.py#L80)) sets
        `entities["active_feeder"]` and keeps a single `focus_feeder` action (the latest wins).
      - `ctx.actions.append(...)` adds `refresh_hierarchy`, `fly_to`, `show_route`, `show_findings` or `download`.
        These are delivered only with the final message.
      - `ctx.act(action)` (L75) appends **and** emits an `action` event right away: `open_sketch`
        (`import_sld_sketch`), `refresh_hierarchy`, `show_overlay` (study results) and `clear_overlay`. Since
        2026-12-17 the browser carries out only `open_sketch` at once; the others wait for the final message.
      - Mutating handlers add to `ctx.changed_feeders`.

18. **`_rule_agent`** ([service.py:161](../../backend/src/gridwright/agents/service.py#L161)) calls
    `RulePlanner.reply(ctx, text)` ([rules_planner.py:200](../../backend/src/gridwright/agents/rules_planner.py#L200)).
    If the turn had photos, it puts `PHOTOS_NEED_LLM` in front of the text. With photos and no text, it uses only
    `PHOTOS_NEED_LLM`. The reply has `agent: "planner"` and carries the planner's `suggestions`.

### 4.6 The rule planner (deterministic fallback)

`RulePlanner.reply` lower-cases the text and tries regex branches **in order**. The first match wins. Every
tool call goes through the inner `call()`, which is `run_step(ctx, "planner", ...)` around `execute(...)`, so
the events and steps look the same as on the LLM path.

| Order | Pattern (simplified) | Tool calls | Line |
|---|---|---|---|
| 1 | `hi / hello / help / what can you do / namaste` | none; adds a `FeederForm` card and `SUGGESTIONS` | L200 |
| 2 | `undo` | `undo_last_change(feeder=_feeder_ref)` | L208 |
| 3 | `assign/move/attach/link/put/connect <level> X to/under Y` | `update_hierarchy_element` | L213 |
| 4 | loose `move/assign/shift/...` | `update_hierarchy_element(level=feeder)` when a feeder code (or the active feeder) and a target are known; otherwise asks which substation | L233 |
| 5 | `set location of <substation> to <place>` | `update_hierarchy_element(location_query)` | L260 |
| 6 | create word + region/sub-region/substation, without "feeder" | `_hierarchy`: `parse_hierarchy` gives an ordered item list; each item becomes `create_hierarchy_element`, and parents are resolved from earlier items or `hierarchy.search` | L271, L420 |
| 7 | create word + feeder/network/line | `parse_feeder_brief` (L46) gives substation, start/destination query, DT count/kVA, RMUs, load, trunk length, schematic mode, DT strategy, overhead, tie, like-feeder, name. Without a location and not schematic it asks "Where should the new feeder go?" with a `FeederForm`. Otherwise it calls `create_feeder` | L278 |
| 8 | question words (what/why/how/explain...) without a feeder code | `search_knowledge` and shows the top 3 hits | L303 |
| | `show the <overlay> overlay of study <id> [in 3D]` (the buttons of study cards) | `show_study_overlay(view=3d)` | `_OVERLAY` |
| | clearance, pole heights, conductors too low / high enough / how far from the ground or buildings | `check_clearances` | `_CLEARANCE` |
| 9 | validate/check/verify/audit | `validate_feeder` | L311 |
| 10 | fix/repair/correct/resolve | `auto_fix`, then `validate_feeder` | L317 |
| 11 | load flow / voltage drop / losses / loading | `run_load_flow` | L327 |
| 12 | show/switch/view + schematic/SLD/map/3D | `change_view` | L339 |
| 13 | `open|close switch|breaker|fuse <id>` | `set_switch` | L346 |
| 14 | delete/remove + feeder | `delete_feeder`, which ends as an approval request | L359 |
| 15 | export/download | `export_nahb` | L367 |
| 16 | `remember (that) ...` | `remember` | L372 |
| 17 | list/which/how many + feeders | `list_feeders(substation|sub_region, min_transformers)` | L376 |
| 18 | show/open/summary/details... with a feeder ref or an active feeder | `feeder_summary` | L401 |
| 19 | anything else | `search_knowledge(text)`. With no hits it says "I did not understand that" and shows `SUGGESTIONS` | L413 |

`_feeder_ref` (L477) finds a feeder in the text in this order:

1. A feeder code that matches `_FEEDER_CODE` (for example `RVSD-11KV-013272`).
2. "feeder \<name\>".
3. "on/of/for \<UPPER NAME\>".

When it returns `None`, the tool resolves the thread's `active_feeder` (`resolve_feeder`,
[tools.py:172](../../backend/src/gridwright/agents/tools.py#L172)). That is why "validate it" works after a create
or after the user clicks a feeder on the map.

### 4.7 Finalize: store, summarise, reindex, send

19. **`_finalize`** ([service.py:175](../../backend/src/gridwright/agents/service.py#L175)):
    - It builds the assistant `ChatMessage`:
      - `content` is the reply text.
      - `steps` are the stored `run_step` results.
      - `actions` is `ctx.actions`, all UI actions of the turn.
      - `suggestions` come from the reply.
      - `agent` is `supervisor` or `planner`.
      - `ui` is `[ctx.ui.program()]`, the cards built from tool results, if any, followed by the LLM's own
        OpenUI programs.
    - It appends the message, runs `_maybe_summarise` and calls `threads.save(thread)`. This is the first time
      the turn's user message is persisted.
    - If `ctx.changed_feeders` is non-empty, it starts `knowledge.build()` as a fire-and-forget background task
      (`_refresh_knowledge`, L197). Errors are logged. The tasks are kept in `self._background` so they are not
      garbage-collected.
    - It emits `{"type":"message","message": message.model_dump(mode="json")}`.
20. **`_maybe_summarise`** (L203):
    - It runs only when more than `SUMMARISE_AFTER` (16) messages lie after `summarised_until`.
    - It summarises everything except the last `KEEP_RECENT` (6) messages. The transcript uses the first 500
      characters of each message.
    - With an LLM, it sends `SUMMARISE` with `role="fast"`. Without one, or on `DependencyUnavailableError`, it
      falls back to an extractive summary: one line per message, first line, first 160 characters.
    - The new summary is appended to `thread.summary`, which keeps only its last 6000 characters.
    - `summarised_until` is moved to the cut.
21. Then the `run` task queues `done` and the sentinel, and the HTTP stream ends.

### 4.8 Frontend: handling events and rendering

22. **`ChatService.onEvent`** ([chat.service.ts:148](../../frontend/src/app/core/chat.service.ts#L148)):

| Event | Effect on Angular state |
|---|---|
| `thread` | `setThread(id)`: `threadId` signal and `localStorage['gridplan.thread']` |
| `status` | `status` signal, shown next to the dot-matrix loader |
| `plan` | `todos` signal |
| `tool` | Upsert in `liveSteps`. A `running` step is appended. A finished step replaces the latest running step with the same tool (`runningIndex`), so nested specialist calls work. `status` becomes the step title while running and "Thinking" after. |
| `progress` | Adds or replaces `{key,text}` in the running step's `live` list |
| `action` | `open_sketch` (`LIVE_ACTIONS`): `store.applyActions([action])` at once. Any other action is held in `deferred` until the answer arrives (since 2026-12-17) |
| `approval` | Appended to the `pending` signal, which shows an approval card |
| `message` | Appended to `messages`; on the next animation frame `store.applyActions(message.actions)` minus those already applied live. The map, overlays and panels change only once the answer is on screen. A turn that fails or is stopped before its message applies only a held `refresh_hierarchy` (no map moves) |
| `error` | `pushAssistant(message)`, a local assistant bubble that is not stored |
| `done` | ignored (the `finally` in `send` resets `streaming`) |

23. **Rendering** ([chat-panel.component.html](../../frontend/src/app/features/chat/chat-panel.component.html)):
    - `app-thread-header` (L1) shows the agent name and the title. The title is the thread title from the list,
      or the first message.
    - The scroll area shows one of three things:
      - `app-dot-matrix-loader` while `opening()` (a saved chat is loading).
      - `app-welcome-screen` when there are no messages.
      - The message list.
    - Each user message renders `app-user-message`
      ([user-message.component.ts](../../frontend/src/app/features/chat/thread/user-message.component.ts)):
      photo thumbnails linked to `/api/v1/chat/attachments/{id}`, then a text bubble with `white-space: pre-wrap`.
    - Each assistant message renders `app-assistant-message`
      ([assistant-message.component.ts](../../frontend/src/app/features/chat/thread/assistant-message.component.ts)):
      - The content goes through `MarkdownPipe`
        ([markdown.pipe.ts](../../frontend/src/app/features/chat/ui/markdown.pipe.ts):
        `marked.parse(text, {gfm: true, breaks: true})`). It is bound with `[innerHTML]`, so Angular's sanitizer
        cleans the HTML.
      - `ui` programs render in a `@defer (on immediate)` `app-genui-message`. See [doc 16](16-generative-ui-openui.md).
      - A collapsible "What I did · N steps" timeline shows each step's title, specialist label, summary and
        details.
      - Follow-up suggestion buttons appear only on the latest assistant message and only when nothing is
        streaming.
    - Pending approvals render as `app-approval-card` after the messages (L36).
    - While `streaming()`, `app-message-loading`
      ([message-loading.component.ts](../../frontend/src/app/features/chat/thread/message-loading.component.ts))
      shows:
      - The compact 4×4 `DotMatrixLoader` with the status text.
      - The to-do list, with pending, in-progress and done styles.
      - Live steps: a spinner while running, a dot when done or failed, the summary when finished, and live
        progress lines with the latest one highlighted.
    - `DotMatrixLoaderComponent`
      ([dot-matrix-loader.component.ts](../../frontend/src/app/features/chat/ui/dot-matrix-loader.component.ts))
      is a port of OpenUI's loader. Two comet trails orbit a 5×5 grid (4×4 compact), painted with
      `requestAnimationFrame`. It respects `prefers-reduced-motion`.
24. **UI actions on the map.** `WorkspaceStore.applyActions`
    ([workspace.store.ts:207](../../frontend/src/app/core/workspace.store.ts#L207)) first clears the GeoJSON
    cache, because the agent may have edited feeders. Then it handles each action:

| Action | Effect |
|---|---|
| `refresh_hierarchy` | `refreshTree()` |
| `focus_feeder {feeder, view?}` | `focusFeeder(code, view)`: loads the feeder and switches the map or schematic (see [05](05-map-overview-and-feeder-loading.md)) |
| `fly_to {lonlat, zoom}` | `mapCommands.next({kind:'fly'})` |
| `show_route {coordinates}` | `route` signal; the map draws the planned road route |
| `show_findings {feeder, findings}` | `findings` signal; validation panel and map markers (see [11](11-validation-and-rulebook.md)) |
| `download {url}` | `window.open(url)` (for example a `.nahb` export) |
| `open_sketch {sketch}` | `sketchJob` signal; opens the SLD review panel (see [21](21-sld-sketch-import.md)) |

`open_sketch` is applied once: live through the `action` event. The final message skips it, along with any other
action that was already applied live. Before 2026-12-17 every streamed action moved the map mid-turn and was then
applied a second time.

25. **Clicks inside cards.** `handleUiAction` ([chat.service.ts:137](../../frontend/src/app/core/chat.service.ts#L137))
    handles three cases:
    - `focus_feeder` (MapButton) calls `store.focusFeeder`.
    - `open_url` opens a new tab.
    - Any other action that has `humanFriendlyMessage` (Button, FeederForm submit) is sent as a new chat turn.

### 4.9 Restoring on page load

26. `ChatPanelComponent.ngOnInit` calls `chat.restore()` ([chat.service.ts:35](../../frontend/src/app/core/chat.service.ts#L35)).
    - If `localStorage` holds a thread id, it calls `GET /chat/threads/{id}` and sets `messages` and `pending`.
    - It re-applies the **last** `focus_feeder` action of the history, so the map shows the feeder that the
      conversation was about.
    - A failed load (for example a deleted thread) calls `newChat()`.

## 5. Data contracts

### Request

```http
POST /api/v1/chat/threads/new/messages?stream=true
Content-Type: application/json
Accept: text/event-stream

{"content": "validate it", "attachments": [], "model": null,
 "context": {"view": "geo", "active_feeder": "RVSD-11KV-013272", "active_feeder_name": "RIVERSIDE 13272",
             "selection": [{"type": "breaker", "id": "BRK-1", "label": "BRK-1"}],
             "panels": {"chat": true, "drawer": true, "drawer_tab": "hierarchy", "findings": 3},
             "map": {"center": [77.255, 28.712], "zoom": 15.2, "bbox": [77.24, 28.70, 77.27, 28.72]},
             "overlay": {"study_id": "st_123", "name": "voltage"}}}
```

### SSE events (in typical order)

The wire format is `event: <type>\ndata: <json>\n\n`. The JSON always contains `type`.

| Type | Emitted by | Example `data` |
|---|---|---|
| `thread` | `_run_turn` (first event) | `{"type":"thread","thread":{"id":"9f2c…","title":"New chat","updated_at":"2026-10-19T08:12:03+00:00","messages":0}}` |
| `status` | `_prepare`, `AgentRunner.loop`, `_llm_agent` fallback, some tools | `{"type":"status","text":"Designer specialist: deciding the next step"}` |
| `plan` | `write_todos` tool | `{"type":"plan","todos":[{"task":"Create the substation","status":"done"},{"task":"Design the feeder","status":"in_progress"}]}` |
| `tool` (running) | `run_step` | `{"type":"tool","agent":"validator","name":"validate_feeder","tool":"validate_feeder","status":"running","args":{"feeder":"RVSD-11KV-013272"},"title":"Validating RVSD-11KV-013272 against the planning rules"}` |
| `progress` | `ToolContext.progress` | `{"type":"progress","tool":"import_sld_sketch","agent":"supervisor","key":"detect","text":"Reading symbols and handwriting: 12 found so far"}` |
| `tool` (finished) | `run_step` | `{"type":"tool","agent":"validator","tool":"validate_feeder","args":{…},"status":"done","title":"Validating …","summary":"Passed: 0 errors, 2 warnings","details":[]}` |
| `action` | `ToolContext.act` (`open_sketch`, `refresh_hierarchy`, `show_overlay`, `clear_overlay`) | `{"type":"action","action":{"type":"open_sketch","sketch":"b41e…"}}` |
| `approval` | `execute` for `needs_approval` tools | `{"type":"approval","action":{"id":"a1b2c3d4e5","tool":"delete_feeder","arguments":{"feeder":"GTB ONE"},"description":"Deleting GTB ONE","created_at":"…"}}` |
| `message` | `_finalize` | `{"type":"message","message":{…ChatMessage…}}` (see below) |
| `error` | `_run_turn` on an unhandled exception | `{"type":"error","message":"Something went wrong: <exc>"}` |
| `done` | `_run_turn` (always last) | `{"type":"done","thread_id":"9f2c…"}` |

The finished `tool` event has no `name` key. The frontend reads `event.tool ?? event.name`. The TypeScript union
of these types is `ChatEvent` ([models.ts:124](../../frontend/src/app/core/models.ts#L124)).

### Stored `ChatMessage`

Pydantic model in [threads.py:27](../../backend/src/gridwright/agents/threads.py#L27). TypeScript mirror in
[models.ts:78](../../frontend/src/app/core/models.ts#L78).

```json
{
  "id": "3c9e0a7b51d2",
  "role": "assistant",
  "content": "**RVSD-11KV-013272** passes validation: 0 error(s), 2 warning(s), 1 note(s).",
  "created_at": "2026-10-19T08:12:07.511+00:00",
  "steps": [{"agent": "planner", "tool": "validate_feeder", "args": {"feeder": null},
             "status": "done", "title": "Validating the current feeder against the planning rules",
             "summary": "Passed: 0 errors, 2 warnings", "details": []}],
  "actions": [{"type": "focus_feeder", "feeder": "RVSD-11KV-013272"},
              {"type": "show_findings", "feeder": "RVSD-11KV-013272", "findings": [{"rule_id": "LF-002", "severity": "warning", "message": "…"}]}],
  "suggestions": [],
  "agent": "planner",
  "ui": ["root = Stack([gp3])\ngp1 = …"],
  "attachments": []
}
```

| Field | Meaning |
|---|---|
| `steps[]` | `{agent, tool, args, status: done|error, title, summary, details[]}` from `run_step` |
| `actions[]` | `UiAction` ([models.ts:65](../../frontend/src/app/core/models.ts#L65)): `focus_feeder`, `refresh_hierarchy`, `fly_to`, `show_route`, `show_findings`, `download`, `open_sketch` |
| `ui[]` | OpenUI Lang programs. The first one is built from tool results; any others come from the LLM's fenced blocks |
| `attachments[]` | Only on user messages: `{id, name, media_type, size, created_at, url}` |
| `agent` | `supervisor` (LLM path) or `planner` (rule path); `null` for user and approval messages |

Persistence: `chat_message` rows (one per message, keyed by `(thread_id, seq)`) with PostgreSQL, or
`var/threads.json` without it. See [doc 13](13-approvals-threads-and-attachments.md#5-data-contracts).

### LLM input (one supervisor call)

```python
[{"role": "system", "content": SUPERVISOR + "\n\nConversation so far:\n- …\n\nWorking context: {\"active_feeder\": \"RVSD-11KV-013272\"}\n\nScreen: {\"view\":\"geo\",\"active_feeder\":\"RVSD-11KV-013272\",\"selection\":[\"breaker:BRK-1\"],\"panels\":{\"chat\":true,\"findings\":3},\"overlay\":{\"study_id\":\"st_123\",\"name\":\"voltage\"}}"},
 {"role": "user", "content": "create a feeder …"}, {"role": "assistant", "content": "Created draft feeder …"},
 {"role": "user", "content": [{"type": "text", "text": "What is this?"},
                              {"type": "image_url", "image_url": {"url": "data:image/png;base64,…"}}]}]
```

## 6. State, persistence and side effects

| Where | What |
|---|---|
| `ToolContext` (one turn, in memory) | `routes` (road routes by `route_ref`), `actions`, `changed_feeders`, `todos`, `ui` builder, running steps, `screen` (the turn's `Screen:` line, never stored) |
| `Thread` (`chat_thread` + `chat_message`, or `threads.json`) | Messages, `summary`, `summarised_until`, `entities` (`active_feeder`, `active_substation`, `last_route`), `pending` |
| Knowledge base | `knowledge.build()` runs in the background after any turn whose tools changed a feeder (`ctx.changed_feeders`). Memory recall happens in `_prepare` |
| Network data | Changed by the tools through the network and hierarchy services (edit commands, audit, undo). See docs [06](06-network-editing-and-undo.md) and [08](08-feeder-design-and-builder.md) |
| Angular `ChatService` signals | `threadId`, `messages`, `streaming`, `status`, `liveSteps`, `todos`, `pending`, `threads`, `threadsLoading`, `opening` |
| Angular `WorkspaceStore` signals | `activeFeeder`/`view` (through `focusFeeder`), `route`, `findings`, `sketchJob`, the tree; the GeoJSON cache is cleared |
| `localStorage` | `gridplan.thread` holds the open thread id |

The thread is saved only in `_finalize`, once per turn. A new thread is persisted empty when the request
arrives.

## 7. Errors, edge cases and fallbacks

| Case | Behaviour |
|---|---|
| Empty message (no text, no photo) | 422 from `MessageIn._not_empty`. The client throws "Chat request failed (422)" |
| Unknown thread id / attachment id | `NotFoundError` raised before streaming starts, so a 404 problem response; a just-created thread is deleted again |
| Chat service not attached | 503 `DependencyUnavailableError("Chat is not available")` |
| No LLM keys | `runner is None`, so the graph routes straight to `rule_agent`. `/chat/status` returns `mode: "rule-based"` |
| LLM fails mid-turn (`DependencyUnavailableError`) | `status` "AI model unavailable; using the built-in planner", then the rule planner answers the same text. Partial LLM steps are not in the stored `steps`, but their `actions` are kept |
| Photos without an LLM | The answer starts with `PHOTOS_NEED_LLM` ("I can't read photos with the built-in planner…") |
| Tool raises a `GridPlanError` | The tool returns `{"error": …}`. The step shows `status: error` and "Failed: …". The agent can recover |
| Unknown tool / foreign tool / bad arguments | Error results (`Unknown tool`, `not available to the <agent> agent`, `Invalid arguments`) |
| Step cap reached | "I stopped after the maximum number of steps; here is what was done so far." (each loop separately) |
| Specialist tries to delegate | `{"error":"Specialists cannot delegate further"}` |
| Unhandled exception in the graph | `error` event "Something went wrong: …", then `done`. **The thread is not saved**, so this turn's user message is lost on reload |
| User presses Stop / closes the tab | The fetch is aborted. The server generator is closed and cancels the graph task. Tools that already finished stay applied. The turn's messages are not saved |
| Second send while streaming | Ignored by `ChatService.send` and `ComposerComponent.submit` |
| Tool result too long | `compact` truncates it at 6000 characters before it goes back to the model |
| Generative UI builder raises | Logged. The tool result is still returned |
| Summary LLM call fails | Extractive summary fallback |

## 8. Configuration

| Setting | Default | Effect |
|---|---|---|
| `GRIDWRIGHT_OPENROUTER_API_KEYS` / `GRIDWRIGHT_OPENROUTER_API_KEYS_FILE` | empty | Any key (or Hugging Face key) enables the LLM path |
| `GRIDWRIGHT_HUGGINGFACE_API_KEYS` / `_FILE` | empty | Fallback provider; also enables the LLM path |
| `GRIDWRIGHT_LLM_MODEL_PLANNER` | `~anthropic/claude-sonnet-latest` | Model for supervisor and specialist loops (`role="planner"`). It must accept images for photo turns |
| `GRIDWRIGHT_LLM_MODEL_FAST` | `openai/gpt-4.1-mini` | Model for thread summaries (`role="fast"`) |
| `GRIDWRIGHT_LLM_MAX_AGENT_STEPS` | `12` | Model calls per agent loop |
| `GRIDWRIGHT_LLM_TIMEOUT_SECONDS`, `GRIDWRIGHT_LLM_MAX_TOKENS`, … | see [15](15-llm-gateway.md) | Gateway behaviour |
| `GRIDWRIGHT_DATABASE_URL` | unset | PostgreSQL thread and attachment stores; otherwise `threads.json` next to `GRIDWRIGHT_WORKSPACE_FILE` |
| `GRIDWRIGHT_EVAL_LLM=1` (env, evals only) | unset | Runs the eval suite against the LLM instead of the rule planner |

Code constants:

- [service.py:40](../../backend/src/gridwright/agents/service.py#L40): `HISTORY_TURNS = 12`, `SUMMARISE_AFTER = 16`,
  `KEEP_RECENT = 6`.
- `tools.MAX_RESULT_CHARS = 6000`.
- `genui.MAX_BLOCKS = 4`.
- `MessageIn.content` max length 4000.
- Frontend: `THREAD_KEY = 'gridplan.thread'`, textarea max height 160 px, `VoiceInput` language `en-IN`.

## 9. Tests

| File | What it covers |
|---|---|
| [backend/tests/unit/test_agents.py](../../backend/tests/unit/test_agents.py) | `TestParsing` (feeder brief and hierarchy parsing); `TestRuleChat.test_conversation` (a full multi-turn rule-planner session: create, validate "it", load flow, event order `thread … tool … done`, delete approval, thread title and message count); `TestLLMChat` with a `ScriptedLLM` (supervisor delegates to the designer, foreign tools rejected, fallback to rules on `DependencyUnavailableError`, summary keeps history ≤ 12); `test_chat_api_streams_sse` (HTTP SSE, `stream=false`, `/chat/status`, 404 on an unknown action, delete) |
| [backend/tests/unit/test_live_progress.py](../../backend/tests/unit/test_live_progress.py) | `test_chat_opens_the_review_at_once_and_narrates_the_reading` (`action` before `progress`, step titles and details); `test_titles_and_summaries_name_what_was_done` (`describe`/`summarise`) |
| [backend/tests/unit/test_attachments.py](../../backend/tests/unit/test_attachments.py) | Photo turns: only the current turn sends `image_url`; the rule planner refuses photos |
| [backend/tests/unit/test_voice_context.py](../../backend/tests/unit/test_voice_context.py) | Screen context: old `UiContext` body still valid, unknown fields dropped, caps, `Screen:` summary (order, 600-character cap); `test_the_agent_sees_the_screen` (the line reaches the supervisor prompt, only `active_feeder` is stored); `test_voice_api.py::test_chat_message_takes_the_screen_context` (HTTP) |
| [backend/tests/evals/test_agent_evals.py](../../backend/tests/evals/test_agent_evals.py) | Golden prompts from `prompt.md` §1.1 with outcome checks (hierarchy, geo feeder with tie, schematic, like-feeder, validate/fix, list, export) |
| [backend/tests/e2e/test_ui.py](../../backend/tests/e2e/test_ui.py) | `test_chat_creates_schematic` checks all six starters, sends a request with Enter, waits for the draft response and verifies that the new feeder opens in Schematic. Upload and history run separately. Each workflow runs on desktop, tablet and phone layouts. |

```bash
cd backend && uv run pytest tests/unit/test_agents.py tests/unit/test_live_progress.py tests/unit/test_attachments.py
cd backend && uv run pytest tests/evals/test_agent_evals.py
cd backend && uv run pytest tests/e2e/test_ui.py -m e2e   # needs Chrome + a built frontend
```

## 10. How to extend or change this flow

**Add a new SSE event type**

1. Emit it with `await ctx.emit({"type": "<new>", ...})` from a tool, `run_step` or the service.
2. Add the type to `ChatEvent['type']` in [models.ts](../../frontend/src/app/core/models.ts).
3. Handle it in `ChatService.onEvent`.
4. Render it, usually in `MessageLoadingComponent` for live state or `AssistantMessageComponent` for stored state.
5. If it must survive a reload, also add a field to `ChatMessage`, both the Pydantic and TS versions. With
   PostgreSQL that also needs a `chat_message` column, an Alembic migration, and updates to `_message_values` and
   `_thread` in `postgres_threads.py`.

**Add a new UI action**

1. Append it in the tool with `ctx.actions.append({...})`, or use `ctx.act(...)` for an immediate one.
2. Extend `UiAction` in `models.ts`.
3. Add a `case` in `WorkspaceStore.applyActions`.

**Add a rule-planner command**

1. Add a branch in `RulePlanner.reply` at the right priority. Order matters: the first match wins.
2. Call tools through `call(...)`, so steps and events are emitted.
3. Add a parsing test in `TestParsing` and a conversation test.

**Change the agent graph** (for example a new node)

1. Edit `ChatService._build_graph` and `TurnState`.
2. Keep `_finalize` as the only place that saves the thread.

**Change context size**

- Edit `HISTORY_TURNS`, `SUMMARISE_AFTER` and `KEEP_RECENT`.
- `test_summary_keeps_context_small` asserts the history window.

**New tool or specialist**

- See [14-agent-tools-and-specialists.md](14-agent-tools-and-specialists.md).
- Add `describe`/`summarise` cases in `narrate.py`, and `LABELS` in `chat.service.ts`.

**Always**

- Update this doc's diagrams and steps and its change history.
- Update the README change log, `docs/agents.md` where relevant.

## 11. Change history

| Date | Change | Files |
|---|---|---|
| 2026-12-20 | Step 4.1.1 rewritten: the mic is voice control, not plain dictation — Command mode (default) routes each utterance through `/api/v1/voice` and applies UI actions, chat messages (with the decision's `model`) or controls; Dictate mode writes live into the draft through `LiveDraft` with every phrase still routed (so "stop dictation" acts); sending ends dictation and drops late results ([22 §4.8](22-frontend-architecture.md), [28](28-voice-control.md)) | frontend/src/app/features/voice/*, features/chat/composer/composer.component.ts |
| 2026-12-20 | The message `context` is the **screen context** (`ScreenContext`, replaces `UiContext` and keeps its two fields; unknown fields ignored, selection capped): `_run_turn` still stores only `active_feeder` and puts `summary()` on `ToolContext.screen`; `_prepare` adds the `Screen: {...}` line (≤ 600 characters) after `Working context`, specialists get it through `_entity_context`, and the common prompt explains it. The browser sends `buildScreenContext(store)` with every message, and a voice command may set `model` for one message ([28](28-voice-control.md)) | backend/src/gridwright/voice/context.py, api/v1/chat.py, agents/service.py, agents/runtime.py, agents/tools.py, agents/prompts.py, frontend core/chat.service.ts |
| 2026-12-17 | Map, overlay and panel actions wait for the end of the turn: streamed `action` events other than `open_sketch` are held and applied with the final message once the answer is shown, each action only once (it was applied twice before) | frontend/src/app/core/chat.service.ts |
| 2026-12-17 | Everything in the chat renders through OpenUI: new browser-built components `Message`, `Text`, `Steps`, `FollowUps`, `Meta`, `Todos`, `Activity` (`genui/chat-library.ts`, `CHAT_SCHEMAS` in `schema.ts`, kept out of the LLM prompt); `genui/chat-program.ts` writes each message's programs (steps + text, the server's cards, planner note + footer + follow-ups) and the running turn's (activity, plan, live steps). Steps look like Claude Code: status mark, type tag (Lookup, Study, Rules, Edit, Specialist...), one-line title, summary; a click opens IN (arguments) / OUT (result, "N more lines" past 6); errors start open; more than 6 steps start collapsed. A specialist's steps sit under its delegation step (live: by order; stored: `steps` on the delegation step, backend `runtime.py`) | frontend/src/app/features/genui/{chat-library,chat-program,schema,library}.ts, genui.css, features/chat/thread/{assistant-message,message-loading}.component.ts, core/models.ts, core/chat.service.ts, backend/src/gridwright/agents/runtime.py |
| 2026-10-11 | ADR 0003: LLM plans through typed tools, deterministic code builds | `agents/*` |
| 2026-10-14 | ADR 0008: chat ported to the OpenUI AgentInterface structure; photo attachments as vision input; stream resolves thread and attachments before the first event | `features/chat/*`, `agents/service.py`, `api/v1/chat.py` |
| 2026-10-19 | Flow documented | — |
| 2026-12-07 | **Built-in planner** as a model choice: `GET /chat/models` always ends with `builtin::planner` (`BUILTIN_PLANNER_OPTION`); `_route` sends that pick to the rule planner without calling any LLM; the yellow "Built-in planner answered" note shows only when it answered as a fallback (`fallback` set) | `agents/service.py`, `api/v1/chat.py`, `features/chat/composer/{model-menu,agent-graph}.component.ts`, `thread/assistant-message.component.ts` |
| 2026-11-13 | Model picker (Auto + configured models, `GET /chat/models`, `MessageIn.model` → `PREFERRED_MODEL`); live continuous dictation added to the draft, with error messages; steps as checkpoints **before** the answer; plain-text specialist summaries; follow-up suggestions for LLM answers (`agents/followups.py`); collapsed Assistant tab shows a spinner while a turn runs and a badge when the answer is unread | `features/chat/composer/*`, `thread/assistant-message.component.ts`, `core/chat.service.ts`, `core/api.service.ts`, `app.ts`, `agents/service.py`, `agents/followups.py`, `agents/narrate.py`, `api/v1/chat.py`, `llm/gateway.py` |
| 2026-11-13 | Composer redesigned like a coding-agent prompt bar: + / mic / agents chip with agent graph popover / running timer / model chip with a searchable grouped menu (provider badges, readable names) / square Send | `features/chat/composer/{composer.component.*,model-menu.component.ts,agent-graph.component.ts}` |
| 2026-11-13 | Turn timing and answering model on each answer (`duration_ms`, `model`, `fallback`) and in the `chat turn` log; planner: "hierarchy overview" → `hierarchy_overview`; substations that cannot be located ask the map to place them (`place_substation` action, click → `PATCH /hierarchy/substation/{code}`); nested notes render as a list | `agents/service.py`, `agents/threads.py`, `agents/rules_planner.py`, `agents/tools.py`, `thread/assistant-message.component.ts`, `core/workspace.store.ts`, `map-view.component.ts`, `map-toolbar.component.ts` |
| 2026-12-13 | Messages starting with "/" and plain greetings go to the built-in planner (no model call): slash commands from `agents/commands.py` run one tool each; follow-up chips come from the latest study's result (`followups.study_followups`, `thread.entities.last_study`) | agents/service.py (`_route`, `_finalize`), agents/rules_planner.py (`_command`), agents/commands.py, agents/followups.py, api/v1/chat.py (`GET /chat/commands`) |
| 2026-12-13 | About commands (/features, /status or /modules, /studies, /scenarios, /overlays, /rules, /tools, /agents, /model, /context, /memory, /examples, /shortcuts, /version) answered from live registries and health checks; /new starts a fresh chat in the browser; /status with a study id checks that study | agents/command_info.py, agents/commands.py, agents/rules_planner.py, frontend features/chat/chat-panel.component.ts |
| 2026-12-26 | Hierarchy words and tool arguments follow the CIM levels (region, sub-region) | agents/rules_planner.py, agents/tools.py, agents/prompts.py |
| 2026-12-28 | `/usage [today \| 7d \| 30d \| all]` (alias `/metrics`): one line of figures and the live usage panel | agents/commands.py, agents/command_info.py, agents/rules_planner.py |
