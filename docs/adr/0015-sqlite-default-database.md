# ADR 0015: SQLite is the default database; PostgreSQL stays supported

Status: accepted (2026-12-25). Amends [ADR 0007](0007-database-system-of-record-and-cim.md).

## Context
Until now the platform had two storage paths. With `GRIDWRIGHT_DATABASE_URL` set, PostgreSQL was the system of
record. Without it, the whole workspace was loaded into memory from `backend/var/workspace.nahb` and saved back as a
whole, with chats, memories, attachments and sketches in separate JSON files and folders. Every new feature needed
both paths, the file mode rewrote a large file on each change, and a new user who did not install PostgreSQL got the
weaker of the two. For an open-source release, the default must work with nothing to install.

## Decision
- **SQLite is the default database.** Without `GRIDWRIGHT_DATABASE_URL`, the app uses
  `sqlite+aiosqlite:///backend/var/gridwright.db`. PostgreSQL (`postgresql://...`) remains fully supported for teams
  and servers. Both run the same models, queries and features through SQLAlchemy.
- **Portable models.** Every column keeps its PostgreSQL type and gets a SQLite variant: `JSONB` → JSON text,
  `text[]` / `real[]` → JSON arrays, `uuid` → 32-character text, `bigint` identity keys → `INTEGER PRIMARY KEY`,
  `timestamptz` → UTC text read back as UTC-aware (`db/models.py`). PostgreSQL DDL is unchanged.
- **Dialect differences in one place** (`db/dialect.py`): the `INSERT ... ON CONFLICT` construct, SQLite's limit of
  32,766 bound parameters per statement, and connection setup. The bulk-read helper (`repository._rows_json`) uses
  `json_agg(json_build_array(...))` on PostgreSQL and `json_group_array(json_array(...))` on SQLite (3.44+ for
  `ORDER BY` inside the aggregate); the change fingerprint is computed in SQL on PostgreSQL and in Python on SQLite.
- **SQLite connections** enforce foreign keys (cascades behave as on PostgreSQL), use WAL journaling (readers do not
  block the writer) and wait up to 30 s for a lock.
- **Schema.** SQLite has no schemas, so the placeholder schema maps to none. Migrations 0001-0007 predate this ADR and
  target PostgreSQL only; a new SQLite database is created from the models, seeded with the rows those migrations
  insert (`COORDINATE_SYSTEMS`) and stamped at the newest revision. **Every new migration must run on both databases**
  (Alembic batch mode is on for SQLite).
- **Adoption.** On the first start with an empty SQLite database, an existing database-less workspace
  (`workspace.nahb`, `threads.json`, `memories.json`) is imported with the existing `db import-files` code. The files
  stay in place.
- **The database-less mode stays** for the test suite and for `start.ps1 -Local` (an empty `GRIDWRIGHT_DATABASE_URL`).
  `.nahb` stays the import/export and exchange format.
- The database integration tests run on a temporary SQLite file by default and on PostgreSQL when
  `GRIDWRIGHT_TEST_DATABASE_URL` is set (`pytest -m database`), so CI covers SQLite on every run.

## Consequences
- New users and contributors get a durable database with no setup; the storage path is the same as in production.
- Migrations need care: write them for both dialects and test them on both.
- SQLite allows one writer at a time. It suits one user or a small team on one machine; several app instances or
  heavy concurrent editing need PostgreSQL.
- The store classes keep their historical names (`PostgresStore`, `PostgresThreadStore`, ...) although they serve both
  databases.
