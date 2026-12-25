# Network creation rule book

> Audience: distribution planners who review designs, and the engineers and coding agents who build the Grid
> Planning Agent. Every feeder the platform creates, edits or imports is validated against these rules.
>
> Sections 1-6 are written by hand. Section 7, the rule catalogue, is generated from
> `backend/src/gridwright/rules/rulebook.yaml` by `uv run gridwright rulebook export`, and a unit test fails when the
> two disagree. To change a rule, edit the YAML (and the code if the logic changes), bump its `version`, and
> regenerate this file.

## 1. Where the rules come from

The rules rest on three kinds of source. Each rule in section 7 cites the ones it uses.

| Source | What it gives | Used for |
|---|---|---|
| **IEC CIM** standards: IEC 61970-301 (Core, Topology, Wires), IEC 61968-11 (assets, datasheets), IEC 61968-13 (CDPSM distribution profiles) | What a network model must satisfy to be *valid and exchangeable* | `CIM-*`, topology and phase rules |
| **ENTSO-E QoCDC 3.2** (Quality of CGMES Datasets and Calculations) | Published rule catalogue with ids, severities and named thresholds, e.g. `TerminalCount2`, `ACLineSegmentR`, `PowerTransformerEndRatedU`, `CNTerminals` | Wording and severity of the conformance rules; the "rules as data" design (section 5) |
| **Distribution practice**: ANSI C84.1 (Range A ±5 %), IEEE 1547-2018 (DER), IEEE C57.12.20 and IS 1180 (transformer ratings), S&C recloser–fuse coordination papers and fuse tables | What a *good* distribution design looks like | Protection, voltage, DER and equipment rules |
| **Training data**: the CYME feeders (`NET.mdb`, `EQP.mdb`) and the 65 CIM feeders (`training data/CIM`) | What real networks *consistently do*, and the parameter values | Evidence for every rule; envelope parameters |

The YouTube playlist referenced in `training data/CIM/links.txt` ("CIM-MODEL") contains six webinars on the CIM and
network model management for utilities. They are background material; no rule cites them.

Some practices have no primary published source. These include the 1.5–3× full-load-current fuse band, the
capacitor switching thresholds and the DER-to-transformer ratio. The rule book says so where it applies, and those
values are operator parameters.

Primary sources:
- QoCDC 3.2: https://eepublicdownloads.entsoe.eu/clean-documents/CIM_documents/Grid_Model_CIM/QUALITY_OF_CGMES_DATASETS_AND_CALCULATIONS_3.2.pdf
- CIM17 class reference: https://modellen.netbeheernederland.nl/tc57cim/cim17/schema/class/Terminal.html
- CDPSM / CIMHub: https://cimhub.readthedocs.io/en/latest/CDPSM.html
- OpenDSS CIM100: https://opendss.epri.com/CommonInformationModelCIM100.html

## 2. The CIM training data

`training data/CIM` holds one export of 65 radial feeders in four files:

| File | Content |
|---|---|
| `connectivity.csv` | 53 768 rows. One row per *oriented terminal* of a ConductingEquipment, with flattened electrical attributes (192 columns) |
| `combined.csv` | The same rows, plus each row's geometry features and asset properties as JSON. The importer reads this file |
| `geometry.csv` | 22 214 geometry features (points, routes, pins, extents) |
| `asset_properties.csv` | The asset properties in long (EAV) form; a duplicate of the JSON in `combined.csv` |

How to read a row: `conducting_equipmentid` is joined to `connectivity_nodeid`, and the edge it forms runs from
`upstream_connectivitynodeid` to `downstream_connectivitynodeid`. `level_id` gives the depth from the source and
increases along every edge.

The export creates synthetic nodes for points that exist only inside it:

| Node id | Meaning |
|---|---|
| `cbr_<n>` | Source side of the circuit-head breaker; the feeder head |
| `-888888<n>` | Load-side bus of the breaker |
| `-999999<n>` | Transformer secondary. All loads and DER connect here |
| `-777777<n>` | Far end of single-terminal equipment: capacitors, end bells, fault indicators, tie cables |
| `-666666<n>` | Line-regulator output |

What the data shows:

- **Sources and voltage.** Every feeder has exactly one circuit-head breaker and one external-grid source:
  39 feeders at 17.28 kV and 26 at 4.16 kV, with Ssc = 100 MVA at 1.03 pu. All 65 are connected. They are
  radial in the normal state apart from 19 closed loops on 10 feeders.
- **Equipment counts.** The data holds:
  - 13 423 line segments: 9 164 overhead and 4 259 underground, with lengths from 0.01 m to 1.6 km
    (median 46 m);
  - 6 851 transformers (5 107 overhead, 1 744 pad-mounted) and 5 107 cutouts;
  - 493 branch fuses, 56 reclosers or fault interrupters, 200 capacitor banks and 17 regulators;
  - 3 877 inverter-based DER (PV and battery) and 9 generators;
  - 6 851 loads.
- **Transformers.** Sizes run from 10 to 2 500 kVA, with vector groups Dd0, Dyn1 and YNyn0 and secondaries of
  120 to 480 V. Every overhead transformer has its own cutout directly upstream.
- **Tie points.** All 570 tie cables are normally open and named `FROM$TO_<device>` after the two circuits they
  join. Another 428 underground and 189 overhead switches are also normally open.
- **Data-quality artefacts** the importer handles and reports rather than hides:
  - transformer-location cabinets are exported with a generic ABC phase;
  - all cutouts carry a generic 50 A rating;
  - 694 segments carry r = x = 0.00001 Ω/km placeholders;
  - 3 208 of the 6 851 loads have P = Q = 0;
  - 247 transformers are labelled "Dyn" but have a delta secondary.

## 3. How the CIM export maps to the platform

The importer (`gridwright.importers.cim`, `uv run gridwright import-cim`) maps the export onto the platform's
section/device model. That model is itself mapped to CIM (`gridwright.cim.mapping`, `GET /feeders/{code}/cim`), so
the CIM rules check the same structure on both data sets.

| Export (`linked_equiptype`) | Platform |
|---|---|
| `CIRCUIT HEAD BREAKER` + external grid | Breaker on the first section; source at the head node, with Thevenin impedance from Ssc, R/X, X0/X and R0/X0 |
| `OH_PRIMARY_CONDUCTOR` / `UG_PRIMARY_CONDUCTOR` | Overhead line / cable with segment length; datasheet built from R1, X1, R0, X0 and ampacity |
| `CUTOUT`, `BRANCH_LINE_FUSE` | Fuse |
| `AUTOMATIC_RECLOSER`, `VAC_FAULT_INTERRUPTER` | Recloser |
| `OH_SWITCH`, `UG_SWITCH`, `ELBOW`, `PE_GEAR_SWITCH`, `UG_BUS`, `JUNCTION_BAR`, `POTHEAD`, `OH_TRANSFORMER_LOCATION`, `DISTRIBUTION_TAP` | Switch. The export models these as bus–bus load-break switches; the original type is kept in `attributes.cim_type` |
| `OH_TRANSFORMER` / `UG_TRANSFORMER` | Transformer at the to-end of a primary → secondary section; datasheet keeps the vector group and winding connections |
| `LOAD` | Spot load on its own section from the secondary, with P/Q as kVA and power factor |
| `SGEN` / `GEN` | `attributes.der` entries on the spot load at that secondary |
| `CAPACITOR_BANK` | Shunt capacitor with `control_mode`, `v_on_pu`, `v_off_pu` |
| `TIE_CABLE` | Normally-open switch with `attributes.tie_to` |
| `LINE_REGULATOR` | Regulator (1:1 with a ratio tap changer) |
| `ENDBELL`, `FAULT_INDICATOR`, `FEED_POINT`, `GROUND_BANK` | Node labels |

The importer also builds the hierarchy and the equipment library:

- **Hierarchy.** Feeders go into circle `CIMREF`, with one substation per voltage.
- **Feeder codes.** `CKT_9024_07660` becomes `CIM9024-17.28KV-007660`, and the feeder name comes from its tie
  cables (e.g. `ALBACORE`).
- **Equipment.** 422 distinct datasheets are added to the library with `source = "cim"`.

## 4. How to create a network

The builder (`design/builder.py`), the agents and planners drawing by hand follow these steps. Each step names the
rules that check it. Every feeder is validated after it is created and after every edit, and the run is stored
(section 5).

1. **Place the feeder in the hierarchy.** Circle > division > sub-division > substation > feeder. Codes are unique
   and parents exist (HIER-001). The feeder code follows `<SS>-<kV>KV-<6 digits>` (NAME-001).
