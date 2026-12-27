# Naming

The project was renamed to **Gridwright** on 2026-12-25 (it was called "Grid Planning Agent", with the package
`gridplan`). This page is the reference for names across the repository.

## The pattern

| | Main app | Study connector | Vision connector | Voice connector | 3D connector |
|---|---|---|---|---|---|
| Name in the UI and docs | **Gridwright** | **Gridwright Study** | **Gridwright Vision** | **Gridwright Voice** | **Gridwright 3D** |
| Folder | `backend/`, `frontend/` | `gridwright-study/` | `gridwright-vision/` | `gridwright-voice/` | `gridwright-3d/` |
| Python distribution | `gridwright` | `gridwright-study` | `gridwright-vision` | `gridwright-voice` | `gridwright-3d` |
| Python package (import) | `gridwright` | `gridwright_study` | `gridwright_vision` | `gridwright_voice` | `gridwright_3d` |
| CLI command | `gridwright` | `gridwright-study` | `gridwright-vision` | `gridwright-voice` | `gridwright-3d` |
| Settings prefix | `GRIDWRIGHT_` | `GRIDWRIGHT_STUDY_` | — | `GRIDWRIGHT_VOICE_` | `GRIDWRIGHT_3D_` |
| Default port | 8010 | 8095 | 8090 | 8096 | 8097 |
| Python environment used by `start.ps1` | `~/.venvs/gridwright` | `~/.venvs/gridwright-study` | `~/.venvs/gridwright-vision` | `~/.venvs/gridwright-voice` | `~/.venvs/gridwright-3d` |

The main app's settings that point at a connector use the connector's short name: `GRIDWRIGHT_STUDY_URL`,
`GRIDWRIGHT_VISION_URL`, `GRIDWRIGHT_VOICE_URL` (and `..._API_KEY`, `..._TIMEOUT_SECONDS`). Those for the 3D connector are named
after what it delivers, `GRIDWRIGHT_SCENE_URL`, as a Python setting cannot begin with a digit. A connector and the main
app share a variable name only when it means the same thing in both, for example `GRIDWRIGHT_VOICE_API_KEY`.

`gridwright-etl/` (package `gridwright_etl`, command `gridwright-etl`) is a tool, not a connector: it has no port or prefix of its own
and reads the main app's settings ([ADR 0018](adr/0018-gridwright-etl.md)).

A new connector follows the same pattern: folder and CLI `gridwright-<name>`, package `gridwright_<name>`, prefix
`GRIDWRIGHT_<NAME>_`. See [connectors.md](connectors.md).

## Identifiers that keep the old name

These are **data formats and stored names**. Changing them would break files, databases or browser state that
already exist, so they keep `gridplan` on purpose. Don't rename them.

| Identifier | Where | Why it stays |
|---|---|---|
| `gridplan.sld` and `gridplan.sld/2` | Diagram format id in `.sld.json` documents, `.nahb` manifests and PNG metadata | Saved diagrams and exported images carry it |
| `meta.gridplan` (`DiagramMeta.gridplan`, `GridplanMeta`) | The Gridwright block inside every diagram document | Same: part of the saved format and its JSON Schema |
| `https://gridplan.local/...` | `$id` of the `.nahb` JSON Schemas and the CIM extension namespace | Identifiers inside files already written |
| PostgreSQL schema `gridplan` | Default of `GRIDWRIGHT_DATABASE_SCHEMA` and the migrations | Existing databases use it; set the variable to use another schema |
| `%USERPROFILE%\.gridplan-local` | Local-mode copy of the workspace made by `start.ps1` | Existing local workspaces live there |
| `gridplan.*` browser storage keys, `gridplan-*` map layer ids | Frontend | Users' saved UI state; internal ids |
| `source="gridplan"` | Places found in the platform's own hierarchy (geocoding) | Internal tag compared in code and tests |
| `~/.cache/gridvoice-models` | Gridwright Voice's speech-model cache | Avoids downloading the models again |
