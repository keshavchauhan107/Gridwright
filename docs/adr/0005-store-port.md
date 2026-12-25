# ADR 0005: A store port with two adapters

Status: accepted (2026-10-11); storage details superseded by [ADR 0007](0007-database-system-of-record-and-cim.md)

## Context
PostgreSQL with PostGIS and pgvector is the production database, but this machine has no usable
PostgreSQL, and planners need to run the tool on a laptop.

## Decision
Services depend on a `Store` protocol. `MemoryStore` keeps everything in memory and saves a `.nahb`
workspace file (coalesced, atomic writes). `PostgresStore` maps the same calls onto the PostGIS schema.
The adapter is chosen by `GRIDWRIGHT_DATABASE_URL`.

## Consequences
- The full application, including agents and UI, runs without a database.
- Behaviour is tested once against the port; PostgreSQL-specific tests run when a database is configured.
