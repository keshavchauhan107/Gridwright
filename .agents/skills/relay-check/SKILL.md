---
name: relay-check
description: Verify Gridwright Relay offline after changes to routing, credentials, quota accounting, fallback or API contracts. Use for Relay smoke tests or regressions.
---

# Verify Gridwright Relay

Read gridwright-relay/AGENTS.md and run its checks from gridwright-relay/. Use the locked environment.

1. Run the offline pytest suite. For targeted triage, use `uv run pytest tests/test_service.py -k "rotation or fallback or parallel or restrictions"`.
2. Validate the shipped configuration with an ephemeral token in a dedicated PowerShell process. Set `$env:GRIDWRIGHT_RELAY_API_KEY=[guid]::NewGuid().ToString('N')` then run `uv run gridwright-relay check --config relay.toml`. The check does not call a model.
3. If a backend change is involved, run the backend checks from the root guide with dotenv loading disabled. See gridwright-relay/README.md for the pilot behavior.
4. Report passed, failed and skipped checks. Distinguish offline checks from provider availability. Never display private configuration or tokens.
