# ADR 0009: The rule book is versioned data in the database; CIM reference feeders are training data

Status: accepted (2026-10-14)

## Context
The product owner added `training data/CIM`, an IEC CIM terminal export of 65 radial feeders. They asked for three
things:
- a detailed network creation rule book, researched against published sources and the data;
- an implementation that validates every created network against those rules;
- rules stored so that they are read from the database at the end, with every kind of data in the database.

Until now rule metadata lived in Python decorators. Parameters were code defaults or values learned from the design
profile. Validation results were returned but never stored, and LLM usage was counted in memory only.

## Decision
- **Rules are data, the checks are code.** `backend/src/gridwright/rules/rulebook.yaml` is the single source of rule
  metadata:
  - statement, rationale and evidence;
  - references resolved against a shared source list;
  - CIM classes, equipment types and parameter names.

  Checks register by id (`@rule("TOPO-008")`), and the engine fails at import if code and rule book disagree. This
  follows ENTSO-E QoCDC (rule records with severity and named thresholds) and W3C SHACL (a shapes graph separate from
  the engine, with severities and deactivation).
- **The database holds the effective rule book.** On every start the YAML is synchronised into `rulebook` and
  `rule_definition` (idempotent, skipped when its content hash is unchanged).
  - Built-in fields follow the YAML.
  - The operator's fields (enabled, severity, parameter overrides set with `PATCH /rules/{id}`) survive. A rule
    whose severity was never changed follows a new default.
  - Rules that leave the YAML are retired, not deleted.
  - Every change is written to `rule_change`.
  - Without a database the same behaviour runs in memory.
- **Every validation uses the effective rule book and is recorded.** Runs on `create`, `edit`, `import`, `manual`
  and `agent` are stored in `validation_run` and `validation_finding`, with trigger, actor, thread and rule-book
  version. `nominal_kv` comes from the feeder's voltage, not a global 11 kV.
- **Graph RAG serves the effective rule book.** Rule chunks carry rationale, evidence, parameters and sources.
- **`docs/rulebook.md` is generated in part.** The narrative is written by hand. The catalogue section is generated
  from the YAML (`gridwright rulebook export`), and a test fails on drift.
- **New rules come from the CIM data.** Ten rules (TOPO-007, TOPO-008, PROT-005, PROT-006, EQP-003, EQP-004,
  CAP-001, CAP-002, DER-001, CIM-010) were calibrated on both training sets before they were accepted. Two were
  reformulated during calibration:
  - TOPO-007 checks devices at section ends, because CYME records the feeding side per device;
  - EQP-004 does not compare X0 with X1, because screened cables have X0 < X1.
- **The CIM importer reads the reference feeders into the platform model.** `gridwright.importers.cim` reads
  `combined.csv` into circle `CIMREF` and derives 422 datasheets. It is imported once on first start
  (`GRIDWRIGHT_AUTO_IMPORT_CIM`) and validated (`import` runs). Export artefacts are reported in the import report,
  not hidden.
- **Migration 0003 is schema only.** It adds the rule book, rule changes, validation runs and findings, and the
  `llm_call` log, which the OpenRouter gateway writes through a usage sink. Reference data is loaded by the
  application, so schema and rule-book versions evolve independently. A PostgreSQL test compares the models with
  the migrated schema.

## Consequences
- Operators can tune rules without a deploy. Every finding can be traced to the rule-book version and settings that
  produced it.
- A rule's text, severity or parameters change only through the YAML (reviewed in code) or the audited API.
- First start imports 65 more feeders (about 10 s plus validation). Later starts are unchanged (about 1.5 s on the
  test database).
- No CIM feeder passes without errors. The errors are data conventions (pad-mounted transformers without modelled
  fuses, 24.9 kV-class primaries) and real overloads; they are open questions in `prompt.md` section 17.
- Rule logic still needs Python. A rule expressed purely as data (for example SHACL shapes over the CIM view) would
  be a further step if non-developers must author new checks.
