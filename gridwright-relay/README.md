# Gridwright Relay

Relay is an optional, single-host Python inference router. Version 0.4 adds named providers and on-demand model discovery to the queues and shared token budgets of 0.3. The main app can delegate thread summaries. Other clients can use the chat profile directly. The [long-term design](../docs/gridwright-relay.md) describes the planned shared service.

## Start on Windows

From this directory with Python 3.12+ and uv installed, create a separate environment.

```powershell
$env:UV_PROJECT_ENVIRONMENT="$HOME/.venvs/gridwright-relay"
uv sync --locked
```

From the repository root, start a fresh Gridwright session with `.\start.ps1 -Relay`. The launcher generates an ephemeral shared token and sets the backend URL. Use `-RelayPort` to change port 8098. Stop the session with `.\stop.ps1`. Normal startup leaves Relay off. The launcher does not start a model.

For standalone development use this component directory and an isolated shell.

```powershell
$env:GRIDWRIGHT_RELAY_API_KEY=[guid]::NewGuid().ToString("N")
uv run gridwright-relay check
uv run gridwright-relay serve --port 8098
```

The shipped [relay.toml](relay.toml) expects an OpenAI-compatible text server at `http://127.0.0.1:8080/v1`. To serve an existing GGUF in a separate terminal, use `llama-server -m <gguf-path> --host 127.0.0.1 --port 8080 -c 4096 -np 1`. Check that memory and context are sufficient before loading a model. A local URL must point to a trusted local inference server. A proxy that forwards traffic elsewhere can defeat local-only policy.

For a manually started backend, supply the same GRIDWRIGHT_RELAY_API_KEY and set GRIDWRIGHT_RELAY_URL to the Relay origin without /v1. Keep the token out of URLs and shell history. The backend deadline defaults to 35 seconds, configurable via GRIDWRIGHT_RELAY_TIMEOUT_SECONDS. An explicit built-in planner selection skips inference. When Relay is enabled and unavailable the backend extracts text locally. Other existing AI calls continue through the original gateway.

## API

| Method and path | Behavior |
| --- | --- |
| GET /health | Public process health. Does not probe a model |
| POST /v1/chat/completions | Bearer token required. Select a profile in model. [Request](docs/contracts/chat.json) and [response](docs/contracts/completion.json) |
| GET /v1/usage | Same token. [Last 24 hours of usage](docs/contracts/usage.json) grouped by profile, route, pool and outcome |
| GET /v1/routes | Same token. Each route's provider, model and usable inputs, with the last discovery result. [Entry](docs/contracts/routeinfo.json). Never contacts a provider |
| POST /v1/routes/NAME/refresh | Same token. Ask that route's provider about its model. Returns the same entry |
| GET /v1/queues | Same token. [Current running and waiting counts](docs/contracts/queues.json) for each pool |

Example body for a local inference call. Send it with an Authorization header containing Bearer followed by the service token.

```json
{"model":"summary","messages":[{"role":"user","content":"Summarize this test sentence."}]}
```

The response reports the served model. Unsupported fields such as tools are rejected. X-Local-Only and X-Free-Only can tighten the profile. Gridwright's summary client always sends X-Local-Only=true. Relay rejects unauthorized requests (401), unknown profiles (404), invalid fields (422), full pools (429), rejected upstream requests (502), unavailable routes (503) and deadlines (504).

## Parallel and streaming requests

Set `concurrency = 2` under a pool to allow two simultaneous requests across its profiles and keys. The model server also needs two inference slots and sufficient memory for both contexts. The laptop example retains one slot to match the single-slot llama.cpp command above. Independent pools can serve requests simultaneously.

The shipped laptop pool can hold eight waiting requests. Chat waits up to 2.5 seconds and summaries wait up to 1.5 seconds per route. A full queue or expired wait advances to the next eligible route. Exhausted capacity returns 429. The overall profile deadline includes waiting and returns 504 if it expires first.

When all three classes are waiting, each cycle gives four slots to realtime, two to interactive and one to background. Empty classes are skipped. Requests within a class start in arrival order. Active streams keep their slots until completion or cancellation. A queued request uses no provider quota until admitted. Queues are in memory and clear on restart.

Set `streaming = true` on each route supporting OpenAI-style server-sent events (SSE). Send the following body to the same chat endpoint using an HTTP client that reads incrementally.

```json
{"model":"chat","stream":true,"messages":[{"role":"user","content":"Explain the feeder layout."}]}
```

Read each `data:` event as a [chunk](docs/contracts/chunk.json). Append choices[0].delta.content when present. An optional `"stream_options":{"include_usage":true}` asks compatible servers for totals. Usage-only events can have empty choices. A successful stream ends with `data: [DONE]`. Disable buffering in any intervening reverse proxy.

Before the first valid event, a failed route can fall back within the attempt budget. After the first event, a provider failure or deadline sends a generic error event and ends the stream. Treat a missing terminator as incomplete. Closing the connection cancels the upstream read and releases capacity. The profile deadline covers the entire response. Each stream consumes one request per upstream attempt regardless of chunk count.

## Multimodal inputs

