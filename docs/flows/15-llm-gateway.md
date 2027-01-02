# LLM gateway

The optional [Relay pilot](../../gridwright-relay/README.md) handles thread summaries when `GRIDWRIGHT_RELAY_URL` is set. A built-in planner selection skips it. The backend requests a local route and falls back to extractive text on failure. Relay counts its own attempts in `/v1/usage`. Other calls continue through the original gateway.

> Part of the [flow docs](README.md). Last verified against the code: 2026-10-19.

## 1. What it does

`LLMGateway` ([gateway.py](../../backend/src/gridwright/llm/gateway.py)) is the single client for chat completions.
It speaks the OpenAI-compatible `/chat/completions` API to **OpenRouter**, a self-hosted server (`local`), **Google
Gemini** (AI Studio) and **Hugging Face Inference Providers** (`router.huggingface.co`), tried in that order by
default (`GRIDWRIGHT_LLM_PROVIDER_ORDER`); any may be configured alone. Each provider has a **key
pool** rotated round-robin with cooldowns, so one rate-limited or out-of-credit key does not stop a conversation.
Callers ask for a **role** (`planner`, `fast`, `vision`; the voice agent's `voice`, `voice_text` and `voice_look`), not a
model. The gateway retries, lowers `max_tokens` when
OpenRouter says the balance cannot cover the request, streams when asked, counts tokens per key and model, and
writes one `llm_call` row per completion when a database is configured. When every provider fails it raises
`DependencyUnavailableError`, and the chat falls back to the rule planner. Related: [ADR 0003](../adr/0003-llm-plans-code-builds.md)
(the LLM plans, code builds), prompt.md §10.7.

## 2. Entry points

| Trigger | Where | Calls |
|---|---|---|
| App startup, keys configured | [extensions.py:63](../../backend/src/gridwright/services/extensions.py#L63) (`attach_extensions`) | `LLMGateway(settings, usage_sink=PostgresLlmCallLog(...) or None)` → `services.extras["llm"]` |
| Each agent step (supervisor / specialist) | [runtime.py:68](../../backend/src/gridwright/agents/runtime.py#L68) | `llm.chat(transcript, tools=schemas, role="planner")` |
| Thread summarisation | [service.py:213](../../backend/src/gridwright/agents/service.py#L213) (`_maybe_summarise`) | `llm.chat([...], role="fast")` |
| Hand-drawn SLD reading | [detect.py:355](../../backend/src/gridwright/sketch/detect.py#L355) (`VlmDetector`) | `llm.chat(..., role="vision", json_schema=..., max_tokens=..., on_text=...)` (streamed) |
| CLI `gridwright sketch read` | [cli.py:462](../../backend/src/gridwright/cli.py#L462) (`_vision_detector`) | `LLMGateway(settings)` without usage sink |
| `GET /api/v1/chat/status` | [chat.py:130](../../backend/src/gridwright/api/v1/chat.py#L130) | `llm.key_stats()`, `llm.usage_by_model` |
| App shutdown | `services.extras["closers"]` | `LLMGateway.close()` (closes each provider's `httpx.AsyncClient`) |

## 3. Flow at a glance

```mermaid
sequenceDiagram
    participant C as Caller (AgentRunner / VlmDetector)
    participant G as LLMGateway.chat
    participant P as _complete (per provider)
    participant K as KeyPool
    participant S as _send
    participant OR as OpenRouter /chat/completions
    participant HF as Hugging Face router
    participant DB as usage_sink → llm_call

    C->>G: chat(messages, tools, role, json_schema?, max_tokens?, on_text?)
    G->>G: body = messages, temperature, max_tokens, tools, response_format, stream
    G->>P: provider=openrouter, model=models[role][0], models=[primary, fallbacks]
    loop attempts = max(llm_max_retries, len(keys))
        P->>K: acquire()
        K-->>P: key state (or None → wait / give up)
        P->>S: POST with Bearer key
        S->>OR: request (stream or not)
        OR-->>S: 200 / 402 / 429 / 5xx
        alt 402 "can only afford N" and last provider
            P->>P: max_tokens = N-64, retry same key
        else 402 "can only afford N", another provider follows
            P->>P: remember (key, N-64), penalise, next key
        else Gemini read timeout, a later model left
            P->>K: penalise_model(key, model, 120 s) → next model
        else 401/402/403/429
            P->>K: penalise(key, Retry-After)
        else 5xx / transport error
            P->>P: back-off, next key
        else 200
            P->>K: reward(key, usage)
            P-->>G: LLMResponse
        end
    end
    alt OpenRouter failed (DependencyUnavailableError)
        G->>P: provider=huggingface, one model per attempt
        P->>HF: request
        HF-->>P: response / 400-404-422 → next model
    end
    opt every provider failed and a key offered a shortened reply
        G->>P: _complete(lower_cap=True, key=that key, max_tokens=N-64)
    end
    G->>DB: _record(model, role, latency, usage, status)
    G-->>C: LLMResponse(content, tool_calls, model, usage, provider)
```

## 4. Step-by-step walkthrough

### 4.1 Keys and settings

1. `Settings` ([config.py](../../backend/src/gridwright/config.py)) reads `GRIDWRIGHT_OPENROUTER_API_KEYS` and
   `GRIDWRIGHT_HUGGINGFACE_API_KEYS` as comma-separated lists (`_split_keys`) of `SecretStr`.
2. `_load_key_files` runs after validation and calls `_merge_key_file` for `GRIDWRIGHT_OPENROUTER_API_KEYS_FILE` and
   `GRIDWRIGHT_HUGGINGFACE_API_KEYS_FILE`: one key per line, `#` starts a comment, BOM tolerated, relative paths
   resolved against `backend/`, keys de-duplicated against the env list. A configured file that does not exist is
   a startup error (`ValueError`). Neither file has a default path.
3. `settings.llm_enabled` is true when either list is non-empty; `settings.llm_providers` lists
   the configured providers sorted by `llm_provider_order` (default `openrouter, local, gemini, huggingface`;
   providers missing from the setting go last). `build_providers` returns its `Provider`s in the same order.
4. `attach_extensions` ([extensions.py:63](../../backend/src/gridwright/services/extensions.py#L63)) builds the
   gateway only when `llm_enabled` and no LLM was injected (tests inject `ScriptedLLM`). With a database it passes
   `PostgresLlmCallLog(store.sessions)` as `usage_sink`. Without keys `llm` is `None`, `ChatService.runner` is
   `None`, and every turn goes to the rule planner.

### 4.2 Building providers

`build_providers(settings, transport)` ([gateway.py:186](../../backend/src/gridwright/llm/gateway.py#L186)) creates up
to two `Provider` objects ([gateway.py:171](../../backend/src/gridwright/llm/gateway.py#L171)):

| | OpenRouter | Hugging Face |
|---|---|---|
| `base_url` | `GRIDWRIGHT_OPENROUTER_BASE_URL` | `GRIDWRIGHT_HUGGINGFACE_BASE_URL` |
| key pool | `KeyPool(openrouter keys, cooldown, "OpenRouter")` | `KeyPool(hf keys, cooldown, "Hugging Face")` |
| `planner` models | `llm_model_planner` + `llm_fallback_models` | `huggingface_model_planner` + `huggingface_fallback_models` |
| `fast` models | `llm_model_fast` + fallbacks | `huggingface_model_fast` + fallbacks |
| `vision` models | `llm_model_vision` or the planner model, + fallbacks | `huggingface_model_vision` + fallbacks |
| `routes_models` | `True` (OpenRouter tries its `models` list itself) | `False` (one model per request) |
| extra headers | `HTTP-Referer: https://gridplan.local`, `X-Title: Gridwright` | none |

`_role_models(primary, fallbacks)` ([gateway.py:182](../../backend/src/gridwright/llm/gateway.py#L182)) puts the
primary first, removes duplicates of it, and keeps at most 3 models. The `httpx.AsyncClient` timeout is
`GRIDWRIGHT_LLM_TIMEOUT_SECONDS`. No provider at all raises `DependencyUnavailableError("No LLM configured ...")`.

**Google Gemini (`gemini`).** With `GRIDWRIGHT_GEMINI_API_KEYS` / `_FILE` (AI Studio keys), a provider named
`gemini` is built after `local` and **before** OpenRouter. It uses AI Studio's OpenAI-compatible endpoint, so the
request and response shapes are the same as the other providers:

| | gemini |
|---|---|
| `base_url` | `GRIDWRIGHT_GEMINI_BASE_URL` (`https://generativelanguage.googleapis.com/v1beta/openai`) |
| key pool | `KeyPool(gemini keys, cooldown, "Gemini")`, `Authorization: Bearer <key>` |
| `planner` models | `GRIDWRIGHT_GEMINI_MODELS_PLANNER`: gemini-3.8-flash (best for agents/tool calling), gemini-3.7-flash, gemini-3.6-flash, gemini-3.5-flash |
| `fast` models | `GRIDWRIGHT_GEMINI_MODELS_FAST`: gemini-3.5-flash-lite, gemini-3.1-flash-lite, gemini-3.5-flash, gemini-3.6-flash |
| `vision` models | `GRIDWRIGHT_GEMINI_MODELS_VISION`: gemini-3.8-flash, gemini-3.7-flash, gemini-3.6-flash, gemini-3.5-flash |
| `routes_models` | `False` (one model per request, the next on 400/404/422) |
| `rate_limits_per_model` | `True`: a 429 cools down that **key+model** (`KeyPool.penalise_model`, delay from Google's `retryDelay` or `Retry-After`, else the base cooldown) and the next model answers; the key stays usable for other models. Models cooled down on every key are skipped up front. A 503 ("high demand") cools the model for 30 s and the next model answers at once, instead of retrying the busy one. A key-wide cooldown (transport error, 401/403) is not a per-model limit and waits as for the other providers. |
| `extra_body` | `{"reasoning_effort": GRIDWRIGHT_GEMINI_REASONING_EFFORT}` (default `low`; blank = omit) |
| `min_max_tokens` | `GRIDWRIGHT_GEMINI_MIN_MAX_TOKENS` (8192): thinking tokens count against `max_tokens`, so the cap is raised to at least this |

Live check on 2026-10-28 with a free-tier key: gemini-3.6-flash, gemini-3.5-flash and gemini-3.5-flash-lite answered; gemini-3.8-flash, 3.7-flash and 3.1-flash-lite were busy (503); gemini-2.5-pro/flash/flash-lite are closed to new users (404); gemini-3.1-pro-preview and gemini-pro-latest have no free quota (429). The lists hold flash models only for that reason. The per-role lists are not cut to 3 models: on the free tier each model has its own quota, so a longer list keeps
answering longer. Gemini 3 returns a thought signature with each tool call (`extra_content.google.thought_signature`)
and rejects the next request of the same turn without it; `_parse` keeps every unknown tool-call field in
`ToolCall.extra` and `LLMResponse.as_message` sends it back unchanged. The SLD prompt asks for `[x0, y0, x1, y1]` on
a 0-1000 grid; Gemini's native box order is `[ymin, xmin, ymax, xmax]`, so reading accuracy with Gemini still has to
be checked on real drawings.

**Self-hosted server (`local`).** When `GRIDWRIGHT_LOCAL_LLM_BASE_URL` is set (for example a llama.cpp
`llama-server` at `http://localhost:8080/v1`), a provider named `local` is built. Its place in the order comes
from `GRIDWRIGHT_LLM_PROVIDER_ORDER` (by default after OpenRouter, before Gemini and Hugging Face):

| | local |
|---|---|
| `base_url` | `GRIDWRIGHT_LOCAL_LLM_BASE_URL` (must include `/v1`) |
| key pool | one entry: `GRIDWRIGHT_LOCAL_LLM_API_KEY` (llama.cpp `--api-key`) or the placeholder `none` |
| `planner` / `fast` models | `[GRIDWRIGHT_LOCAL_LLM_MODEL]` (default `local`; llama.cpp serving one model ignores the name) |
| `vision` models | the same model when `GRIDWRIGHT_LOCAL_LLM_VISION=true`, else **none**: vision calls skip it |
| timeout | `GRIDWRIGHT_LOCAL_LLM_TIMEOUT_SECONDS` (600 s; CPU inference is slow) |
| `routes_models` | `False` |

`chat` skips a provider whose model list for the role is empty, noting `"<provider>: no <role> model"` in the
error. A local server that is down raises transport errors, so after its retries the next provider answers. A
5xx from it is **not** retried (`Provider.retry_server_errors=False`): llama.cpp answers HTTP 500 "does not match
the expected ... format" when a small model writes a malformed tool call, it fails the same way again, and each
attempt can take minutes on a CPU.

Measured 2026-10-28 with Llama-3.1-8B-Instruct Q4_K_M on a laptop CPU (llama.cpp, 8192-token context): ~5 prompt
and ~3 output tokens/s. One planner turn sends ~3.8k prompt tokens (system prompt + 13 tool schemas) with
`max_tokens` 4096, which nearly fills the context. The first call ran ~4 min and failed with the 500 above, so
the turn fell back to the rule planner.

### 4.3 `KeyPool`: rotation and cooldown

[gateway.py:119](../../backend/src/gridwright/llm/gateway.py#L119)

- `acquire()` walks an `itertools.cycle` over the keys (round-robin) and returns the first key whose
  `cooldown_until <= now`, or `None` when all are cooling.
- `penalise(state, seconds)` increments `failures` and sets `cooldown_until = now + seconds`, or, without
  `seconds`, `cooldown_s * min(2 ** (failures - 1), 16)`: 60 s, 120 s, 240 s ... up to 16x (16 min with the default).
- `reward(state, usage)` resets `failures` and adds `requests`, `prompt_tokens`, `completion_tokens`.
- `soonest_available_in()` is the wait until the first key cools down.
- `stats()` returns `{key: "...abcd" (last 4 chars only), requests, prompt_tokens, completion_tokens, cooling_down_s}`.

Pool state is in memory per process; a restart clears cooldowns and counters.

### 4.4 `LLMGateway.chat`

[gateway.py:274](../../backend/src/gridwright/llm/gateway.py#L274)

1. Builds the body: `messages`, `temperature` (`GRIDWRIGHT_LLM_TEMPERATURE` unless given), `max_tokens` (argument or
   `GRIDWRIGHT_LLM_MAX_TOKENS`; always sent because OpenRouter otherwise reserves credit for the model's whole output
   window), `stream: true` when `on_text` is given, `tools` + `tool_choice: "auto"` when tools are given, and
   `response_format: {"type":"json_schema","json_schema":{"name":"result","strict":true,"schema":...}}` for
   `json_schema`.
2. For each provider in order (`last` = the final one):
   - `attempts = [models]` for OpenRouter (one request with `model = models[0]` and `models = [...]`), or
     `[[m] for m in models]` for Hugging Face (one request per model; with streaming it adds
     `stream_options: {"include_usage": true}`).
   - `_complete(provider, request, chosen, on_text, lower_cap=last)`.
   - `_ModelRejectedError` (Hugging Face 400/404/422) → record the error, try the next model.
   - `DependencyUnavailableError` → record it and leave this provider.
   - Success → set `result.provider`, `_record(..., "ok")`, return.
3. When all providers fail: `_record(primary model, role, ..., "error", message)` and raise
   `DependencyUnavailableError("All LLM providers failed: openrouter: ... | huggingface: ...")`.

### 4.5 `_complete`: retries per provider

[gateway.py:401](../../backend/src/gridwright/llm/gateway.py#L401)

`attempts = max(GRIDWRIGHT_LLM_MAX_RETRIES, number of keys)`, so every key is tried at least once. Each iteration:

1. Take `retry_key` if one is pending (a free retry), else count an attempt and `pool.acquire()`.
2. No free key: if the wait is over 30 s, or this is not the last provider (`lower_cap=False`), stop and let the
   next provider answer; otherwise `asyncio.sleep(wait)` and loop.
3. `_send(...)`. `httpx.TransportError` (timeout, connection; the error text names the exception class) →
   penalise the key for 5 s, sleep `min(2**attempt, 8) * 0.25` s, continue. Exception: an `httpx.ReadTimeout` on
   a per-model provider (Gemini) with a later model left (`next_model=True`) cools that key+model for 120 s and
   raises `_ModelRejectedError`, so the next model answers at once (overloaded Gemini models can hang rather than
   answer 503).
4. **HTTP 402 "can only afford N"**: if `512 <= N - 64 < max_tokens` and this is the last provider
   (`lower_cap`), set `max_tokens = N - 64` and retry the **same key without using an attempt** (the cap only
   goes down, so this terminates). When another provider follows, remember `(key, N - 64)` as `short` and fall
   through; if every key then fails, `_CreditShortError` is raised instead of `DependencyUnavailableError`, and
   `chat` keeps it as a last resort: after all providers have failed it calls `_complete(lower_cap=True, key=…)`
   with the lowered cap on that key (its cooldown is bypassed). A short reply beats none.
5. **401/402/403/429** → `penalise(state, Retry-After seconds if numeric)`, log "llm key rejected" with the last 4
   characters of the key, continue with the next key. With a fallback provider configured, a low-credit OpenRouter
   key therefore counts as failed and Hugging Face gives the full-length reply instead of a shortened one.
6. **5xx** → back-off sleep, continue (no penalty).
7. **Other 4xx**: Hugging Face 400/404/422 raises `_ModelRejectedError` (next model); anything else raises
   `DependencyUnavailableError("LLM request rejected: HTTP ...")`, which leaves the provider without trying more keys.
8. A 200 body with `error` and no `choices` → continue.
9. Success: `_parse(data)`, `pool.reward(state, usage)`, add `requests` and `total_tokens` to
   `usage_by_model[model]`, return.

After the loop: `DependencyUnavailableError("All <provider> keys failed: <last error>")`.

### 4.6 `_send`: plain and streaming requests

[gateway.py:358](../../backend/src/gridwright/llm/gateway.py#L358)

- **Plain:** `POST /chat/completions` with `Authorization: Bearer <key>` plus provider headers; returns
  `(status, error text, headers, json or None)`.
- **Streaming** (`on_text` set): `client.stream("POST", ...)`. Error statuses read the body and return. Otherwise it
  calls `on_text("")` first (a retry restarts the text), then reads SSE lines: skips non-`data:` lines (OpenRouter
  `: OPENROUTER PROCESSING` comments), stops at `[DONE]`, turns an in-stream `{"error": ...}` without choices into a
  502, and accumulates `delta.content`, calling `on_text(full_text_so_far)` after each piece. `model`, `usage` and
  `finish_reason` are taken from the chunks. It returns a synthetic completion `{model, usage, choices: [{message:
  {role, content}, finish_reason}]}`. Streaming collects **text only**; tool-call deltas are ignored, so streaming is
  used with `json_schema` (SLD reading), never with tools.

### 4.7 Parsing the reply

`_parse` ([gateway.py:484](../../backend/src/gridwright/llm/gateway.py#L484)) reads `choices[0].message`:

- `tool_calls` → `ToolCall(id or "call_i", name, arguments=parse_arguments(raw), raw_arguments)`.
- `content` as a string, or joined `text` parts when a provider returns content parts.
- `LLMResponse(content, tool_calls, model, finish_reason, usage)`.

`parse_arguments` ([gateway.py:87](../../backend/src/gridwright/llm/gateway.py#L87)) is tolerant: dicts pass through,
empty → `{}`, Markdown code fences are stripped, and on a JSON error it tries the outermost `{...}`; failing that it
returns `{"_raw": raw}` (the tool then fails argument validation and the model sees the error). A non-object JSON
value becomes `{"value": ...}`.

`LLMResponse.as_message()` ([gateway.py:59](../../backend/src/gridwright/llm/gateway.py#L59)) converts the reply back
into an assistant message with `tool_calls` (using the raw argument string) so the agent loop can append it to the
transcript.

### 4.8 Usage accounting

Three places, with different granularity:

| Where | Granularity | Lifetime |
|---|---|---|
| `KeyPool.states` (`requests`, `prompt_tokens`, `completion_tokens`) | per key, successful requests | process |
| `LLMGateway.usage_by_model` (`requests`, `tokens`) | per model actually used (`data.model`) | process |
| `llm_call` table via `usage_sink` | one row per `chat()` call: `ok` on success, one `error` row when every provider failed | durable (database only) |

`_record` ([gateway.py:337](../../backend/src/gridwright/llm/gateway.py#L337)) sends
`{model, purpose: role, prompt_tokens, completion_tokens, total_tokens, latency_ms, status, error}`; latency covers
the whole `chat()` call including retries and provider fallback. Failures of the sink are logged and swallowed.
`PostgresLlmCallLog` ([postgres_rules.py:283](../../backend/src/gridwright/store/postgres_rules.py#L283)) inserts an
`LlmCallRow`; its `summary(since)` aggregation (calls, tokens, average latency per model) is not called by any
route today.

**Live tracing and `/usage`.** `chat()` wraps `_chat()` in a trace ([trace.py](../../backend/src/gridwright/llm/trace.py)):
`LlmTracer.start` lists the call as running, and `answered`, `failed` or `cancelled` moves it to the latest 150 calls
with its messages (pictures and sound only named), reply, reasoning, tool calls, time to the first token and the
providers that failed first. The `TURN` context variable, set per chat turn, ties calls and tool runs to the user's
question; `run_step` (agents/narrate.py) times the tools. All of it is in memory only.

`UsageService` ([usage.py](../../backend/src/gridwright/llm/usage.py)) joins this with the rows of
`PostgresLlmCallLog.calls(since, limit)` for `GET /chat/usage`. The rows of a period are read again after a call ends
or after 15 s, so the panel can ask every second. Answer times leave failed calls out. Without a database, the history
is what the tracer holds.

### 4.9 `GET /api/v1/chat/status`

[chat.py:130](../../backend/src/gridwright/api/v1/chat.py#L130). Response:

```json
{
  "mode": "openrouter+huggingface",
  "keys": [
    {"provider": "openrouter", "key": "...a1b2", "requests": 14, "prompt_tokens": 51230,
     "completion_tokens": 2210, "cooling_down_s": 0},
    {"provider": "huggingface", "key": "...9f0e", "requests": 0, "prompt_tokens": 0,
     "completion_tokens": 0, "cooling_down_s": 0}
  ],
  "usage": {"anthropic/claude-sonnet-4.6": {"requests": 14, "tokens": 53440}}
}
```

`mode` is `"rule-based"` when no LLM is attached. Keys are always masked to their last 4 characters. The frontend
does not call this route; it reads `llm.enabled`, `planner`, `keys` (count) and `providers` from `GET /api/v1/meta`,
and `GET /ready` (health router, [system.py:43](../../backend/src/gridwright/api/v1/system.py#L43)) reports the
same `mode` string as `llm`.

### 4.10 `partial_json`: reading JSON while it streams

[partial_json.py](../../backend/src/gridwright/llm/partial_json.py) serves the streamed vision call:

- `ArrayItems(key)` finds `"key": [` in the growing text and, on each `feed(text)`, scans from where it stopped,
  tracking string/escape state and `{[`/`]}` depth. Each top-level item whose closing brace arrives is parsed with
  `json.loads`; dict items are appended to `items` and returned as new. The array's own `]` sets `done`. If the text
  gets shorter (a retry restarted it via `on_text("")`), the reader resets.
- `salvage(text, keys)` runs a fresh reader per key over a complete (possibly truncated) reply and returns the
  complete items, so a reply cut off by the output limit still yields every finished symbol.

`VlmDetector` ([detect.py:336](../../backend/src/gridwright/sketch/detect.py#L336)) feeds `on_text` chunks into
`ArrayItems("symbols")` to show symbols live, and falls back to `salvage(..., ("symbols", "links", "texts"))` when
`parse_arguments` fails. See [SLD sketch import](21-sld-sketch-import.md).

### 4.11 `ScriptedLLM` and `tool_call`

`ScriptedLLM(steps)` ([gateway.py:517](../../backend/src/gridwright/llm/gateway.py#L517)) implements the same
`LLMClient` protocol for tests and evals: it records each call's messages in `calls`, pops the next step (an
`LLMResponse` or a callable of `(messages, tools)`), replays text in 40-character chunks to `on_text`, and returns
`"(script finished)"` when the script runs out. `tool_call(name, **args)` builds a response with one tool call.
`OpenRouterClient` is an alias of `LLMGateway` kept for the old name.

## 5. Data contracts

Request body sent to OpenRouter by an agent step (shortened):

```json
{
  "messages": [{"role": "system", "content": "You are part of Gridwright..."},
               {"role": "user", "content": "Validate RVSD-11KV-000001"}],
  "temperature": 0.1,
  "max_tokens": 4096,
  "tools": [{"type": "function", "function": {"name": "validate_feeder", "description": "...",
             "parameters": {"type": "object", "properties": {"feeder": {"type": "string"}}}}}],
  "tool_choice": "auto",
  "model": "~anthropic/claude-sonnet-latest",
  "models": ["~anthropic/claude-sonnet-latest", "anthropic/claude-sonnet-4.6", "openai/gpt-4.1"]
}
```

Photo turns put `content` as parts: `[{"type":"text",...}, {"type":"image_url","image_url":{"url":"data:image/png;base64,..."}}]`
(built in `ChatService._history`).

Types in [gateway.py](../../backend/src/gridwright/llm/gateway.py): `ToolCall(id, name, arguments, raw_arguments)`,
`LLMResponse(content, tool_calls, model, finish_reason, usage, provider)`, `LLMClient` protocol
(`chat(messages, *, tools, role, temperature, json_schema, max_tokens, on_text)`), `Role = "planner"|"fast"|"vision"`,
`UsageSink`, `TextSink`.

Table `llm_call` (`LlmCallRow`, [models.py:624](../../backend/src/gridwright/db/models.py#L624), migration
`0003_rulebook_validation_llm`): `id` bigint PK, `created_at` timestamptz (indexed, server default now), `model`
(indexed), `purpose` (the role), `prompt_tokens`, `completion_tokens`, `total_tokens`, `latency_ms`, `status`
(`ok`/`error`), `error`.

## 6. State, persistence and side effects

- In memory: key cooldowns and counters, `usage_by_model`, one `httpx.AsyncClient` per provider.
- Database: `llm_call` rows (only with `GRIDWRIGHT_DATABASE_URL`; the CLI sketch reader never writes them).
- Logs (structlog): "llm key rejected", "llm credit low; lowering max_tokens", "llm model refused",
  "llm provider failed; trying the next one", "llm usage not recorded". Keys appear only as `...` plus 4 characters.

## 7. Errors, edge cases and fallbacks

| Situation | Result |
|---|---|
| No keys configured | No gateway; chat uses the rule planner; `/chat/status` mode `rule-based`; SLD reading unavailable |
| Key 401/403/429 | Key cools down (`Retry-After` honoured), next key |
| Key 402, not last provider | Key counts as failed; next key, then next provider. If it offered "can only afford N" and every later provider fails too, that key is retried with `max_tokens = N - 64` |
| Gemini model times out (read), a later model left | Key+model cools 120 s, next model at once |
| Key 402 "can only afford N", last provider | Same key retried with `max_tokens = N - 64` if ≥ 512; else treated as failed |
| All keys cooling, wait ≤ 30 s, last provider | Sleeps until a key is free |
| 5xx / timeout | Back-off (0.25–2 s), next key; timeouts also cool the key for 5 s |
| HF model refused (400/404/422) | Next HF model |
| Other 4xx | Provider abandoned immediately |
| Everything failed | `DependencyUnavailableError` (HTTP 503 if it reaches a route). `ChatService._llm_agent` catches it, emits status "AI model unavailable; using the built-in planner" and runs the rule planner; `_maybe_summarise` falls back to an extractive summary |
| Malformed tool arguments | `{"_raw": ...}` → tool argument validation error returned to the model |
| Text-only model given a photo | Provider rejects the request (see ADR 0008) |

## 7a. The user's model choice

The chat composer offers **Auto** (the order above) or any configured model. `GET /api/v1/chat/models` returns
`LLMGateway.available_models()`: each provider's `planner` then `fast` models, once each, as
`{id: "<provider>::<model>", provider, provider_label, model}`. A message with `model` set runs its turn with the
`PREFERRED_MODEL` context variable set inside the turn's task, so concurrent turns do not see each other's choice.
`chat()` then walks `_ordered(role)`: the chosen provider first with the chosen model at the front, then the other
providers in the usual order, so a busy or out-of-quota pick still gets an answer. Photos (`vision`) ignore the pick.

## 7b. Failing fast, and timing

- Connecting to any provider times out after `llm_connect_timeout_seconds` (3 s); reading keeps the long timeout
  (`local_llm_timeout_seconds`, `llm_timeout_seconds`). Before, an LLM server that was down cost about 21 s per call.
- A provider that cannot be reached at all (connect error / timeout / DNS) is skipped for
  `llm_unreachable_skip_seconds` (60 s): later calls note "unreachable, skipped" without waiting. A success clears it.
- Logs: `llm call` (provider, model, role, ms, total_ms, tokens) on success; `llm provider unreachable; skipping
  it for a while`; `llm call failed everywhere` (ms). Each answering model is added to the turn's `TURN_MODELS` list.

## 8. Configuration

| Setting | Default | Effect |
|---|---|---|
| `GRIDWRIGHT_OPENROUTER_API_KEYS` | empty | Comma-separated OpenRouter keys |
| `GRIDWRIGHT_OPENROUTER_API_KEYS_FILE` | unset | Key file merged with the env keys; missing file = startup error |
| `GRIDWRIGHT_OPENROUTER_BASE_URL` | `https://openrouter.ai/api/v1` | OpenRouter endpoint |
| `GRIDWRIGHT_LLM_MODEL_PLANNER` | `~anthropic/claude-sonnet-latest` | `planner` role (agent loops) |
| `GRIDWRIGHT_LLM_MODEL_FAST` | `openai/gpt-4.1-mini` | `fast` role (thread summaries) |
| `GRIDWRIGHT_LLM_MODEL_VISION` | unset → planner model | `vision` role (SLD reading) |
| `GRIDWRIGHT_LLM_FALLBACK_MODELS` | `anthropic/claude-sonnet-4.6,openai/gpt-4.1` | OpenRouter `models` fallbacks |
| `GRIDWRIGHT_LLM_MODEL_VOICE`, `_VOICE_TEXT`, `GRIDWRIGHT_LLM_MODELS_VOICE_LOOK` | free models | the voice agent's roles `voice` (hears), `voice_text` (reads the transcript) and `voice_look` (sees a picture of the screen; its own list of at most three, without the fallbacks): [voice-agent.md §10](../voice-agent.md), with the free-only guard and the allowance |
| `GRIDWRIGHT_HUGGINGFACE_API_KEYS` / `_FILE` | empty / unset | Hugging Face tokens |
| `GRIDWRIGHT_HUGGINGFACE_BASE_URL` | `https://router.huggingface.co/v1` | HF endpoint |
| `GRIDWRIGHT_HUGGINGFACE_MODEL_PLANNER` | `moonshotai/Kimi-K3` | HF `planner` |
| `GRIDWRIGHT_HUGGINGFACE_MODEL_FAST` | `openai/gpt-oss-120b` | HF `fast` |
| `GRIDWRIGHT_HUGGINGFACE_MODEL_VISION` | `Qwen/Qwen3.5-397B-A17B` | HF `vision` |
| `GRIDWRIGHT_HUGGINGFACE_FALLBACK_MODELS` | `Qwen/Qwen3.8-27B` | Tried after the role's HF model |
| `GRIDWRIGHT_GEMINI_API_KEYS` / `_FILE` | empty / unset | AI Studio keys (`backend/secrets/gemini_keys.txt`); tried after OpenRouter and `local` by default |
| `GRIDWRIGHT_GEMINI_BASE_URL` | `https://generativelanguage.googleapis.com/v1beta/openai` | Gemini OpenAI-compatible endpoint |
| `GRIDWRIGHT_GEMINI_MODELS_PLANNER` | `gemini-3.8-flash,gemini-3.7-flash,gemini-3.6-flash,gemini-3.5-flash` | Gemini `planner`, in order |
| `GRIDWRIGHT_GEMINI_MODELS_FAST` | `gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-3.5-flash,gemini-3.6-flash` | Gemini `fast`, in order |
| `GRIDWRIGHT_GEMINI_MODELS_VISION` | `gemini-3.8-flash,gemini-3.7-flash,gemini-3.6-flash,gemini-3.5-flash` | Gemini `vision`, in order |
| `GRIDWRIGHT_GEMINI_REASONING_EFFORT` | `low` | `reasoning_effort` sent to Gemini; blank = model default |
| `GRIDWRIGHT_GEMINI_MIN_MAX_TOKENS` | 8192 | Lowest output cap for Gemini calls (thinking counts against it) |
| `GRIDWRIGHT_LOCAL_LLM_BASE_URL` | unset | Self-hosted OpenAI-compatible server (llama.cpp); tried after OpenRouter by default |
| `GRIDWRIGHT_LLM_FREE_MODELS` | `nvidia/nemotron-3-ultra-550b-a55b:free,openrouter/free` | OpenRouter models that need no credit (`planner`, `fast`). A 402 switches the request to them on the same key at once, with no cooldown; later keys in the turn go straight to them. Listed in the model picker. Empty = off |
| `GRIDWRIGHT_LLM_FREE_MODELS_VISION` | `nvidia/nemotron-3.5-super-vl:free,openrouter/free` | The same for `vision` (image input) |
| `GRIDWRIGHT_LLM_PROVIDER_ORDER` | `openrouter,local,gemini,huggingface` | Order in which the configured providers are tried; unlisted ones go last. A model picked in the composer still goes first |
| `GRIDWRIGHT_LOCAL_LLM_MODEL` | `local` | Model name sent to it |
| `GRIDWRIGHT_LOCAL_LLM_API_KEY` | unset | Bearer token, when the server was started with `--api-key` |
| `GRIDWRIGHT_LOCAL_LLM_VISION` | false | The local model reads images; otherwise `vision` calls skip it |
| `GRIDWRIGHT_LOCAL_LLM_TIMEOUT_SECONDS` | 600 | httpx timeout per request to the local server |
| `GRIDWRIGHT_LLM_TIMEOUT_SECONDS` | 90 | httpx timeout per request (OpenRouter, Hugging Face) |
| `GRIDWRIGHT_LLM_MAX_RETRIES` | 3 | Minimum attempts per provider (at least one per key) |
| `GRIDWRIGHT_LLM_KEY_COOLDOWN_SECONDS` | 60 | Base cooldown, doubled per consecutive failure up to 16x |
| `GRIDWRIGHT_LLM_TEMPERATURE` | 0.1 | Default temperature (SLD reading passes 0.0) |
| `GRIDWRIGHT_LLM_MAX_TOKENS` | 4096 | Output cap per completion (SLD reading uses `GRIDWRIGHT_SKETCH_VLM_MAX_TOKENS`) |
| `GRIDWRIGHT_LLM_MAX_AGENT_STEPS` | 12 | Not used by the gateway; caps calls per agent loop |
| `GRIDWRIGHT_DATABASE_URL` | unset | Enables the `llm_call` usage sink |

Never put keys in docs or logs; `backend/secrets/` holds key files and is gitignored.

## 9. Tests

[test_llm_geo.py](../../backend/tests/unit/test_llm_geo.py) `TestGateway` uses `httpx.MockTransport`:
`test_parse_arguments`, `test_key_pool_rotation_and_cooldown`, `test_rate_limited_key_falls_over_to_next`,
`test_all_keys_failing`, `test_low_credit_lowers_max_tokens` (same key, cap 4096 → 3900, no attempt used),
`test_out_of_credit_reports_the_402`, `test_bad_request_is_not_retried`,
`test_huggingface_takes_over_when_openrouter_fails`, `test_low_credit_goes_to_huggingface_instead_of_a_short_reply`,
`test_a_refused_huggingface_model_falls_to_the_next`, `test_all_providers_failing_names_both`,
`test_gemini_models_per_role_before_openrouter`, `test_rate_limited_gemini_model_hands_over_to_the_next`,
`test_busy_gemini_model_hands_over_and_key_errors_are_not_model_limits`, `test_hung_gemini_model_hands_over_to_the_next`,
`test_low_credit_takes_the_short_reply_when_huggingface_fails_too`, `test_gemini_thought_signature_is_sent_back`,
`test_gemini_keys_from_file`, `test_no_keys_at_all`, `test_scripted`; plus `test_keys_file_is_merged_with_env_keys`,
`test_huggingface_keys_from_env_and_file`, `test_missing_keys_file_is_an_error`. Agent fallback:
`test_agents.py::TestLLMChat::test_falls_back_to_rules_when_llm_unavailable`.

```bash
cd backend && uv run pytest tests/unit/test_llm_geo.py -k "Gateway or keys"
```

## 10. How to extend or change this flow

- **New role** (e.g. `embedding` or `router`): add it to `Role`, add settings in config.py for both providers, add
  it to both `models` dicts in `build_providers`, and pass `role=` from the caller.
- **New provider**: add settings (keys, `_FILE`, base URL, models), a `_merge_key_file` call, an entry in
  `llm_providers`, and a `Provider(...)` in `build_providers` at the right position in the order; set
  `routes_models` only if the endpoint accepts a `models` list.
- **Change retry policy**: `_complete` is the only place; keep the "cap only goes down" property of the 402 path.
- **Streaming with tools** would need tool-call delta assembly in `_send`.
- **Expose usage history**: wire `PostgresLlmCallLog.summary` into a route.
- Update this doc, its change history, the README change log

## 11. Change history

| Date | Change | Files |
|---|---|---|
| 2026-12-27 | Role `voice_look` for the voice agent (V4.4): a picture and the tools, to a list of models of its own; a model picked in the chat does not change it | llm/gateway.py, config.py |
| 2026-10-11 | OpenRouter key-pool gateway with role-based models (ADR 0003, prompt.md §10.7) | llm/gateway.py |
| 2026-10-14 | `llm_call` usage table written through `usage_sink` (migration `0003_rulebook_validation_llm`) | db/models.py, store/postgres_rules.py |
| 2026-10-15 | `vision` role, streaming with `on_text`, `partial_json` for live SLD symbols (ADR 0010) | llm/gateway.py, llm/partial_json.py |
| — | `max_tokens` always sent; 402 "can only afford" lowering; Hugging Face fallback provider | llm/gateway.py, config.py |
| 2026-10-19 | Flow documented | — |
| 2026-10-28 | `local` provider for a self-hosted llama.cpp server, tried first; skipped for `vision` unless enabled | llm/gateway.py, config.py |
| 2026-10-28 | `gemini` provider (AI Studio, OpenAI-compatible): per-role model lists, per-model 429 cooldown, `reasoning_effort`, thought signatures echoed | llm/gateway.py, config.py, api/v1/system.py |
| 2026-10-29 | Shortened reply from a low-credit key as a last resort when every provider fails (`_CreditShortError`); a Gemini read timeout hands over to the next model; transport errors name the exception | llm/gateway.py |
| 2026-11-13 | User's model choice: `PREFERRED_MODEL` context variable (`<provider>::<model>`, set per chat turn) puts that provider first and that model at the front of its list for `planner` / `fast` (`_ordered`); `vision` keeps its order; unknown picks act as Auto. `available_models()` feeds `GET /chat/models` | llm/gateway.py, agents/service.py, api/v1/chat.py |
| 2026-12-07 | Free-model fallback: an OpenRouter 402 ("can only afford 2112") switches to `llm_free_models` on the same key instead of cooling all keys down for 60 s (`Provider.free_models`, `_complete(free=...)`); free models are pickable | config.py, llm/gateway.py, tests/unit/test_llm_geo.py |
| 2026-12-07 | `GRIDWRIGHT_LLM_PROVIDER_ORDER`; OpenRouter is tried first by default (Gemini's free tier answered 503 or hung for 90 s twice per turn, the local proxy was offline: a "hi" took 3 min of fallbacks) | config.py, llm/gateway.py, tests/unit/test_llm_geo.py, tests/conftest.py |
| 2026-11-13 | 3 s connect timeout for every provider; unreachable providers skipped for 60 s; `llm call` timing logs; `TURN_MODELS` per chat turn | llm/gateway.py, config.py |
| 2026-12-28 | Calls are traced while they run (`LlmTracer`), and `UsageService` serves metrics for `/usage`: `GET /chat/usage`, `GET /chat/usage/calls/{id}` | llm/trace.py, llm/usage.py, llm/gateway.py, store/postgres_rules.py, services/extensions.py, api/v1/chat.py, agents/narrate.py, agents/service.py |
| 2027-01-01 | Optional local Relay summary pilot with extractive fallback. | agents/service.py, services/gridwright_relay_client.py |
| 2027-01-01 | Relay 0.2 exposes parallel text streams and optional multimodal input to direct clients. Backend summaries still use a single JSON response. | gridwright-relay/src/gridwright_relay/api.py, router.py, ledger.py |
| 2027-01-02 | Relay 0.3 schedules waiting requests by workload, reserves shared token budgets and exposes authenticated queue and usage metrics. Summary requests use the background class. | gridwright-relay/src/gridwright_relay/scheduler.py, ledger.py, router.py, api.py |
| 2027-01-02 | Relay 0.4 maps requests for Gemini, Groq, NVIDIA and OpenRouter, reads a route's model details on request and moves to the next route on 404. The backend's summary call is unchanged. | gridwright-relay/src/gridwright_relay/providers.py, router.py, api.py |
