# ADR 0018: imports are a package of their own, gridwright-etl

Status: accepted (2026-12-26). Amends [ADR 0017](0017-cim-grid-model-and-bdgd-import.md).

## Context
Each import so far had its own command with its own options, report, file output and way into the database. The BDGD
importer alone is about 3,000 lines and brings pyogrio with GDAL, which the app never needs. More utilities and formats
will follow, and each would have repeated the same work around its reader.

## Decision
- **`gridwright-etl/` is a package with one command** for all sources: `inspect` what is in a file, `run` it. An
  adapter reads one kind of source and returns a `NahbDocument` with an `ImportReport`. Selection of substations, ground
  elevation, checks, report, `.nahb` file and database loading are shared.
- **It uses the platform as a library.** It imports `gridwright` for the data model, the rule book, the `.nahb` format and
  the database. The app never imports or calls it. So it is not a connector: those are services with contracts and no
  shared code ([connectors.md](../connectors.md)), and an import that writes the platform's own tables would need a copy
  of the whole model.
- **The result of an import is a `.nahb` document**, in memory or as a file. `gridwright.services.import_service.
  persist_document` stores it in one transaction, whatever its source. A `.nahb` file is itself a source, so a large
  import can be read once, looked at, and loaded later.
- **The BDGD importer moved** there with its tests. The CYME and CIM importers stay in the backend, because the app uses
  them when it first starts; adapters offer them through the same command.
- **Every import is checked the same way**: references (an error stops the import), coverage of the data that studies and 3D
  need, and the rule book.

## Alternatives considered
- **A service with an API**, started with the app. An import is run a few times a year by one person, takes minutes, and
  replaces data: a command with a report fits better than a service that waits.
- **No import of `gridwright`**, exchanging files by JSON Schema like the connectors. The data model, code patterns, rule
  book and sealed file format would exist twice and drift apart.
- **An importer configured by a mapping file** instead of code. It suits tables that already say what is connected to what.
  Real sources need rules for what the data means, which a mapping does not express. It can come later as one more
  adapter.

## Consequences
- The backend's environment stays without GDAL. Its tests use a made-up network that a tool in `gridwright-etl` writes
  (`backend/tests/fixtures/utility_network.json`); a test there fails when it is out of date.
- `gridwright-etl` must be updated together with the backend. Both are in one repository and have one version of the model.
- The settings, and so the target database, are the app's own (`backend/.env`), from any working directory.
