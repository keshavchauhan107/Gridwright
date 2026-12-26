# Importing a Brazilian distribution network (BDGD)

Every Brazilian distributor files its whole network with the regulator ANEEL once a year as a BDGD (*Base de Dados
Geográfica da Distribuidora*): an Esri File Geodatabase with high, medium and low voltage, poles, equipment, energy
per customer and typical load curves. Gridwright imports the high-voltage grid of the distributor and the complete
network of the substations you choose.

Decisions behind it: [ADR 0017](../../docs/adr/0017-cim-grid-model-and-bdgd-import.md). Code:
[`gridwright_etl.sources.bdgd`](../src/gridwright_etl/sources/bdgd/importer.py). The commands and options are the same for
every source: see the [README](../README.md).

## Import a substation

1. Download the distributor's file from ANEEL's open data portal (`dadosabertos.aneel.gov.br`, dataset *Base de Dados
   Geográfica da Distribuidora – BDGD*). It is a ZIP that holds a `.gdb` folder; there is no need to unzip it. Its
   name must end in `.gdb.zip`.
2. For ground elevations, download the Copernicus GLO-30 tiles that cover the area (1° x 1°, named by their
   south-west corner, for example `Copernicus_DSM_COG_10_S16_00_W049_00_DEM.tif`). Put them in one folder. Optional.
3. Install the package once: `uv sync` in `gridwright-etl/`.
4. List the substations and choose one or more:

   ```bash
   gridwright-etl inspect path/to/Utility.gdb.zip
   ```

5. Try it without changing anything, and read the report:

   ```bash
   gridwright-etl run path/to/Utility.gdb.zip -s RVS --dem path/to/tiles --report report.json --out rvs.nahb
   ```

6. Load the result into the database:

   ```bash
   gridwright-etl run rvs.nahb --db              # beside what is there
   gridwright-etl run rvs.nahb --db --replace    # instead of what is there
   ```

`-s` takes the code of a substation in the file (`SUB.COD_ID`). **Back up the database before `--replace`.** Reading a
substation with 16 feeders takes one to four minutes.

With `--replace` the design profile (voltage, construction, typical equipment, fuse sizes) is learned from the imported
network, so rules, new designs and the assistant follow its practice. Stop the app before the import and start it
afterwards: it rebuilds its knowledge index from the new content at the start.

## What is imported

| BDGD layer | Gridwright | IEC CIM class |
|---|---|---|
| `BASE`, `CONJ` | Region (the distributor), sub-regions (its supply areas) | `GeographicalRegion`, `SubGeographicalRegion` |
| `SUB` | Substation, at the centre of its area | `Substation` |
| `UNTRAT`, `EQTRAT` | `PowerTransformer` | `PowerTransformer` |
| `BAR`, `BAY`, `UNSEAT`, `UNSEMT` and `UNCRMT` inside the substation | `SubstationEquipment` | `BusbarSection`, `Bay`, `Breaker`, `Disconnector`, `LinearShuntCompensator` |
| `CTAT`, `SSDAT` | `HvLine`, `HvSegment` | `Line`, `ACLineSegment` |
| `CTMT` | Feeder, its source and operating voltage | `Feeder`, `EnergySource` |
| `SSDMT`, `SEGCON` | Sections with cables or overhead lines | `ACLineSegment`, `WireInfo` |
| `UNSEMT` | Breakers, reclosers, switches, fuses | `Breaker`, `Recloser`, `LoadBreakSwitch`, `Disconnector`, `Fuse` |
| `UNTRMT`, `EQTRMT` | Distribution transformers | `PowerTransformer`, `PowerTransformerInfo` |
| `UNREMT`, `EQRE`, `UNCRMT` | Regulators, capacitor banks | `RatioTapChanger`, `LinearShuntCompensator` |
| `SSDBT` | `LvSegment` | `ACLineSegment` |
| `UCBT_tab`, `UCMT_tab`, `PIP`, `RAMLIG` | Totals per node, phase and class: `LvLoad`, and one load per transformer and class in the feeder | `EnergyConsumer` |
| `UGBT_tab`, `UGMT_tab` | PV per transformer (feeder device) and per low-voltage node | `PhotoVoltaicUnit` |
| `CRVCRG` | `LoadProfile` per consumer class and per feeder: working day, Saturday, Sunday | `ConformLoadSchedule` |
| `PONNOT` | `Structure` with height, material, shape, strength and elevation | `Pole`, `Tower`, `UndergroundStructure` |

The high-voltage grid covers the whole distributor; medium and low voltage cover the substations you name. Feeder codes
follow the platform's pattern with the utility's own number (`RV12` becomes `RVS-13.8KV-000012`); the original code is
kept as an alias.

**Coordinates** are SIRGAS 2000, which agrees with WGS84 to within centimetres, and are stored as they are.

### Loads

The BDGD has the energy each customer used per month, and a typical daily curve per customer type. The importer
shares each month's energy over its days in proportion to the curves, as ANEEL does for its loss calculation, and
finds the quarter-hour of the year with the highest demand of the feeder. The loads of the feeder are the demands at
that moment; the date and hour are in the report. Power factor is 0.92, the regulated minimum, because the BDGD has no
reactive energy.

PV is stored with its rating and the sunlight at the hour of the peak (`snapshot_irradiance`), which is zero for a
feeder that peaks in the evening. Studies of a day or of light load use the sun of their own hour.

