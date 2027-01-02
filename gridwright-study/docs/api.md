# HTTP API and MCP tools

Base URL `http://localhost:8095`. Auth: `X-API-Key` when `GRIDWRIGHT_STUDY_API_KEY` is set.

| Method | Path | Body / query | Response |
|---|---|---|---|
| GET | `/health` | — | `{status, engine_version, workers}` |
| GET | `/catalogue` | — | study types with options schema, overlays, rule ids |
| POST | `/studies` | `StudyRequest` with `study_type` | 200 with the result when it finishes within `?wait=` seconds (0-600), else 202 `{study_id, status}`. A repeated `request_id` returns the earlier study with `reused: true` |
| POST | `/what-if` | `StudyRequest` with `scenario` + `studies` | same |
| GET | `/studies/{id}` | — | `StudyResult` |
| POST | `/studies/{id}/rerun` | optional `{network or networks, equipment, substation?, profiles?}`, `?wait=` | like `/studies`: the same question (type, options, scenario, limits) as a new study with `rerun_of`, on the network given or, without a body, on the network it had. Equipment that only the scenario names is taken from the earlier request when the body lacks it. The earlier study is not changed |
| POST | `/revision` | `{network or networks, equipment, substation?}` | `{input_revision}` of that network, without solving: equal to a stored result's when nothing changed |
| GET | `/studies` | `?feeder=&type=&limit=` | list of runs, newest first: `study_id, feeder, study_types, status, created, finished, summary, input_revision, scenario_name, engine_version, service_version, rerun_of` |
| GET | `/studies/{id}/overlays/{name}` | `?level=` (default: the study's first level) | `StudyOverlay` (ETag, 304 on `If-None-Match`) |
| GET | `/studies/{id}/elements` | `?kind=&level=&case=&sort=&order=&top=&ids=&where=&at_least=&at_most=` | rows of the [results table](results-table.md): every section, transformer, node, load, device or lateral |
| GET | `/studies/{id}/artifacts/{file}` | — | `feeder.dss`, `result.json`, CSVs, PNGs |
| POST | `/export` | `{network, equipment, frequency_hz?, check?}` | `{dss, counts, assumptions, check: {converged, dead_nodes, unreachable_sections}}` |
| DELETE | `/studies/{id}` | — | 204 |

Errors: request validation fails with 422 `{error: "invalid_request", message, details}` at submit. Problems found
while running (unknown ids, a place without lonlat, a study type of a later phase) give a result with
`status: "failed"`, `error` (message) and `error_code` (`unknown_id`, `place_unresolved`, `not_supported`,
`invalid_request`, `engine_error`). A solve that does not converge is not an error: the result has
`engine.converged: false` and a `STUDY-PF-005` finding. 401 `unauthorised` without the right `X-API-Key` when
`GRIDWRIGHT_STUDY_API_KEY` is set (`/health` stays open).

## Where a result came from

Every result says what produced it: `study_id` (the run), `input_revision` (SHA-256 of the network, its equipment and
the substation, whatever the order of elements), `engine.version` and `service_version`, `assumptions`, `created` and
`finished` (ISO 8601, UTC) and, for a rerun, `rerun_of`. Options, scenario, limits and load profiles are not part of
the revision. They are in the stored request, which a rerun repeats. Runs are never overwritten. A run stored by
version 0.1.0 gets its revision from its stored request when it is first asked for; a service of that version can go on
using the same results folder.

## MCP tools (`gridwright-study mcp`)

`run_study`, `what_if`, `rerun_study`, `study_status`, `get_study` (digest; `full=true` for everything), `list_studies`,
`compare_studies`, `get_overlay` (first 200 values), `get_elements` (the results table), `catalogue`. They return the
digest of `gridwright_study.digest`. Arguments match the HTTP bodies. For MCP clients that cannot send a whole network,
`run_study` and `what_if` also accept `{feeder, gridwright_url}` and fetch the network from the main app's API
(read-only), with the equipment the scenario asks for. `what_if` takes `compare_with`.

## Change history

| Date | Change |
|---|---|
| 2026-12-11 | First version |
| 2027-01-02 | 0.2.0: `POST /studies/{id}/rerun`, `POST /revision`, MCP `rerun_study`; results carry `created`, `finished`, `service_version`, `rerun_of`; `GET /studies` gives times as ISO 8601 (were seconds) and says where each run came from; `input_revision` no longer depends on the order of elements |
| 2026-12-12 | As implemented: wait/202 semantics, idempotent `request_id`, failed results, export body, MCP tool list |
| 2027-01-02 | `GET /studies/{id}/elements`, MCP `get_elements`, `compare_with` in MCP `what_if` |
