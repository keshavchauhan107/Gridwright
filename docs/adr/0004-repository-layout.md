# ADR 0004: Repository layout

Status: accepted (2026-10-11), revised the same day; revised 2026-12-25 (rename to Gridwright)

## Context
The platform was first built in a sub-folder because the repository root held an earlier OpenStreetMap
map-agent prototype. That prototype was removed at the product owner's request, and the product was named
**Gridwright**, with `.nahb` as its native file format.

## Decision
The platform lives at the repository root:

```
backend/     FastAPI service, Python package `gridwright`
frontend/    Angular app `gridwright`
docs/        architecture, data model, .nahb format, ADRs
knowledge/   design profile learned from the CYME networks
training data/  CYME training databases (EQP.mdb, NET.mdb)
prompt.md    master specification
```

Identifiers that cannot contain spaces use `gridwright` (package, CLI, `GRIDWRIGHT_` settings prefix). The
file format keeps its own name, `nahb`.

## Consequences
- GitHub picks up `.github/workflows/ci.yml` directly.
- Data paths resolve from the repository root (`GRIDWRIGHT_TRAINING_DATA_DIR` overrides them).

## Revision 2026-12-25: renamed to Gridwright, connectors at the top level

The product, until then called "Grid Planning Agent" (package `gridplan`), was renamed **Gridwright** for its
open-source release. The standalone services became connectors with one naming pattern: `gridwright-study/`,
`gridwright-vision/`, `gridwright-voice/` (folder and CLI), `gridwright_<name>` (package), `GRIDWRIGHT_<NAME>_`
(settings). Each connector is optional; the main app runs without any of them (see `docs/connectors.md`).

Data-format identifiers keep `gridplan` so existing files and databases stay readable: the `gridplan.sld` diagram
format, the `meta.gridplan` block, the `https://gridplan.local/` schema ids, the PostgreSQL schema `gridplan`
and `%USERPROFILE%\.gridplan-local`. The full list is in `docs/naming.md`.

Private material (utility data in `training data/`, drawings rendered from it, the learned design profile, chats,
logs, secrets and confidential documents) is excluded by `.gitignore` and never published.
