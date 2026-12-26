# Gridwright ETL (`gridwright-etl/`, package `gridwright_etl`)

Reads network data of a utility, checks it, and loads it into [Gridwright](../README.md). Every kind of source goes
through the same steps, so a new one needs only an adapter that reads it.

```mermaid
flowchart LR
  A["Source<br/>BDGD · CYME · CIM · .nahb"] --> B["Adapter<br/>read and translate"]
  B --> C["Shared steps<br/>region name, ground elevation"]
  C --> D["Checks<br/>consistency · coverage · rule book"]
  D -->|errors| X["Report only,<br/>nothing written"]
  D --> E["Report"]
  D --> F[".nahb file"]
  D --> G["Database of the app"]
```

| Source | `--source` | What it is | Read by |
|---|---|---|---|
| BDGD | `bdgd` | Open network database of a Brazilian distributor: `.gdb` folder or `.gdb.zip` ([guide](docs/bdgd.md)) | this package |
| CYME | `cyme` | Folder with `EQP.mdb` and `NET.mdb` (Windows, Access driver) | the platform's importer |
| IEC CIM | `cim` | Terminal export: folder with `combined.csv` or `connectivity.csv` | the platform's importer |
| Gridwright file | `nahb` | A `.nahb` file from an earlier run or from the app | the platform's reader |

## Install

```bash
cd gridwright-etl
uv sync                 # installs ../backend with it
```

On Windows with the repository inside OneDrive, keep the environment outside it:
`UV_PROJECT_ENVIRONMENT=~/.venvs/gridwright-etl UV_LINK_MODE=copy uv sync`.

## Use

```bash
uv run gridwright-etl sources                              # the kinds of source
uv run gridwright-etl inspect Utility.gdb.zip              # its substations, to choose from
uv run gridwright-etl run Utility.gdb.zip -s RVS --out rvs.nahb --report rvs.json     # try it, change nothing
uv run gridwright-etl run rvs.nahb --db                    # load the checked file beside what is there
uv run gridwright-etl run rvs.nahb --db --replace          # or instead of what is there
```

| Option of `run` | Meaning |
|---|---|
| `-s`, `--substation CODE` | Only this substation; repeat for several. A BDGD needs at least one |
| `--source NAME` | The kind of source, when it cannot be told from the path |
| `--dem DIR` | Folder with Copernicus GLO-30 tiles: fills the ground elevation of poles and towers that have none |
| `--region-name NAME` | Another name for the region, the top level of the hierarchy |
| `--out FILE.nahb`, `--report FILE.json` | Write the result, and the report with all three checks |
| `--db` | Load into the app's database |
| `--replace` | With `--db`: first remove every network, its diagrams, checks and history, the hierarchy and the equipment library. Conversations, sketches, memories and the rule book stay. Asks first; `--yes` skips the question |

**Before `--replace`, back up the database and stop the app.** Start the app afterwards: it builds its knowledge
index from the new network. The database changes in one transaction, so a failed import leaves it as it was.

The settings are the app's own, read from `backend/.env` whatever folder you run the command in. `run --db` prints
which database it wrote to, and `--replace` names it in its question.

## What a run tells you

1. **Report**: counts, and everything the adapter corrected, assumed or left out, each with a code and examples.
2. **Coverage**: how much of the network has the data that studies and 3D need, for example line impedances, source
   impedances, load curves, pole heights. A gap is no error; the study service states what it assumes instead.
3. **Rule book**: the findings the app will show for the imported feeders.

A reference that leads nowhere is an error (`INTEGRITY`). Then nothing is written and the exit code is 1.

## Add a source

Write one class with three methods and add it to a list: [docs/adding-a-source.md](docs/adding-a-source.md).

## Layout

```
gridwright-etl/
├── src/gridwright_etl/
│   ├── cli.py            sources, inspect, run
│   ├── pipeline.py       one run: adapter, shared steps, consistency check
│   ├── model.py          SourceAdapter (what an adapter must offer), Extract (what it returns)
│   ├── check.py          consistency, coverage, rule book
│   ├── load.py           to a .nahb file, to the database
│   ├── gis.py            layers of any file GDAL reads, in WGS84; in-memory tables for tests
│   ├── elevation.py      Copernicus GLO-30 tiles
│   ├── naming.py         codes in the platform's patterns
│   ├── selection.py      keep some substations, rename the region
│   ├── settings.py       the app's settings
│   └── sources/          bdgd/, cyme.py, cim.py, nahb.py; the list of adapters
├── tests/                made-up data only; no database server or source file needed
├── tools/backend_fixture.py    writes the made-up network the backend's tests use
└── docs/                 bdgd.md, adding-a-source.md
```

## Not a connector

Study, Vision and Voice are [connectors](../docs/connectors.md): services the app calls over HTTP, with no shared code.
This is a tool a person runs, and it uses the platform as a library: one data model, one rule book, one way into the
database. The dependency goes one way. The app never imports or calls this package and runs without it
([ADR 0018](../docs/adr/0018-gridwright-etl.md)).

## Develop

```bash
uv run pytest -q
uv run ruff check . && uv run ruff format --check . && uv run mypy
```

After a change to the BDGD adapter that alters its result, run `uv run python tools/backend_fixture.py`; a test fails
until you do. Never commit source files, results or names from a real network: the tests use made-up ones
([CONTRIBUTING](../CONTRIBUTING.md)).
