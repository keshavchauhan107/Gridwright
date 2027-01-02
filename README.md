<div align="center">

# Gridwright

**Plan power distribution networks by talking to them.**

An open-source AI agent that builds, checks and studies electricity distribution feeders from plain-language
requests, on a real map.

[Quick start](#quick-start) · [How it works](#how-it-works) · [Connectors](#connectors) ·
[Documentation](#documentation) · [Contributing](CONTRIBUTING.md)

</div>

---

## What is Gridwright?

Planning a distribution feeder means drawing every line, transformer and switch, checking it against design
rules, and running power-flow studies, usually in several separate tools.

With Gridwright, a planner describes what they want instead:

> *"Create a feeder from Riverside substation to Oak Park with 30 single-phase transformers and 3 ring main units,
> and tie it to feeder RVS-11KV-0042."*

A team of AI agents then:

1. **builds** the network, routed along real streets from OpenStreetMap, or as a single-line diagram;
2. **checks** it against a rule book of 51 design rules based on the IEC CIM standard;
3. **studies** it with OpenDSS (load flow, what-if scenarios, hosting capacity) when the Study connector is on;
4. **explains** what it did, with tables, charts and cards you can click.

Planners can also draw and edit networks by hand, import hand-drawn single-line diagrams from a photo or by holding them
up to the camera, look at the network in 3D, and control the app by voice.

## Features

| | |
|---|---|
| 💬 **Chat to plan** | Ask in plain English (or Hindi by voice). Nothing changes until you approve it. |
| 🗺️ **Real maps** | Lines follow real roads (MapLibre and OpenStreetMap). |
| 📐 **Single-line diagrams** | View and edit any feeder as a clean schematic, and export it as PNG or SVG. |
| ✅ **Design rule book** | 51 rules with sources. Every edit is checked and every check is recorded. |
| ⚡ **Power-system studies** | Load flow, what-if scenarios, losses, contingency and more, through OpenDSS. |
| 🏙️ **3D view** | Poles, conductors, transformers and substations as they stand in the street, and a check of how far the conductors are from the ground, streets and buildings. Photographed places can be shown underneath ([guide](gridwright-3d/docs/captures.md)). |
| 📷 **Photo → network** | Turn a photo or scan of a hand-drawn diagram into an editable feeder, or hold the sheet up to the camera and say "read this sketch". |
| 🎙️ **Voice control** | "Zoom to feeder 12", "add a 100 kVA transformer, then two lines", "which is the longest line?", or dictate into the chat. A step drawn by voice is applied at once; changes to existing equipment are read back first, and "undo" takes any step back. If a voice model is configured, the recording of each request is sent to it (`GRIDWRIGHT_VOICE_AGENT_SEND_AUDIO=false`: only the text), and a picture of the map or the diagram when a question needs one (`GRIDWRIGHT_VOICE_AGENT_LOOK=false`: never). With the camera on, ask about what you show ("what does this plate say?"); it only goes on when you ask for it, and a picture is only sent when you ask something (`GRIDWRIGHT_VOICE_AGENT_CAMERA=false`: no camera). |
| 🔌 **Standards and open data** | IEC CIM (61970/61968) import and export, CYME import, whole substations from Brazil's open grid database (BDGD), and an open `.nahb` file format. |
| 🤖 **Works with any AI** | OpenRouter, Google Gemini, Hugging Face or a self-hosted model. With no key, a built-in rule-based planner still works. |
| 🧩 **MCP server** | Use Gridwright's tools from Claude Desktop or any other MCP client. |

## How it works

Gridwright is **one main app** plus **optional connectors**. The main app works on its own. Each connector adds
one feature, and if a connector is missing or stopped, only that feature turns off.

```mermaid
flowchart LR
    U([Planner]) --> FE["Web app<br/>Angular + MapLibre"]
    FE --> BE["Gridwright main app<br/>FastAPI + AI agents<br/>port 8010"]
    BE --> DB[("SQLite file<br/>or PostgreSQL")]
    BE -. optional .-> ST["Gridwright Study<br/>OpenDSS studies<br/>port 8095"]
    BE -. optional .-> VI["Gridwright Vision<br/>diagram reader<br/>port 8090"]
    BE -. optional .-> VO["Gridwright Voice<br/>speech to text, spoken replies<br/>port 8096"]
    BE -. optional .-> TD["Gridwright 3D<br/>3D scenes, clearances<br/>port 8097"]
    BE -. optional .-> AI["AI model provider<br/>OpenRouter, Gemini, ..."]
```

## Quick start

### What you need

- [Python 3.12+](https://www.python.org/downloads/) and [uv](https://docs.astral.sh/uv/getting-started/installation/)
- [Node.js 22+](https://nodejs.org/) (to build the web app)
- Windows, macOS or Linux. The one-click start script is for Windows; the manual steps work everywhere.

### 1. Get the code

```bash
git clone https://github.com/<your-org>/gridwright.git
cd gridwright
```

### 2. Build the web app (once, and after UI changes)

```bash
cd frontend
npm ci
npx ng build
cd ..
```

### 3. Start the main app

```bash
cd backend
uv sync
uv run gridwright serve
```

Open **http://localhost:8010**. That's it. Your data is kept in a SQLite file, `backend/var/gridwright.db`;
for a team server, point `GRIDWRIGHT_DATABASE_URL` at PostgreSQL instead (see the [guide](docs/guide.md#the-database-sqlite-or-postgresql)).

> **Windows shortcut:** after the first setup, double-click `start.bat` (or run `.\start.ps1`). It starts the
> main app and every connector you have installed, then opens the browser. Stop everything with `.\stop.ps1`.

### 4. Optional: turn on the AI agents

Without a key, the chat uses a built-in rule-based planner that understands the common commands. For the full AI
agents, copy `.env.example` to `backend/.env` and add **one** provider key:

```bash
GRIDWRIGHT_OPENROUTER_API_KEYS=sk-or-...     # or GRIDWRIGHT_GEMINI_API_KEYS=..., or a local model
```

Every setting is explained in [`.env.example`](.env.example).

### Your first feeder

Gridwright starts with an empty workspace. Try one of these:

- In the chat, type: *"Create a feeder from <a substation> to <a place> with 10 transformers"*.
- Use the drawing tools on the right of the map to draw lines and add equipment.
- Import your own data: CYME (`.mdb`), IEC CIM exports, or `.nahb` files (see the [guide](docs/guide.md#import-your-own-data)).
- Load a real network from open data: any substation of a Brazilian utility, with low voltage, poles and loads (see the
  [BDGD guide](gridwright-etl/docs/bdgd.md)).

## Connectors

Connectors are separate services in this repository. Each has its own Python environment, tests and README. The main app
talks to them over HTTP and finds them through one setting each.

| Connector | Folder | What it adds | Turn it on with | Without it |
|---|---|---|---|---|
| **Gridwright Study** | [`gridwright-study/`](gridwright-study/) | OpenDSS studies: load flow, what-if scenarios, hosting capacity, contingency, losses | `GRIDWRIGHT_STUDY_URL=http://localhost:8095` | Study tools reply that studies are unavailable |
| **Gridwright Vision** | [`gridwright-vision/`](gridwright-vision/) | Exact, model-free reading of diagrams exported by Gridwright | `GRIDWRIGHT_VISION_URL=http://localhost:8090` | Drawings are read by the AI vision model instead |
| **Gridwright Voice** | [`gridwright-voice/`](gridwright-voice/) | Private, local speech-to-text (Whisper) for voice control, and a computer voice that reads the replies | `GRIDWRIGHT_VOICE_URL=http://localhost:8096` | The browser's own speech recognition is used |
| **Gridwright 3D** | [`gridwright-3d/`](gridwright-3d/) | The network in 3D on real ground, and the clearance check | `GRIDWRIGHT_SCENE_URL=http://127.0.0.1:8097` | There is no "3D" button |
| **Gridwright Relay** | [gridwright-relay/](gridwright-relay/README.md) | Optional local thread summaries and shared inference routing pilot | `GRIDWRIGHT_RELAY_URL=http://127.0.0.1:8098` and bearer token, or `.\start.ps1 -Relay` | Unset uses the existing gateway. Unavailable Relay falls back to extracted text |

To start a connector by hand, for example Study:

```bash
cd gridwright-study
uv sync --extra api
uv run gridwright-study serve --port 8095
```

Type `/status` in the chat to see which connectors are connected, and `/usage` for live metrics of the AI calls
([guide](docs/guide.md#ai-usage-usage)). How connectors work, and how to add a new one,
is explained in [docs/connectors.md](docs/connectors.md).

## Project layout

```
gridwright/
├── backend/              Main app: FastAPI, AI agents (LangGraph), rule engine, importers, MCP server
├── frontend/             Web app: Angular, MapLibre map, chat, single-line diagram editor
├── gridwright-study/     Connector: OpenDSS power-system studies
├── gridwright-vision/    Connector: single-line diagram image reader
├── gridwright-voice/     Connector: speech-to-text and spoken replies
├── gridwright-3d/        Connector: 3D scenes of the network and the clearance check
├── gridwright-etl/       Command that reads, checks and loads a utility's network data
├── docs/                 Guides, architecture, decisions (ADRs), and one page per feature flow
├── knowledge/            Learned design profile from your own data (optional; see knowledge/README.md)
├── start.ps1, stop.ps1   One-click start and stop on Windows
└── .env.example          Every setting, with explanations
```

## Documentation

| Read this | To learn |
|---|---|
| [User and operator guide](docs/guide.md) | AI providers, web search, the database (SQLite or PostgreSQL), the rule book, diagram import, all commands |
| [Connectors](docs/connectors.md) | How the optional services plug in, and how to add one |
| [Architecture](docs/architecture.md) | How the pieces fit together |
| [Feature flows](docs/flows/README.md) | Step by step through every feature, with links to the code |
| [Data model](docs/data-model.md) and [`.nahb` format](docs/nahb-format.md) | How networks are stored |
| [Gridwright ETL](gridwright-etl/README.md) | Inspect, check and load a utility's network data; how to add a source |
| [BDGD import](gridwright-etl/docs/bdgd.md) | How to load a real Brazilian network from open data |
| [Gridwright 3D](gridwright-3d/README.md) | How 3D scenes are made, what in them is assumed, and how to read a clearance finding |
| [Rule book](docs/rulebook.md) | The 51 design rules, with sources |
| [Decisions (ADRs)](docs/adr/) | Why things are the way they are |
| [Naming](docs/naming.md) | Names used across the project |

The API documentation is served by the running app at http://localhost:8010/docs.

## Contributing

Contributions are welcome: bug reports, documentation, rules, connectors and code. Start with
[CONTRIBUTING.md](CONTRIBUTING.md). Everyone taking part follows the [Code of Conduct](CODE_OF_CONDUCT.md).
To report a security problem, see [SECURITY.md](SECURITY.md); please don't open a public issue for it.

## Data and privacy

This repository contains **no utility data and no secrets**. Real feeder databases, the drawings made from them,
chat history and API keys stay on your machine and are excluded by `.gitignore`. If you work with a utility's data,
keep it out of commits, issues and screenshots.

## License

Gridwright is released under the [GNU Affero General Public License v3.0 or later](LICENSE) (AGPL-3.0-or-later).
You may use, modify and share it, including commercially. If you distribute a modified version, or let people use
one over a network (for example as a hosted service), you must make its complete source code available to them
under the same license. See [NOTICE](NOTICE) for copyright and third-party attributions.
