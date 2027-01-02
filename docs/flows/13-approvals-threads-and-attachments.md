# Approvals, threads and attachments

> Part of the [flow docs](README.md). Last verified against the code: 2026-10-19.

## 1. What it does

This doc covers three parts of the chat that sit around a single turn
([12-chat-turn-end-to-end.md](12-chat-turn-end-to-end.md)):

- **Threads.** Every conversation is saved automatically. A thread stores:
  - the full message history, for the UI;
  - a rolling summary plus the last 12 messages, for the LLM;
  - working entities (active feeder, active substation, last route);
  - actions that are waiting for approval.

  The history drawer lists saved chats grouped by age. A chat can be opened, a new chat started, or a chat
  deleted. **Renaming is not implemented.** There is no rename route or button, and the title is set
  automatically from the first message.
- **Approvals (human in the loop).** Destructive tools do not run directly. Today only `delete_feeder` is
  destructive. The tool call creates a *pending action*, and the chat shows an approval card. The tool runs only
  after the user clicks Approve. Cancel discards it.
- **Photo attachments.** The user can pick, paste or drop up to 4 images per message, each at most 5 MB. Each
  image is resized in the browser, uploaded at once, and sent by id with the message. Only the current turn's
  photos go to the vision-capable planner model ([ADR 0008](../adr/0008-openui-chat-interface-and-photos.md)).
  The rule planner cannot read photos.

## 2. Entry points

