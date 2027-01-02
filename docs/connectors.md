# Connectors

Gridwright is **one main app** (`backend/` + `frontend/`) and a set of **connectors**: separate services that each
add one feature. The main app never needs a connector to start or to do its core job (building, editing, validating
and explaining networks). If a connector is not configured, stopped or broken, only its feature turns off, and the
app says so in plain words.

## The connectors

Gridwright Study power-flow results carry a feeder identifier and input revision for matching a comparison to its DSS export and for telling whether the network was edited since. Single-feeder results can include thermal and voltage margins and modeled isolation alongside violations.

| Connector | Folder | Default port | Feature | Main-app setting | When it is missing |
|---|---|---|---|---|---|
| Gridwright Study | [`gridwright-study/`](../gridwright-study/) | 8095 | OpenDSS studies: power flow, what-if scenarios, hosting capacity, capacitor placement, protection, contingency, losses | `GRIDWRIGHT_STUDY_URL` | Study tools answer that the service is not available; everything else works |
| Gridwright Vision | [`gridwright-vision/`](../gridwright-vision/) | 8090 | Exact, model-free reading of single-line diagrams that Gridwright exported (PNG/SVG) | `GRIDWRIGHT_VISION_URL` | Every drawing goes through the AI vision-model import instead |
| Gridwright Voice | [`gridwright-voice/`](../gridwright-voice/) | 8096 | Local speech-to-text (Whisper) for voice commands and dictation, and a computer voice for the replies; `speech_end` tells the app where each utterance's audio lies, so the voice agent can hear it (V4, [voice-agent.md](voice-agent.md)) | `GRIDWRIGHT_VOICE_URL` | The browser's own speech recognition is used; voice commands still work |
| Gridwright 3D | [`gridwright-3d/`](../gridwright-3d/) | 8097 | 3D scenes of feeders, poles and substations on real ground, and the check of how far conductors are from the ground, streets and buildings | `GRIDWRIGHT_SCENE_URL` | There is no "3D" button; the assistant says that the 3D view is not available |
| Gridwright Relay | [gridwright-relay/](../gridwright-relay/README.md) | 8098 | Text inference routing pilot | `GRIDWRIGHT_RELAY_URL` and bearer token | Existing routing when unset, extractive summaries on failure |

AI model providers (OpenRouter, Gemini, Hugging Face, a self-hosted server) and web search (Tavily) follow the same
rule: without a key the app falls back (to the built-in rule-based planner, or a "not configured" answer) instead of
failing.

## How a connector plugs in

```mermaid
sequenceDiagram
    participant A as Main app (backend)
    participant C as Connector
    Note over A: GRIDWRIGHT_<NAME>_URL unset → feature off, nothing is called
    A->>C: GET /health (status check)
    C-->>A: {"status": "ok"}
    A->>C: request (HTTP, JSON contract)
    C-->>A: result
    Note over A: connection error or 5xx → DependencyUnavailableError (HTTP 503)<br/>with a message the chat shows to the user
```

Every connector follows the same five rules:

1. **Own project.** It has its own folder, `pyproject.toml`, Python environment, tests, README and release pace.
2. **No shared code.** It never imports `gridwright` (the main app) and the main app never imports it
   (`gridwright-voice/tests/test_rules.py` and `gridwright-3d/tests/test_contract.py` enforce this; new connectors should
   have the same test).
3. **Contracts are files.** Requests and results are described by JSON Schemas in the connector's `docs/contracts/`
   or `schema/` folder; network data uses the platform's `docs/nahb-schema/network.schema.json`.
4. **Found through one setting.** The main app reads `GRIDWRIGHT_<NAME>_URL` (plus an optional
   `GRIDWRIGHT_<NAME>_API_KEY`, sent as `X-API-Key`, and a timeout). Unset means "off".
5. **Fails soft.** The main app's client for the connector turns "not configured", "not reachable" and server
   errors into `DependencyUnavailableError`. The API answers 503 with that message, and the agents tell the user
   the feature is unavailable. Nothing else is affected.

Each connector serves `GET /health` returning `{"status": "ok"}` when ready. `start.ps1` uses it to wait for the
connector, and the chat command `/status` shows which connectors are connected.

## Where the main app talks to each connector

| Connector | Settings (`backend/src/gridwright/config.py`) | Client | Used by |
|---|---|---|---|
| Study | `study_url`, `study_api_key`, `study_sync_wait`, `study_timeout_seconds` | `services/gridwright_study_client.py` | `agents/tools.py` (`run_study`, `what_if`, ...), study API routes |
| Vision | `vision_url`, `vision_timeout_seconds` | `sketch/vision.py` | the drawing import (`sketch/`) |
| Voice | `voice_url`, `voice_api_key`, `voice_timeout_seconds`, `voice_language`; the voice agent (in the app, not the connector): `voice_agent`, `voice_agent_send_audio`, `voice_agent_timeout_seconds`, `voice_agent_hedge_seconds`, `voice_agent_recent_turns`, `voice_agent_confirm_changes`, `voice_agent_max_steps`, `voice_agent_look`, `voice_agent_camera` | `services/gridwright_voice_client.py` | `voice/runtime.py`, `voice/stream.py`, `voice/agent.py`, `/api/v1/voice/*` |
| 3D | `scene_url`, `scene_api_key`, `scene_timeout_seconds` | `services/gridwright_3d_client.py` | `/api/v1/scenes/*`, `/api/v1/captures/*`, `/api/v1/terrain`, `agents/tools.py` (`check_clearances`) ([flow 29](flows/29-3d-view.md)) |
| Relay | `relay_url`, `relay_api_key`, `relay_timeout_seconds` | `services/gridwright_relay_client.py` | Thread summaries only, via the OpenAI-compatible bearer header |

## Run a connector

Each connector's README has the details. In short:

```bash
cd gridwright-study            # or gridwright-vision, gridwright-voice, gridwright-3d
uv sync --extra api            # see the README for optional extras
uv run gridwright-study serve --port 8095
```

Then point the main app at it, in `backend/.env`:

```bash
GRIDWRIGHT_STUDY_URL=http://localhost:8095
```

On Windows, `start.ps1` starts installed connectors from `%USERPROFILE%\.venvs\`. Relay requires the explicit `-Relay` switch. Its health endpoint checks the process only. See the [Relay guide](../gridwright-relay/README.md).

## Add a new connector

1. **Create the project** in a new top-level folder `gridwright-<name>/`, with a Python package
   `gridwright_<name>`, a CLI `gridwright-<name>` (at least `serve --port`), and env prefix `GRIDWRIGHT_<NAME>_`.
   See [naming.md](naming.md).
2. **Serve `GET /health`** returning `{"status": "ok"}` once it is ready to work.
3. **Write the contract** as JSON Schemas in `gridwright-<name>/docs/contracts/`, and test that your responses
   validate against them.
4. **Add a test that forbids imports of `gridwright`** in your connector (copy
   `test_no_main_app_or_language_model_imports` from `gridwright-voice/tests/test_rules.py`).
5. **In the main app**, add `<name>_url` (default `None`) and any key or timeout to `config.py`, write a small client
   that raises `DependencyUnavailableError` when the URL is unset or the call fails, and use it from the tools or
   routes that need it. Add a unit test that the feature reports "unavailable" when the URL is unset.
6. **Document it**: a row in the table above, the README's connector table, `.env.example`, and an optional block in
   `start.ps1` and `stop.ps1` that follows the existing ones.
