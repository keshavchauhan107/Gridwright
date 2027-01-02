---
name: relay-config
description: Design or update Gridwright Relay TOML profiles, loopback or HTTPS routes, account key references and shared quota pools. Use for configuring a new endpoint or diagnosing a rejected route.
---

# Configure Gridwright Relay

Read gridwright-relay/AGENTS.md and README.md. Use the component directory. The runtime format is TOML. Start from relay.toml, examples/providers.toml (Gemini, Groq, NVIDIA, OpenRouter: set provider, leave out url) or examples/multi-account.toml.

1. Identify the workload and allowed data destinations. Preserve local-only defaults unless the user explicitly requests remote routing. Use only environment variable names for upstream keys.
2. Map accounts sharing a quota to the same pool. Set conservative rolling limits and concurrency. Never infer independent allowances from the number of credentials.
3. Give each workload an ordered route list, deadline and maximum output. Keep the backend summary pilot local. Avoid declaring unverified remote pricing free.
4. Validate using `uv run gridwright-relay check --config <path>` with disposable values for referenced variables in a separate shell. Run the offline tests. Report the configured scope and any unverified eligibility. Avoid live inference during configuration checks.