2. **Start at the source.** There is one head node carrying the substation source at the feeder's voltage
   (TOPO-001, CIM-008), followed directly by the feeder breaker (PROT-001).
3. **Draw from the source outwards.** Every section runs from its upstream node to its downstream node, and devices
   at a section end face the source (TOPO-007). The network stays connected (TOPO-002), ids stay unique (TOPO-004),
   and no node is left without equipment (CIM-002).
4. **Choose conductors.**
   - Every device uses a real library item (EQP-001, EQP-002).
   - Conductors are rated for the voltage (VOLT-001) and have plausible impedance (EQP-004).
   - Each section carries one conductor (CIM-004) with a positive length (CIM-003) that agrees with the drawn
     geometry (GEO-002).
   - Phases never widen downstream (PH-001, CIM-009).
5. **Grade the protection from the source outwards.** The order is breaker, then reclosers, then lateral fuses,
   then transformer fuses:
   - no fuse sits upstream of a recloser or breaker (PROT-005);
   - series fuses get smaller downstream (PROT-006);
   - every transformer has its own fuse or protective device (PROT-002), sized 1.5–3× its full-load current
     (PROT-003);
   - switchgear is rated for the load through it (PROT-004).
6. **Place transformers at the end of branches.** Use preferred kVA ratings (EQP-003) whose primary matches the
   feeder voltage and phase count (VOLT-002), with windings that match the vector group (CIM-010) and two rated ends
   (CIM-006). Only loads and DER are connected beyond a transformer (TOPO-008).
7. **Connect loads and DER.**
   - Transformers should stay within 80 % (target) to 100 % (limit) loading (LOAD-002).
   - Single-phase transformers are balanced across A, B and C (PH-002).
   - DER behind a transformer does not exceed its rating (DER-001).
8. **Add compensation only where it is needed.** Switched capacitor banks have consistent on/off thresholds
   (CAP-001) and do not exceed the feeder's reactive demand (CAP-002).
9. **Close the design.**
   - Every branch ends in a transformer, load, capacitor or open point (TOPO-005), and every load is energised
     (TOPO-006).
   - The feeder is radial with normally-open points (TOPO-003, CIM-007), and the open points tie to neighbouring
     feeders (TIE-001).
10. **Check capacity.**
    - Conductor current stays within ampacity (LOAD-001).
    - Voltage drop stays within 5 %, ANSI C84.1 Range A (VD-001).
    - The feeder stays inside the learned size and capacity envelope (ENV-001, LOAD-003).
    - In geo mode every node is georeferenced (GEO-001).

Errors block approval; warnings and info are advice. Fix commands attached to findings can be applied with
`POST /feeders/{code}/fix`.

## 5. How the rules are stored, changed and applied

```
rules/rulebook.yaml ──sync on startup──▶ rulebook + rule_definition (PostgreSQL)
        │                                   │  operators: PATCH /api/v1/rules/{id}
        │                                   ▼
        └──▶ docs/rulebook.md     effective rule book ──▶ validate() ──▶ validation_run + validation_finding
                                            │
                                            └──▶ Graph RAG (kb_chunk / kb_edge "governs" CIM classes)
```

- **Rules are data, the logic is code.** Each rule is a record in `rulebook.yaml` with:
  - `id`, `title`, `category`, `severity`;
  - `statement`, `rationale` and `evidence`;
  - `references` to sources;
  - the CIM classes and equipment types it constrains;
  - the parameters it reads.

  The checks are Python functions registered by id (`@rule("TOPO-008")`). The engine refuses to start if a rule
  lacks code or code lacks a rule. This is the pattern of ENTSO-E's QoCDC catalogue and W3C SHACL: rule, severity,
  message and named thresholds as data, checked by a generic engine.
- **The database holds the effective rule book.** On every start (and with `uv run gridwright rulebook sync`) the
  YAML is synchronised into `rule_definition`. The sync is skipped when the rule book's content hash is unchanged.
  - Built-in fields (texts, references, default severity) follow the YAML.
  - The operator's fields (enabled, severity, parameter overrides) are kept. A rule whose severity the operator
    never changed follows a new default.
  - Rules removed from the YAML are retired, not deleted.
  - Every change is written to `rule_change`.
- **Validation reads the effective rule book from the database.** It runs the enabled rules with the operator's
  severities and parameters, on top of the defaults: code defaults, values learned from the design profile, and the
  feeder's own voltage.
- **Validation runs are recorded.** Each run stores the trigger (`create`, `edit`, `import`, `manual`, `agent`),
  actor, thread, rule-book version, counts and every finding in `validation_run` / `validation_finding`.
- **Agents retrieve the rules through Graph RAG.** Each rule is a knowledge chunk carrying its rationale, evidence,
  parameters and sources, and is linked to the CIM classes it governs.
- **Without a database** the same model runs in memory: the built-in rule book plus overrides for the process
  lifetime, and the last 50 runs per feeder.

| Interface | Purpose |
|---|---|
| `GET /api/v1/rulebook` | Version, parameters, customised rules |
| `GET /api/v1/rules[?category=]`, `GET /api/v1/rules/{id}` | Effective rules with parameter values and sources |
| `PATCH /api/v1/rules/{id}` | `{"enabled": false}`, `{"severity": "error"}`, `{"param_overrides": {"fuse_ratio_max": 2.5}}`, `{"reset": true}` |
| `GET /api/v1/rules/{id}/changes` | Audit trail |
| `GET /api/v1/feeders/{code}/validations`, `GET /api/v1/validations/{run_id}` | Validation history and findings |
| `uv run gridwright rulebook list / sync / export` | Inspect, synchronise, regenerate this document |
| `uv run gridwright import-cim "../training data/CIM" [--db] [--out x.nahb]` | Import the CIM feeders (validated, optionally into PostgreSQL) |

## 6. Results on the reference data

**CIM feeders.** On the 2026-10-14 import, all 65 feeders pass every structural and CIM conformance rule: TOPO-001,
TOPO-002, TOPO-004, TOPO-008, CIM-001 to CIM-004 and CIM-006 to CIM-009, and PROT-001. **None passes without
errors.** The errors come from data conventions and real overloads, not from the model:

| Rule | Errors | Cause |
|---|---|---|
| PROT-002 | 962 | Pad-mounted transformers whose internal fuses the export does not model |
| VOLT-002 | 754 | 24.9 kV-class transformers on 17.28 kV feeders |
| LOAD-001 / PROT-004 | 167 / 101 | Conductors and switches loaded above their rating |
| PH-001 | 83 | Phase discontinuities |
| TOPO-003 | 19 | Loops closed in the normal state |

Warnings are dominated by artefacts of the export: PROT-003 (1 293) and PROT-006 (545) from the generic cutout
rating, EQP-004 (114) from placeholder impedances, and TOPO-005 (606) from dead ends (conductor stubs, end-belled cables).

**CYME feeders.** The new rules are almost silent on the 63 CYME feeders. TOPO-007 is reported on 28 feeders
(devices whose recorded feeding side is downstream), PROT-005 on 1 and TOPO-008 on 2. EQP-003 and EQP-004 are
clean.

**Generated feeders.** Feeders produced by the builder pass every rule without errors (unit test
`test_generated_feeders_are_clean`).

Open questions for the product owner:

1. **Pad-mounted transformers.** Should they count as protected (internally fused) when they sit behind a
   switchgear unit? This would clear most PROT-002 errors on the CIM data. It needs a confirmed modelling
   convention, not an assumption.
2. **24.9 kV transformers.** Are the 24.9 kV transformers on 17.28 kV feeders dual-rated units? If so, VOLT-002
   should accept a rated-voltage range rather than one primary voltage.
3. **Standard sizes.** Should EQP-003 use separate preferred-size lists for Indian (IS 1180) and North American
   (IEEE C57.12) networks, selected by the feeder's region?

## 7. Rule catalogue

<!-- rulebook:begin (generated by `gridwright rulebook export`; do not edit) -->

Rule book `gridplan-network-rulebook` version **2026.12.1**: 53 rules (29 errors, 23 warnings, 1 info).

