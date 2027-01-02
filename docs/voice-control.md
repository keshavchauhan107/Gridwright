# Voice control (Gridwright Voice)

Status: design accepted 2026-12-20 (ADR 0014). **V1 built 2026-12-20** (`gridwright-voice/`, `gridwright.voice`,
`features/voice/`) and **verified the same day** with a live end-to-end test (service, backend proxy and a headless
browser with a fake microphone; numbers in section 8 and in `docs/flows/28-voice-control.md` section 9). A
cross-part review of the three builds led to the fixes F1–F10 recorded in the change history; this page describes
the behaviour with those fixes.

> **V4 accepted (2026-12-25):** an LLM voice agent in front of every spoken request, with this page's
> catalogue as the fallback. See [voice-agent.md](voice-agent.md) and ADR 0016; V4.1 (gateway), V4.2 (the agent for app
> control), V4.3 (drawing by voice), V4.4 (questions about the network, a look at the screen), V4.5 (the camera) and V4.6 (a spoken conversation) are built.

You can drive Gridwright by speaking: navigate the app, draw the network, start studies and ask
questions. This page is the single source of truth for the design. The contracts in sections 4–7 are binding for
`gridwright-voice/`, `backend/src/gridwright/voice/` and `frontend/src/app/features/voice/`.

## 1. Names

| What | Name |
|---|---|
| Product name (UI, docs) | **Gridwright Voice** |
| Speech service folder | `gridwright-voice/` (standalone project, like `gridwright-study/` and `gridwright-vision/`) |
| Python package, CLI | `gridwright_voice` |
| Service env prefix | `GRIDWRIGHT_VOICE_` |
| Service HTTP port | **8096** (main app 8010, gridwright-vision 8090, gridwright-study 8095) |
| Service virtualenv | `~/.venvs/gridwright-voice` (outside OneDrive) |
| Main-app settings | `GRIDWRIGHT_VOICE_URL`, `GRIDWRIGHT_VOICE_API_KEY`, `GRIDWRIGHT_VOICE_TIMEOUT_SECONDS` (5), `GRIDWRIGHT_VOICE_LANGUAGE`, `GRIDWRIGHT_VOICE_NO_SPEECH_MAX` (0.6), `GRIDWRIGHT_VOICE_LOGPROB_MIN` (-1.0) |
| Main-app module | `gridwright.voice` (catalogue, screen context, router, WebSocket proxy) |
| Main-app API | `/api/v1/voice/*` |
| Frontend feature | `frontend/src/app/features/voice/` |
| Start scripts | `start.ps1` starts Gridwright Voice on 8096 (optional, `-NoVoice` / `-VoicePort`); `stop.ps1 -Ports` covers 8096 |

Alternatives that were considered are listed in `gridwright-voice/docs/service-names.md`.

## 2. How the agent knows what is on screen

A spoken utterance never reaches an agent alone. With every utterance, and with every typed chat message too, the
browser sends a **screen context**: a structured snapshot built from `WorkspaceStore` signals. It isn't a screenshot.
That snapshot is how the agent resolves "this feeder", "it", "here", "the selected breaker" or "show its voltages".

Why structured state instead of a screenshot: it's exact (ids rather than pixels), small (about 1 kB rather than 1 MB
of image tokens), free (no vision model) and fast. It also works with the built-in rule planner, which has no model
at all. A screenshot can be added later for "what is this?" questions about pixels, but it's never required.

The backend:

- stores `active_feeder` in thread entities, as it does today;
- adds a compact `Screen: …` line to the agent's working context. This is one line of JSON keys in a fixed order,
  with lists capped and empty fields dropped;
- uses it in the voice router to fill slots ("run a load flow" → the active feeder; "zoom to it" → the selection).

## 3. Architecture

```
Browser (Angular)                       Main backend :8010 (gridwright)                 Gridwright Voice :8096 (gridwright_voice)
──────────────────                      ─────────────────────────────                 ─────────────────────────────
mic → AudioWorklet → 16 kHz PCM16 ──WS /api/v1/voice/stream──► proxy ──WS /v1/stream──► Silero VAD → faster-whisper
screen context (on change) ────────►    │                                                │ partial / final text
                                        │ ◄──────────────────────────────────────────────┘ (+ avg_logprob, no_speech_prob)
                                        ▼
                               VoiceRouter(text, screen context, confidence)
                                 Tier 1  catalogue match (deterministic, ~0.1 ms)
                                 Tier 2  small LLM picks a catalogue command   (only when Tier 1 misses)
                                 Tier 3  forward to chat (rule planner or LLM agent, existing)
                                 gate    an unreliable final may not confirm, cancel or chat (section 6)
                                        │
◄── {type:"final", text, decision} ─────┘
apply decision:
  ui       → store.applyActions(actions)               (navigation, views, panels, zoom, overlays)
  chat     → chat.send(text, model)                    (drawing, studies, questions → existing agents and tools)
  control  → stop / cancel / confirm / reject approval
  dictate  → append to the composer, don't send
  none     → nothing; with `say` ("Did you say ...?") an info toast
```

**Tier 2** (`gridwright.voice.intent`, built 2026-12-21). What Tier 1's patterns do not match ("close the chatbot panel",
"get rid of the toolbar", "take me to ashbrook eighty two sixty one") goes to the fast model with the screen summary
and the catalogue (ids, two examples each, slot value lists). It answers strict JSON: one command id from an enum, or
`chat` / `none`, and raw slot values. The command's own actions are used, never the model's; every slot value goes
through the Tier 1 resolvers (an unknown feeder or panel sends the sentence to the chat); `control.confirm` and
`control.reject` are never offered; the confidence gate applies afterwards; sentences over
`GRIDWRIGHT_VOICE_INTENT_MAX_WORDS` (25) skip it; a slow (`GRIDWRIGHT_VOICE_INTENT_TIMEOUT_SECONDS`, 6 s), unreachable
or unreadable answer leaves the decision at Tier 3. `GRIDWRIGHT_VOICE_INTENT_MODEL=false` turns it off. A Tier 2
decision has `tier: 2`; same words and screen can give a different command on another run, unlike Tier 1.

