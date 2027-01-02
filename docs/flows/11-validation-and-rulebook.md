# Validation and the rule book

> Part of the [flow docs](README.md). Last verified against the code: 2026-10-19.

## 1. What it does

Every feeder is checked against the **network creation rule book**. The rule book has 51 rules: topology, phases, voltage, protection, equipment, loading, geography, naming, CIM conformance, and sketch import. A check produces **findings**: rule id, severity, message, the elements it concerns and, for some rules, edit commands that fix it. Validation runs on its own after a feeder is created, edited, imported from the CIM reference data or approved from a sketch. It also runs when a user presses *Validate* and when an agent calls `validate_feeder`. Recorded runs go to a validation history.

Rules are **data plus code** ([ADR 0009](../adr/0009-rulebook-as-data-and-cim-reference-feeders.md)):
- `rules/rulebook.yaml` holds every rule's metadata: title, severity, statement, rationale, evidence, sources, CIM classes and parameter names.
- Python functions hold the check logic. They bind to the YAML by rule id.
- On startup the YAML is synchronised into the database (or into memory when there is no database). Operators can then disable a rule, change its severity or override its parameters through `PATCH /api/v1/rules/{id}`. Every such change is audited.
- Validation always runs against this *effective* rule book.
- The catalogue section of `docs/rulebook.md` is generated from the YAML. A test fails when the document and the YAML drift apart.

## 2. Entry points

