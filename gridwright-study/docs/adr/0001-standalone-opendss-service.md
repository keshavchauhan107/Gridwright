# ADR 0001 — A standalone OpenDSS study service with no language model

Date: 2026-12-11. Status: accepted.

## Context

Gridwright needs engineering studies beyond its own balanced-per-phase backward/forward sweep:
what-if scenarios, DER impact, hosting capacity, capacitor placement, fault duty and reach, BESS siting with
schedules, contingencies, energy losses. OpenDSS covers all of these for unbalanced distribution networks.

## Decision

1. Build it as a separate project `gridwright-study/` (package `gridwright_study`), like `gridwright-vision/`: own environment, own
   release cadence, HTTP API and MCP server, contracts as JSON Schemas, no imports from `gridwright`.
2. OpenDSS through `opendssdirect-py` (DSS C-API): cross-platform, one engine per process, no COM.
3. No LLM inside the service. The main app's new `engineer` specialist turns questions into typed requests and
   narrates typed results. This keeps every number reproducible and testable ("LLM plans, code builds", main
   ADR 0003).
4. The network and equipment travel inline in each request. The service never reads the platform database.
5. Every default used for missing data is reported in `result.assumptions`.

## Consequences

- The main app can run without the service; the engineer specialist is registered only when
  `GRIDWRIGHT_STUDY_URL` is set.
- Long studies are asynchronous (job id + polling); chat turns do not block past a short wait.
- Results are only as good as the impedance, rating and source data; the assumptions list makes that visible.
- The existing in-app load flow stays for validation rules (fast, no dependency); studies use OpenDSS.