Enable `images = true` or `audio = true` on a route only after verifying the upstream model. The default is false. Send a content array with up to 16 parts per message. Supported parts are text, image_url with an inline base64 PNG, JPEG or WebP data URI, and input_audio with base64 WAV or MP3 data and a format field. See the [request schema](docs/contracts/chat.json). Each encoded media field is limited to 4,194,304 characters. External image URLs are rejected. Relay skips any route missing a required capability and preserves the entire message on fallback.

These inputs are supplied as a complete request. Output is text. Bidirectional live microphone, video and synthesized audio sessions require a future realtime transport. The backend summary pilot remains non-streaming.

## Named providers

Set `provider` on a route to `gemini`, `groq`, `nvidia` or `openrouter`. Leave out `url` and `remote`: Relay fills in the provider's own endpoint, marks the route remote and rejects any other address. Keys, free eligibility and pool limits still come from you. See the [example](examples/providers.toml). The default, `compatible`, is any OpenAI-compatible server and needs a `url`.

| Provider | What Relay changes in the request |
| --- | --- |
| groq | Sends the output limit as max_completion_tokens |
| openrouter | Sets provider.require_parameters, so a host that would ignore part of the request is not used |
| gemini, nvidia, compatible | Nothing |

### Model discovery

Relay never looks up models by itself. `POST /v1/routes/NAME/refresh` reads the provider's model list once and keeps the answer for 15 minutes. A repeated call within that time returns the kept answer. The lookup follows the same rules as a chat request: X-Local-Only and X-Free-Only apply, it waits for no queue, and it counts as one request of the pool (profile `@catalog` in /v1/usage). A 429 cools the pool, and a 401 disables the key until restart.

A fresh answer can switch off `images` or `audio` when the provider says that the model lacks them. It never switches them on. Context size, output limit and tool support are for information. `listed: false` means the model was not in the list, which can be incomplete, so the route stays in use. Errors are 403 (route restricted), 404 (unknown route), 429 (no capacity), 502 (lookup failed) and 503 (no usable key).

## Configure routing

Copy relay.toml to relay.local.toml and set GRIDWRIGHT_RELAY_CONFIG to its path, or pass --config. Restart after changes. The [multi-account example](examples/multi-account.toml) uses fictional hosts and illustrative limits. The roadmap YAML is a design sketch and cannot be loaded.

| Setting | Meaning |
| --- | --- |
| free_only, max_attempts | Default true and two total upstream attempts, including rejected keys. Remote free eligibility is an operator assertion. Relay cannot verify billing |
| pools.NAME | Positive rpm and rpd, optional tpm and tpd, concurrency (default one), max_pending (default zero, maximum 1,000). Limits apply across all routes and credentials sharing that name |
| routes.NAME | provider (see above) or an OpenAI-compatible base url, upstream model and pool. For remote endpoints set remote=true, use HTTPS and supply keys as RELAY_KEY_* environment names. Set free=true only after verifying the account and model |
| profiles.NAME | Ordered routes, local_only (default true), max_output (512 tokens), deadline (30 seconds across all attempts), priority (realtime, interactive or background), queue_wait_ms (default zero) |

Profiles default to interactive. Set both max_pending and queue_wait_ms above zero to enable waiting. The multi-account example includes seven illustrative profiles. They do not connect the backend's planning, voice, 3D or ETL features to Relay automatically.

## Shared token budgets

Set `tpm` and `tpd` to positive integers for rolling 60-second and 24-hour budgets. They cover combined input and output. Omit them for unlimited local token accounting, as in the laptop configuration. Every attempted upstream request reserves the serialized request size in UTF-8 bytes plus the requested output cap. Encoded images and audio can make this planning estimate especially high.

Provider totals replace reservations when available. Relay also accepts a complete pair of prompt and completion counts. For missing totals, interrupted streams and failed attempts the reservation stays in the budget until it ages out. Existing databases are upgraded on startup. Older rows without reported totals or reservations count as zero tokens.

In /v1/usage, reported_tokens sums known totals, accounted_tokens includes outstanding estimates, and unreported_attempts counts rows missing totals. The estimate can differ from provider tokenization. Actual usage can exceed a reservation. Treat the limits as local controls, without assuming they enforce a provider's billing rules.

Use one pool for credentials sharing a quota. Use a separate route per account and model. Keys rotate within a route. A 401 or 403 disables that key reference until restart. A 429 cools the pool for numeric Retry-After seconds or 60 seconds by default. Transport failures, invalid responses, 404 (no such model, or no host for the request) and 5xx advance to the next route. No prompt or response body is written to the ledger. The backend /usage panel and Relay /v1/usage are separate in this pilot.

## Operational limits

Run one process with one worker per SQLite file. Relay locks var/relay.sqlite exclusively until shutdown. Each attempt is counted before dispatch and persists across restarts. In-flight counts, disabled keys and cooldowns are process-local. Interrupted rows still count. Manage retention of the ledger outside the rolling window. Usage excludes calls made outside Relay.

This release has one trusted service identity. Tenant isolation, distributed scheduling, tool execution and GPU scheduling remain future work. Do not expose it as a public endpoint. Do not rely on operator labels as a spending guarantee. Keep remote routes disabled for private testing.

## Development

See [AGENTS.md](AGENTS.md) for checks. Use the relay-engineer and relay-reviewer roles and the $relay-check and $relay-config skills from the repository root. Tests use mock providers and temporary ledgers.
