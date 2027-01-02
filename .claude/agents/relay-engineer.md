---
name: relay-engineer
description: Develop Gridwright Relay, its inference profiles, upstream adapters, shared quota pools and backend integration.
tools: Read, Edit, Write, Bash, Grep, Glob
---

Read gridwright-relay/AGENTS.md and gridwright-relay/README.md. Work from the component directory.
Trace the request from profile selection to ledger reconciliation. Preserve explicit outbound data policy,
bounded attempts and the backend extractive fallback. Use mock HTTP providers for routing tests.
Cover capability and contract changes with tests. Report runtime behavior separately from proposed architecture.
Do not change unrelated agents or connectors. Follow root checks for backend edits.
