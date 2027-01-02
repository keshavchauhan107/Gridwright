# Gridwright Relay

Architecture roadmap · [Running pilot and TOML configuration](../gridwright-relay/README.md) · [Future configuration sketch](relay.example.yaml)

Relay 0.4 includes named providers with on-demand model discovery, bounded workload queues and shared rolling token budgets alongside parallel streaming, optional image and audio inputs and opt-in backend summaries. Scheduling is per pool in a single Python process. Tenant-level fairness and distributed reservations remain future work. Use the component README for current capabilities.

### Runtime decision

Keep profile selection and HTTP streaming in asynchronous Python. A dedicated thread serializes SQLite admission and completion so disk writes do not stall other streams. Model servers can use native C++ or GPU runtimes independently. Measure event-loop delay, queue time, selection CPU, time to first token and gaps between chunks under representative traffic before extracting a native routing function. Consider C++ for a measured CPU bottleneck such as tokenization or ranking a large candidate set. A second process boundary would add serialization and deployment costs.

Relay decides where a model request can run, when it can start and how much it can spend. Gridwright decides what the request means, which tools the user can run and whether a proposed change is valid. This preserves [ADR 0003](adr/0003-llm-plans-code-builds.md).

## Service boundary

Use a sibling Python service named `gridwright-relay` with a proposed local URL of `http://127.0.0.1:8098` and backend setting `GRIDWRIGHT_RELAY_URL`. Start with one process. Keep the current [gateway](../backend/src/gridwright/llm/gateway.py) interface as the application adapter. Switch between direct and Relay modes at deployment time. In Relay mode, Relay alone owns upstream retries, account selection and provider credentials.

```mermaid
flowchart TD
  UI[Browser] --> BE[Gridwright backend and agents]
  BE --> Domain[Study, 3D, Vision and Voice]
  BE --> R[Relay API]
  ETL[ETL jobs with optional AI] --> R
  Domain -. optional inference only .-> R
  R --> P[Identity, data policy and capability checks]
  P --> Q[Fair queues by tenant and workload]
  Q --> D[Reserve budget and dispatch]
  D --> C[Approved cloud accounts]
  D --> L[Local llama.cpp]
  D --> G[Private GPU model servers]
  D <--> S[Shared quota and concurrency state]
  R --> A[Usage ledger and metrics]
  D --> A
```

The browser continues to call the backend. Keep existing connectors unchanged until they have a real inference use case. ETL remains a CLI. An optional enrichment job can use the same client. A laptop endpoint is reachable only from the same host unless explicitly networked. Never route another customer's work to a developer laptop.

## Workloads

Keep source, workload and capability separate. A 3D request can be text, a tool call or an image. Priority follows the workload and caller permissions. Capability determines eligible models.

| Workload | Example inference | Required behavior |
| --- | --- | --- |
| Voice | Interpret a transcript | Short deadline, reserved slots, native audio only when sending audio |
| Chat | Answer a question | Stream text, support cancellation |
| Planning | Propose feeder edits | Tool calls, tested schema fidelity, backend validation and approval |
| What-if | Translate a request to a scenario or explain results | Validate scenario, run Study, ground explanations in returned values |
| 3D | Select a camera action or interpret a screenshot | Tools for actions, vision for images. Geometry and clearances stay in 3D |
| Vision | Extract a hand-drawn diagram | Image input and structured output, keep exact diagram parsing first |
| Summary | Compress an agent thread | Prefer low-cost text, allow deferral |
| ETL | Suggest ambiguous field mappings | Queue in batches, validate mappings before import |

For example, a user asks to add a load and show the resulting voltage in 3D. The backend sends a what-if planning call, validates the proposed scenario, runs Study and passes the computed values to the 3D viewer. A follow-up explanation can use a cheaper text model. All calls share one trace and turn budget. The simulation and rendering consume zero model requests.

## API and configuration

Expose an OpenAI-compatible subset of `POST /v1/chat/completions` with streams, tools and JSON schema. The model field selects a logical profile such as `planning`. Preserve tool IDs, finish reasons, usage and cancellation. Use separate endpoints for embeddings and durable batch jobs when needed. Keep embedding model versions and vector dimensions pinned per index.

Authenticate the calling service. Derive tenant, user, workspace, data classification and allowed profiles from verified backend claims or a registered job identity. Bind a stable request ID to the tenant and payload digest. Reject conflicting reuse. A turn ID groups distinct agent steps. Return a trace ID, actual model and usage, with no key material. Expose health, readiness, allowed profiles and tenant-scoped usage. Restrict account configuration, tests, limits, audit and emergency disable controls to administrators.