| Trigger | Where | Calls |
|---|---|---|
| App startup | `lifespan` in [main.py:49](../../backend/src/gridwright/main.py#L49) | `RulebookService.sync()` |
| CLI `gridwright rulebook sync` | [cli.py:187](../../backend/src/gridwright/cli.py#L187) | migrate, then `RulebookService(PostgresRulebookRepository).sync()` |
| CLI `gridwright rulebook export` | [cli.py:172](../../backend/src/gridwright/cli.py#L172) | `render_catalogue` + `replace_catalogue` → `docs/rulebook.md` |
| CLI `gridwright rulebook list` | [cli.py:161](../../backend/src/gridwright/cli.py#L161) | prints `builtin_rulebook()` |
| CLI `gridwright import-cim` | [cli.py:82](../../backend/src/gridwright/cli.py#L82) | `_print_validation` (built-in book, not recorded); with `--db`, `import_cim_reference` (recorded as `import`) |
| UI shield button (network tools) | [network-tools.component.ts:39](../../frontend/src/app/features/map/network-tools.component.ts#L39) | `WorkspaceStore.validateActive()` → `POST /api/v1/feeders/{code}/validate` |
| UI "Validate active feeder" (map settings) | [map-view.component.ts:88](../../frontend/src/app/features/map/map-view.component.ts#L88) | same |
| Click a finding | [findings-panel.component.ts:56](../../frontend/src/app/features/map/findings-panel.component.ts#L56) | `mapCommands.next({kind:'highlight'})` |
| `POST /api/v1/feeders/{code}/validate` | [feeders.py:190](../../backend/src/gridwright/api/v1/feeders.py#L190) | `NetworkService.validate(trigger="manual", actor="user")` |
| `POST /api/v1/feeders/{code}/fix` | [feeders.py:197](../../backend/src/gridwright/api/v1/feeders.py#L197) | `NetworkService.auto_fix(actor="user")` (no UI button calls it today) |
| `GET /api/v1/rulebook`, `GET/PATCH /api/v1/rules…`, `GET …/changes`, `GET /api/v1/feeders/{code}/validations`, `GET /api/v1/validations/{run_id}` | [api/v1/rules.py](../../backend/src/gridwright/api/v1/rules.py) | `RulebookService` |
| Agent tool `validate_feeder` | [tools.py:793](../../backend/src/gridwright/agents/tools.py#L793) | `NetworkService.validate(trigger="agent")` + `show_findings` UI action |
| Agent tool `auto_fix` (mutating) | [tools.py:831](../../backend/src/gridwright/agents/tools.py#L831) | `NetworkService.auto_fix(actor="agent")` |
| Feeder create / edit / undo | [network_service.py:188](../../backend/src/gridwright/services/network_service.py#L188), [:105](../../backend/src/gridwright/services/network_service.py#L110) | `validate(trigger="create" / "edit")` |
| CIM reference import (first start) | [bootstrap.py:80](../../backend/src/gridwright/services/bootstrap.py#L80) | `validate(trigger="import", actor="cim-import")` per feeder |
| Sketch review / approval | [sketch/service.py:490](../../backend/src/gridwright/sketch/service.py#L490), [:645](../../backend/src/gridwright/sketch/service.py#L653) | not recorded while reviewing; `trigger="sketch"` on approval |
| Knowledge build | [knowledge/service.py:112](../../backend/src/gridwright/knowledge/service.py#L112) | `RulebookService.catalogue()` → rule chunks |

## 3. Flow at a glance

```mermaid
sequenceDiagram
    participant UI as FindingsPanel / NetworkTools
    participant WS as WorkspaceStore
    participant API as feeders.py validate
    participant NS as NetworkService.validate
    participant RS as RulebookService
    participant Repo as Rulebook/ValidationRun repository
    participant ENG as rules.engine.validate
    participant CHK as checks / cim / cim_practice
    participant DB as PostgreSQL

    Note over RS,DB: startup: RulebookService.sync() → repo.sync(builtin_rulebook()) → rulebook, rule_definition, rule_change
    UI->>WS: validateActive()
    WS->>API: POST /api/v1/feeders/{code}/validate {}
    API->>NS: validate(code, rule_ids=None, trigger="manual", actor="user")
    NS->>NS: store.get_network, feeder(), node_index(), library(), run_load_flow()
    NS->>RS: active()
    RS->>Repo: load() (cached until a PATCH)
    Repo->>DB: SELECT rulebook, rule_definition
    NS->>ENG: validate(RuleContext, rule_ids, book)
    ENG->>ENG: effective_params(); _select(enabled feeder-scope rules)
    loop each selected rule
        ENG->>CHK: REGISTRY[id].check(ctx) → Finding*
        ENG->>ENG: apply operator severity, rule-book title
    end
    ENG-->>NS: ValidationReport
    NS->>RS: record(report, trigger, actor, thread_id)
    RS->>Repo: record(ValidationRun.of(...))
    Repo->>DB: INSERT validation_run, validation_finding (batches of 2000)
    NS-->>API: ValidationReport
    API-->>WS: JSON {findings, counts, rules_run, rulebook_version}
    alt Request still current for the selected feeder
        WS->>WS: Publish findings and counts with the feeder identity
    else Selection, network or request changed
        WS->>WS: Discard response without a notification
    end
    UI->>WS: click finding → mapCommands.next({kind:'highlight', ids})
    WS-->>UI: MapViewComponent.runCommand → gridplan-highlight layer + fitBounds
```

## 4. Step-by-step walkthrough

### 4.1 Rule metadata: `rulebook.yaml` and its model

1. **`rules/rulebook.yaml`** ([file](../../backend/src/gridwright/rules/rulebook.yaml)) has these top-level parts:
   - `id: gridplan-network-rulebook` and `version: "2026.10.3"`.
   - `title` and `description`.
   - `sources`: citation keys with `title` and `url`.
   - `parameters`: each `RuleParams` field with its unit and description.
   - `rules`: a list of rule entries. Each entry has these keys:
     - `id` (pattern `^[A-Z]+-\d{3}$`), `title`, `category`, and optional `scope` (`feeder` by default, or `hierarchy` or `sketch`);
     - `severity`, and optional `enabled`;
     - `statement`, `rationale`, `evidence`;
     - `references`, a list of `{source, clause, url?}`;
     - `cim_classes`, `equipment_types`, `parameters`.

   The header comment says to bump `version` when a rule is added or removed, or when its statement changes.
2. **`builtin_rulebook()`** ([rulebook.py:157](../../backend/src/gridwright/rules/rulebook.py#L157)) is `@cache`d. It reads the YAML and calls `parse_rulebook` ([:127](../../backend/src/gridwright/rules/rulebook.py#L127)), which:
   - resolves each reference's `source` key against `sources`. An unknown key raises `ValueError`. The url falls back to the source's url.
   - validates each rule into `RuleDefinition` ([:45](../../backend/src/gridwright/rules/rulebook.py#L45));
   - sorts the rules by id.

   `Rulebook._consistent` ([:93](../../backend/src/gridwright/rules/rulebook.py#L93)) rejects duplicate ids, and parameter names that are not fields of `RuleParams`, in both `parameters` and `param_overrides`.
3. `RuleDefinition` carries the *effective* `severity` and `enabled`, plus these operator fields:
   - `default_severity`: the built-in severity, set once the rule has been stored;
   - `param_overrides` and `revision`;
   - `customised` ([:70](../../backend/src/gridwright/rules/rulebook.py#L70)): true when the rule is disabled, has overrides, or its severity differs from the default.

   `cim_uris` turns `cim_classes` into `cim:Xxx` strings.
4. **`Rulebook.effective_params(base)`** ([:111](../../backend/src/gridwright/rules/rulebook.py#L111)) merges the `param_overrides` of every **enabled** rule over `base`, and re-validates the result as `RuleParams`. Overrides apply to the whole book, not to one rule. `nominal_kv` is read by VOLT-001 and VOLT-002, and `demand_factor` by PROT-004, LOAD-001 and LOAD-002. Overriding `demand_factor` on one of those rules changes it for every rule that uses it, including `RuleContext.node_kva`. When two rules override the same parameter, the later rule id wins.
5. **`Rulebook.content_hash()`** ([:119](../../backend/src/gridwright/rules/rulebook.py#L119)) is a SHA-256 of the book's JSON without `param_overrides` and `revision`. The PostgreSQL sync uses it to skip work when the YAML has not changed.

### 4.2 Rule logic and binding

1. **Primitives** live in [base.py](../../backend/src/gridwright/rules/base.py):
   - `Severity` (`error|warning|info`, [:25](../../backend/src/gridwright/rules/base.py#L25)).
   - `Finding` ([:31](../../backend/src/gridwright/rules/base.py#L31)).
   - `RuleParams` ([:44](../../backend/src/gridwright/rules/base.py#L44)): the tunable limits with code defaults. Some are replaced by the learned design profile; see 4.4.
   - `RuleContext` ([:82](../../backend/src/gridwright/rules/base.py#L82)). It holds `net`, `library`, `params`, `feeder`, `other_feeder_nodes` and `load_flow`. It also has these lazy helpers:
     - `graph` (`NetworkGraph`) and `cim` (`feeder_to_cim`, built on first use);
     - `node_kva` (downstream kVA × `demand_factor`);
     - `section_current_a` (phase-aware: 1, 2 or 3 phases);
     - `equipment(device)`;
     - `mode` (GEO by default).
2. **`Rule`** ([base.py:148](../../backend/src/gridwright/rules/base.py#L148)) is a frozen dataclass: id, title, severity, category, description, check and CIM references. `Rule.finding(ctx, message, elements, *, severity, suggestion, fix)` builds a `Finding` with the rule's defaults.
3. **Registration.** `@rule("ID")` ([base.py:183](../../backend/src/gridwright/rules/base.py#L183)) stores the function in `CHECKS` ([:179](../../backend/src/gridwright/rules/base.py#L179)) and raises on a duplicate id. `capped()` ([:195](../../backend/src/gridwright/rules/base.py#L195)) yields the first 25 findings of a rule and then one "... and N more" summary finding. Most checks also cap their own output at `MAX_LISTED = 25`.
4. The checks live in three modules:
   - [checks.py](../../backend/src/gridwright/rules/checks.py): TOPO-001..006, TIE-001, PH-*, VOLT-*, PROT-001..004, EQP-001/002, LOAD-*, ENV-001, VD-001, GEO-*, NAME-001.
   - [cim.py](../../backend/src/gridwright/rules/cim.py): CIM-001..009. These read the CIM view `ctx.cim`; the `_summary` helper reports each rule as one finding.
   - [cim_practice.py](../../backend/src/gridwright/rules/cim_practice.py): TOPO-007/008, PROT-005/006, EQP-003/004, CAP-*, DER-001, CIM-010. These are calibrated on the CIM reference feeders. The module docstring lists the equipment `params` and device `attributes` they read.

   VD-001 runs only when `ctx.load_flow` is set. LOAD-001 prefers load-flow currents when they exist.
5. **Binding.** [engine.py](../../backend/src/gridwright/rules/engine.py) imports the three modules for their side effects, then calls `_bind(builtin_rulebook())` at import time ([engine.py:27](../../backend/src/gridwright/rules/engine.py#L27), called at [:41](../../backend/src/gridwright/rules/engine.py#L41)).
   - `_bind` compares the ids of `scope: feeder` rules with `CHECKS`.
   - If an id has no code, or code has no entry, it raises `RuntimeError("rule book and implementations differ …")`. The app fails to start.
   - Otherwise it fills `REGISTRY` with `Rule` objects that carry the **built-in** severity and title.

   Checks look up their rule with `_r("ID") = REGISTRY["ID"]`. `hierarchy` and `sketch` scope rules have no `@rule` function: HIER-001 is handled by `validate_hierarchy`, and the SKETCH rules by `gridwright.sketch.validate` (see [21-sld-sketch-import.md](21-sld-sketch-import.md)).

### 4.3 Startup synchronisation (YAML → effective rule book)

1. `build_services` ([container.py:83](../../backend/src/gridwright/services/container.py#L83)) calls `_rulebook_service(store)` ([:95](../../backend/src/gridwright/services/container.py#L110)).
   - With a `PostgresStore`, it builds `RulebookService(PostgresRulebookRepository, PostgresValidationRunRepository)`.
   - Otherwise it builds `RulebookService()`, which uses the in-memory repositories.

   The same `RulebookService` instance is passed to `NetworkService`.
2. `lifespan` ([main.py:49](../../backend/src/gridwright/main.py#L49)) runs `prepare_database` and then `await services.rulebook.sync()`. This happens before seeding, before profile loading and before the CIM reference import, so the import validates against a synchronised book.
3. `RulebookService.sync()` ([rulebook_service.py:37](../../backend/src/gridwright/services/rulebook_service.py#L37)) calls `self.rules.sync(builtin_rulebook())`, clears the `_active` cache, and logs the number of changed rules.
4. **`PostgresRulebookRepository.sync`** ([postgres_rules.py:84](../../backend/src/gridwright/store/postgres_rules.py#L84)) runs in one transaction:
   - If the `rulebook` row exists with the same `content_hash`, it returns `[]` and does nothing else ([:88](../../backend/src/gridwright/store/postgres_rules.py#L88)).
   - Otherwise it upserts the `rulebook` row: version, title, description, parameters, hash and `synced_at`.
   - For each built-in rule it calls `merge(builtin, stored)` ([repository.py:90](../../backend/src/gridwright/rules/repository.py#L90)). `merge` keeps the stored `enabled` and the stored severity *only if the operator changed it* (stored severity ≠ stored default). It also keeps the overrides whose parameter the rule still lists. It takes every other field from the YAML and bumps `revision` when anything changed.
   - Each changed rule is upserted into `rule_definition` with `updated_by='rulebook-sync'`, and a `rule_change` row `{"rulebook_version", "revision"}` is added.
   - Stored rules that are no longer in the YAML get `retired_at = now()` and a `rule_change` row `{"retired": true}`. They are retired, not deleted.
5. **`InMemoryRulebookRepository.sync`** ([repository.py:143](../../backend/src/gridwright/rules/repository.py#L143)) applies the same `merge` to its in-process copy, without the hash short-cut.
6. `RulebookService.active()` ([rulebook_service.py:45](../../backend/src/gridwright/services/rulebook_service.py#L45)) returns the effective book. It is cached in `_active` behind an `asyncio.Lock`. If `load()` raises `NotFoundError` (the database was never synchronised), it syncs first. `PostgresRulebookRepository.load` ([postgres_rules.py:144](../../backend/src/gridwright/store/postgres_rules.py#L144)) reads the newest `rulebook` row and its non-retired `rule_definition` rows, ordered by id.

### 4.4 Running validation: `NetworkService.validate`

`NetworkService.validate(feeder_code, *, net=None, feeder=None, rule_ids=None, with_load_flow=True, trigger=None, actor="system", thread_id=None)` ([network_service.py:231](../../backend/src/gridwright/services/network_service.py#L231)) is the single gateway. Every production caller in section 4.6 goes through it.

1. It loads `net` from the store unless the caller passed one. Create, edit, import and sketch pass the network they just built, which saves a read.
2. It resolves the `Feeder` through `HierarchyService`. A `NotFoundError` leaves `feeder=None`.
3. **Parameters.** It sets `params = self.params` with `nominal_kv = feeder.voltage_kv`, so a 33 kV or 24.9 kV feeder is not judged at 11 kV. `self.params` is built by `params_from_profile` ([container.py:33](../../backend/src/gridwright/services/container.py#L33)): learned envelope maxima for `max_transformers`, `max_installed_kva` and `max_conductor_length_3p_m`. With a database, `load_database_profile` replaces them with the stored profile through `Services.apply_profile` ([container.py:63](../../backend/src/gridwright/services/container.py#L63)).
4. It reads `store.node_index()` and passes every *other* feeder's node ids as `other_feeder_nodes` (used by TOPO-005 and TIE-001). It also reads `store.library()`.
5. If `with_load_flow` is set and the network has a head node and loads, it runs `run_load_flow` (see [10-load-flow-analysis.md](10-load-flow-analysis.md)).
6. It builds the `RuleContext` and calls **`engine.validate(ctx, rule_ids, await self.rulebook.active())`** ([engine.py:116](../../backend/src/gridwright/rules/engine.py#L116)):
   - `ctx.params = book.effective_params(ctx.params)`: operator overrides go on top of the profile and the feeder voltage.
   - `_select` ([:109](../../backend/src/gridwright/rules/engine.py#L109)) takes the `scope == "feeder"` rules that are in `REGISTRY`. With `rule_ids=None` it keeps only **enabled** rules. With explicit `rule_ids` the listed rules run **even if disabled**.
   - Each check runs inside `try`. If a check raises, the error is logged and replaced by a single *warning* finding "Rule could not be evaluated: …", so one broken rule does not hide the others.
   - **Severity override** ([:141](../../backend/src/gridwright/rules/engine.py#L141)): a finding whose severity equals the rule's built-in default gets the operator's severity. Graded findings keep theirs, for example LOAD-002's `info` for loading between the warn and max levels, or TOPO-001's `warning` for "no source". The title is replaced by the effective title.
   - It returns `ValidationReport` ([:61](../../backend/src/gridwright/rules/engine.py#L61)) with `feeder_code`, `findings`, `counts` (all three severities, zero-filled), `rules_run` and `rulebook_version`. `passed` is true when there are no errors. `summary()` returns `{feeder, passed, counts, by_rule, rulebook_version}`.
7. **Recording.** When `trigger is not None`, it calls `RulebookService.record(report, trigger, actor, thread_id)` ([rulebook_service.py:70](../../backend/src/gridwright/services/rulebook_service.py#L70)), which calls `ValidationRun.of(...)` ([repository.py:54](../../backend/src/gridwright/rules/repository.py#L54)) and then `runs.record`:
   - **PostgreSQL** ([postgres_rules.py:219](../../backend/src/gridwright/store/postgres_rules.py#L219)) inserts the `validation_run` row and flushes to get its UUID. It then bulk-inserts `validation_finding` rows (`seq` = finding index) in chunks of 2,000, in the same transaction.
   - **In memory** ([repository.py:180](../../backend/src/gridwright/rules/repository.py#L180)) keeps a `deque(maxlen=50)` per feeder plus an id index, and evicts the oldest run. Runs are lost when the process restarts. They are not written to the `.nahb` workspace.
8. It returns the report. Callers return either the report or `report.summary()`.

### 4.5 Operator changes: PATCH a rule

1. `PATCH /api/v1/rules/{rule_id}` with a `RulePatch` body ([repository.py:24](../../backend/src/gridwright/rules/repository.py#L24)): `enabled?`, `severity?`, `param_overrides?` (replaces the previous overrides) and `reset` (default false). The route ([rules.py:64](../../backend/src/gridwright/api/v1/rules.py#L64)) calls `RulebookService.update_rule(rule_id, patch, actor="api")` ([rulebook_service.py:63](../../backend/src/gridwright/services/rulebook_service.py#L63)).
2. The repository applies the patch with `apply_patch(rule, patch)` ([repository.py:111](../../backend/src/gridwright/rules/repository.py#L111)):
   - `reset` first restores `enabled=True`, the default severity and empty overrides.
   - Then the given fields are applied.
   - An override key that the rule does not list in `parameters` raises `ValidationFailedError` (HTTP 422).
   - `revision` is incremented, and the result is re-validated as `RuleDefinition`. A bad override value type also fails here.
3. **PostgreSQL** ([postgres_rules.py:166](../../backend/src/gridwright/store/postgres_rules.py#L166)) locks the row with `SELECT … FOR UPDATE`. It returns 404 if the rule is missing or retired. It updates `enabled`, `severity`, `param_overrides`, `revision`, `updated_by` and `updated_at`, then adds a `rule_change` row with `change = patch.model_dump(exclude_none=True)`, for example `{"enabled": false, "reset": false}`. The in-memory repository appends a `RuleChange` to a per-rule list.
4. The service clears `_active`, so the **next validation uses the change**. The route returns the updated `RuleInfo` through `GET /rules/{id}`.
5. The knowledge corpus has its own rule chunks, built by `rule_chunks` in [knowledge/corpus.py:78](../../backend/src/gridwright/knowledge/corpus.py#L78). They pick up the change only on the next knowledge build; see [17-knowledge-graph-rag-and-memory.md](17-knowledge-graph-rag-and-memory.md).

### 4.6 Every caller of validation

| Caller | Trigger / actor | Recorded? | Notes |
|---|---|---|---|
| `NetworkService.create_feeder` ([:183](../../backend/src/gridwright/services/network_service.py#L188)) | `create` / `user` (REST) or `agent` (tool `create_feeder`) | yes | `CreateResult.validation = report.summary()`; see [08](08-feeder-design-and-builder.md) |
| `NetworkService.apply` ([:105](../../backend/src/gridwright/services/network_service.py#L110)) | `edit` / caller's actor (`user`, `agent`, `undo`) | yes, unless `validate_after=False` | `relayout` passes `validate_after=False`; `undo` re-enters `apply` as actor `undo`; see [06](06-network-editing-and-undo.md) |
| `POST /feeders/{code}/validate` ([feeders.py:190](../../backend/src/gridwright/api/v1/feeders.py#L190)) | `manual` / `user` | yes | body `{"rule_ids": [...]}` optional |
| Agent `validate_feeder` ([tools.py:793](../../backend/src/gridwright/agents/tools.py#L793)) | `agent` / `agent`, `thread_id` | yes | also used by the rule planner fallback and the MCP server |
| `import_cim_reference` ([bootstrap.py:67](../../backend/src/gridwright/services/bootstrap.py#L67)) | `import` / `cim-import` | yes | first start (`ensure_cim_reference`) or `gridwright import-cim --db` |
| `SketchService.approve` ([sketch/service.py:653](../../backend/src/gridwright/sketch/service.py#L653)) | `sketch` / approver | yes | the review-time `_validate` ([:483](../../backend/src/gridwright/sketch/service.py#L490)) passes no trigger |
| `NetworkService.auto_fix` ([:263](../../backend/src/gridwright/services/network_service.py#L268)) | none for the first validation | no | the `apply` that follows records an `edit` run |
| CLI `_print_validation` ([cli.py:118](../../backend/src/gridwright/cli.py#L118)) | — | no | calls `engine.validate` directly with the **built-in** book |

The CYME seed import (`ensure_seed_data`) and `.nahb` import do **not** run rules. `.nahb` import checks only `Hierarchy.integrity_errors()`.

### 4.7 Auto-fix

`NetworkService.auto_fix(feeder_code, rule_ids, *, actor, thread_id)` ([network_service.py:268](../../backend/src/gridwright/services/network_service.py#L268)):

1. Validates without recording.
2. Collects every `Finding.fix` command and de-duplicates them by their sorted items.
3. Returns `None` if there is nothing to apply.
4. Otherwise calls `apply(..., summary="Auto-fix N finding(s)")`. That call writes an undoable `CommandRecord` and records an `edit` validation run.

Rules that propose fixes:

| Rule | Fix command |
|---|---|
| PH-001 | `update_section` phase, when the parent is single-phase |
| PROT-003 | `update_device` with `equipment_id`: the best fuse from `_best_fuse` |
| GEO-002 | `update_device` with `length_m` set to the drawn length |
| CIM-007 | `update_device` with `state: closed` |

REST `POST /feeders/{code}/fix` returns `{"applied": bool, "result": ChangeResult|null}`. The agent tool `auto_fix` is `mutating=True`, so it goes through the approval flow ([13](13-approvals-threads-and-attachments.md)). It returns `applied: 0` with a message when no fix exists. The validator specialist's prompt ([prompts.py:89](../../backend/src/gridwright/agents/prompts.py#L89)) tells it to validate, explain, auto-fix and re-validate. Details in [14-agent-tools-and-specialists.md](14-agent-tools-and-specialists.md).

### 4.8 Frontend

1. **Trigger.** Both buttons call `WorkspaceStore.validateActive()` ([workspace.store.ts:198](../../frontend/src/app/core/workspace.store.ts#L198)): the shield icon in `NetworkToolsComponent` and the map-settings button in `MapViewComponent`. Both are disabled without an active feeder. `validateActive` calls `ApiService.validate(code)` ([api.service.ts:59](../../frontend/src/app/core/api.service.ts#L59)), which sends `POST /api/v1/feeders/{code}/validate` with body `{}`, so all enabled rules run. Findings have one writer at a time ([findings-state.ts](../../frontend/src/app/core/findings-state.ts)): a validation or study takes a ticket when it is asked for, and the one asked last wins whatever the order of the answers. A feeder change, active network edit or undo turns away every ticket taken before. A study of an earlier network never writes findings ([27](27-gridwright-study-standalone.md) §6).
2. **Agent path.** `validate_feeder` appends a UI action `{"type":"show_findings","feeder","findings":[up to 50, errors first, without fix]}`. `WorkspaceStore.applyActions` ([workspace.store.ts:223](../../frontend/src/app/core/workspace.store.ts#L223)) checks the action and finding feeder codes against the active selection before updating the same `findings` signal. The chat can also render findings inline with the OpenUI `Findings` component ([16](16-generative-ui-openui.md)).
3. **`FindingsPanelComponent`** ([findings-panel.component.ts](../../frontend/src/app/features/map/findings-panel.component.ts)) shows only when `store.findings()` is non-empty:
   - a header with the source (Validation or Study), active feeder and error and warning counts. Clicking the header minimises the panel, and × clears the findings.
   - one row per finding, with a severity dot, the `rule_id` and the message.

   Clicking a row runs `show(f)` ([:56](../../frontend/src/app/features/map/findings-panel.component.ts#L56)), which emits `mapCommands.next({kind:'highlight', ids: f.element_ids})`.
4. **Highlight.** `MapViewComponent.runCommand` ([map-view.component.ts:384](../../frontend/src/app/features/map/map-view.component.ts#L384)) finds the features of `store.activeGeojson()` whose `id` is in the set, or whose `layer:id` is. Element ids are the same strings the GeoJSON uses as feature ids: `section:S1`, `node:N1`, and device uids such as `fuse:FU-3` ([services/geojson.py](../../backend/src/gridwright/services/geojson.py)). The matches are written to the `gridplan-highlight` source, drawn as a red blurred line and a red circle ([:260](../../frontend/src/app/features/map/map-view.component.ts#L261)). The map then fits to their bounding box. Findings with no element ids, such as feeder-level LOAD-003 and NAME-001, highlight nothing.
5. **Device properties.** `DevicePropertiesComponent` ([device-properties.component.ts:84](../../frontend/src/app/features/map/device-properties.component.ts#L84)) filters `store.findings()` by the selected device's uid. It shows a badge and a list of those findings.

## 5. Data contracts

**`POST /api/v1/feeders/{code}/validate`**: request `{}` or `{"rule_ids": ["PROT-003"]}`. Response (`ValidationReport`):

```json
{
  "feeder_code": "RVSD-11KV-013272",
  "findings": [
    {"rule_id": "PROT-003", "severity": "warning", "title": "Fuse sized for its transformers",
     "message": "Fuse FU-3 (FUSE_100A) is 4.2x the 23.6 A full-load current of 1 transformer(s)",
     "feeder_code": "RVSD-11KV-013272", "element_ids": ["fuse:FU-3", "transformer:T-3"],
     "suggestion": "Use FUSE_40A",
     "fix": [{"op": "update_device", "type": "fuse", "id": "FU-3", "equipment_id": "FUSE_40A"}]}
  ],
  "counts": {"error": 0, "warning": 1, "info": 0},
  "rules_run": ["CAP-001", "CAP-002", "CIM-001", "..."],
  "rulebook_version": "2026.10.3"
}
```

**`GET /api/v1/rules?category=protection`** returns `RuleInfo[]` ([engine.py:44](../../backend/src/gridwright/rules/engine.py#L44)). Fields: `id, title, severity, category, description` (the statement), `references` (the `cim:` URIs), `scope, enabled, rationale, evidence`, `sources: Reference[]`, `equipment_types`, `parameters` (name → effective value) and `customised`. The effective parameter values use `services.networks.params` as base, not a feeder's voltage. **`GET /api/v1/rules/{id}`** returns one rule, or 404.

**`GET /api/v1/rulebook`** returns `RulebookInfo` ([rules.py:24](../../backend/src/gridwright/api/v1/rules.py#L24)): `{id, version, title, description, parameters: {name: {unit, description}}, rules: 51, enabled: 51, customised: ["PROT-003"]}`.

**`PATCH /api/v1/rules/{id}`** takes `{"enabled": false}`, `{"severity": "error"}`, `{"param_overrides": {"fuse_ratio_max": 2.5}}` or `{"reset": true}`. It returns the updated `RuleInfo`.

**`GET /api/v1/rules/{id}/changes?limit=50`** (1–500) returns `RuleChange[]` `{rule_id, actor, change, created_at}`, newest first. The actor is `api` for operator edits and `rulebook-sync` for synchronisation.

**`GET /api/v1/feeders/{code}/validations?limit=20`** (1–200) returns `ValidationRun[]`, newest first, with `findings: null`. **`GET /api/v1/validations/{run_id}`** returns one run with its findings, or 404. `ValidationRun` ([repository.py:40](../../backend/src/gridwright/rules/repository.py#L40)) has these fields: `id` (UUID), `feeder_code`, `trigger`, `actor`, `thread_id`, `rulebook_version`, `passed`, `counts`, `rules_run`, `created_at` and `findings`.

**Frontend `Finding`** ([models.ts:40](../../frontend/src/app/core/models.ts#L40)) has `rule_id, severity, title, message, feeder_code, element_ids, suggestion?`. It has no `fix`. The `show_findings` `UiAction` carries `findings?: Finding[]`.

**Tables** (migration `0003_rulebook_validation_llm`, models in [db/models.py](../../backend/src/gridwright/db/models.py)):

| Table | Key columns | Written by |
|---|---|---|
| `rulebook` | `id` PK, `version`, `title`, `description`, `parameters` (JSON), `content_hash`, `synced_at` | sync |
| `rule_definition` | `id` PK, `rulebook_id` FK, `category`, `scope`, `title`, `statement`, `rationale`, `evidence`, `references` JSONB, `cim_classes`, `equipment_types`, `parameters`, `default_severity`, `severity` (CHECK error/warning/info), `enabled`, `param_overrides`, `revision`, `updated_by`, `created_at`, `updated_at`, `retired_at` | sync, PATCH |
| `rule_change` | `id` bigserial, `rule_id`, `actor`, `change` JSON, `created_at` | sync, PATCH |
| `validation_run` | `id` UUID PK, `feeder_code` (no FK, so the audit trail outlives the feeder), `trigger`, `actor`, `thread_id`, `rulebook_version`, `passed`, `counts`, `rules_run`, `created_at`; index `(feeder_code, created_at)` | `NetworkService.validate` with a trigger |
| `validation_finding` | PK `(run_id, seq)`, `run_id` FK ON DELETE CASCADE, `rule_id` (indexed), `severity`, `title`, `message`, `element_ids`, `suggestion`, `fix` JSONB | same |

## 6. State, persistence and side effects

| What | Database mode | MemoryStore (.nahb) mode |
|---|---|---|
| Built-in rule book | `builtin_rulebook()` `@cache`, process lifetime | same |
| Effective rule book | `rulebook` + `rule_definition`, cached in `RulebookService._active` until a PATCH or sync | `InMemoryRulebookRepository`; operator changes are lost on restart |
| Rule audit | `rule_change` | in-process list per rule |
| Validation history | `validation_run` + `validation_finding`, unbounded | `InMemoryValidationRunRepository`, last 50 runs per feeder, lost on restart |
| `REGISTRY` / `CHECKS` | module globals filled at import | same |

Side effects:
- Validation itself does not modify the network. `auto_fix` does, through `apply`, which also writes undo history.
- In the frontend, only the `findings` signal changes, plus the toast and the map highlight source.
- The `.nahb` format has an optional `validation.json`, but the MemoryStore does not write validation runs into it.

## 7. Errors, edge cases and fallbacks

- **Code and YAML drift.** If a feeder-scope rule has no check, or a check has no rule, `RuntimeError` is raised when `rules.engine` is imported. The backend does not start.
- **Invalid YAML.** A duplicate id, an unknown source key or an unknown parameter raises `ValueError` or `ValidationError` in `builtin_rulebook()`.
- **A check raises.** It is logged with `log.exception("rule failed")`, and the report gets a `warning` finding "Rule could not be evaluated: …". The other rules still run. See `test_broken_rule_does_not_stop_others`.
- **Unknown rule id on GET or PATCH, or a retired rule.** `NotFoundError` → 404. An unknown run id → 404.
- **Override of a parameter the rule does not read.** `ValidationFailedError` → 422, for example `{"nominal_kv": 33}` on PROT-003.
- **Wrong override value type.** Pydantic `ValidationError` from `RuleDefinition.model_validate`. This is not a `GridPlanError`, so it is reported the way [02-http-request-pipeline.md](02-http-request-pipeline.md) describes.
- **Explicit `rule_ids`.** Disabled rules run anyway. Unknown ids and non-feeder ids are silently ignored.
- **Feeder not in the hierarchy.** `feeder=None`, so `nominal_kv` stays at the profile default (11 kV) and `mode` is GEO.
- **No head node or no loads.** No load flow runs. VD-001 is then silent, and LOAD-001 uses the estimated currents from `RuleContext.section_current_a`.
- **Large reports.** Rules cap their element lists and findings at 25 each. PostgreSQL inserts findings in batches of 2,000. The agent tool returns 12 findings to the LLM and sends 50 to the UI.
- **Frontend.** `validateActive` has no `try/catch`. A failed request rejects the promise; the global HTTP error handling applies ([22](22-frontend-architecture.md)). Highlighting only finds features of the *active* feeder's GeoJSON.

## 8. Configuration

| Setting / constant | Default | Effect |
|---|---|---|
| `GRIDWRIGHT_DATABASE_URL` | unset | Set: rule book and runs live in PostgreSQL. Unset: both live in memory. |
| `GRIDWRIGHT_AUTO_IMPORT_CIM` | `true` | First start imports the CIM reference feeders and records one `import` run per feeder. |
| `GRIDWRIGHT_TRAINING_DATA_DIR` | `<project>/training data` | Location of `CIM/` for the reference import. |
| `GRIDWRIGHT_KNOWLEDGE_DIR` | `<project>/knowledge` | `design_profile.json`, the source of the learned envelope `RuleParams`. |
| `rulebook.yaml` `version` | `2026.10.3` | Stored on every run as `rulebook_version`. |
| `RuleParams` defaults | [base.py:44](../../backend/src/gridwright/rules/base.py#L44) | Code defaults for every threshold. Change them per deployment with `PATCH` `param_overrides`, not by editing the YAML. |
| `MAX_LISTED` | 25 | Per-rule cap in checks.py, cim.py and cim_practice.py. |
| `InMemoryValidationRunRepository(keep_per_feeder)` | 50 | Size of the in-memory history. |

## 9. Tests

| File | Covers |
|---|---|
| [test_rules.py](../../backend/tests/unit/test_rules.py) | catalogue completeness, clean generated feeders, per-category rule behaviour (topology, phase/voltage, protection, equipment/loading, geo/naming), broken-rule isolation, HIER-001, section current by phase |
| [test_rulebook.py](../../backend/tests/unit/test_rulebook.py) | code ↔ YAML binding, every rule documented and cited, parameters described, unknown source or parameter rejected, disabled rules, operator severity and parameters, sync keeps operator settings, PATCH validation and reset, `merge` dropping stale overrides, **`test_document_catalogue_is_up_to_date`** (the drift test for `docs/rulebook.md`) |
| [test_rules_api.py](../../backend/tests/unit/test_rules_api.py) | `/rulebook` and `/rules`, PATCH followed by validation, history and run detail, `edit` runs recorded, CIM import recording `import` runs |
| [test_cim_practice.py](../../backend/tests/unit/test_cim_practice.py) | each CIM-practice rule on a clean reference feeder and on targeted violations |
| [test_cim.py](../../backend/tests/unit/test_cim.py) | CIM ontology and mapping, CIM-00x rules, rules naming their CIM classes, CIM in the knowledge graph |
| [integration/test_postgres.py](../../backend/tests/integration/test_postgres.py) | `test_rulebook_and_validation_history_in_database` (needs PostgreSQL) |

```bash
cd backend && uv run pytest tests/unit/test_rules.py tests/unit/test_rulebook.py tests/unit/test_rules_api.py tests/unit/test_cim_practice.py tests/unit/test_cim.py
```

## 10. How to extend or change this flow

### Rule categories (computed from `rulebook.yaml` version 2026.10.3)

| Category | Scope | Rules | Count | Error / Warning / Info |
|---|---|---|---|---|
| topology | feeder | TOPO-001..008, TIE-001 | 9 | 5 / 4 / 0 |
| phase | feeder | PH-001, PH-002 | 2 | 1 / 1 / 0 |
| voltage | feeder | VOLT-001, VOLT-002 | 2 | 2 / 0 / 0 |
| protection | feeder | PROT-001..006 | 6 | 3 / 3 / 0 |
| equipment | feeder | EQP-001..004 | 4 | 1 / 3 / 0 |
| loading | feeder | LOAD-001..003, ENV-001, VD-001 | 5 | 1 / 4 / 0 |
| compensation | feeder | CAP-001, CAP-002 | 2 | 1 / 1 / 0 |
| der | feeder | DER-001 | 1 | 0 / 1 / 0 |
| geo | feeder | GEO-001, GEO-002 | 2 | 1 / 1 / 0 |
| naming | feeder | NAME-001 | 1 | 0 / 0 / 1 |
| cim | feeder | CIM-001..010 | 10 | 6 / 4 / 0 |
| hierarchy | hierarchy | HIER-001 | 1 | 1 / 0 / 0 |
| sketch | sketch | SKETCH-001..006 ([21](21-sld-sketch-import.md)) | 6 | 6 / 0 / 0 |
| **Total** | | | **51** (44 feeder-scope) | **28 / 22 / 1** |

### Add a new feeder rule

1. **YAML entry.** Add the rule to `rules/rulebook.yaml` under `rules:`:
   - fields: `id` (for example `PROT-007`), `title`, `category` (an existing key of `CATEGORY_TITLES` in [rulebook_doc.py:18](../../backend/src/gridwright/rules/rulebook_doc.py#L18), or add one there), `severity`, `statement`, `rationale`, `evidence`;
   - `references` with keys from `sources` (add a source if needed);
   - `cim_classes`, `equipment_types`, and `parameters` (the `RuleParams` fields the rule reads).

   Then bump `version`.
2. **New parameter (if needed).** Add a typed field with a default to `RuleParams` ([base.py:44](../../backend/src/gridwright/rules/base.py#L44)), and describe it under `parameters:` in the YAML. `test_parameters_are_described` enforces the description.
3. **Check implementation.** Write `@rule("PROT-007") def prot_007(ctx: RuleContext) -> Iterator[Finding]` in the fitting module:
   - `checks.py` for generic planning rules, `cim.py` for checks on the CIM view, `cim_practice.py` for practice calibrated on the reference data.
   - Use `_r("PROT-007").finding(ctx, message, [element refs], suggestion=…, fix=[…])`.
   - Element refs must be `section_ref()`, `node_ref()` or `device.uid`, so the map can highlight them.
   - Cap the output with `MAX_LISTED` or `capped()`.
   - Add `fix` commands only if they are valid edit commands ([06](06-network-editing-and-undo.md)).
4. **Binding** is automatic: `_bind` pairs the id at import. A missing side fails fast in `test_every_rule_has_code_and_every_check_a_rule`.
5. **Regenerate the docs:** `cd backend && uv run gridwright rulebook export --out ../docs/rulebook.md`. Hand-written narrative outside the markers is kept.
6. **Tests.** Add a positive case and a negative case, in the style of `test_rules.py` or `test_cim_practice.py`. Check that `test_generated_feeders_are_clean` still passes, or that the rule is calibrated on the reference feeders as ADR 0009 requires. Run the test command in section 9.
7. **Deploy.** The next startup sync inserts the rule into `rule_definition`. The content hash changed, so a `rule_change` row is written. No migration is needed.

### Other changes

- **Change a severity or threshold in production.** Use `PATCH /api/v1/rules/{id}`, not the YAML. The change is audited and survives later syncs.
- **Change a built-in text or default.** Edit the YAML, bump `version`, then regenerate `docs/rulebook.md`. Operator overrides survive, and a default severity change applies only to rules the operator never customised.
- **Remove a rule.** Delete its YAML entry and its `@rule` function together. Sync retires the database row; it does not delete it.
- **New trigger.** Pass a new `trigger` string to `NetworkService.validate`. Update the `ValidationRunRow.trigger` comment and this doc's table in section 4.6.

After any change, update this doc's diagram and steps, its Change history, the README change log.

## 11. Change history

| Date | Change | Files |
|---|---|---|
| 2027-01-02 | The order of writers moved to its own class; opening an earlier study leaves the findings and a running validation alone. | `findings-state.ts`, `workspace.store.ts` |
| 2026-12-30 | Discard superseded validation and overlay requests, clear reports on feeder changes and edits, and label the panel with its source and feeder. | `workspace.store.ts`, `sld-view.component.ts`, `findings-panel.component.ts` |
| 2026-12-17 | `Findings` with a `feeder`: "and N more" is now a "Show N more" link that re-validates the feeder (`POST /feeders/{code}/validate`, records a manual run) and lists all current findings in the card (errors first, scrolls past 360 px, "Show fewer"); without a feeder (sketch review) it says "and N more in the review panel" | frontend/src/app/features/genui/library.ts, genui.css, core/models.ts (`Finding.fix`) |
| 2026-10-14 | Rule book becomes versioned data (`rulebook.yaml`) synchronised into the database. Operator overrides with an audit trail. Validation runs recorded. CIM reference feeders imported and validated. Ten CIM-calibrated rules added. Migration 0003 (ADR 0009). | `rules/*`, `store/postgres_rules.py`, `services/rulebook_service.py`, `api/v1/rules.py`, `db/migrations/versions/0003_rulebook_validation_llm.py` |
| 2026-10-19 | Flow documented | — |
| 2026-12-13 | DER-002 (DER ratings) and DER-003 (DER energised); DER-001 counts pv / bess / generator devices; TOPO-005/008 accept DER; rule book 2026.12.1 | rules/cim_practice.py, rules/checks.py, rules/rulebook.yaml |
