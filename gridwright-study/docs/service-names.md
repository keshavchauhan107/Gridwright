# Service names

Chosen 2026-12-11; renamed with the project to the Gridwright family on 2026-12-25 (see `../../docs/naming.md`). The platform already uses one lowercase word per project for code identifiers
(`gridwright`, `gridwright_vision`) and a hyphenated folder (`gridwright-vision/`). This service follows the same pattern.

## Chosen

| What | Name |
|---|---|
| Product name (UI, docs) | **Gridwright Study** (the Study panel, "Run a study") |
| Folder | `gridwright-study/` |
| Python package | `gridwright_study` |
| CLI, MCP server name | `gridwright-study` |
| Env prefix | `GRIDWRIGHT_STUDY_` |
| Main-app setting | `GRIDWRIGHT_STUDY_URL` |
| HTTP port | 8095 |
| Database schema (when PostgreSQL) | `gridwright_study` |
| Main-app specialist agent | `engineer` |
| Finding rule-id prefix | `STUDY-` (`STUDY-PF-001` undervoltage, `STUDY-SC-001` interrupting rating, `STUDY-DER-001` hosting limit) |
| UI actions added to the main app | `show_overlay`, `clear_overlay`, `open_panel` |
| Map layers added to the main app | `gridplan-study-sections`, `gridplan-study-nodes`, `gridplan-study-markers` |

Internal component names (used in code, docs and logs): Exporter, Scenario composer, Engine, Study catalogue,
Optimisers, Violation checker, Overlay builder, Results store, Job queue, UI director (the prompt/agent, not a
runtime component).

## Alternatives considered

| Candidate | Why not |
|---|---|
| `gridsim` / "GridSim" | Says simulation, hides scenarios and optimisation; several products use it. |
| `feederlab` / "FeederLab" | Good, but the service will also take substation-level and multi-feeder cases. |
| `whatif` | Only half the job (studies without a change are the other half). |
| `dsslab` / `opendss-service` | Names the engine, not the capability; a pandapower or PowerModels backend may be added later. |
| `powerlens`, `gridprobe`, `voltscope` | Brandable but opaque; engineers search for "study". |
| `scenarioforge` | Marketing tone; too long as a CLI. |
| `gridplan.studies` (inside the backend) | Rejected by ADR 0001: the OpenDSS dependency, process model and release cadence differ from the chat backend. |

If a brand name is wanted later, keep `gridwright_study` as the identifier and put the brand in the UI only, as was done
with "Gridwright" over `gridwright`.