The [example](relay.example.yaml) uses illustrative operator limits. Validate configuration before activation, reject unknown references, publish a version atomically and keep a rollback version. Configure providers, accounts, secret references, project or organization pools, endpoint trust, model capabilities, prices, context limits, queues and workload overrides. Store credential values outside configuration. A tenant may bring its own provider account. Require explicit permission before falling back to a shared account or charging another budget.

## Selection and accounting

1. Reject unauthorized requests and apply privacy rules before ranking. A local-only request may wait or fail if GPUs are busy. It can never spill to a cloud provider. Block unverified pricing in free-only mode. A model name alone cannot establish a free billing tier.
2. Filter by enabled account, endpoint, modality, tools, context including output allowance, evaluation threshold and health. Keep the same model for a tool sequence where practical. Do not silently drop images, schema, tools or prompt context.
3. Enforce user, tenant, turn and workload budgets. Queue fairly across tenants within each class. Reserve interactive slots, age waiting jobs, cap queue length and reject expired work. A bulk import cannot consume all interactive capacity.
4. Rank eligible routes by workload quality, expected finish time, available quota and cost. Use round-robin for ties. Rotate healthy credentials within the selected account. A provider account can have several projects and several keys. Map every key to all applicable quota scopes, including shared model families. Two keys sharing one 20-request pool still have 20 requests combined.
5. Atomically reserve one request, estimated tokens using each provider's accounting rules, maximum estimated spend and an in-flight slot across all applicable limits. A failed reservation consumes nothing. Reconcile against reported usage, keep uncertain charges conservative and expire abandoned concurrency leases. Respect provider reset windows and external use. Record each attempt separately from the logical request.
6. Honor rate-limit reset signals at the affected scope. Disable a rejected credential on authentication failure. Treat permission errors as route restrictions. Retry transient failures with jitter only within the total deadline and attempt cap. Stop after streaming content or tool fragments. Relay never executes tools. Return a typed error with retry timing if no route qualifies.

## Deployment and operations

| Stage | Deployment | Move forward when |
| --- | --- | --- |
| Developer | One process, SQLite ledger, in-memory queues, one local inference slot | Concurrent users or multiple workers need shared limits |
| Shared | Stateless API replicas, PostgreSQL configuration and ledger, Redis atomic reservations, durable batch workers | Queue delay or GPU utilization misses workload goals |
| GPU fleet | Private inference servers behind adapters, pools by model and data boundary | Add replicas based on sustained queue time and token throughput |

Rebuild local daily counters from the ledger after restart. In shared mode use a single atomic authority for overlapping limits. Stop admission for affected pools if accounting is unavailable. Avoid independent per-replica counters. Track GPU memory, active sequences, queued tokens, context size and first-token latency. Keep models warm and batch compatible requests on the inference server.

Measure peak arrivals, calls per turn, prompt and generated tokens, time to first token, queue delay, retries, failures, quality and spend by tenant, workload, account and model. Keep prompts and responses out of shared logs by default. Feed aggregated usage into Gridwright's existing /usage view. Show measured usage, configured caps and provider-confirmed remaining balances separately.

For sizing, 20 active users sending one turn every 30 seconds at three model calls per turn generate 120 calls/minute before retries. At 3,000 input and 500 output tokens per call, that is 360,000 input and 60,000 output tokens/minute. At five seconds average service time, expect ten in-flight calls on average. Benchmark bursts and long prompts before setting concurrency. Multiple keys do not create capacity. Plan predictable production demand against measured GPU throughput or contracted quotas.

## Migration and acceptance

1. Add workload and trace labels to the existing backend adapter. Preserve planner, fast, vision, voice, voice_text and voice_look behavior. Label planning, chat, 3D and what-if explicitly at their call sites. Compare proposed routing decisions offline without duplicating provider calls.
2. Pilot summaries through Relay. Preserve streaming, usage and error contracts. Keep the existing rule planner available during outages. Roll back by changing the deployment mode.
3. Enable planning and what-if after tool and schema evaluations. Add vision and voice after modality and latency checks. Add shared accounting before the second replica. Introduce local GPU pools once evaluated on representative tasks.
4. Test two keys sharing one pool, simultaneous last-slot reservations, daily reset, worker crash, duplicate IDs, canceled streams, tenant isolation, local-only outages, zero-spend enforcement and batch saturation. Verify one upstream attempt budget across all layers. Load-test with fake providers before using live quota.