Fallback: when `GRIDWRIGHT_VOICE_URL` is unset or the service is down, the browser uses the Web Speech API that it
already has (`composer/voice-input.ts`). On a final result it calls `POST /api/v1/voice/route` with the text and the
screen context. Either way, the decision and how it's applied are identical. `GET /api/v1/voice/status` tells the
browser which engine to use and, when Gridwright Voice is configured but cannot be used, why (`error`: the model is still
loading, or the service rejected the app's API key), so the toast says so before browser speech takes over.

Rules:

1. **Gridwright Voice only does speech.** It turns audio into text (and, from V3, text into audio). It has no language model,
   no knowledge of grids and no imports from `gridwright`. What it may expect to hear (`prompt`) is sent by the main
   app at the start of each stream.
2. **The main app decides what a sentence means.** The catalogue, the screen context, the router and the tool calls
   all live in `gridwright.voice`, because they need tools, threads, approvals, undo and the database.
3. **Deterministic first.** Most spoken commands are matched by the catalogue. An LLM is used only when the catalogue
   can't match: the user's local CPU model runs at about 3 tokens/s, and remote keys can run out of credit.
4. **Mutations go through the chat turn.** Drawing, editing and studies are sent to the existing chat pipeline, so
   they get steps, approvals, undo, validation and history for free. Voice never calls a mutating tool directly.
5. **The browser talks only to the main app.** One origin, one place for auth, no cross-origin setup.
6. **Nothing is guessed, and nothing unreliable mutates.** An unresolved slot goes to the chat (the agent asks); a
   final whose confidence is low may still navigate or be typed, but never confirms, cancels or starts a chat turn.

## 4. Screen context contract (`ScreenContext`)

Sent as `context` on `POST /api/v1/chat/threads/{id}/messages` (this replaces the old `UiContext`, whose two fields
it keeps) and on every voice route and stream. All fields are optional. The backend accepts unknown fields and
drops them (`extra="ignore"`). Lists are capped as noted.

```jsonc
{
  "view": "geo" | "schematic",
  "active_feeder": "ASHB_11KV_008261",          // max 64 chars
  "active_feeder_name": "Ashbrook 8261",        // max 120
  "selection": [{ "type": "breaker", "id": "BRK-1", "label": "BRK-1" }],   // max 50 items
  "selected": { "type": "fuse", "id": "FU-3" },   // device whose properties panel is open
  "panels": {                                     // what is open right now
    "chat": true, "drawer": true, "drawer_tab": "hierarchy" | "layers" | "...",
    "search": false, "properties": false, "findings": 3, "sketch_job": null,
    "map_toolbar": true, "sld_strip": false, "help": false
  },
  "map": { "center": [77.21, 28.61], "zoom": 14.2, "bbox": [77.1, 28.5, 77.3, 28.7] },
  "sld": { "open": false, "has_selection": false, "status": "saved" },
  "tool": "breaker",                              // active drawing/placing tool id, if any
  "overlay": { "study_id": "st_123", "name": "voltage" },
  "last_study_id": "st_123",
  "camera": "on" | "off",                         // V4.5
  "draw_cursor": { "element_id": "BRK-1", "direction": "down" }   // V2: drawing by voice
}
```

Backend model: `gridwright.voice.context.ScreenContext` (pydantic v2). Frontend builder:
`features/voice/screen-context.ts` → `buildScreenContext(store): ScreenContext`, used by `chat.service.ts` for every
message and by the voice service for every utterance.

**Which fields the browser fills depends on the view** (so a slot resolver or a test must not expect `map` or `sld`
in both views):

| Field | Present when | Notes |
|---|---|---|
| `selection` | a device is selected, or (Schematic view only) the SLD editor has a selection | the selected device plus the SLD selection, deduplicated by `type:id`, at most 50 |
| `selected` | the properties panel's device | |
| `panels.properties` | `true` only while the drawer shows the Properties tab for a selected device | |
| `panels.map_toolbar` | always | the toolbar at the bottom of the map and of the diagram; `false` while it is folded into its "Tools" tab |
| `panels.sld_strip` | Schematic view only | |
| `panels.help` | the "What can I say?" list is open (V4.5) | |
| `map` | geo view only | centre and bbox rounded to 5 decimals, zoom to 2; re-read on MapLibre `moveend` |
| `sld` | Schematic view only | `open`, `has_selection`, `status` of the editor |
| `overlay`, `last_study_id` | a study overlay is or was drawn | `last_study_id` = the last overlay drawn |
| `tool` | a drawing or placing tool is active | |
| `camera` | the computer has a camera and the server allows it (V4.5) | `on` also while it is starting; without the field there is none, and the agent is told of none |

Ids longer than the backend's field limits are left out and names are shortened, so a request never fails validation
(recorded in the frontend change row below). `false` and `0` are kept because they say something (the chat is
closed, no findings); `null`, `""`, `[]` and `{}` are dropped.

`ScreenContext.summary()` returns the compact one-line `Screen: {...}` string for the agent prompt. It's at most
600 chars; selection is cut to 10 ids (written `type:id`, plus `selection_count` when more were selected), and
`map.bbox`, false and empty values are dropped. When the line is still too long, whole parts are dropped (map,
panels, sld, draw cursor, selected, feeder name, then selection ids), so it stays valid JSON. Only `active_feeder` is
stored in the thread; the rest is per turn.

## 5. Voice command catalogue (`backend/src/gridwright/voice/catalogue.yaml`)

The single source of the spoken vocabulary, structured like `rules/rulebook.yaml`. One file generates the matcher,
the "What can I say?" help (`GET /api/v1/voice/commands`), the `prompt` sent to Gridwright Voice, and the
test cases (every `examples` entry must route to its own command, and every pattern must be matched by at least one
of its command's examples; tests enforce both, C11).

```yaml
version: "2026.12.7"
vocabulary: [busbar, feeder, breaker, isolator, RMU, CT, PT, "11 kV", transformer, fuse, recloser, sectionaliser,
             schematic, load flow, hosting capacity, overlay]
spoken: [Validate the feeder., Zoom in., Add a 160 kVA transformer to S2., ...]
corrections: {"bus bar": busbar, "bass bar": busbar, "sea tea": CT, "load flaw": load flow}
fillers: [please, now, then, okay, ok, "can you", "could you", "i want to", "let's", just]   # removed at both ends
noise: [uh, um, er, hmm]                                          # removed anywhere; nothing else left = kind "none"
commands:
  - id: view.schematic
    kind: ui                      # ui | chat | control | dictate
    patterns: ["(switch to|show|open) (the )?(schematic|sld|single line( diagram)?)"]
    examples: ["switch to schematic", "show the SLD"]
    actions: [{type: set_view, view: schematic}]
    say: Schematic view
  - id: feeder.open
    kind: ui
    patterns: ["(open|show|go to|load) (feeder )?{feeder}"]
    slots: {feeder: feeder}       # slot resolver name
    examples: ["open feeder ASHB 8261"]
    actions: [{type: focus_feeder, feeder: "{feeder}"}]
    say: Opening {feeder_name}    # display names in `say` (the feeder's name, not its code)
  - id: study.load_flow
    kind: chat                    # forwarded to the chat turn
    patterns: ["run (a )?load ?flow( on {feeder})?", "check (the )?voltages"]
    slots: {feeder: feeder_or_active}
    examples: ["run a load flow", "check the voltages"]
    chat: "Run a load flow on feeder {feeder}"   # normalised text sent to chat ("feeder X" is what the rule planner reads)
    model: builtin::planner              # deterministic: the rule planner understands it
  - id: control.confirm
    kind: control
    control: confirm
    patterns: ["(yes|confirm|approve|go ahead|do it)"]
    examples: ["confirm", "yes go ahead"]
```

Pattern syntax: a Python regex over the normalised utterance (lower case, corrections applied, noise words removed,
fillers removed at both ends, punctuation removed, `-` `_` `/` read as spaces, `%` read as " percent"), anchored at
both ends, with `{slot}` placeholders replaced by named groups. Commands are tried in order; the first one whose
pattern matches and whose slots all resolve wins. Slot resolvers:

| Resolver | Resolves | From |
|---|---|---|
| `feeder` | spoken feeder name or code → feeder code (and `feeder_name`, the display name, for `say`) | the in-memory feeder index (code, name, aliases; spaces, "underscore", spoken digits and number words tolerated), strictly: see below |
| `feeder_or_active` | as `feeder`; empty, "this", "it" or "here" → `context.active_feeder` | context, then the index |
| `overlay` | voltage, loading, losses, hosting, violations… | the overlay names in context, then a fixed list; `say` uses the display name ("hosting capacity") |
| `number` | "twenty", "20", "20 percent", "a hundred and fifty" → the number; anything that is not one number → unresolved | word-number parser, strict (C3, below) |
| `zoom_level` | a `number` that is a map zoom level: only in the geo view (or with no view), 0–22, no "percent" | view-aware `number` (C2) |
| `zoom_percent` | a `number` that is a zoom percentage: only in the Schematic view, 10–800 | view-aware `number` (C2) |
| `study_type` | a spoken study name → its Gridwright Study id ("n minus one" → `contingency_n1`); unknown names unresolved; also offers `{study_name}`, `{study_text}` (the fixed chat phrase) and `{study_model}` | `STUDY_WORDS` and `STUDY_TYPES` in `slots.py` (C6, below) |
| `view` | map/geo → geo; schematic/sld/single line → schematic | fixed map |
| `panel` | hierarchy, layers, findings, search, chat, properties, drawer, toolbar ("the tools") | fixed map; `say` uses the display name ("toolbar", "side panel" for the drawer, as their own buttons say) |
| `text` | free text, unchanged | — |
| `study` | the study whose results are on screen, else the last study (needs no words; used by `overlay.show`) | `context.overlay.study_id`, then `context.last_study_id` |

Feeder names are matched against an in-memory index of codes, names and aliases (refreshed in the background every
30 s), never with a database query per utterance. The resolver is **strict** (F5, `FeederIndex.match` in
`slots.py`). A code, name or alias said exactly (words joined, articles kept, so "A-BLOCK BIRCHWOOD" keeps its
"a") that only one feeder has resolves at once. Otherwise the strict rule applies: best score ≥ 0.8
(`FEEDER_SCORE_MIN`), a margin ≥ 0.15 over the runner-up (`FEEDER_MARGIN_MIN`), and every spoken token matching a
token of the code or name at ≥ 0.8 (`FEEDER_TOKEN_MIN`). The score is the token-length-weighted mean similarity.
Numbers must be equal, not just similar, and a word or number prefix no longer matches. Besides "feeder", "the" and
"a", the words number, no, code, named, called and the spoken separators (underscore, dash, hyphen, slash, dot) are
dropped. Two feeders that fit equally well stay unresolved (in the 63-feeder workspace, the two feeders named
"STONEBRIDGE"). So "open feeder RIVERBEND WTP I" and "open feeder 2LK1 11KV 081899" both open
`2LK1-11KV-081899`, while "open feeder ASHB 1" (no feeder has both a "ashb" and a "1") and "open feeder ashbrook"
(no such feeder) are unresolved and go to the chat, where the agent asks. Before this rule a misheard "ASHB 1"
opened a feeder the speaker never named (live test, 2026-12-20).

Spoken numbers and codes in names (C8, review round 3): the index also holds each name with its Roman numerals as
digits (ii → 2, iii → 3, iv → 4, and i → 1 when it is not the first word), so "ashbourne fdr two" and "ashbourne
fdr 2" open `ASHB-11KV-008261` (ASHBOURNE FDR-II) and "riverbend wtp one" opens `2LK1-11KV-081899`; spoken number
words become digits before matching, so the digit form covers both. The raw code with its leading zeros is an exact
form too, and the exact check also runs on the digit-joined words, so a code spelled out ("b h a g eleven k v zero
zero eight two six one", "two w z one eleven kv zero eight one eight nine nine") resolves. These are exact forms
only; they add no tokens to the strict scoring, so "open feeder ASHB 1" stays unresolved.

When a required slot can't be resolved, the next commands are tried; if none resolves, the decision is
`kind: "chat"`, `tier: 3`, `command_id: null`, with the original text (the agent will ask), never a wrong action.

`say` texts use display names (F6): the feeder's name rather than its code, as the hierarchy stores it (not
re-cased: "Opening RIVERBEND WTP-I"), panel
names as shown in the UI ("Opened toolbar", "Opened side panel") and overlay names ("Showing hosting capacity").

**Zoom has a unit** (C2, review round 3). Two commands share the action `{type: zoom, zoom: N}`, which the browser
reads as a map level in the geo view and a percentage in the Schematic view (6.1): `zoom.level` ("zoom to (level)
N", "zoom level N", "set the zoom (level) to N") resolves only in the geo view (or with no view) for 0 ≤ N ≤ 22 and
says "Zoom to level N"; `zoom.percent` ("zoom to N percent", "set the zoom to N percent", "%" too) resolves only in
the Schematic view for 10 ≤ N ≤ 800 and says "Zoom to N percent". Any other combination ("zoom to 150 percent" on the
map, "zoom to level 15" in the schematic, "zoom to level 500") goes to the chat, where the agent can explain.

**Numbers must be grammatical** (C3). The `number` parser reads one digit token alone ("15", "0.5") or one
grammatical English number: a unit, teen or tens word; a tens word and a unit below 10 ("twenty five"); a unit or
teen word (or "a") before "hundred" or "thousand", optionally followed by "and" and a smaller number ("a hundred and
fifty", "one hundred fifty", "two thousand five hundred"); decimals ("two point five", "point five"). "one fifty",
"one five zero", "twelve fifteen", "20 30", "twenty, thirty", "1 5" and "20 percent 30 percent" (two unit words) are
unresolved, so the words go to the chat; nothing is summed or guessed. A bare "hundred" reads as 100.

**A question is not an approval** (C1). When the heard text ends with "?", the `confirm` and `reject` controls do not
match and routing goes on: "Yes?", "Approve?", "No?", "Do it?" and "Can you do it?" ("can you" is a filler) end as
chat at tier 3. "Yes.", "Yes" and "No." still confirm and reject; other controls ("What can I say?") are unaffected.

**Study names are resolved** (C6). `study.run` ("run a/an/the X( study| analysis| check)( on feeder Y)") resolves X
with `study_type` to a Gridwright Study id; an unknown name ("run a banana study") goes to the chat. The chat text is fixed
per type and chosen so the rule planner acts on it, checked by a test that runs the real `RulePlanner.reply` with a
recording `run_step`; the model is `builtin::planner` where the planner acts on the bare request and the user's model
(`null`) where it needs more (motor starting needs a size and a node, microgrid a boundary, DER impact a size and a
place). `say` is "Running the <display name> study on <feeder name>". Power flow is `study.load_flow`.

| Spoken | Gridwright Study id | Display name | Chat text ("… on feeder X") | Model |
|---|---|---|---|---|
| hosting (capacity), pv/solar hosting | `hosting_capacity` | hosting capacity | Run a hosting capacity study | planner |
| n minus one, n 1, n1, contingency (analysis) | `contingency_n1` | N-1 contingency | Run an N-1 contingency study | planner |
| losses, energy loss(es) | `losses_energy` | energy losses | Run an energy losses study | planner |
| short circuit, fault (level, current), protection (adequacy) | `protection_adequacy` | protection adequacy | Run a protection adequacy study | planner |
| (protection, relay) coordination | `protection_coordination` | protection coordination | Run a protection coordination study | planner |
| motor start(ing) | `motor_starting` | motor starting | Run a motor starting study | user's |
| microgrid (islanding), island(ing) | `microgrid_island` | microgrid islanding | Run a microgrid islanding study | user's |
| der/pv/solar impact | `der_impact` | DER impact | Run a DER impact study | user's |
| battery siting/placement, bess (siting) | `bess_siting` | battery siting | Run a battery siting study | planner |
| capacitor (placement) | `capacitor_placement` | capacitor placement | Run a capacitor placement study | planner |
| voltage regulation | `voltage_regulation` | voltage regulation | Run a voltage regulation study | planner |
| (phase) unbalance, imbalance | `unbalance` | unbalance | Run an unbalance study | planner |
| harmonic(s), thd | `harmonics` | harmonics | Run a harmonics study | planner |
| reliability | `reliability` | reliability | Run a reliability study | planner |
| arc flash | `arc_flash` | arc flash | Run an arc flash study | planner |
| yearly/annual energy, 8760 | `yearly_energy` | yearly energy | Run a yearly energy study | planner |
| load growth | `load_growth` | load growth | Run a load growth study | planner |

**Load decrease** (C5). `study.what_if_load_drop` ("what if (the) load decreases/drops/falls/goes down/reduces/is
reduced (by) N percent", "reduce/decrease/lower/cut the load by N percent") sends "What if the load decreases by N% on
feeder X" to the rule planner, which scales the load by 1 − N/100, and says "Load drop of N percent on <feeder name>".

**Undo names its feeder** (C9). `edit.undo` takes the feeder on screen (`feeder_or_active`) and sends "Undo the last
change on feeder X", which the planner's `_feeder_ref` reads; with no feeder open, "undo" goes to the chat (tier 3),
so it never undoes a remembered feeder the user cannot see.

**Common phrasings** (C7): "back to the map", bare "map", "back to the schematic", "show the schematic for feeder X",
"stop the load flow" (`control.cancel`; "stop listening" stays `control.stop`), "mute", "stop the mic", "turn on / off
dictation", "hide the voltages" (`overlay.clear_named`, "it" and "that" being the overlay on screen; it takes "clear",
"hide" and "turn off" but not "remove", and never a bare word that is also a network term: "load", "fault", "dip",
"loss", "placement", so "remove the load" or "turn off the load" goes to the chat as the edit it sounds like), "undo that
change", "check the feeder", "run a validation check", "zoom out a bit more" and bare "fit" all route to their
commands.

The catalogue is validated when it loads (F8): ids unique, controls known, `ui` action types in
`UI_ACTION_TYPES`, and the action field values too, per action (`ACTION_VALUES` in `catalogue.py`) — `view` in the
known views (`set_view`, `focus_feeder`), `zoom` a known step or a slot placeholder, `panel` a known panel
(`close_panel` also `all`). A typo in the YAML fails the tests, not a user's command.

The Whisper `prompt` (`Catalogue.prompt()`) is the active feeder's name and code, the `vocabulary`, and then the sentences in
`spoken`: "Grid planning terms: FEEDER ONE, …, busbar, feeder, …. Validate the feeder. … Add a 160 kVA transformer to
S2. …". Whisper goes on in the **style** of its prompt. After the comma-separated list of commands it got until 2026-12-26,
short commands ended in endless repetition ("zoom in, zoom in, zoom in, …") and "no" came out as "Now"; after sentences it
writes "TR 7" and "100 kVA" the way the app reads them (measured in
[gridwright-voice/docs/models.md](../gridwright-voice/docs/models.md), "The form of the prompt"). Three things stay out, and tests check it:
**words that act on their own** (F1: "yes", "confirm", "cancel", "stop", "undo"), since the words of a prompt turn up in the
transcripts of short noises; **feeder names** other than the active one (C4), which it would then hear in others (listing
every feeder's name was tried and helped with none); and **"kWh"**, which it would then write for "kilowatts". Names that are
too long for Whisper's 223 tokens push out terms, never the sentences.

`units_written` (`voice/normalise.py`) then puts right how sizes come out: "100 kV-a", "100 kV ADT" ("100 kVA DT"), "the 250
kVa1" ("the 250 kVA one"), "the rating of TR 7-1000 kVA" ("TR 7 to 1000 kVA"); and what a quickly said "undo" turns into:
"On do that" ("Undo that"), and "and do." or "on you." where they are everything that was heard ("Undo.").

The V1 catalogue covers at least: views (geo, schematic), open feeder, zoom in/out/to fit/to a level or percentage,
open/close each panel, the drawer tabs, clear selection, show/clear overlay (by name), clear the route; as chat
commands: run a load flow, validate the feeder, undo the last change, run a study of type X, what if load grows N
percent; and as controls: new chat, stop listening, cancel, confirm/reject the pending approval, dictate mode
on/off ("start dictation" / "stop dictation"), and "what can I say" (control `help`, which opens the help popover).
38 commands in version 2026.12.7: 21 `ui`, 6 `chat`, 11 `control` (V4.6: `replies.on`, `replies.off`, `replies.repeat`). `zoom.selected` ("zoom to it", "fit the
selection") goes to the one selected element through the resolver `selected`, which needs exactly one. The newest are the camera's
(V4.5): `camera.on` and `camera.off`, and `camera.sketch` ("read this sketch"), which needs a camera that is on (resolver
`camera_on`); with it off the words go to the voice agent, which asks first. With the voice agent
on, `GET /voice/commands` starts with entries on how to draw (`draw.agent`), what to ask (`ask.agent`, V4.4) and what to show
(`camera.agent`, V4.5), which are no catalogue commands.

## 6. Voice decision contract (`VoiceDecision`)

`POST /api/v1/voice/route` returns it, and the stream sends it inside `final` events.

```jsonc
{
  "kind": "ui" | "chat" | "control" | "dictate" | "none",
  "command_id": "view.schematic" | null,
  "tier": 1 | 2 | 3 | 4,                // 1 catalogue, 2 small LLM (V2), 3 forwarded unmatched to chat, 4 voice agent (V4)
  "text": "switch to schematic",        // the transcript as heard
  "normalised": "switch to schematic",
  "actions": [ /* UiAction[] for kind=ui */ ],
  "chat_text": "Run a load flow on ASHB_11KV_008261",   // kind=chat
  "model": "builtin::planner" | null,   // kind=chat; null = the user's model choice
  "control": "stop" | "cancel" | "confirm" | "reject" | "dictate_on" | "dictate_off" | "new_chat" | "help"
    | "speak_on" | "speak_off" | "repeat",   // V4.6: the app's voice; may come along with actions
  "say": "Schematic view",              // short confirmation for a toast
  "speak": "Added T R 2." | null,       // V4.6: what to read aloud, written for the ear
  "slots": { "feeder": "ASHB_11KV_008261", "feeder_name": "Ashbrook 8261" },
  "low_confidence": false,              // true when the gate below downgraded the decision
  "applied": false,                     // V4: carried out already, from the stream's `agent` event
  "ask": "confirm" | "answer" | null,   // V4.3: the app's open question, and what it wants
  "question": "Remove DT3?" | null,
  "failed": false,                      // V4.3: an edit could not be stored; `say` tells why
  "is_answer": false,                   // V4.4: `say` answers a question, so it stays on screen longer
  "look": "5f0c..." | null,             // V4.4: carry out the actions, then send a picture with this id (7.1)
  "look_at": "screen" | "camera" | "clip"  // V4.5: what the picture is to be of
}
```

`kind: "none"` is for empty or noise-only text (for example "uh") and for a downgraded decision (below). Anything
else unmatched is `chat` at tier 3, with `chat_text = text`. A `none` decision with a non-empty `say` is shown by the
browser as an info toast and does nothing else, in both modes (in dictate mode a low-confidence phrase is not typed
either); a `none` without `say` is ignored.

**Confidence gate (F1).** Gridwright Voice's `final` carries `avg_logprob` and `no_speech_prob`; the proxy passes them to
the router, and `POST /voice/route` accepts them as optional fields (`no_speech_prob`, `avg_logprob`; the browser
engine sends none, so no gate applies there). A final is **unreliable** when `no_speech_prob >
GRIDWRIGHT_VOICE_NO_SPEECH_MAX` (default 0.6) or `avg_logprob < GRIDWRIGHT_VOICE_LOGPROB_MIN` (default -1.0). For an
unreliable final:

- decisions of kind `ui` and `dictate` apply unchanged (navigation is harmless and visible; typed text is reviewed), except for
  the camera (V4.5): turning it on or photographing with it is held back like the ones below, and a "yes" then does it;
- decisions of kind `control` (any control) and `chat` (tier 1 or 3) become `kind: "none"` with
  `low_confidence: true` and `say: 'Did you say "<text>"?'`; `command_id`, `control` and `chat_text` stay filled so a
  client could offer a retry.

So a cough that Whisper hears as "Yes." cannot approve a pending mutation, and "you" or "Bye." cannot start an LLM
turn; the user sees "Did you say ...?" and repeats the command. The thresholds are faster-whisper's own defaults,
which the service leaves active as its first line of defence.

### 6.1 New UI actions (added to `UiAction` in `frontend/src/app/core/models.ts`)

The existing ten (`focus_feeder`, `refresh_hierarchy`, `fly_to`, `show_route`, `show_findings`, `download`,
`open_sketch`, `place_substation`, `show_overlay`, `clear_overlay`) stay. V1 adds the actions below. They are also
available to the chat agents and to director mode (`?uiHook=1`).

| `type` | Fields | Effect |
|---|---|---|
| `set_view` | `view: "geo" \| "schematic"` | Switch the main view (opens the active feeder's SLD for `schematic`) |
| `zoom` | `zoom: "in" \| "out" \| "fit" \| number` | Map zoom one step, fit to the active feeder or selection, or an absolute level; in the Schematic view the diagram zooms instead (1.4× per step) and a number is a percentage, 100 = 1:1. Voice sends a number only in the matching unit (C2): `zoom.level` (0–22) in the geo view, `zoom.percent` (10–800) in the Schematic view; any other combination goes to the chat |
| `open_panel` | `panel: "chat" \| "drawer" \| "hierarchy" \| "layers" \| "search" \| "findings" \| "properties" \| "map_toolbar" \| "help" \| "camera"` | Open or show that panel (hierarchy and layers are both the drawer's Network tab; `map_toolbar` is the toolbar at the bottom of the map and of the diagram, closed: folded into its "Tools" tab; V4.5: `help` is the "What can I say?" list, `camera` turns the camera on or off) |
| `close_panel` | `panel` as above, or `"all"` | Close it (`findings` clears the findings, as the panel's close button); `all` closes everything except the assistant, where the mic and its state are shown |
| `clear_selection` | – | Empty the map and SLD selection, close the properties panel |
| `clear_route` | – | Remove the drawn route |
| `select_elements`, `zoom_to_element`, `open_properties`, `network_changed` | `ids`, `id`, `id`, `feeder` + `ids` | The voice agent's (V4), by ref: see [voice-agent.md §12](voice-agent.md). `zoom_to_element` also selects a device, without opening the drawer |
| `read_sketch` | `name?`, `substation?` (code), `voltage_kv?` | V4.5: photograph the drawing in front of the camera and import it; the review opens ([voice-agent.md §11](voice-agent.md)) |
| `show_clearances` | `feeder` | The chat agents' (3D view, 2026-12-27): the 3D view with the clearance check open ([29](flows/29-3d-view.md)) |

The backend validates action types against this list (`gridwright.voice.actions.UI_ACTION_TYPES`), and a test checks
that the list matches `models.ts`.

## 7. Streams

### 7.1 Browser ↔ main app: `WS /api/v1/voice/stream`

Client → server:

- Text `{"type":"start","language":"en","context":{ScreenContext},"thread_id":"...","session_id":"...","mode":"command"}`,
  first (the browser takes `language` from `/voice/status`; V4: `mode` is `command` or `dictate`, and in dictate mode
  nothing goes to the voice agent, [voice-agent.md](voice-agent.md); `session_id` is the browser tab, for which the agent
  keeps what was drawn and asked). `POST /voice/route` takes `thread_id`, `session_id` and `mode` as well.
- Binary frames: PCM 16-bit little-endian, mono, 16 000 Hz. Any frame size; 20–100 ms is typical (the browser sends
  frames of 2048 captured samples, about 43 ms at 48 kHz).
- Text `{"type":"context","context":{...},"mode":"command"}` whenever the screen or the voice mode changes (the latest
  one is used for routing; `mode` optional, V4).
- V4.6: `start` has `"replies": true` when the browser reads the replies aloud, and Text `{"type":"speaking","text":"...","played_ms":0}`
  tells what it begins to read or goes on with (`played_ms` of it were heard before); without `text`: it stopped. The proxy takes these
  words out of what is heard meanwhile (`POST /voice/route`: `speaking`).
- Text `{"type":"stop"}`: flush and close. The browser closes the microphone at once, sends `stop` and sends no
  further `context`; the proxy forwards `stop` to Gridwright Voice and **keeps relaying until Gridwright Voice has closed** (cap
  30 s), then closes the browser socket with 1000; the browser keeps the socket until that close (`STOP_WAIT_MS`
  30 s, the voice line shows "Finishing…") and still carries out every `final` that arrives meanwhile (F4). At the
  cap it closes the socket and shows the error toast "The last words were not recognised in time"; pressing the mic
  again gives the remaining finals up. Measured: 6–24 ms from `stop` to the close when nothing is left to flush; one
  queued utterance adds one engine call (a `stop` sent right after the audio still delivered the final 0.42–0.47 s
  later, then close 1000).

Server → client: every Gridwright Voice event is relayed unchanged (`ready`, `speech_start`, `partial`, `speech_end`,
`error`), except `final`, which gets `"decision": VoiceDecision` added (routed with the final's `avg_logprob` /
`no_speech_prob`, see the gate in section 6; V4: possibly decided by the voice agent, `tier: 4`, whose call started on
the audio at `speech_end`; finals still arrive in utterance order). If Gridwright Voice isn't configured or reachable, or breaks off mid-stream, the server sends
`{"type":"error","code":"engine_unavailable",...}` and closes with code 1013; the browser then switches to Web
Speech. Other proxy errors: `bad_request` (the first message isn't `start`, or none within 10 s; close 1008),
`bad_message` (an unknown message type; the stream goes on), `internal_error` (close 1013), `unavailable` (the app
is still starting; close 1013). With `GRIDWRIGHT_API_KEYS` set, the socket needs the `X-API-Key` header or the
`api_key` query parameter, else it is closed with 1008 before it is accepted.

Upstream errors are diagnosable (F2): any Gridwright Voice `error` event before `ready` (`unauthorised`, `busy`,
`engine_unavailable`, `protocol_error`, `invalid_request`) is logged at warning with its code and message, the
browser gets `{"type":"error","code":<upstream code>,"message":…}` and then `engine_unavailable` (also when the
service refused before `start` was sent), and the upstream close code is kept in the message, e.g. "Gridwright Voice
refused the stream: unauthorised (Missing or wrong X-API-Key); close code 1008". After an upstream
`unauthorised` or `busy` the runtime caches `{engine: "browser", reachable: true, error: "<code>"}` for the normal
status TTL instead of forgetting the status, so the browser does not pay a failed stream on every mic press.

`GET /api/v1/voice/status` returns `{engine: "gridwright-voice" | "browser", configured, reachable, model, language,
error}`:

- `configured`: `GRIDWRIGHT_VOICE_URL` is set; `reachable`: Gridwright Voice's `/health` answered;
- `engine: "gridwright-voice"` when health is `ok`, the model is `loaded` and (when the app has a key) `auth` is not
  `invalid`; otherwise `"browser"`;
- `error`: `null`, or why a reachable service is not used, checked in this order: `"unauthorised"` (`auth ==
  "invalid"`: the service rejected the app's `GRIDWRIGHT_VOICE_API_KEY`; also after an upstream `unauthorised`
  error), then the health status when it is not `ok` (`"degraded"`), then `"loading"` (`loaded: false`; the answer
  is cached 2 s, `LOADING_TTL_S`, instead of 10 so the engine flips as soon as the model is in); `"busy"` (all
  sessions in use) comes only from an upstream error.

The health probe sends the configured key, uses one shared `httpx.AsyncClient` per `VoiceRuntime` (created lazily,
reused, `trust_env=False` so `HTTP(S)_PROXY` is ignored like on the stream, 1.5 s timeout, no TLS context set up
for a plain `http://` URL; closed on app shutdown) and is cached about 10 s (F3). Measured after the fix:
7.6–7.9 ms with the service up (server side, uncached; the first call, 65 ms, creates the shared client), 0.9 ms
cached, 1.50–1.55 s with the service down. Before the fix each call built a new HTTP client and took 1.1–1.4 s up
and 2.6–3.9 s down. On a mic press with `configured` true, `engine: "browser"`
and `error` set, the browser explains before browser speech starts: `loading` → "Gridwright Voice is loading the speech
model; using browser speech for now", `unauthorised` → "Gridwright Voice rejected the app's API key; using browser speech",
`busy` → "Gridwright Voice is busy with other sessions; using browser speech", another code → "Gridwright Voice is not available
(<code>); using browser speech", a message → "<message>; using browser speech". A stream that fails before `ready`
with a server `error` event goes through the same mapping; failures without a server event (the 20 s `ready` wait,
connection refused) keep the generic "Gridwright Voice is not available; using browser speech".

`GET /api/v1/voice/commands` returns `{version, commands: [{id, kind, examples, say}]}`.

`POST /api/v1/voice/look {look, image, context, thread_id, session_id}` (V4.4) sends the picture a decision asked for and returns
the rest of it as a `VoiceDecision`: see [voice-agent.md §12](voice-agent.md).

### 7.2 Main app ↔ Gridwright Voice: `WS /v1/stream` (contract `gridwright-voice/docs/contracts/stream-events.schema.json`)

Client → service:

- Text `{"type":"start","sample_rate":16000,"language":"en","prompt":"..."}` (`hotwords`, a list of words, is optional; the
  main app has sent none since V4.3).
- Binary PCM16LE mono frames.
- Text `{"type":"stop"}` (flush and close) or `{"type":"reset"}` (drop the current utterance).

Service → client:

| Event | Fields |
|---|---|
| `ready` | `session_id`, `model`, `device`, `language`, `sample_rate` |
| `speech_start` | `utterance_id`, `at_ms` |
| `partial` | `utterance_id`, `text` (every `GRIDWRIGHT_VOICE_PARTIAL_INTERVAL_MS` while speaking; 0 = off; best effort, see below) |
| `speech_end` | `utterance_id`, `start_ms`, `end_ms` (V4: sent when the end of the utterance is detected, before transcription; where its audio lies on the audio clock, so the main app can cut the clip for the voice agent, [voice-agent.md §12](voice-agent.md)) |
| `final` | `utterance_id`, `text`, `language`, `audio_ms`, `latency_ms`, `avg_logprob`, `no_speech_prob`, `start_ms`, `end_ms` |
| `error` | `code`, `message` |

An utterance ends after `GRIDWRIGHT_VOICE_SILENCE_MS` (default 500) of silence, or at `GRIDWRIGHT_VOICE_MAX_UTTERANCE_S`
(default 15). Authentication is the `X-API-Key` header, or the `api_key` query parameter for browsers, when
`GRIDWRIGHT_VOICE_API_KEY` is set. A rejected key or a full service (`GRIDWRIGHT_VOICE_MAX_SESSIONS`, default 4) is answered with
an `error` event (`unauthorised`, `busy`) and a close; every refused or failed stream is logged at warning as
`stream_failed code=... message=... close_code=...` (F2).

`GET /health` (never rejected; it accepts an optional `X-API-Key` header or `api_key` query parameter) returns
`{status: "ok" | "degraded", version, model, device, compute_type, loaded, vad, language, inference_ms, partials,
sessions, max_sessions, error, auth}`:

- `loaded`: the model is in memory (`false` while it loads, which only happens after start-up with
  `GRIDWRIGHT_VOICE_PRELOAD=0` or when the preload failed); `status` is `ok` whenever an engine exists and no load error is
  recorded, so a caller must read `loaded` too;
- `auth` (F2): `"not_required"` (no `GRIDWRIGHT_VOICE_API_KEY`), `"ok"` (the key sent matches) or `"invalid"` (a key is set
  and the header is missing or wrong) — how the main app detects a key mismatch without opening a stream;
- `inference_ms`: the latest engine call; `partials`: whether partials currently keep up with the interval.

Models are loaded from the local cache first (`local_files_only=True`); the Hugging Face hub is contacted only when a
model is missing (F10), so a cached start works offline and makes no network call. The log says where the model
came from: `model_loaded source=cache|download|path`.

Partials are best effort: one at a time, none once the speaker pauses, and none while one engine call takes longer
than `GRIDWRIGHT_VOICE_PARTIAL_INTERVAL_MS`, because a partial still running when the speaker stops would delay the final.
With `small` on a CPU (about 2.3 s per call) there are no partials; with `tiny`, or on a GPU, they come. Finals are
always sent, in utterance order; `text` may be empty (noise), and `avg_logprob` / `no_speech_prob` are `null` when
nothing was recognised. Errors before or in `start` (`unauthorised`, `busy`, `engine_unavailable`, `protocol_error`,
`invalid_request`) close the socket; after `start`, an unknown text message gets a `protocol_error` event and
`transcription_failed` reports one failed utterance, and the stream goes on (so the proxy must not forward the
browser's `context` messages). Details: `gridwright-voice/docs/api.md`.

## 8. Models

| Role | V1 default | Notes |
|---|---|---|
| Speech-to-text | **faster-whisper** (CTranslate2). `GRIDWRIGHT_VOICE_MODEL=auto` → `large-v3-turbo` on CUDA (float16), `small` on CPU (int8) | Multilingual (English, Hindi, Hinglish); `GRIDWRIGHT_VOICE_LANGUAGE=en\|hi\|auto`. `distil-large-v3`, `medium`, `base` and `tiny` are also allowed. This machine has no NVIDIA GPU, so CPU int8 is the tested path. **Measured 2026-12-20 on this CPU** (int8, with the vocabulary bias, from the end of speech to the final over the service's own stream, `gridwright-voice/docs/models.md`): `small` 2.96 s (9/10 commands, no partials), `base` 1.33 s (10/10, no partials), `tiny` 1.00 s (10/10, with partials). Through the main app's proxy, with the backend sharing the CPU, `base` took 2.40 s mean (2.28–2.55 s; the service's own `latency_ms` 1.84 s mean, the rest is the 500 ms silence detection and the relay). **Keep `auto` (`small`) for accuracy on real voices; set `GRIDWRIGHT_VOICE_MODEL=base` in `gridwright-voice/.env` on a CPU-only laptop when the wait feels long** — `base` was as accurate on the command set and answers about twice as fast; re-check with real speakers before changing the default. |
| Speech detection | **Silero VAD** (the ONNX model bundled with faster-whisper, run by onnxruntime), with a numpy energy VAD as fallback and for tests | Ends utterances on pauses; cut every test clip into exactly one utterance |
| Command understanding | Catalogue (no model), then the existing chat agents through the existing LLM gateway | A Tier 2 small LLM (Qwen3-family 4–8B via `GRIDWRIGHT_LOCAL_LLM_*`) is V2 and optional |
| End of a turn | **Smart Turn v3.2** (BSD-2, 9 MB) since V4.6 | Is the speaker done, or thinking? |
| Text-to-speech | **Supertonic 3** (code MIT, weights OpenRAIL-M, 0.4 GB) since V4.6, `POST /v1/audio/speech` | One short reply at a time, for the ear |

Other measured figures (2026-12-20, live test, `GRIDWRIGHT_VOICE_MODEL=base`): Gridwright Voice ready about 4 s after start
(model load 1.6 s, warm-up 0.8 s; 9 s on a busy laptop); `ready` 13–25 ms after the browser's `start`; routing
0.05–0.3 ms per decision (0.14–4.2 ms with logging, 6–9 ms per `POST /voice/route`); the 63-feeder index built in
10 ms; the rule planner's load flow for a spoken "run a load flow" in 0.12 s; `engine_unavailable` after 2.0 s when
the service is down; in a headless browser with a fake microphone, mic click → listening 1.95 s and click → view
switched 8.7 s (the looping clip started mid-sentence, so two utterances were heard).

## 9. Phases

| Phase | Scope |
|---|---|
| **V1** (built and verified 2026-12-20) | Gridwright Voice service (STT + VAD, WS + OpenAI-compatible HTTP, CLI, tests, docs); `gridwright.voice` (catalogue, ScreenContext, Tier 1 router with the confidence gate, `/voice/route`, `/voice/stream` proxy, `/voice/status`, `/voice/commands`); screen context on every chat message; frontend voice feature (command and dictation modes, AudioWorklet capture, Web Speech fallback, new UI actions); `start.ps1` / `stop.ps1` integration |
| V2 | Drawing by voice: the `draw_cursor` in the screen context, `draw.*` catalogue commands mapped to `edit_feeder` through the rule planner, and Tier 2 small-LLM matching against the catalogue |
| V3 | Spoken replies (**built with V4.6**), a wake word, per-user vocabulary, an utterance log in the database with an evaluation set |
| V4 (accepted 2026-12-25; V4.1 to V4.5 built) | LLM voice agent for every utterance (audio, screen and camera, drawing by voice), catalogue as fallback, free models with a paid switch by settings: [voice-agent.md](voice-agent.md) |

## Change history

| Date | Change |
|---|---|
| 2026-12-20 | First version: names, architecture, screen context, catalogue, decision and stream contracts, models, phases. |
| 2026-12-20 | Backend V1 built (`gridwright.voice`, `/api/v1/voice/*`). Details settled while building, all additive: catalogue key `noise` (hesitations removed anywhere; fillers only at both ends, so feeder names keep their words); slot resolver `study`; an unresolved slot gives `chat` at tier 3 with `command_id: null`, the same as unmatched text; chat templates say "on feeder {feeder}" so the rule planner reads the code; "what can I say" is the control `help`; `summary()` adds `selection_count` and drops whole parts to stay ≤ 600 chars; setting `GRIDWRIGHT_VOICE_TIMEOUT_SECONDS`; the proxy's other error codes and the API-key check on the socket (7.1); the shapes of `/voice/status` and `/voice/commands` (7.1). |
| 2026-12-20 | Frontend V1 built (`frontend/src/app/features/voice/`). Clarified while building, all additive: 6.1 effects of `zoom` in the Schematic view (a number is a percentage), `layers` (the drawer's Network tab) and `close_panel all` (the assistant stays open); the screen context leaves out ids longer than the backend's field limits and shortens names, so it never fails a request (4); the browser sends `start.language` from `/voice/status` (7.1). |
| 2026-12-20 | Gridwright Voice V1 built (`gridwright-voice/`). Changed in 7.2, forced by measurement: partials are best effort and skipped while one engine call is slower than `GRIDWRIGHT_VOICE_PARTIAL_INTERVAL_MS` (otherwise a running partial delays the final by up to a whole call); with `small` on this CPU (~2.3 s per call) there are none, with `tiny` they come. Clarified, additive: `final.text` may be empty and its `avg_logprob` / `no_speech_prob` are `null` when nothing was recognised; which errors close the socket; an unknown text message (such as `context`) gets a `protocol_error` event. Measured over the stream on this CPU (`gridwright-voice/docs/models.md`): from the end of speech to the final 2.96 s with `small` (9/10 commands), 1.33 s with `base` (10/10), 1.00 s with `tiny` (10/10); the vocabulary bias (`prompt`, `hotwords`) is what makes "busbar" and feeder names come out right. |
| 2026-12-20 | **Cross-part review and live end-to-end test; fixes F1–F10.** Live test (service with `base`, database-less backend, WebSocket client with real-time PCM, headless Chromium with a fake microphone): 5 of 6 spoken commands transcribed exactly and routed right (view, zoom, load flow, what-if, a context switch mid-stream), stop / bad first message / fallback to browser speech all as designed, no tracebacks; one wrong action ("open feeder ashbrook" heard as "ASHB 1" opened `MAPL-11KV-027403`) and slow status calls, both fixed below. **F1** confidence gate: `VoiceDecision.low_confidence`; the proxy routes finals with `avg_logprob` / `no_speech_prob`, `POST /voice/route` accepts them; unreliable finals (`no_speech_prob` > `GRIDWRIGHT_VOICE_NO_SPEECH_MAX` 0.6 or `avg_logprob` < `GRIDWRIGHT_VOICE_LOGPROB_MIN` -1.0) keep `ui` and `dictate` but turn `control` and `chat` into `none` with `say: Did you say "..."?`, which the browser shows as a toast; control examples left out of the Whisper prompt (6, 5). **F2** `/health` accepts the key and reports `auth` (`not_required` / `ok` / `invalid`) and `loaded`; `/voice/status` gains `error` (`loading`, cached 2 s; `unauthorised`; `busy`); the proxy logs upstream errors before `ready` at warning with the close code and caches `{engine: browser, error}` after `unauthorised` / `busy`; the browser's toast says why (7.1, 7.2). **F3** one shared `httpx.AsyncClient` per runtime, `trust_env=False`, 1.5 s (status under 100 ms up / 1.6 s down). **F4** `stop`: the proxy relays until Gridwright Voice closes (cap 30 s) and the browser waits for that close (`STOP_WAIT_MS` 30 s instead of 6 s, "Finishing…", error toast at the cap), acting on every final meanwhile (7.1). **F5** strict feeder resolver (score ≥ 0.8, lead ≥ 0.15, every spoken token matched; "ASHB 1" and "ashbrook" unresolved → the agent asks) (5). **F6** `say` with display names (`feeder_name` slot, panel and overlay names); `zoom.level` accepts "zoom to N" and "zoom to N percent" and says what was spoken (5, 6.1). **F7** the browser engine behaves like Gridwright Voice in both modes: every settled phrase goes through `/voice/route`; in dictate mode only `dictate_off` and `stop` act and every other decision's transcript is typed (the local "stop dictation" regex is gone; a mode change no longer restarts the recogniser); sending a message sends the draft as shown, forgets the live state, stops listening (Gridwright Voice `reset` + `stop`, browser speech aborted) and drops later finals with their words, and a decision that would type within `STALE_AFTER_SEND_MS` 1.5 s of the send is dropped too; live writing in dictate mode restored through `features/voice/live-draft.ts` (`LiveDraft`: the draft is what was typed + settled phrases awaiting their route decision + words in progress, the user's edits win; words in progress only in the voice line in command mode). **F8** catalogue action values validated at load (5). **F9** `websockets` declared in `backend/pyproject.toml`. **F10** Gridwright Voice loads models from the local cache first (no hub call when cached; `model_loaded source=`), logs `stream_failed` at warning, config comment and docs tidied (7.2). Tests after the fixes: Gridwright Voice 176 + 4 real-model, frontend 104 specs in 16 files. Documented: view-dependent screen-context fields (4), "what can I say" as the control `help` (5), measured latencies and the `GRIDWRIGHT_VOICE_MODEL=base` recommendation (8), `start.ps1` (1). |
| 2026-12-20 | Aligned with the finished backend fixes: catalogue version 2026.12.2 (28 commands); `say` keeps the feeder name as the hierarchy stores it ("Opening RIVERBEND WTP-I"); the Whisper prompt also leaves out `edit.undo`'s example (`PROMPT_SKIP`); load validation of action values per action (`ACTION_VALUES`: `view` for `set_view` / `focus_feeder`, `panel` `all` only for `close_panel`); feeder resolver: an exact code, name or alias of one feeder resolves at once, else the strict rule with named thresholds, length-weighted score, equal numbers, no prefix matches, more filler words dropped, equal fits unresolved ("STONEBRIDGE") (5); `/voice/status` `error` order (`unauthorised`, then a non-ok status such as `degraded`, then `loading`); a refusal before `start` was sent gives the upstream `error` and then `engine_unavailable`, as on the relay path; measured status times (7.6–7.9 ms up, 0.9 ms cached, 1.50–1.55 s down) replace the F3 target, and a `stop` right after the audio still delivers the final 0.42–0.47 s later (7.1). |
| 2026-12-20 | **Review round 3** (two reviewers ran the router on ~320 transcripts; catalogue 2026.12.3, 31 commands: 17 `ui`, 6 `chat`, 8 `control`) (5, 6.1). **C1** a heard text ending in "?" never confirms or rejects ("Yes?", "Can you do it?" → chat). **C2** zoom has a unit: `zoom.level` (geo, 0–22, "Zoom to level N") and the new `zoom.percent` (Schematic, 10–800, "Zoom to N percent"), resolvers `zoom_level` / `zoom_percent`; other combinations go to the chat. **C3** numbers must be one grammatical English number or one digit token ("one fifty", "twenty, thirty", "20 percent 30 percent" → unresolved). **C4** the Whisper prompt skips examples that name a feeder or have 3+ digits, and lists the chat commands first. **C5** the new `study.what_if_load_drop` ("what if load drops N percent" → "What if the load decreases by N% on feeder X"); the rule planner's decrease regex now matches "decreases", "reduces", "drops", "falls", "goes down". **C6** resolver `study_type`: spoken study names → Gridwright Study ids, fixed chat text per type, `model: "{study_model}"` (planner, or the user's model for motor starting, microgrid and DER impact); unknown names go to the chat; derived slots `{study_name}`, `{study_text}`, `{study_model}`, and a `model` may now be a slot template. **C7** common phrasings added (back to the map, bare "map" and "fit", stop the load flow, mute, turn on/off dictation, hide the voltages as `overlay.clear_named`, undo that change, check the feeder, zoom out a bit more). **C8** feeder names with Roman numerals said as numbers, and codes spelled out with their zeros. **C9** `edit.undo` names the feeder on screen and goes to the chat with none open. **C10** the gated `say` quotes the words without the end punctuation (`Did you say "New chat"?`); the drawer reads as "side panel". **C11** every pattern has an example (a test). |
| 2026-12-20 | Coordinator check after round 3: `overlay.clear_named` no longer takes "remove" or a bare word that is also a network term (resolver `overlay_named`, `AMBIGUOUS_OVERLAY_WORDS` in slots.py: load, fault, dip, loss, placement), so "remove the load" / "turn off the load" go to the chat instead of silently clearing the loading overlay (5). Independent test run: backend unit suite 983 passed (the one failure predating today excluded), voice tests 518; Gridwright Voice 176 passed, 4 skipped; frontend 104 passed, typecheck clean. |
| 2026-12-21 | **Tier 2 built** (`gridwright.voice.intent`, section 3): the fast model maps unmatched words to a catalogue command, checked by the Tier 1 resolvers; never `confirm` / `reject`; gated; settings `GRIDWRIGHT_VOICE_INTENT_MODEL`, `_TIMEOUT_SECONDS`, `_MAX_WORDS`. `VoiceRouter.gate` and `VoiceRouter.env` split out for it. Panel words "chatbot" and "chat bot" added (5). |
| 2026-12-25 | V4 proposed, then accepted: [voice-agent.md](voice-agent.md), ADR 0016 (status note above, phase row in section 9). V4.1 (gateway: voice role, free-only guard, free allowance, capability registry) built; V4.2 (the agent for app control) built 2026-12-26. |
| 2026-12-25 | V4.2 built ([voice-agent.md](voice-agent.md)): Gridwright Voice's `speech_end {utterance_id, start_ms, end_ms}` and the final's `start_ms` / `end_ms` (7.2); the browser's optional `mode` in `start` and `context`, `speech_end` relayed, tier-4 decisions from the voice agent (7.1). 2026-12-26: a new `agent {utterance_id, decision}` event may come before the `final` (a view change of the voice agent; the final's decision then says `applied`), and `VoiceDecision.applied`. |
| 2026-12-26 | **V4.3** ([voice-agent.md](voice-agent.md)): catalogue 2026.12.4 with `zoom.selected`, 32 commands (5); `ask`, `question` and `failed` in the decision (6); the action `network_changed`, and `zoom_to_element` selects what it frames (6.1); `session_id` in `start` and in `POST /voice/route`, which also takes `mode`, so dictated words never reach the voice agent (7.1). |
| 2026-12-27 | The hint for Whisper ends in plain sentences (catalogue key `spoken`) instead of the commands' examples in a list, and `start` carries no `hotwords` any more (5, 7.2): far fewer short commands misheard, and no repetition loops (measured in `gridwright-voice/docs/models.md`). `units_written` also reads the dash in "TR 7-1000 kVA" as "to", and a lone "and do." or "on you." as "Undo." (5). |
| 2026-12-27 | **V4.4** ([voice-agent.md](voice-agent.md)): `is_answer` and `look` in the decision (6), `POST /voice/look`, `ask.agent` in `/voice/commands` (5, 7.1). |
| 2026-12-27 | "Open the tools" opens the toolbar on screen: `map_toolbar` stood for a signal that no component showed; it is the toolbar behind the "Tools" tab now, in both views (4, 6.1). Catalogue 2026.12.5: the words "tool", "toolbox", "tools menu" and "tools bar", "toolbar" read back, and what Whisper `base` makes of "close tools" and "hide tools" ("close to als", "high tools") as corrections (5). |
| 2026-12-27 | **V4.5** ([voice-agent.md](voice-agent.md)): the camera. Catalogue 2026.12.6 with `camera.on`, `camera.off` and `camera.sketch`, 35 commands, and the "What can I say?" list opened and closed like a panel (5); `look_at` in the decision, no camera on words that are not sure (6); the action `read_sketch`, the panels `camera` and `help` (6.1); `camera` in the screen context (4) and in `/voice/status`, `camera.agent` in `/voice/commands` (7.1). |
| 2026-12-28 | **V4.6** ([voice-agent.md](voice-agent.md)): replies read aloud and interrupted. Catalogue 2026.12.7 with `replies.on`, `replies.off` and `replies.repeat`, 38 commands (5); `speak` in the decision and three controls (6); `replies` in `start` and the message `speaking` (7.1); `/voice/speak`, `/voice/gist`; the end of a turn and the voice in Gridwright Voice (8). |
