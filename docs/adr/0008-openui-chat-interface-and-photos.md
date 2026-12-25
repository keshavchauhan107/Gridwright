# 0008. OpenUI chat interface and photo attachments

Status: accepted (2026-10-14)

## Context

ADR 0006 used OpenUI only for the generative UI inside assistant answers. The rest of the chat (history
dropdown, new chat, typing dots, welcome screen, composer) was hand-written markup in one 250-line component,
and users could not send photos.

OpenUI's reference chat is `AgentInterface` in `@openuidev/react-ui`: Sidebar (header, new-chat button,
ThreadList), ThreadHeader, ScrollArea with WelcomeScreen / Messages / MessageLoading (DotMatrixLoader),
ScrollToLatest and Composer. That package and `@openuidev/react-headless` are React-only; the Angular
package `@openuidev/angular-lang` renders OpenUI Lang but has no chat layout. OpenUI's composer has no
attachments.

## Decision

- **Port the AgentInterface structure to Angular** instead of embedding React. `features/chat` is split into
  one component per OpenUI part:
  `sidebar/` (ChatSidebar, ThreadList with skeleton, age groups and delete), `thread/` (ThreadHeader,
  WelcomeScreen with long-variant starters, UserMessage, AssistantMessage, MessageLoading, ApprovalCard),
  `composer/` (Composer, VoiceInput) and `ui/` (DotMatrixLoader ported from OpenUI, Icon, markdown pipe).
  `chat-panel` only composes them, follows the conversation and handles drag and drop.
- Assistant answers keep rendering their generative UI with `<openui-renderer>` (ADR 0006).
- **Photos**: the composer accepts PNG, JPEG, GIF and WebP (picker, paste or drop; at most 4 per message,
  5 MB each). Large photos are scaled to 2000 px in the browser. Each photo is uploaded at once
  (`POST /chat/attachments`) and sent by id with the message (`attachments: [id]`); a message may be a photo
  alone. The server checks type and magic bytes (no SVG).
- **Storage**: `chat_attachment` (bytes plus metadata, `thread_id` set when the message is sent, cascade on
  thread delete; migration `0002_chat_attachments`) and `chat_message.attachments` (metadata). Without a
  database the files go to an `attachments/` folder next to `threads.json`.
- **Model input**: only the current turn's photos are sent to the planner model, as `image_url` content parts
  (data URLs); earlier photos are named in the history (`[Photos: site.png]`) to keep context small. The
  rule-based planner says it cannot read photos.
- The stream request resolves the thread and attachments before the first event, so an unknown id is a 404
  and no empty thread is left behind.

## Consequences

- The planner model must accept images (the default Claude Sonnet does); a text-only model rejects photo turns.
- Uploaded photos that are never sent stay in `chat_attachment` without a thread; a clean-up job is a
  follow-up.
- If OpenUI ships Angular chat components, the ported parts can be replaced one by one; the boundaries match.