### Equipment library

Only the types in use are created, with ids that say what they are: `13.8KV_3P_AL_185MM2_COVERED`,
`3P_13.8/0.38KV_75KVA`, `13.8KV_FUSE_5H`. Two records share an id only when all electrical values agree. A value the
BDGD does not have (zero-sequence impedance, breaking capacity) is left out, so a study that needs it reports its own
assumption.

## What the importer corrects

The file is made for the regulator's energy balance, and some things in it do not work for a power flow. Each
correction is counted in the report.

| Report code | What the source has | What the importer does |
|---|---|---|
| `FUSE_REPLACED` | A pole has two connection points per feeder, one on each side of its devices, and branches often hang on the wrong one: a 6 A link would carry half a feeder | Puts each fuse in front of the transformer it is named after, or of a branch of its pole that the link can carry and whose phases it covers |
| `FUSE_WITHOUT_BRANCH` | A fuse with no such branch | Keeps it as a stub on its pole |
| `LOOP_SPLIT` | A lateral that passes a pole of its own trunk shares the trunk's connection point, which looks like a closed loop | Traces the trunk first and gives the lateral a point of its own |
| `DEVICE_BESIDE` | A recloser and its isolators are listed between the same two points | One section with the isolators in series |
| `LOAD_PHASE_NOT_SURVEYED` | Every single-phase customer of many three-phase transformers is recorded on phase A | Spreads that transformer's load over its phases; the low-voltage records keep the phase as filed |
| `FEEDER_EXIT_ASSUMED` | The cable from the breaker to the first pole is a placeholder without size | Assumes 185 mm² copper XLPE and marks the equipment `assumed` |
| `TRANSFORMER_LOSS_LOW` | Losses too low for the rating | Kept as filed, reported |
| `SUPPLY_POINT_NOT_CONNECTED` | A customer, lamp or generator points to a transformer that is not in service | Left out |
| `ELEMENT_NOT_CONNECTED` | A line or switch without a path to its feeder | Left out |
| `TIE_OUTSIDE_IMPORT` | An open point to a feeder of another substation | The switch stays, open, without a partner |

Elements left out for want of data have a code of their own: `OUT_OF_SERVICE`, `TRANSFORMER_NOT_CONNECTED`,
`POWER_TRANSFORMER_WITHOUT_DATASHEET`, `ELEMENT_SHORTED`, `HV_SPAN_SKIPPED`, `LV_SPAN_SKIPPED`. `CONDUCTOR_UNKNOWN` leaves
a section without equipment and `SWITCH_TYPE_UNKNOWN` imports a load-break switch. `FEEDER_WITHOUT_BUSBAR` and
`SECTION_BEHIND_OPEN_SWITCH` describe the network. `INTEGRITY` is an error of the importer, and nothing is written.

## What is assumed

| Quantity | Value | Why |
|---|---|---|
| Reactance of a power transformer | 12 % on its rating | Not in the BDGD (only losses are); typical for 138/13.8 kV |
| Fault level of the high-voltage grid | 5,000 MVA | Not in the BDGD |
| Zero-sequence impedance of lines | Not stored; the study service assumes 3 x positive sequence | Not in the BDGD |
| Frequency | 60 Hz | The Brazilian grid |
| Which side of an open point belongs to which feeder | The feeder that lists the switch | Both feeders end at the same pole |

Fault currents, protection and arc-flash results depend on the first three. Replace them with the utility's values when
you have them: the datasheet of the power transformer, and the source of the feeder.

## Privacy, licence and attribution

- Customer rows are added up as they are read. No customer code, address, registration or individual consumption is
  stored, logged or put in the report.
- ANEEL publishes the BDGD as open data. Check the terms on its portal before you publish anything derived from it. This
  repository contains no BDGD data: tests use made-up tables (`tests/fixtures/bdgd_tables.py`).
- Elevations: *Copernicus DEM GLO-30: © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018, provided under
  COPERNICUS by the European Union and ESA; all rights reserved.* Keep this notice where you show them. The model is a
  surface model: in built-up streets it can include roofs and trees, so an elevation is good to a few metres.

## Read it back

| Request | Content |
|---|---|
| `GET /api/v1/hierarchy/tree` | Region > sub-region > substation > feeder |
| `GET /api/v1/grid/overview` | High-voltage lines, power transformers and substations as GeoJSON (the map's layer) |
| `GET /api/v1/grid?substation=RVS` | Equipment inside the substation and the lines that reach it |
| `GET /api/v1/grid?feeder=RVS-13.8KV-000012` | Low-voltage network, structures, loads per class and load curves of a feeder |
| `GET /api/v1/grid/cim.xml?substation=\|feeder=` | The same as IEC CIM RDF/XML |
| `GET /api/v1/feeders/{code}/cim.xml` | The medium-voltage feeder as CIM RDF/XML |

A `.nahb` export of a feeder carries its part of the grid in `grid.json` ([format](../../docs/nahb-format.md)).

## Known limits

- The power flow puts the low-voltage load at the transformer's secondary terminals. Voltage drop and losses in the
  low-voltage network are not calculated, although the network is stored.
- Transformer tap positions and voltage regulator settings are not in the BDGD.
- A handful of records are implausible in the source, for example a transformer loaded to five times its rating. They
  are imported as filed; the rule book and the power flow point them out.
- One distributor's file has been used so far. Another distributor may use codes the importer reports as unknown.