| Rule | Title | Severity | Category |
|---|---|---|---|
| [CAP-001](#cap-001--capacitor-control-settings-are-consistent) | Capacitor control settings are consistent | error | compensation |
| [CAP-002](#cap-002--capacitors-do-not-over-compensate) | Capacitors do not over-compensate | warning | compensation |
| [CIM-001](#cim-001--series-equipment-joins-two-connectivity-nodes) | Series equipment joins two connectivity nodes | error | cim |
| [CIM-002](#cim-002--no-isolated-connectivity-nodes) | No isolated connectivity nodes | warning | cim |
| [CIM-003](#cim-003--line-segments-have-a-length) | Line segments have a length | error | cim |
| [CIM-004](#cim-004--one-line-segment-per-section) | One line segment per section | warning | cim |
| [CIM-005](#cim-005--datasheets-carry-current-ratings) | Datasheets carry current ratings | warning | cim |
| [CIM-006](#cim-006--transformers-have-two-rated-ends) | Transformers have two rated ends | error | cim |
| [CIM-007](#cim-007--only-switches-are-normally-open) | Only switches are normally open | error | cim |
| [CIM-008](#cim-008--energy-source-matches-the-base-voltage) | Energy source matches the base voltage | error | cim |
| [CIM-009](#cim-009--terminal-phases-within-the-section) | Terminal phases within the section | error | cim |
| [CIM-010](#cim-010--winding-connections-match-the-vector-group) | Winding connections match the vector group | warning | cim |
| [DER-001](#der-001--der-within-transformer-rating) | DER within transformer rating | warning | der |
| [DER-002](#der-002--der-ratings-are-complete) | DER ratings are complete | error | der |
| [DER-003](#der-003--der-is-energised) | DER is energised | warning | der |
| [ENV-001](#env-001--feeder-size-envelope) | Feeder size envelope | warning | loading |
| [EQP-001](#eqp-001--equipment-exists-in-the-library) | Equipment exists in the library | error | equipment |
| [EQP-002](#eqp-002--no-placeholder-equipment) | No placeholder equipment | warning | equipment |
| [EQP-003](#eqp-003--standard-transformer-ratings) | Standard transformer ratings | warning | equipment |
| [EQP-004](#eqp-004--line-impedance-is-plausible) | Line impedance is plausible | warning | equipment |
| [GEO-001](#geo-001--georeferenced-nodes) | Georeferenced nodes | error | geo |
| [GEO-002](#geo-002--lengths-match-geometry) | Lengths match geometry | warning | geo |
| [HIER-001](#hier-001--valid-hierarchy) | Valid hierarchy | error | hierarchy |
| [LOAD-001](#load-001--conductor-ampacity) | Conductor ampacity | error | loading |
| [LOAD-002](#load-002--transformer-loading) | Transformer loading | warning | loading |
| [LOAD-003](#load-003--feeder-capacity-envelope) | Feeder capacity envelope | warning | loading |
| [NAME-001](#name-001--feeder-naming-convention) | Feeder naming convention | info | naming |
| [PH-001](#ph-001--phase-continuity) | Phase continuity | error | phase |
| [PH-002](#ph-002--single-phase-load-balance) | Single-phase load balance | warning | phase |
| [PROT-001](#prot-001--feeder-breaker-at-the-source) | Feeder breaker at the source | error | protection |
| [PROT-002](#prot-002--transformers-are-protected) | Transformers are protected | error | protection |
| [PROT-003](#prot-003--fuse-sized-for-its-transformers) | Fuse sized for its transformers | warning | protection |
| [PROT-004](#prot-004--switchgear-rated-for-the-load) | Switchgear rated for the load | error | protection |
| [PROT-005](#prot-005--no-fuse-upstream-of-a-recloser-or-breaker) | No fuse upstream of a recloser or breaker | warning | protection |
| [PROT-006](#prot-006--fuse-ratings-decrease-downstream) | Fuse ratings decrease downstream | warning | protection |
| [SKETCH-001](#sketch-001--no-open-recognition-issue) | No open recognition issue | error | sketch |
| [SKETCH-002](#sketch-002--proposed-connections-are-confirmed) | Proposed connections are confirmed | error | sketch |
| [SKETCH-003](#sketch-003--required-ratings-are-known) | Required ratings are known | error | sketch |
| [SKETCH-004](#sketch-004--every-symbol-has-a-cim-class) | Every symbol has a CIM class | error | sketch |
| [SKETCH-005](#sketch-005--unconnected-equipment-is-intended) | Unconnected equipment is intended | error | sketch |
| [SKETCH-006](#sketch-006--one-source-feeds-the-sketch) | One source feeds the sketch | error | sketch |
| [TIE-001](#tie-001--open-points-tie-to-another-feeder) | Open points tie to another feeder | warning | topology |
| [TOPO-001](#topo-001--single-source-at-the-head-node) | Single source at the head node | error | topology |
| [TOPO-002](#topo-002--feeder-is-connected) | Feeder is connected | error | topology |
| [TOPO-003](#topo-003--radial-in-normal-state) | Radial in normal state | error | topology |
| [TOPO-004](#topo-004--unique-ids-and-valid-references) | Unique ids and valid references | error | topology |
| [TOPO-005](#topo-005--dead-ends-terminate-properly) | Dead ends terminate properly | warning | topology |
| [TOPO-006](#topo-006--equipment-is-energised) | Equipment is energised | warning | topology |
| [TOPO-007](#topo-007--end-devices-face-the-source) | End devices face the source | warning | topology |
| [TOPO-008](#topo-008--only-loads-and-der-beyond-a-distribution-transformer) | Only loads and DER beyond a distribution transformer | error | topology |
| [VD-001](#vd-001--voltage-drop) | Voltage drop | warning | loading |
| [VOLT-001](#volt-001--conductor-voltage-rating) | Conductor voltage rating | error | voltage |
| [VOLT-002](#volt-002--transformer-matches-feeder-voltage) | Transformer matches feeder voltage | error | voltage |

### Topology

#### TIE-001 — Open points tie to another feeder

*Severity:* **warning** · *Scope:* feeder · *CIM:* Switch, Feeder

**Rule.** A normally-open switch should connect to another feeder (or close a documented loop).

**Why.** An open point that leads nowhere offers no back-feed and is usually a misplaced switch.

**Evidence.** All 570 tie cables in the CIM data are normally open and named FROM$TO after the two circuits they join.

**Sources.**

- [CIM17 class reference (Netbeheer Nederland model browser)](https://modellen.netbeheernederland.nl/tc57cim/cim17/schema/class/Terminal.html): Switch.normalOpen
- CIM training data (training data/CIM, 65 radial feeders, 53 768 terminal rows): TIE_CABLE

#### TOPO-001 — Single source at the head node

*Severity:* **error** · *Scope:* feeder · *CIM:* EnergySource, Feeder, ConnectivityNode

**Rule.** A feeder has exactly one head node that exists in the network and carries the source.

**Why.** Radial distribution planning, load flow and protection all assume one energising point. In CIM the Feeder's NormalHeadTerminal and the EnergySource (a Thevenin equivalent of the upstream grid) mark it.

**Evidence.** Every one of the 65 CIM feeders has exactly one circuit-head breaker and one external-grid source.

**Sources.**

- [CIM17 class reference (Netbeheer Nederland model browser)](https://modellen.netbeheernederland.nl/tc57cim/cim17/schema/class/Terminal.html): Feeder.NormalHeadTerminal
- [CIMHub / GridAPPS-D CIM profile documentation (CDPSM)](https://cimhub.readthedocs.io/en/latest/CDPSM.html): EnergySource as the feeder's Thevenin source (Fig. 1, 22)
- [ENTSO-E Quality of CGMES Datasets and Calculations for System Operations, edition 3.2 (2020)](https://eepublicdownloads.entsoe.eu/clean-documents/CIM_documents/Grid_Model_CIM/QUALITY_OF_CGMES_DATASETS_AND_CALCULATIONS_3.2.pdf): EnergySourceVoltage

#### TOPO-002 — Feeder is connected

*Severity:* **error** · *Scope:* feeder · *CIM:* ConnectivityNode, Terminal

**Rule.** Every node and section is physically connected to the head node (through closed or open sections).

**Why.** An island cannot be supplied, cannot be traced and is usually a drawing error.

**Evidence.** All 65 CIM feeders form one connected component.

**Sources.**

- [ENTSO-E Quality of CGMES Datasets and Calculations for System Operations, edition 3.2 (2020)](https://eepublicdownloads.entsoe.eu/clean-documents/CIM_documents/Grid_Model_CIM/QUALITY_OF_CGMES_DATASETS_AND_CALCULATIONS_3.2.pdf): SmallTopologicalIsland, DisconnectedTerminal

#### TOPO-003 — Radial in normal state

*Severity:* **error** · *Scope:* feeder · *CIM:* Switch, ConnectivityNode

**Rule.** Loops may only be closed through normally-open switches.

**Why.** Distribution feeders are operated radially; meshes are broken by normally-open points so that protection grades from the source and fault current has one path.

**Evidence.** Ignoring switch states the CIM feeders contain 104 independent loops; most are broken by normally-open switches, and the 19 loops closed in the normal state (on 10 feeders) are reported.

**Sources.**

- [IEC 61970-301 Energy management system API - Common Information Model (CIM) base](https://webstore.iec.ch/en/publication/74467): Wires: Switch.normalOpen
- [S&C Electric Technical Paper 200-T76 - recloser and fuse coordination](https://www.sandc.com/globalassets/sac-electric/documents/public---documents/sales-manual-library---external-view/technical-paper-200-t76.pdf)

#### TOPO-004 — Unique ids and valid references

*Severity:* **error** · *Scope:* feeder · *CIM:* IdentifiedObject

**Rule.** Node, section and device ids are unique and every reference points to an existing element.

**Why.** Identity (IdentifiedObject.mRID) and referential integrity are preconditions for any exchange or analysis.

**Sources.**

- [ENTSO-E Quality of CGMES Datasets and Calculations for System Operations, edition 3.2 (2020)](https://eepublicdownloads.entsoe.eu/clean-documents/CIM_documents/Grid_Model_CIM/QUALITY_OF_CGMES_DATASETS_AND_CALCULATIONS_3.2.pdf): IDuniqueness, DanglingReference
- [CIM17 class reference (Netbeheer Nederland model browser)](https://modellen.netbeheernederland.nl/tc57cim/cim17/schema/class/Terminal.html): IdentifiedObject.mRID

#### TOPO-005 — Dead ends terminate properly

*Severity:* **warning** · *Scope:* feeder · *CIM:* ConnectivityNode, Terminal

**Rule.** A dead-end section should end in a transformer, a load, a capacitor or an open point.

**Why.** A conductor ending in nothing is either unfinished design work or a missing open point.

**Sources.**

- [ENTSO-E Quality of CGMES Datasets and Calculations for System Operations, edition 3.2 (2020)](https://eepublicdownloads.entsoe.eu/clean-documents/CIM_documents/Grid_Model_CIM/QUALITY_OF_CGMES_DATASETS_AND_CALCULATIONS_3.2.pdf): CNTerminals (dead-end ConnectivityNodes)

#### TOPO-006 — Equipment is energised

*Severity:* **warning** · *Scope:* feeder · *CIM:* Equipment

**Rule.** Transformers and loads must be reachable from the source through closed sections.

**Why.** De-energised customers in the normal state mean a wrong open point or a missing connection.

**Sources.**

- [IEC 61970-301 Energy management system API - Common Information Model (CIM) base](https://webstore.iec.ch/en/publication/74467): Equipment.normallyInService

#### TOPO-007 — End devices face the source

*Severity:* **warning** · *Scope:* feeder · *CIM:* Terminal, ConnectivityNode

**Rule.** A device at the from- or to-end of an energised section is fed from the upstream node: its normal feeding node (or, when unset, the section's from-node) is the node towards the source.

**Why.** Device locations (from-end fuse, to-end transformer), CIM Terminal.sequenceNumber 1 on the source side and every upstream/downstream trace depend on a consistent orientation. A reversed section puts a from-end fuse on the load side of its transformer.

**Evidence.** The CIM export orients every terminal (upstream and downstream node) and the hierarchy level grows along every edge. Validation reports end devices fed from their load side on 24 of the 65 CIM feeders and on 28 of the 63 CYME feeders (CYME keeps the feeding side per device in NormalFeedingNodeId).

**Sources.**

- [CIM17 class reference (Netbeheer Nederland model browser)](https://modellen.netbeheernederland.nl/tc57cim/cim17/schema/class/Terminal.html): Terminal.sequenceNumber (numbering starts with 1)
- [ENTSO-E Quality of CGMES Datasets and Calculations for System Operations, edition 3.2 (2020)](https://eepublicdownloads.entsoe.eu/clean-documents/CIM_documents/Grid_Model_CIM/QUALITY_OF_CGMES_DATASETS_AND_CALCULATIONS_3.2.pdf): TerminalSeqNum, TerminalSeqNumOrder
- CIM training data (training data/CIM, 65 radial feeders, 53 768 terminal rows): upstream_connectivitynodeid / downstream_connectivitynodeid

#### TOPO-008 — Only loads and DER beyond a distribution transformer

*Severity:* **error** · *Scope:* feeder · *CIM:* PowerTransformer, PowerTransformerEnd, BaseVoltage, EnergyConsumer

**Rule.** Downstream of a distribution transformer (secondary at or below lv_max_kv) there are only loads and distributed generation; medium-voltage conductors, switchgear and transformers belong upstream.

**Why.** The transformer changes the BaseVoltage. MV equipment on its secondary would be energised at low voltage, which is a modelling error (wrong BaseVoltage) or a wrongly placed transformer.

**Evidence.** All 6 851 loads, 3 877 inverter-based generators and 9 generators in the CIM data connect to a transformer secondary node, and nothing else does. Two CYME feeders have an overhead line beyond a transformer and are reported.

**Parameters.**

- `lv_max_kv` = 1 kV — Secondary voltage at or below which a transformer is a distribution transformer

**Sources.**

- [ENTSO-E Quality of CGMES Datasets and Calculations for System Operations, edition 3.2 (2020)](https://eepublicdownloads.entsoe.eu/clean-documents/CIM_documents/Grid_Model_CIM/QUALITY_OF_CGMES_DATASETS_AND_CALCULATIONS_3.2.pdf): CEBaseVoltage, InconsistentTnBaseVoltage
- [CIMHub / GridAPPS-D CIM profile documentation (CDPSM)](https://cimhub.readthedocs.io/en/latest/CDPSM.html): each PowerTransformerEnd references its own BaseVoltage (Fig. 22)
- CIM training data (training data/CIM, 65 radial feeders, 53 768 terminal rows): -999999 secondary nodes

### Phases

#### PH-001 — Phase continuity

*Severity:* **error** · *Scope:* feeder · *CIM:* Terminal, PhaseCode

**Rule.** A section's phases must be a subset of the phases of the section feeding it.

**Why.** A phase that is not present upstream cannot be energised downstream.

**Evidence.** 83 discontinuities on 27 CIM feeders, after the importer gives transformer-location cabinets (exported with a generic ABC phase) the phases of their feeding section.

**Sources.**

- [IEC 61968-13 Common Distribution Power System Model (CDPSM) profiles](https://cimhub.readthedocs.io/en/latest/CDPSM.html): ACLineSegmentPhase, SwitchPhase
- [CIM17 class reference (Netbeheer Nederland model browser)](https://modellen.netbeheernederland.nl/tc57cim/cim17/schema/class/Terminal.html): Terminal.phases (PhaseCode)

#### PH-002 — Single-phase load balance

*Severity:* **warning** · *Scope:* feeder · *CIM:* PowerTransformer, PhaseCode

**Rule.** Single-phase transformer kVA should be balanced across phases A, B and C.

**Why.** Unbalance raises neutral current, losses and voltage unbalance at the substation.

**Evidence.** The CIM feeders spread single-phase transformers evenly (A 286, B 275, C 257 single-phase connections).

**Parameters.**

- `phase_imbalance_pct` = 20 % — Largest single-phase transformer kVA spread across phases

**Sources.**

- CYME training data (training data/NET.mdb, EQP.mdb), learned design profile
- CIM training data (training data/CIM, 65 radial feeders, 53 768 terminal rows): xfrmr_connected_phase

### Voltage

#### VOLT-001 — Conductor voltage rating

*Severity:* **error** · *Scope:* feeder · *CIM:* ACLineSegment, BaseVoltage, WireInfo

**Rule.** Cables and lines must be rated at least for the phase-to-neutral voltage of the feeder. Single-core cables rated for U0/U are valid on three-phase sections (laid three per circuit).

**Why.** Insulation below the system voltage fails.

**Parameters.**

- `nominal_kv` = 11 kV — Feeder nominal line-to-line voltage; taken from the feeder record when it has one

**Sources.**

- [ENTSO-E Quality of CGMES Datasets and Calculations for System Operations, edition 3.2 (2020)](https://eepublicdownloads.entsoe.eu/clean-documents/CIM_documents/Grid_Model_CIM/QUALITY_OF_CGMES_DATASETS_AND_CALCULATIONS_3.2.pdf): BranchBaseVoltage

#### VOLT-002 — Transformer matches feeder voltage

*Severity:* **error** · *Scope:* feeder · *CIM:* PowerTransformerEnd, BaseVoltage

**Rule.** Transformer primary voltage and phase count must match the section it is connected to.

**Why.** A primary winding for another voltage class gives the wrong secondary voltage or fails.

**Evidence.** In the CIM data 16.34 kV and 16 kV primaries sit on 17.28 kV feeders and 4.16/4 kV primaries on 4.16 kV feeders; 754 transformers with 24.9 kV primaries are flagged by this rule as data findings.

**Parameters.**

- `nominal_kv` = 11 kV — Feeder nominal line-to-line voltage; taken from the feeder record when it has one

**Sources.**

- [ENTSO-E Quality of CGMES Datasets and Calculations for System Operations, edition 3.2 (2020)](https://eepublicdownloads.entsoe.eu/clean-documents/CIM_documents/Grid_Model_CIM/QUALITY_OF_CGMES_DATASETS_AND_CALCULATIONS_3.2.pdf): PowerTransformerEndRatedU, BranchBaseVoltage

### Protection

#### PROT-001 — Feeder breaker at the source

*Severity:* **error** · *Scope:* feeder · *CIM:* Breaker, Feeder

**Rule.** The feeder must start with a circuit breaker (or recloser) within the first two sections from the source.

**Why.** The feeder-head breaker clears faults anywhere on the feeder and is the last backup protection.

**Evidence.** Every CIM feeder starts with a circuit-head breaker directly at the source node.

**Sources.**

- [S&C Electric Technical Paper 200-T76 - recloser and fuse coordination](https://www.sandc.com/globalassets/sac-electric/documents/public---documents/sales-manual-library---external-view/technical-paper-200-t76.pdf)
- CIM training data (training data/CIM, 65 radial feeders, 53 768 terminal rows): CIRCUIT HEAD BREAKER

#### PROT-002 — Transformers are protected

*Severity:* **error** · *Scope:* feeder · *CIM:* Fuse, PowerTransformer

**Rule.** Every transformer needs a dedicated fuse, breaker or recloser upstream: one that protects at most a few transformers, not only the feeder breaker.

**Why.** A transformer fault must not trip the whole feeder.

**Evidence.** All 5 107 overhead transformers in the CIM data have their own cutout fuse directly upstream. The 962 transformers reported on 54 CIM feeders are mostly pad-mounted units whose internal fuses the export does not model.

**Parameters.**

- `max_dts_per_protective_device` = 3 — Most transformers one fuse or recloser may protect

**Sources.**

- [S&C Electric Data Bulletin 350-115 - transformer fuse selection tables](https://www.sandc.com/globalassets/sac-electric/documents/public---documents/sales-manual-library---external-view/data-bulletin-350-115.pdf)
- CIM training data (training data/CIM, 65 radial feeders, 53 768 terminal rows): CUTOUT

#### PROT-003 — Fuse sized for its transformers

*Severity:* **warning** · *Scope:* feeder · *CIM:* Fuse, SwitchInfo, PowerTransformerEnd

**Rule.** A transformer fuse should be rated between fuse_ratio_min and fuse_ratio_max times the full-load current it protects.

**Why.** Too small a fuse blows on inrush and cold-load pickup; too large a fuse does not protect the transformer. The 1.5x-3x band is utility practice (no primary standard states it); manufacturers publish exact links per kVA and kV in their fuse tables.

**Evidence.** Reported on 13 of the 63 CYME feeders. On 57 CIM feeders nearly every cutout is reported because the export gives all cutouts a generic 50 A rating.

**Parameters.**

- `fuse_ratio_min` = 1.5 x FLC — Smallest transformer fuse rating as a multiple of full-load current
- `fuse_ratio_max` = 3 x FLC — Largest transformer fuse rating as a multiple of full-load current

**Sources.**

- [S&C Electric Data Bulletin 350-115 - transformer fuse selection tables](https://www.sandc.com/globalassets/sac-electric/documents/public---documents/sales-manual-library---external-view/data-bulletin-350-115.pdf): transformer fuse selection tables
- CYME training data (training data/NET.mdb, EQP.mdb), learned design profile

#### PROT-004 — Switchgear rated for the load

*Severity:* **error** · *Scope:* feeder · *CIM:* Switch, SwitchInfo

**Rule.** Breakers, switches and reclosers must be rated above the estimated current through them.

**Why.** Overloaded switchgear overheats and cannot interrupt.

**Parameters.**

- `demand_factor` = 1 — Factor applied to connected kVA to estimate peak demand

**Sources.**

- [IEC 61968-11 Common Information Model (CIM) extensions for distribution](https://webstore.iec.ch/en/publication/32554): SwitchInfo.ratedCurrent

#### PROT-005 — No fuse upstream of a recloser or breaker

*Severity:* **warning** · *Scope:* feeder · *CIM:* Recloser, Breaker, Fuse

**Rule.** Reclosers, breakers and sectionalisers are not placed downstream of a fuse; fuses protect laterals and transformers below the interrupting devices.

**Why.** Coordination grades from the source: breaker, then reclosers, then lateral fuses, then transformer fuses. A fuse upstream of a recloser cannot be saved by fast reclosing and blows before the recloser acts.

**Evidence.** Of the 56 reclosers and fault interrupters in the CIM data, 55 have no fuse between them and the source; one CYME feeder has 4 breakers downstream of a fuse.

**Sources.**

- [S&C Electric Technical Paper 200-T76 - recloser and fuse coordination](https://www.sandc.com/globalassets/sac-electric/documents/public---documents/sales-manual-library---external-view/technical-paper-200-t76.pdf): recloser - fuse coordination
- CIM training data (training data/CIM, 65 radial feeders, 53 768 terminal rows): AUTOMATIC_RECLOSER, VAC_FAULT_INTERRUPTER

#### PROT-006 — Fuse ratings decrease downstream

*Severity:* **warning** · *Scope:* feeder · *CIM:* Fuse, SwitchInfo

**Rule.** A fuse is rated at most as high as the nearest fuse upstream of it (ratio at least fuse_series_ratio_min), so the fuse closest to a fault blows first.

**Why.** Series fuses coordinate only when the downstream (protecting) link is smaller than the upstream (protected) link.

**Evidence.** Engineering practice. On the CIM data it reports 34 feeders, because the export gives cutouts a generic 50 A rating that exceeds the 15-40 A branch fuses above them.

**Parameters.**

- `fuse_series_ratio_min` = 1 — Smallest upstream-to-downstream fuse rating ratio

**Sources.**

- [S&C Electric Technical Paper 200-T76 - recloser and fuse coordination](https://www.sandc.com/globalassets/sac-electric/documents/public---documents/sales-manual-library---external-view/technical-paper-200-t76.pdf)

### Equipment

#### EQP-001 — Equipment exists in the library

*Severity:* **error** · *Scope:* feeder · *CIM:* AssetInfo

**Rule.** Every device references an equipment id that exists in the equipment library.

**Why.** Ratings and impedances come from the datasheet (AssetInfo); without it nothing can be calculated.

**Sources.**

- [IEC 61968-11 Common Information Model (CIM) extensions for distribution](https://webstore.iec.ch/en/publication/32554): AssetInfo, PowerSystemResource.AssetDatasheet
- [ENTSO-E Quality of CGMES Datasets and Calculations for System Operations, edition 3.2 (2020)](https://eepublicdownloads.entsoe.eu/clean-documents/CIM_documents/Grid_Model_CIM/QUALITY_OF_CGMES_DATASETS_AND_CALCULATIONS_3.2.pdf): DanglingReference

#### EQP-002 — No placeholder equipment

*Severity:* **warning** · *Scope:* feeder · *CIM:* AssetInfo

**Rule.** Placeholder ids (DEFAULT, NA, XMER, 0/0 kV transformers) should be replaced by real catalogue items.

**Why.** Placeholders import cleanly but carry no usable ratings.

**Sources.**

- CYME training data (training data/NET.mdb, EQP.mdb), learned design profile

#### EQP-003 — Standard transformer ratings

*Severity:* **warning** · *Scope:* feeder · *CIM:* TransformerTankInfo, PowerTransformer

**Rule.** Transformers use a preferred kVA rating (standard_transformer_kva).

**Why.** Standard sizes are stocked, interchangeable and have published fuse tables.

**Evidence.** The CYME feeders use preferred ratings only (with 990 kVA, an Indian utility size). The CIM data uses the IEEE ratings 10-2 500 kVA for almost all units; 43 non-standard ratings (banks such as 87.5 or 125 kVA) are reported on 51 feeders.

**Parameters.**

- `standard_transformer_kva` = 5, 10, 15, 16, 25, 37.5, 45, 50, 63, 75, 100, 112.5, 150, 160, 167, 200, 225, 250, 300, 315, 333, 400, 500, 630, 750, 800, 990, 1000, 1250, 1500, 1600, 2000, 2500, 3150, 3750, 5000 kVA — Preferred transformer ratings (IEEE C57.12 and IS 1180)

**Sources.**

- [IEEE C57.12.20 Overhead-type distribution transformers 500 kVA and smaller](https://standards.ieee.org/ieee/C57.12.20/3215)
- [IS 1180 Outdoor type oil-immersed distribution transformers up to and including 2500 kVA, 33 kV](https://www.services.bis.gov.in/php/BIS_2.0/bisconnect/standard_review/Standard_review/Isdetails?ID=MTg2OTg%3D)
- CIM training data (training data/CIM, 65 radial feeders, 53 768 terminal rows): xfrmrassetinfo_normalmva

#### EQP-004 — Line impedance is plausible

*Severity:* **warning** · *Scope:* feeder · *CIM:* ACLineSegment, WireInfo

**Rule.** A line or cable type has positive-sequence resistance and reactance above line_r_min_ohm_per_km and line_x_min_ohm_per_km, and zero-sequence resistance at least its positive-sequence resistance. (X0 may be below X1 for screened cables and is not checked.)

**Why.** Near-zero impedances are placeholders that hide voltage drop and short-circuit current; the zero-sequence return path (neutral, screen or earth) only adds resistance.

**Evidence.** 694 conductor rows in the CIM data carry r = x = 0.00001 ohm/km (bus jumpers and placeholders); they are reported on 59 CIM feeders. The CYME library passes.

**Parameters.**

- `line_r_min_ohm_per_km` = 0.001 ohm/km — Smallest plausible positive-sequence resistance of a line type
- `line_x_min_ohm_per_km` = 0.001 ohm/km — Smallest plausible positive-sequence reactance of a line type

**Sources.**

- [ENTSO-E Quality of CGMES Datasets and Calculations for System Operations, edition 3.2 (2020)](https://eepublicdownloads.entsoe.eu/clean-documents/CIM_documents/Grid_Model_CIM/QUALITY_OF_CGMES_DATASETS_AND_CALCULATIONS_3.2.pdf): ACLineSegmentR, ACLineSegmentX (EQ_BRANCH_X_LIMIT)
- [IEC 61968-13 Common Distribution Power System Model (CDPSM) profiles](https://cimhub.readthedocs.io/en/latest/CDPSM.html): PerLengthSequenceImpedance

### Loading and envelope

#### ENV-001 — Feeder size envelope

*Severity:* **warning** · *Scope:* feeder · *CIM:* Feeder

**Rule.** Three-phase conductor length and transformer count stay within the learned envelope.

**Why.** Long, heavily tapped feeders have poor voltage and reliability.

**Parameters.**

- `max_conductor_length_3p_m` = 18200 m — Longest three-phase conductor length of a feeder (learned envelope)
- `max_transformers` = 510 — Most transformers on one feeder (learned envelope)

**Sources.**

- CYME training data (training data/NET.mdb, EQP.mdb), learned design profile: learned design profile

#### LOAD-001 — Conductor ampacity

*Severity:* **error** · *Scope:* feeder · *CIM:* ACLineSegment, WireInfo

**Rule.** Estimated peak current must not exceed the cable or line rating.

**Why.** Overloaded conductors anneal, sag or fail thermally.

**Parameters.**

- `demand_factor` = 1 — Factor applied to connected kVA to estimate peak demand

**Sources.**

- [IEC 61968-11 Common Information Model (CIM) extensions for distribution](https://webstore.iec.ch/en/publication/32554): WireInfo.ratedCurrent

#### LOAD-002 — Transformer loading

*Severity:* **warning** · *Scope:* feeder · *CIM:* PowerTransformer, EnergyConsumer

**Rule.** Connected load on a transformer should stay below dt_loading_max_pct of its rating (dt_loading_warn_pct is the planning target).

**Why.** Transformer life is set by insulation temperature; planning leaves headroom for growth.

**Parameters.**

- `dt_loading_warn_pct` = 80 % — Transformer loading planning target
- `dt_loading_max_pct` = 100 % — Transformer loading limit
- `demand_factor` = 1 — Factor applied to connected kVA to estimate peak demand

**Sources.**

- CYME training data (training data/NET.mdb, EQP.mdb), learned design profile

#### LOAD-003 — Feeder capacity envelope

*Severity:* **warning** · *Scope:* feeder · *CIM:* Feeder, EnergyConsumer

**Rule.** Installed transformer kVA and connected load stay within the feeder envelope.

**Why.** Larger feeders exceed the substation bay rating and lose the ability to transfer load.

**Parameters.**

- `max_installed_kva` = 12750 kVA — Most installed transformer capacity on one feeder (learned envelope)
- `max_firm_kva` = 6700 kVA — Firm capacity of a feeder (connected load limit)

**Sources.**

- CYME training data (training data/NET.mdb, EQP.mdb), learned design profile: learned design profile

#### VD-001 — Voltage drop

*Severity:* **warning** · *Scope:* feeder · *CIM:* ACLineSegment, BaseVoltage

**Rule.** Voltage drop from the source to any node stays within max_voltage_drop_pct (needs a load-flow result).

**Why.** Customers must be supplied within the service voltage range.

**Parameters.**

- `max_voltage_drop_pct` = 5 % — Largest voltage drop from the source (ANSI C84.1 Range A is 5 %)

**Sources.**

- [ANSI C84.1 Electric Power Systems and Equipment - Voltage Ratings (Range A +/-5 %)](https://rd.usda.gov/sites/default/files/UEP_Bulletin_1724D-113.pdf): Range A (+/-5 %)

### Reactive compensation

#### CAP-001 — Capacitor control settings are consistent

*Severity:* **error** · *Scope:* feeder · *CIM:* LinearShuntCompensator

**Rule.** A switched capacitor bank switches on below and off above its thresholds: v_on_pu < v_off_pu, both within capacitor_v_min_pu and capacitor_v_max_pu.

**Why.** Inverted or out-of-range thresholds make a bank hunt (switch on and off repeatedly) or never act.

**Evidence.** All 193 switched capacitor banks in the CIM data switch on at 0.95-1.017 pu and off at 1.033-1.054 pu.

**Parameters.**

- `capacitor_v_min_pu` = 0.9 pu — Lowest allowed capacitor switch-on voltage
- `capacitor_v_max_pu` = 1.1 pu — Highest allowed capacitor switch-off voltage

**Sources.**

- [ENTSO-E Quality of CGMES Datasets and Calculations for System Operations, edition 3.2 (2020)](https://eepublicdownloads.entsoe.eu/clean-documents/CIM_documents/Grid_Model_CIM/QUALITY_OF_CGMES_DATASETS_AND_CALCULATIONS_3.2.pdf): VoltageLimitsConsistency (high limit above low limit)
- [ANSI C84.1 Electric Power Systems and Equipment - Voltage Ratings (Range A +/-5 %)](https://rd.usda.gov/sites/default/files/UEP_Bulletin_1724D-113.pdf): Range A
- CIM training data (training data/CIM, 65 radial feeders, 53 768 terminal rows): shunt_v_thr_on, shunt_v_thr_off

#### CAP-002 — Capacitors do not over-compensate

*Severity:* **warning** · *Scope:* feeder · *CIM:* LinearShuntCompensator, EnergyConsumer

**Rule.** Installed capacitor kvar stays within capacitor_max_reactive_ratio times the feeder's reactive demand at the planning load.

**Why.** Over-compensation drives the feeder leading, raising voltage at light load.

**Evidence.** Reported on 45 CIM feeders, partly because 3 208 of the 6 851 exported loads carry no P or Q.

**Parameters.**

- `capacitor_max_reactive_ratio` = 1 — Largest installed kvar as a multiple of the feeder reactive demand

**Sources.**

- [ANSI C84.1 Electric Power Systems and Equipment - Voltage Ratings (Range A +/-5 %)](https://rd.usda.gov/sites/default/files/UEP_Bulletin_1724D-113.pdf)

### Distributed energy resources

#### DER-001 — DER within transformer rating

*Severity:* **warning** · *Scope:* feeder · *CIM:* PowerTransformer, EnergyConsumer, PowerElectronicsConnection, SynchronousMachine

**Rule.** Distributed generation behind a distribution transformer is rated at most der_max_dt_ratio times the transformer's kVA.

**Why.** Reverse power above the transformer rating overloads it and raises secondary voltage; IEEE 1547 sets the interconnection requirements, the utility sets the hosting limit.

**Evidence.** Behind the 1 850 CIM transformers with DER the median DER is 23 % of the transformer rating; 63 transformers on 24 feeders carry more DER than their rating and are reported.

**Parameters.**

- `der_max_dt_ratio` = 1 — Largest DER rating behind a transformer as a multiple of its kVA

**Sources.**

- [IEEE 1547-2018 Interconnection and interoperability of distributed energy resources](https://standards.ieee.org/ieee/1547/5915/)
- CIM training data (training data/CIM, 65 radial feeders, 53 768 terminal rows): SGEN, GEN

#### DER-002 — DER ratings are complete

*Severity:* **error** · *Scope:* feeder · *CIM:* PowerElectronicsConnection, BatteryUnit, SynchronousMachine

**Rule.** A PV, battery or generator device states its active power rating (attribute kw > 0); a battery also its energy capacity (kwh > 0) and a state-of-charge window inside 0-100 % with the minimum below the maximum. A kVA rating, when given, is not below the kW rating; a power factor is within -1..1 and not 0; a PV control mode is fixed_pf, volt_var or volt_watt; a battery dispatch mode is discharge, charge, idle or schedule (24 hourly kW values).

**Why.** DER carry their ratings as device attributes, not library records; a study cannot model a DER without them (the Gridwright Study service skips a DER with no kW rating and reports it).

**Sources.**

- [IEEE 1547-2018 Interconnection and interoperability of distributed energy resources](https://standards.ieee.org/ieee/1547/5915/)
- [IEC 61970-301 Energy management system API - Common Information Model (CIM) base](https://webstore.iec.ch/en/publication/74467): PowerElectronicsConnection.ratedS, BatteryUnit.ratedE

#### DER-003 — DER is energised

*Severity:* **warning** · *Scope:* feeder · *CIM:* PowerElectronicsConnection, SynchronousMachine

**Rule.** PV, battery and generator devices must be reachable from the source through closed sections.

**Why.** A DER on a de-energised part of the feeder produces nothing in the normal state (anti-islanding trips it) and usually means a wrong open point or a missing connection.

**Sources.**

- [IEEE 1547-2018 Interconnection and interoperability of distributed energy resources](https://standards.ieee.org/ieee/1547/5915/): 8.1 Unintentional islanding
- [IEC 61970-301 Energy management system API - Common Information Model (CIM) base](https://webstore.iec.ch/en/publication/74467): Equipment.normallyInService

### Geography

#### GEO-001 — Georeferenced nodes

*Severity:* **error** · *Scope:* feeder · *CIM:* Location, PositionPoint

**Rule.** In geo mode every node has WGS84 coordinates.

**Why.** A map network without coordinates cannot be drawn, routed or measured.

**Sources.**

- [IEC 61968-11 Common Information Model (CIM) extensions for distribution](https://webstore.iec.ch/en/publication/32554): Location, PositionPoint

#### GEO-002 — Lengths match geometry

*Severity:* **warning** · *Scope:* feeder · *CIM:* Location, Conductor

**Rule.** A conductor's stored length is within geo_length_tolerance_pct (or geo_length_tolerance_m) of its drawn geometry.

**Why.** Length drives impedance; a drawn route and a stored length that disagree hide errors.

**Parameters.**

- `geo_length_tolerance_pct` = 10 % — Allowed difference between stored and drawn conductor length
- `geo_length_tolerance_m` = 5 m — Allowed absolute difference between stored and drawn length

**Sources.**

- [IEC 61970-301 Energy management system API - Common Information Model (CIM) base](https://webstore.iec.ch/en/publication/74467): Conductor.length

### Naming

#### NAME-001 — Feeder naming convention

*Severity:* **info** · *Scope:* feeder · *CIM:* IdentifiedObject, Feeder

**Rule.** Feeder codes follow <SS>-<kV>KV-<6 digits> and names are upper-case.

**Why.** Codes are the planner's search key across systems.

**Parameters.**

- `feeder_code_pattern` = `^[A-Z0-9]+-\d+(\.\d+)?KV-\d{6}$` — Pattern feeder codes must match

**Sources.**

- CYME training data (training data/NET.mdb, EQP.mdb), learned design profile

### Hierarchy

#### HIER-001 — Valid hierarchy

*Severity:* **error** · *Scope:* hierarchy · *CIM:* GeographicalRegion, SubGeographicalRegion, Substation

**Rule.** Codes are unique per level and every entity references an existing parent.

**Why.** The circle > division > sub-division > substation > feeder tree is how planners navigate.

**Sources.**

- [CIM17 class reference (Netbeheer Nederland model browser)](https://modellen.netbeheernederland.nl/tc57cim/cim17/schema/class/Terminal.html): GeographicalRegion, SubGeographicalRegion, Substation.Region

### CIM conformance

#### CIM-001 — Series equipment joins two connectivity nodes

*Severity:* **error** · *Scope:* feeder · *CIM:* Terminal, ConnectivityNode, ConductingEquipment

**Rule.** Series ConductingEquipment (ACLineSegment, Switch, PowerTransformer) has two Terminals on two different ConnectivityNodes; shunt equipment (EnergyConsumer, EnergySource, LinearShuntCompensator) has exactly one.

**Why.** Terminal cardinality is what makes topology processing possible.

**Sources.**

- [ENTSO-E Quality of CGMES Datasets and Calculations for System Operations, edition 3.2 (2020)](https://eepublicdownloads.entsoe.eu/clean-documents/CIM_documents/Grid_Model_CIM/QUALITY_OF_CGMES_DATASETS_AND_CALCULATIONS_3.2.pdf): TerminalCount1, TerminalCount2, SwitchTerminals
- [CIM17 class reference (Netbeheer Nederland model browser)](https://modellen.netbeheernederland.nl/tc57cim/cim17/schema/class/Terminal.html): Terminal.ConductingEquipment [1], Terminal.ConnectivityNode [0..1]

#### CIM-002 — No isolated connectivity nodes

*Severity:* **warning** · *Scope:* feeder · *CIM:* ConnectivityNode, Terminal

**Rule.** A ConnectivityNode exists to join Terminals; a node no Terminal connects to should be removed.

**Why.** Isolated nodes are leftovers of edits and confuse tracing.

**Sources.**

- [ENTSO-E Quality of CGMES Datasets and Calculations for System Operations, edition 3.2 (2020)](https://eepublicdownloads.entsoe.eu/clean-documents/CIM_documents/Grid_Model_CIM/QUALITY_OF_CGMES_DATASETS_AND_CALCULATIONS_3.2.pdf): CNTerminals

#### CIM-003 — Line segments have a length

*Severity:* **error** · *Scope:* feeder · *CIM:* ACLineSegment, Conductor

**Rule.** Conductor.length is positive for every ACLineSegment.

**Why.** Impedance is per-length impedance times length; CDPSM requires length in all four line models.

**Sources.**

- [CIMHub / GridAPPS-D CIM profile documentation (CDPSM)](https://cimhub.readthedocs.io/en/latest/CDPSM.html): Conductor.length required (Fig. 2)
- [IEC 61970-301 Energy management system API - Common Information Model (CIM) base](https://webstore.iec.ch/en/publication/74467): Conductor.length

#### CIM-004 — One line segment per section

*Severity:* **warning** · *Scope:* feeder · *CIM:* ACLineSegment

**Rule.** An ACLineSegment is one conductor run between two terminals; a section carrying several conductors maps to series segments of unknown order and should be split.

**Why.** Order matters for voltage drop and for placing devices between the segments.

**Sources.**

- [IEC 61970-301 Energy management system API - Common Information Model (CIM) base](https://webstore.iec.ch/en/publication/74467): Wires: ACLineSegment

#### CIM-005 — Datasheets carry current ratings

*Severity:* **warning** · *Scope:* feeder · *CIM:* WireInfo, SwitchInfo, AssetInfo

**Rule.** WireInfo.ratedCurrent and SwitchInfo.ratedCurrent are present for every line and switch datasheet.

**Why.** Without ratings, loading and protection checks are blind.

**Sources.**

- [IEC 61968-11 Common Information Model (CIM) extensions for distribution](https://webstore.iec.ch/en/publication/32554): WireInfo.ratedCurrent, SwitchInfo.ratedCurrent

#### CIM-006 — Transformers have two rated ends

*Severity:* **error** · *Scope:* feeder · *CIM:* PowerTransformer, PowerTransformerEnd, TransformerEndInfo

**Rule.** A two-winding PowerTransformer has PowerTransformerEnd 1 (high voltage) and 2 (low voltage), each with ratedU, and ratedS; end 1 is the higher voltage.

**Why.** Per-unit conversion and short-circuit calculation need both rated voltages.

**Sources.**

- [ENTSO-E Quality of CGMES Datasets and Calculations for System Operations, edition 3.2 (2020)](https://eepublicdownloads.entsoe.eu/clean-documents/CIM_documents/Grid_Model_CIM/QUALITY_OF_CGMES_DATASETS_AND_CALCULATIONS_3.2.pdf): PowerTransformerEndRatedU, PTTerminalConsistency
- [CIMHub / GridAPPS-D CIM profile documentation (CDPSM)](https://cimhub.readthedocs.io/en/latest/CDPSM.html): highest ratedU end is endNumber 1 (Fig. 6, 25)

#### CIM-007 — Only switches are normally open

*Severity:* **error** · *Scope:* feeder · *CIM:* Switch

**Rule.** normalOpen is an attribute of Switch and its subclasses (Breaker, LoadBreakSwitch, Fuse, Recloser, Sectionaliser); a line, transformer or load cannot be open.

**Why.** Opening non-switching equipment has no physical meaning and breaks exchange.

**Sources.**

- [CIM17 class reference (Netbeheer Nederland model browser)](https://modellen.netbeheernederland.nl/tc57cim/cim17/schema/class/Terminal.html): Switch.normalOpen
- [ENTSO-E Quality of CGMES Datasets and Calculations for System Operations, edition 3.2 (2020)](https://eepublicdownloads.entsoe.eu/clean-documents/CIM_documents/Grid_Model_CIM/QUALITY_OF_CGMES_DATASETS_AND_CALCULATIONS_3.2.pdf): SwitchOpenVsConnected

#### CIM-008 — Energy source matches the base voltage

*Severity:* **error** · *Scope:* feeder · *CIM:* EnergySource, BaseVoltage

**Rule.** The EnergySource at the feeder head and the feeder's equipment share one BaseVoltage.

**Why.** A source at another voltage than its feeder is a unit or data error.

**Sources.**

- [ENTSO-E Quality of CGMES Datasets and Calculations for System Operations, edition 3.2 (2020)](https://eepublicdownloads.entsoe.eu/clean-documents/CIM_documents/Grid_Model_CIM/QUALITY_OF_CGMES_DATASETS_AND_CALCULATIONS_3.2.pdf): NominalVoltage, CEBaseVoltage, EnergySourceVoltage

#### CIM-009 — Terminal phases within the section

*Severity:* **error** · *Scope:* feeder · *CIM:* Terminal, PhaseCode

**Rule.** Terminal.phases of equipment on a section is a subset of the phases the section carries.

**Why.** Equipment cannot connect to a phase conductor that is not there.

**Sources.**

- [CIM17 class reference (Netbeheer Nederland model browser)](https://modellen.netbeheernederland.nl/tc57cim/cim17/schema/class/Terminal.html): Terminal.phases (if missing, ABC is assumed)
- [IEC 61968-13 Common Distribution Power System Model (CDPSM) profiles](https://cimhub.readthedocs.io/en/latest/CDPSM.html): a 3-phase load on a 2-phase line is a modelling error

#### CIM-010 — Winding connections match the vector group

*Severity:* **warning** · *Scope:* feeder · *CIM:* PowerTransformerEnd, PowerTransformer

**Rule.** A three-phase transformer's winding connections (PowerTransformerEnd.connectionKind) agree with its vector group: D/d is delta, Y/y and YN/yn are wye (YN grounded).

**Why.** The vector group is derived from connectionKind and phaseAngleClock; a contradiction gives a wrong phase shift and earthing.

**Evidence.** 2 508 Dyn1 transformers in the CIM data have a grounded-wye secondary as expected; 247 records labelled Dyn with a delta secondary (27 datasheets) are reported.

**Sources.**

- [IEC 61968-13 Common Distribution Power System Model (CDPSM) profiles](https://cimhub.readthedocs.io/en/latest/CDPSM.html): PowerTransformerEnd.connectionKind, phaseAngleClock, vectorGroup
- [ENTSO-E Quality of CGMES Datasets and Calculations for System Operations, edition 3.2 (2020)](https://eepublicdownloads.entsoe.eu/clean-documents/CIM_documents/Grid_Model_CIM/QUALITY_OF_CGMES_DATASETS_AND_CALCULATIONS_3.2.pdf): WindingConnectionAngle

### Hand-drawn SLD import

#### SKETCH-001 — No open recognition issue

*Severity:* **error** · *Scope:* sketch · *CIM:* Terminal, ConnectivityNode

**Rule.** Every issue found while reading a hand-drawn SLD (lines meeting in an unclear knot, a symbol with more wires than terminals, the vision model and the traced lines disagreeing) is resolved by the planner before the network is approved. Each issue keeps its own severity; informational ones never block.

**Why.** Recognition is evidence, not truth. An unresolved ambiguity would otherwise become a wrong connection in a network that downstream studies (load flow, short circuit) trust.

**Sources.**

- Gridwright - hand-drawn SLD import specification (docs/sld-sketch-import.md): Principles 1 and 3; step 5

#### SKETCH-002 — Proposed connections are confirmed

*Severity:* **error** · *Scope:* sketch · *CIM:* Terminal, ConnectivityNode

**Rule.** A connection the system only proposed (near miss, symbols drawn touching, seen by the vision model only) is confirmed or rejected by the planner when its confidence is below `sketch_min_confidence`; above it the connection is reported as a warning.

**Why.** Never present an uncertain AI-generated connection as verified electrical connectivity.

**Parameters.**

- `sketch_min_confidence` = 0.6 0-1 — Lowest confidence at which a proposed connection read from a sketch may be approved without confirmation

**Sources.**

- Gridwright - hand-drawn SLD import specification (docs/sld-sketch-import.md): Principle 1; step 3 fusion

#### SKETCH-003 — Required ratings are known

*Severity:* **error** · *Scope:* sketch · *CIM:* AssetInfo, ACLineSegment, EnergyConsumer, EnergySource

**Rule.** Each piece of equipment has the attributes its symbol requires (library equipment, conductor length, load kVA, source voltage). A value the system suggested is reported as a warning until the planner accepts it; a missing value is an error.

**Why.** Load flow, short-circuit and capacity studies need ratings; a silently defaulted rating looks like data but is a guess.

**Sources.**

- Gridwright - hand-drawn SLD import specification (docs/sld-sketch-import.md): Principle 3; step 4 equipment matching
- [IEC 61968-11 Common Information Model (CIM) extensions for distribution](https://webstore.iec.ch/en/publication/32554): AssetInfo

#### SKETCH-004 — Every symbol has a CIM class

*Severity:* **error** · *Scope:* sketch · *CIM:* Equipment

**Rule.** Every recognised symbol is mapped to a catalogue type and therefore to a CIM class.

**Why.** An unclassified symbol cannot be modelled; guessing its type changes the network's electrical behaviour.

**Sources.**

- [IEC 60617 Graphical symbols for diagrams (junction dot, crossing without connection)](https://webstore.iec.ch/en/publication/2723): Graphical symbols for diagrams
- Gridwright - hand-drawn SLD import specification (docs/sld-sketch-import.md): Step 1 symbol catalogue

#### SKETCH-005 — Unconnected equipment is intended

*Severity:* **error** · *Scope:* sketch · *CIM:* ConnectivityNode, Terminal

**Rule.** Equipment that cannot be reached from the source through active connections is either connected by the planner or marked as intentionally disconnected (spare equipment, a boundary, a future extension). Normally-open points are not a reason: they are traversed for this check.

**Why.** Isolated equipment on a sketch usually means a missed or mis-read wire, but disconnected equipment can be legitimate; the planner decides, the system never rejects or connects it on its own.

**Sources.**

- Gridwright - hand-drawn SLD import specification (docs/sld-sketch-import.md): Step 5 validation and review policy

#### SKETCH-006 — One source feeds the sketch

*Severity:* **error** · *Scope:* sketch · *CIM:* EnergySource, Feeder

**Rule.** Exactly one source (grid / substation bus symbol) is drawn, so the feeder head and the direction of supply are known.

**Why.** Orientation of every section, protection order and load flow depend on where the supply comes from.

**Sources.**

- [IEC 61970-301 Energy management system API - Common Information Model (CIM) base](https://webstore.iec.ch/en/publication/74467): EnergySource; Feeder.NormalHeadTerminal
- Gridwright - hand-drawn SLD import specification (docs/sld-sketch-import.md): Step 4 orientation

<!-- rulebook:end -->