| Trigger | Where | Calls |
|---|---|---|
| Open the history drawer | [thread-header.component.ts:11](../../frontend/src/app/features/chat/thread/thread-header.component.ts#L11) → `ChatPanelComponent.toggleHistory` | `ThreadListComponent.ngOnInit`, then `ChatService.loadThreads()`, then `GET /api/v1/chat/threads` |
| Click a saved chat | [thread-list.component.ts:30](../../frontend/src/app/features/chat/sidebar/thread-list.component.ts#L30) | `ChatPanelComponent.openThread`, then `ChatService.open(id)`, then `GET /api/v1/chat/threads/{id}` |
| New chat (header "+" or drawer button) | [thread-header.component.ts:18](../../frontend/src/app/features/chat/thread/thread-header.component.ts#L18), [sidebar.component.ts:17](../../frontend/src/app/features/chat/sidebar/sidebar.component.ts#L17) | `ChatService.newChat()`. This is client-side only. The thread is created by the next message (`threads/new/messages`) |
| Delete a chat (trash icon, `confirm()`) | [thread-list.component.ts:84](../../frontend/src/app/features/chat/sidebar/thread-list.component.ts#L84) | `ChatService.deleteThread`, then `DELETE /api/v1/chat/threads/{id}` |
| Page load | `ChatPanelComponent.ngOnInit` | `ChatService.restore()` with the id in `localStorage['gridplan.thread']` |
| Approve / Cancel | [approval-card.component.ts:14](../../frontend/src/app/features/chat/thread/approval-card.component.ts#L14) | `ChatService.decide`, then `POST /api/v1/chat/threads/{id}/actions/{action_id}` `{approve}` |
| Say "confirm" / "yes go ahead" or "reject" (voice, Command mode) | `VoiceController` → `applyDecision` control `confirm` / `reject` ([voice-decision.ts](../../frontend/src/app/features/voice/voice-decision.ts)) | `ChatService.decide` on the **oldest** card in `pending`; with none waiting, an info toast "No action is waiting for your approval" ([22](22-frontend-architecture.md) §4.8). A transcript Gridwright Voice is not sure about (`no_speech_prob` > 0.6 or `avg_logprob` < -1.0) never confirms or rejects: the router returns `none` with "Did you say ...?" and the browser only shows that toast ([28](28-voice-control.md) §4.5) |
| Say "new chat" (voice) | control `new_chat` | `ChatService.newChat()`, as the header "+" |
| Add photos (picker, paste, drop) | [composer.component.ts:131](../../frontend/src/app/features/chat/composer/composer.component.ts#L131) `addFiles`; `ChatPanelComponent.onDrop` | `prepareImage`, then `POST /api/v1/chat/attachments` (multipart) |
| Show a photo | `<img src="/api/v1/chat/attachments/{id}">` in `UserMessageComponent` | `GET /api/v1/chat/attachments/{id}` |
| REST | `POST /api/v1/chat/threads` (create empty), `GET /api/v1/chat/threads?limit=` (1..200, default 50) | [chat.py:55](../../backend/src/gridwright/api/v1/chat.py#L55)–[75](../../backend/src/gridwright/api/v1/chat.py#L75) |

## 3. Flow at a glance

```mermaid
sequenceDiagram
    autonumber
    participant UI as Approval card / Thread list / Composer
    participant CS as ChatService (Angular)
    participant API as chat.py
    participant SVC as agents/service.py ChatService
    participant EX as tools.execute
    participant TS as ThreadStore (Postgres or threads.json)
    participant AS as AttachmentStore (chat_attachment or folder)

    Note over EX: during a turn
    EX->>EX: delete_feeder needs_approval and not ctx.approved
    EX->>TS: (thread.pending.append(PendingAction), saved in _finalize)
    EX-->>CS: SSE approval {action}
    CS->>UI: pending signal shows the ApprovalCard
    UI->>CS: decide(action, true/false)
    CS->>API: POST /chat/threads/{id}/actions/{action_id} {approve}
    API->>SVC: decide(thread_id, action_id, approve)
    SVC->>TS: get(thread_id)
    alt approve
        SVC->>EX: run_step(execute(ctx approved=True))
        EX->>EX: handler runs (hierarchy.delete ...)
    end
    SVC->>TS: save(thread) with "Done: …" / "Cancelled: …" message
    API-->>CS: {thread_id, message, events}
    CS->>CS: messages += message; WorkspaceStore.applyActions

    Note over UI,AS: photo upload
    UI->>UI: prepareImage(file), scaled to 2000 px
    UI->>API: POST /chat/attachments (multipart file)
    API->>AS: put(name, media_type, bytes), validate_image
    API-->>UI: Attachment {id, url, …}
    UI->>API: POST /chat/threads/{id|new}/messages {attachments:[id]}
    API->>SVC: stream(): attachments.link(ids, thread.id)
    SVC->>AS: get(id) to build data URLs for the vision model
```

## 4. Step-by-step walkthrough

### 4.1 Threads

#### Model

[threads.py](../../backend/src/gridwright/agents/threads.py) defines three Pydantic models:

- `ChatMessage` (L27): `id` (12 hex characters), `role`, `content`, `created_at`, `steps`, `actions`,
  `suggestions`, `agent`, `ui`, `attachments`.
- `PendingAction` (L40): `id` (10 hex characters), `tool`, `arguments`, `description`, `created_at`.
- `Thread` (L48): `id` (32 hex characters), `title` (default "New chat"), `created_at`, `updated_at`, `summary`,
  `summarised_until`, `entities`, `messages`, `pending`.

`Thread.brief()` (L59) returns `{id, title, updated_at, messages: count}` for lists and the `thread` SSE event.

`ThreadStore` (L68) is a Protocol with `create`, `get`, `save`, `list` and `delete`. It has two implementations,
and `attach_extensions` picks one ([extensions.py:49](../../backend/src/gridwright/services/extensions.py#L49)):

| Store | When | Storage |
|---|---|---|
| `PostgresThreadStore` ([postgres_threads.py:76](../../backend/src/gridwright/store/postgres_threads.py#L76)) | `GRIDWRIGHT_DATABASE_URL` set | `chat_thread` + `chat_message` |
| `FileThreadStore` ([threads.py:80](../../backend/src/gridwright/agents/threads.py#L80)) | no database | in-memory dict, flushed to `threads.json` next to `GRIDWRIGHT_WORKSPACE_FILE` (default `backend/var/threads.json`) |

#### PostgreSQL store

- **`create`** (L80) inserts a `ChatThreadRow` built by `_thread_values` (L18).
- **`get`** (L101) loads the thread row and its messages. `_messages` (L86) runs one query ordered by
  `(thread_id, seq)`. `_thread` (L48) maps the rows back to models. A missing row raises `NotFoundError`, which
  gives 404.
- **`save(thread, touch=True)`** (L109) runs in one transaction:
  1. It sets `updated_at = now` unless `touch=False`. The file-to-database migration
     ([file_migration.py:49](../../backend/src/gridwright/services/file_migration.py#L49)) passes `touch=False` to
     keep the original timestamps.
  2. It upserts the thread row with `INSERT … ON CONFLICT (id) DO UPDATE`.
  3. It upserts **every** message by `(thread_id, seq)`, where `seq` is the list index. Rows are sent in batches
     of 1000 to stay below the driver's bind-parameter limit.
  4. It deletes rows with `seq >= len(messages)`, so a thread that got shorter loses its extra rows.

  Every save rewrites the whole thread. Messages have no other identity in the table than their position.
- **`list(limit)`** (L135) orders threads by `updated_at desc`. It loads **all messages** of those threads, and
  the route then reduces each thread to `brief()`.
- **`delete`** (L149) deletes the thread row. The foreign keys with `ondelete="CASCADE"` remove its
  `chat_message` and `chat_attachment` rows. If no row was deleted, it raises `NotFoundError`.
- **`count`** (L145) is used by tests and the migration.

#### File store

- `FileThreadStore` loads `threads.json` once at start. An unreadable file becomes an empty dict.
- `get` returns a deep copy. `save` stores a deep copy under an `asyncio.Lock`.
- `_flush` rewrites the whole JSON file atomically: it writes `.tmp` and then calls `os.replace`, inside
  `asyncio.to_thread`. With `path=None` (tests) nothing is written.

#### Lifecycle during a turn

See [doc 12 §4.4–4.7](12-chat-turn-end-to-end.md#44-backend-starting-the-turn-chatservicestream-and-_run_turn).

1. `ChatService.stream` calls `get` or `create`.
2. `_run_turn` copies the UI's `active_feeder` into `entities`.
3. `_prepare` appends the user message and sets the title. The title is the first 60 characters of the text, or
   the first photo's name, while it is still "New chat".
4. Tools change `entities`:
   - `ctx.focus` sets `active_feeder`.
   - `create_hierarchy_element` and `create_feeder` set `active_substation`.
   - `plan_route` sets `last_route = {ref, coordinates[:2000], distance_m}`.
   - `delete_feeder` removes `active_feeder`.
5. `_finalize` appends the answer, runs `_maybe_summarise`, and calls `save` **once**.

#### Context window: rolling summary and the last 12 messages

`ChatService` constants are at [service.py:40](../../backend/src/gridwright/agents/service.py#L40).

- `_history` sends at most `HISTORY_TURNS = 12` messages after `summarised_until`.
- When more than `SUMMARISE_AFTER = 16` messages are unsummarised, `_maybe_summarise` folds all but the last
  `KEEP_RECENT = 6` into `thread.summary` and moves `summarised_until`. It uses the `fast` LLM with the
  `SUMMARISE` prompt, or an extractive fallback. The summary is capped at 6000 characters.
- `_prepare` passes the summary to the model as "Conversation so far:".
- It passes the entities, without `last_route`, as "Working context:".
- Specialists get the entities through `runtime._entity_context`, with `last_route` reduced to `last_route_ref`.
- The full history stays in the store for the UI. Only the model's view is trimmed.

#### Frontend

- **`ChatService`** ([chat.service.ts](../../frontend/src/app/core/chat.service.ts)):
  - `loadThreads` (L52) fills the `threads` signal. It falls back to `[]` on error and sets `threadsLoading`.
  - `open(id)` (L72) calls `setThread(id)`, clears `messages`, and calls `restore()`.
  - `restore` (L35) does the following:
    1. Sets `opening`, which makes the panel show the dot-matrix loader.
    2. Loads the thread.
    3. Sets `messages` and `pending`.
    4. Re-applies the last `focus_feeder` action of the history.
    5. Calls `newChat()` on error.
  - `newChat` (L78) aborts any running stream and clears the thread id (and its `localStorage` entry),
    `messages`, `pending`, `todos` and `liveSteps`.
  - `deleteThread` (L61) does the following:
    1. Calls `DELETE`. On failure it shows the toast "The chat could not be deleted".
    2. Removes the row from `threads`.
    3. Calls `newChat()` if the deleted thread was open.
- **Components:**
  - `ChatSidebarComponent` ([sidebar.component.ts](../../frontend/src/app/features/chat/sidebar/sidebar.component.ts))
    is a drawer with a header, a close button (Escape also closes it), a New chat button and the thread list.
  - `ThreadListComponent` ([thread-list.component.ts](../../frontend/src/app/features/chat/sidebar/thread-list.component.ts)):
    - It loads threads on init.
    - It shows a shimmer skeleton while `threadsLoading` is true and the list is empty.
    - Its `groups` computed (L64) sorts threads into Today, Yesterday, Previous 7 days and Older by `updated_at`.
    - The open thread's row is highlighted.
  - `ChatPanelComponent.submit` reloads the list after every turn. Titles and order therefore stay current.

### 4.2 Approval of destructive tools

1. **Marking a tool.** The `@tool(..., needs_approval=True)` decorator sets the flag. `delete_feeder` is the only
   tool with it today ([tools.py:774](../../backend/src/gridwright/agents/tools.py#L774)). Both the supervisor's
   tool list and the rule planner can reach it.
2. **Interception.** `execute` ([tools.py:147](../../backend/src/gridwright/agents/tools.py#L147)) handles the call
   when `spec.needs_approval and not ctx.approved`:
   - It creates `PendingAction(tool, arguments=validated args (JSON), description=describe(tool, args))`. The
     description is a plain sentence such as "Deleting GTB ONE".
   - It appends the action to `ctx.thread.pending`.
   - It emits `{"type":"approval","action":{…}}`.
   - It returns `{"status":"awaiting_approval","action_id","message":"Ask the user to approve this action in the chat panel before it runs."}`.

   `summarise` turns that result into the step summary "Waiting for your approval". `UiBuilder.from_tool` skips
   it.
3. **Reply.**
   - The LLM supervisor's prompt says: "Destructive actions (delete) need the user's approval: call the tool,
     then tell the user to approve."
   - The rule planner answers with a fixed sentence: "Deleting a feeder cannot be undone. Approve the action in
     the card below to continue." ([rules_planner.py:375](../../backend/src/gridwright/agents/rules_planner.py#L375)).
   - `_finalize` saves the thread, so the action lands in `chat_thread.pending` (JSONB) or `threads.json`.
4. **Card.**
   - `ChatService.onEvent('approval')` appends the action to the `pending` signal.
   - The panel template renders one `ApprovalCardComponent` per pending action, after the messages
     ([chat-panel.component.html:36](../../frontend/src/app/features/chat/chat-panel.component.html#L36)).
   - The card shows "Approval needed", the description, a red **Approve** button and a **Cancel** button. Its
     host has `role="alert"`.
   - After a reload, `restore()` fills `pending` from `thread.pending`, so the card comes back.
5. **Decision (frontend).** `ChatService.decide` ([chat.service.ts:122](../../frontend/src/app/core/chat.service.ts#L122)):
   1. Returns if there is no thread id.
   2. Removes the card optimistically.
   3. POSTs `{approve}`.
   4. Appends the returned `message` and runs `store.applyActions(message.actions)`. After a delete this is
      `refresh_hierarchy`.
   5. On an HTTP error it pushes a local assistant bubble with `err.error.detail`, which is the problem-details
      text.
6. **Route.** `decide` ([chat.py:125](../../backend/src/gridwright/api/v1/chat.py#L125)) validates the body
   `Decision {approve: bool}` and calls `ChatService.decide`.
7. **Execution.** `ChatService.decide` ([service.py:299](../../backend/src/gridwright/agents/service.py#L299)):
   1. Loads the thread and finds the action by id. An unknown id raises `NotFoundError` (404).
   2. Removes the action from `thread.pending`, whatever the decision.
   3. **Approve:**
      - Builds a fresh `ToolContext(approved=True)`. Its `emit` collects events in a list.
      - Runs `run_step(ctx, "supervisor", action.tool, action.arguments, execute(...))`. The `approved=True`
        flag skips the interception, so the handler runs. For `delete_feeder` that is
        `hierarchy.delete(FEEDER, code)`, `entities.pop("active_feeder")` and a `refresh_hierarchy` action.
      - The message is `"Done: <description>."` or `"The action failed: <error>"`. It carries `actions`, `ui`
        (cards built from the result, if any) and the single `step`.
   4. **Reject:** the message is `"Cancelled: <description>."`.
   5. Appends the message and saves the thread.
   6. Returns `{thread_id, message, events}`. This is plain JSON, not SSE. The frontend ignores `events`.

   The approved call does **not** trigger a knowledge rebuild (`changed_feeders` is not consulted here).

```mermaid
stateDiagram-v2
    [*] --> Pending: execute() on needs_approval tool
    Pending --> Pending: page reload (restored from thread.pending)
    Pending --> Executed: POST approve=true
    Pending --> Cancelled: POST approve=false
    Executed --> [*]: "Done: …" or "The action failed: …"
    Cancelled --> [*]: "Cancelled: …"
```

### 4.3 Photo attachments

#### Client-side preparation

[image.ts](../../frontend/src/app/core/image.ts) and
[composer.component.ts](../../frontend/src/app/features/chat/composer/composer.component.ts).

1. **`addFiles`** (L131):
   - It rejects types outside `IMAGE_TYPES` (`image/png`, `image/jpeg`, `image/gif`, `image/webp`) through the
     `rejected` output, which becomes an error toast in the panel.
   - It stops at `MAX_PHOTOS = 4`.
   - It starts `upload(file)` for each accepted file. The photo button is disabled at 4 photos.
2. **`upload`** (L192):
   1. Adds a `PendingPhoto {status:'uploading', preview: objectURL}`.
   2. Calls `prepareImage(file)` (image.ts L13):
      - A GIF is returned unchanged, to keep animation.
      - If `createImageBitmap` fails, the original is returned and the server reports the problem.
      - `scale = min(1, 2000 / longest side)`. When `scale == 1` and the file is ≤ 2.5 MB, the original is
        returned.
      - Otherwise the image is drawn on a canvas and re-encoded. A PNG stays PNG, which keeps drawings sharp.
        Everything else becomes JPEG at quality 0.88.
      - The re-encoded blob is used only if it is smaller than the original.
   3. Rejects the result if it is still larger than 5 MB.
   4. Calls `ApiService.uploadAttachment(blob, uploadName(file, blob))`
      ([api.service.ts:95](../../frontend/src/app/core/api.service.ts#L95)). This is `FormData` with the field
      `file`. `uploadName` changes the extension to `.jpg` when the type changed.
   5. On success the status becomes `ready` with the returned `Attachment`. On failure it becomes `error` and the
      detail is shown.

#### Server-side upload

3. **`upload_attachment`** ([chat.py:78](../../backend/src/gridwright/api/v1/chat.py#L78)):
   - It reads at most `MAX_IMAGE_BYTES + 1` bytes and rejects anything larger with 422 "Images may be at most 5 MB".
   - It calls `attachments.put(filename or "photo", content_type, data)` and returns
     `attachment.model_dump(mode="json")` with status 201. The dump includes the computed `url`.
4. **`validate_image`** ([attachments.py:51](../../backend/src/gridwright/agents/attachments.py#L51)) checks four
   things:
   - The declared type must be in `_SIGNATURES`. SVG and anything else are rejected.
   - The data must not be empty.
   - The size must be ≤ 5 MB.
   - The bytes must start with the type's magic number. WebP also needs `WEBP` at bytes 8–12.

   Every failure raises `ValidationFailedError` (422).
5. **`put`** works the same way in both stores (`name[:200]`, a new 32-hex id):
   - `PostgresAttachmentStore.put` ([postgres_attachments.py:24](../../backend/src/gridwright/store/postgres_attachments.py#L24))
     inserts a `chat_attachment` row with `thread_id = NULL` and the bytes in `data`.
   - `FileAttachmentStore.put` ([attachments.py:85](../../backend/src/gridwright/agents/attachments.py#L85)) writes
     `<root>/<id>` (bytes) and `<root>/<id>.json` (metadata). The root is `attachments/` next to the workspace
     file. With `root=None` it keeps everything in memory.

#### Sending

6. `ComposerComponent.submit` sends the `ready` attachments. `ChatService.send` adds them to the optimistic user
   message and sends their ids in `body.attachments`.
7. **Linking.** `ChatService.stream` calls `attachments.link(ids, thread.id)` before the stream starts.
   - The PostgreSQL version ([postgres_attachments.py:38](../../backend/src/gridwright/store/postgres_attachments.py#L38)):
     1. Selects only the metadata columns, not the bytes.
     2. Raises `NotFoundError` for the first missing id.
     3. Runs `UPDATE chat_attachment SET thread_id = :thread`.
     4. Returns the `Attachment`s in the requested order.
   - The file version only checks that each id exists (`get`).
   - A missing id gives 404, and a thread that was just created for this request is deleted again.
8. **Vision input.**
   - `_prepare` stores the `Attachment` metadata on the user `ChatMessage`. It then reads each photo's bytes
     (`attachments.get`) and turns them into `data:<type>;base64,…` URLs (`data_url`).
   - `_history` sends them as `image_url` parts on the **latest** message only. Older photo messages are only
     named, for example `"What is this?\n[Photos: pole.png]"`.
   - The planner model must accept images. See [15-llm-gateway.md](15-llm-gateway.md).
   - Without an LLM, the rule planner's answer starts with `PHOTOS_NEED_LLM`.
   - A hand-drawn SLD photo is handled by the `import_sld_sketch` tool. See [21](21-sld-sketch-import.md).
9. **Display.** `UserMessageComponent` shows thumbnails from `attachment.url`. A single photo is shown larger,
   and each thumbnail opens the full image in a new tab.
10. **Serving.** `get_attachment` ([chat.py:90](../../backend/src/gridwright/api/v1/chat.py#L90)) returns the
    bytes with the stored media type, `Cache-Control: private, max-age=31536000, immutable` and
    `X-Content-Type-Options: nosniff`. `FileAttachmentStore.get` accepts only 32-character alphanumeric ids
    before it touches the disk. That blocks path traversal.

## 5. Data contracts

### REST

| Method & path | Request | Response |
|---|---|---|
| `GET /chat/threads?limit=50` | — | `[{"id","title","updated_at","messages"}]` sorted by `updated_at` desc |
| `POST /chat/threads` | — | 201 `brief()` of an empty "New chat" |
| `GET /chat/threads/{id}` | — | Full `Thread`: `id, title, created_at, updated_at, summary, summarised_until, entities, messages[], pending[]` |
| `DELETE /chat/threads/{id}` | — | `{"deleted": "<id>"}` or 404 |
| `POST /chat/threads/{id}/actions/{action_id}` | `{"approve": true}` | `{"thread_id", "message": ChatMessage, "events": [...]}` |
| `POST /chat/attachments` | multipart `file` | 201 `Attachment` |
| `GET /chat/attachments/{id}` | — | raw image bytes |

Example approval result:

```json
{"thread_id": "9f2c…",
 "message": {"id": "71be0c2a9d10", "role": "assistant", "content": "Done: Deleting GTB ONE.",
             "steps": [{"agent": "supervisor", "tool": "delete_feeder", "args": {"feeder": "GTB ONE"},
                        "status": "done", "title": "Deleting GTB ONE", "summary": "Done", "details": []}],
             "actions": [{"type": "refresh_hierarchy"}], "suggestions": [], "agent": null, "ui": [], "attachments": []},
 "events": [{"type": "tool", "status": "running", "...": "..."}, {"type": "tool", "status": "done", "...": "..."}]}
```

Example `Attachment` ([attachments.py:38](../../backend/src/gridwright/agents/attachments.py#L38); TS
[models.ts:94](../../frontend/src/app/core/models.ts#L94)):

```json
{"id": "5d0c3e0f8b2a4f6e9a1c7b3d2e4f6a8b", "name": "site.jpg", "media_type": "image/jpeg", "size": 812345,
 "created_at": "2026-10-19T08:10:00+00:00", "url": "/api/v1/chat/attachments/5d0c3e0f8b2a4f6e9a1c7b3d2e4f6a8b"}
```

`PendingAction` (TS [models.ts:110](../../frontend/src/app/core/models.ts#L110)):
`{"id":"a1b2c3d4e5","tool":"delete_feeder","arguments":{"feeder":"GTB ONE"},"description":"Deleting GTB ONE","created_at":"…"}`

### Tables ([db/models.py:258](../../backend/src/gridwright/db/models.py#L258))

| Table | Columns | Notes |
|---|---|---|
| `chat_thread` | `id` PK, `title`, `created_at`, `updated_at` (indexed), `summary`, `summarised_until`, `entities` JSONB, `pending` JSONB | Migration `0001_initial` |
| `chat_message` | PK `(thread_id, seq)`, `id`, `role`, `content`, `created_at`, `agent`, `steps`, `actions`, `suggestions`, `ui` (JSONB), `attachments` JSONB (default `[]`) | FK → `chat_thread` `ON DELETE CASCADE`; `attachments` added in `0002_chat_attachments` |
| `chat_attachment` | `id` PK, `thread_id` (nullable, indexed), `name`, `media_type`, `size`, `data` bytea, `created_at` | FK → `chat_thread` `ON DELETE CASCADE`; migration `0002_chat_attachments` |

Without a database, the same data lives in `var/threads.json` (`{"threads":[Thread…]}`) and
`var/attachments/<id>` + `<id>.json`.

## 6. State, persistence and side effects

| Where | What |
|---|---|
| `chat_thread.pending` / `Thread.pending` | Pending approvals, until a decision |
| `chat_thread.summary`, `summarised_until` | Rolling summary for the LLM |
| `chat_thread.entities` | `active_feeder`, `active_substation`, `last_route` (≤ 2000 coordinates) |
| `chat_attachment` | Image bytes. `thread_id` is set when the message is sent. Rows are deleted with their thread |
| Angular `ChatService` | `threadId` (+ `localStorage['gridplan.thread']`), `threads`, `threadsLoading`, `opening`, `pending` |
| Composer | `photos` signal (`PendingPhoto[]` with object URLs, revoked on send, remove and destroy) |
| Network | An approved `delete_feeder` deletes the feeder through the hierarchy service (see [04](04-hierarchy-management.md)) |

## 7. Errors, edge cases and fallbacks

| Case | Behaviour |
|---|---|
| Unknown thread on GET, DELETE or decide | `NotFoundError`, 404 problem JSON |
| Unknown or already decided action id | 404 `No pending action '<id>'` |
| Approved tool fails | The tool returns `{error}`, the message is "The action failed: …", the step status is `error`. The action is still removed from `pending` |
| Decide request fails in the browser | The card is already removed. A local bubble shows the error. A reload restores the card if the server still has the action |
| Unsupported type, bad magic bytes, empty or over 5 MB photo | 422 `ValidationFailedError`. The composer marks the thumbnail red and shows a toast |
| Client checks | Not an image type, or a 5th photo, gives a toast and no upload. Sending is blocked while any photo is uploading |
| Unknown attachment id in a message | 404 before streaming. A thread created for that request is deleted again |
| Photos uploaded but never sent | They stay in `chat_attachment` with `thread_id = NULL`, or in the folder. No clean-up job exists yet (ADR 0008) |
| Thread deleted, file store | Thread removed from JSON. Its attachment files stay in `attachments/` (no cascade) |
| Two turns on the same thread at once | No locking. Each turn saves its own copy, so the last save wins. The UI prevents it within a tab (`streaming` guard) |
| `threads.json` unreadable at start | Ignored; an empty store is used |
| Rename a thread | Not supported. The title comes from the first message |

## 8. Configuration

| Setting / constant | Default | Effect |
|---|---|---|
| `GRIDWRIGHT_DATABASE_URL` | unset | Selects the PostgreSQL thread and attachment stores |
| `GRIDWRIGHT_DATABASE_SCHEMA` | `gridplan` | Schema of the chat tables |
| `GRIDWRIGHT_WORKSPACE_FILE` | `backend/var/workspace.nahb` | Without a database, `threads.json` and `attachments/` are created next to it |
| `GRIDWRIGHT_LLM_MODEL_PLANNER` | `~anthropic/claude-sonnet-latest` | Must be vision-capable for photo turns |
| `GRIDWRIGHT_LLM_MODEL_FAST` | `openai/gpt-4.1-mini` | Writes thread summaries |
| `MAX_IMAGE_BYTES` / `MAX_PER_MESSAGE` | 5 MB / 4 | [attachments.py:23](../../backend/src/gridwright/agents/attachments.py#L23). Mirrored by `MAX_IMAGE_BYTES` / `MAX_PHOTOS` in [image.ts](../../frontend/src/app/core/image.ts) |
| `MAX_SIDE` (frontend) | 2000 px | Longest side after resizing |
| `HISTORY_TURNS` / `SUMMARISE_AFTER` / `KEEP_RECENT` | 12 / 16 / 6 | Context window ([service.py:40](../../backend/src/gridwright/agents/service.py#L40)) |
| `GET /chat/threads?limit` | 50 (1–200) | Size of the history list |

## 9. Tests

| File | Covers |
|---|---|
| [backend/tests/unit/test_attachments.py](../../backend/tests/unit/test_attachments.py) | `TestValidation` (accepted types, rejected SVG and bad bytes); file store round trip; `TestPhotoTurns` (only the current turn carries `image_url`, older photos are named, the rule planner refuses photos and the title comes from the photo name); `test_attachment_api` (upload 201, serve, 422 for SVG and empty messages, 404 for an unknown attachment with no thread left behind, photo-only message) |
| [backend/tests/unit/test_agents.py](../../backend/tests/unit/test_agents.py) | `test_conversation`: delete leads to an `approval` event, then `decide(..., True)` gives "Done…" and the feeder is gone; title and message count. `test_summary_keeps_context_small`. `test_chat_api_streams_sse`: thread list and get, 404 on an unknown action, DELETE |
| [backend/tests/integration/test_postgres.py](../../backend/tests/integration/test_postgres.py) | `test_threads_in_database` (save, reload, shrinking a thread removes rows, list, delete); `test_chat_photos_in_database` (put, link, missing id, cascade on delete). Needs `GRIDWRIGHT_TEST_DATABASE_URL` |
| [backend/tests/e2e/test_ui.py](../../backend/tests/e2e/test_ui.py) | `test_chat_photo_upload` sends a photo from an empty chat and checks the image in the message. `test_chat_history_and_new_chat` opens a saved conversation created through the API, verifies its selection and starts a new chat. Both run on desktop, tablet and phone layouts. |

```bash
cd backend && uv run pytest tests/unit/test_attachments.py tests/unit/test_agents.py
cd backend && uv run pytest tests/integration/test_postgres.py -m database
cd backend && uv run pytest tests/e2e/test_ui.py -m e2e
```

## 10. How to extend or change this flow

**Make another tool require approval**

1. Pass `needs_approval=True` in its `@tool(...)` decorator.
2. Add a `describe` case in [narrate.py](../../backend/src/gridwright/agents/narrate.py). The approval card shows
   that text.
3. Make sure the supervisor or specialist prompt tells the model to ask for approval.
4. If the rule planner can call the tool, give it a clear "approve in the card" reply.
5. If the tool changes feeders, consider calling `_refresh_knowledge` in `ChatService.decide` as well. Today only
   turns trigger it.

**Add thread rename**

1. Add `PATCH /chat/threads/{id}` with a `{title}` body in `api/v1/chat.py`. It should load the thread with
   `threads.get`, set the title and call `save`.
2. Add `ApiService.renameThread` and a `ChatService.renameThread` that updates the `threads` signal.
3. Add an edit control to `ThreadListComponent`.
4. Add tests in `test_agents.py`.

**Add a thread field**

1. Add the field to `Thread` (Pydantic) and the TS `Thread` interface.
2. Add the column to `ChatThreadRow` with an Alembic migration.
3. Map it in `_thread_values` and `_thread`.
4. `FileThreadStore` needs no change, because it serialises the model.

**Accept a new image type**

1. Add its magic bytes to `_SIGNATURES`.
2. Add it to `IMAGE_TYPES` in `image.ts`.
3. Check that the vision model accepts it.

**Clean up orphan attachments**

- A job that deletes `chat_attachment` rows with `thread_id IS NULL` older than N hours. This is still an open
  follow-up in ADR 0008.

**Always**

- Update this doc and its change history.
- Update the README change log, `docs/data-model.md` (tables).

## 11. Change history

| Date | Change | Files |
|---|---|---|
| 2026-12-20 | Confidence gate on spoken approvals: a low-confidence Gridwright Voice transcript (`no_speech_prob` > `GRIDWRIGHT_VOICE_NO_SPEECH_MAX` 0.6 or `avg_logprob` < `GRIDWRIGHT_VOICE_LOGPROB_MIN` -1.0) cannot confirm, reject or cancel — the router answers `none` with "Did you say ...?" and the browser shows an info toast; the control examples are also kept out of the recogniser's prompt ([28](28-voice-control.md) §4.5) | backend/src/gridwright/voice/{router,stream,models}.py, frontend/src/app/features/voice/voice-decision.ts |
| 2026-12-20 | Voice entry points: the spoken controls `confirm` / `reject` decide the oldest pending approval through `ChatService.decide`, `new_chat` starts a new conversation (Gridwright Voice, [voice-control.md](../voice-control.md)) | frontend/src/app/features/voice/{voice-decision,voice-controller}.ts |
| 2026-12-12 | Second tool behind approval: `apply_study_recommendation`; after approval `decide` answers with what was applied and the new power flow | agents/service.py, agents/tools.py |
| 2026-10-14 | Photo attachments: `chat_attachment` table and `chat_message.attachments` (migration `0002_chat_attachments`), upload and serve routes, vision parts for the current turn, OpenUI-style sidebar and thread list (ADR 0008) | `agents/attachments.py`, `store/postgres_attachments.py`, `api/v1/chat.py`, `features/chat/*`, `core/image.ts` |
| 2026-10-19 | Flow documented | — |
