# ADR 0007: One PostgreSQL schema is the system of record; IEC CIM is the network ontology

Status: accepted (2026-10-12)

## Context
The product owner will supply a PostgreSQL database (URL with user, password and database) and a schema in which
the user may create, update and insert anything. All data has to live there, not in project files: networks for the
map and the single-line diagram, the equipment library, chats and sessions, and the knowledge base as Graph RAG.
A schema-scoped user can usually not install extensions (`CREATE EXTENSION postgis` needs a superuser).

The CYME databases contain only sample networks. They show what is typical, not what a valid network model is,
so rules learned from them alone are incomplete.

## Decision
- With `GRIDWRIGHT_DATABASE_URL` set, every store is a PostgreSQL adapter in `GRIDWRIGHT_DATABASE_SCHEMA`:
  `PostgresStore` (hierarchy, networks, equipment, edit log), `PostgresThreadStore` (chat threads and messages) and
  `PostgresKnowledgeRepository` (knowledge chunks with embeddings, typed graph nodes and edges, long-term memory,
  named documents such as the design profile). Nothing is written to `backend/var`.
- The schema needs no extensions: lon/lat columns instead of PostGIS geometry, `real[]` embeddings instead of
  pgvector, similarity computed in the service. The corpus is small (about a thousand chunks).
- ORM models use the placeholder schema `gridplan`; the engine's `schema_translate_map` maps it to the configured
  schema. Alembic keeps its version table in that schema and runs on startup (`GRIDWRIGHT_DATABASE_AUTO_MIGRATE`).
- On first start the training data is imported into the database, the design profile is learned from it and stored
  as a document, and the knowledge base is built. Embeddings are reused while a chunk's content hash and the
  embedder name are unchanged.
- The IEC Common Information Model (IEC 61970-301, IEC 61968-11 / -9) is the network ontology. `gridwright.cim` holds
  the classes the platform uses, the mapping of platform elements to CIM, and a CIM view of each feeder. CIM classes
  are knowledge chunks and graph nodes (`subclass_of`, `association`, `maps_to`, `governs` edges). Every rule names
  the CIM classes it constrains, and the CIM conformance rules `CIM-001`…`CIM-009` check the CIM view.

## Consequences
- Any PostgreSQL 14+ works with schema-level rights only; `gridwright db upgrade`, `db status` and `db import-files`
  manage it.
- No spatial SQL or ANN index until PostGIS or pgvector is available; both can be added as extra columns later
  without changing the domain.
- Restarts are fast (about 5 s on the training data); the first start imports the training data (about 1 minute).
- Agents can answer modelling questions from CIM (`search_knowledge` with kinds `cim`, `rule`), and validation
  covers model validity, not only similarity to the samples.
- Without a database URL the `.nahb` workspace keeps working for development (ADR 0005).
