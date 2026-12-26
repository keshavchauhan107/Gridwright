# ADR 0017: a CIM hierarchy, a model of the whole grid, and the BDGD importer

Status: accepted (2026-12-25); where the importer lives is amended by [ADR 0018](0018-gridwright-etl.md). Amends [ADR 0001](0001-cyme-compatible-model.md) and
[ADR 0007](0007-database-system-of-record-and-cim.md).

## Context
Gridwright stored feeders: medium-voltage sections, devices and one load per transformer, under a hierarchy named after
the offices of one Indian utility (circle, division, sub-division). Three things were missing:

- **Places outside India.** Circle and division mean nothing to most utilities, and defaults such as 11 kV underground
  cable, 50 Hz and rupees were written into code and prompts.
- **The grid around the feeders.** High-voltage lines, power transformers, busbars, the low-voltage network, customers
  per class, load curves and the poles that carry all of it had no place in the model. Studies had to assume what
  utilities know.
- **A public dataset with all of it.** The network used until now had no poles, no low voltage, no customers and no
  coordinates for much of its equipment.

The BDGD (*Base de Dados Geográfica da Distribuidora*), which Brazilian distributors file every year with their
regulator ANEEL, has every one of these for whole utilities, with coordinates, in one documented format.

## Decision
- **Hierarchy names follow IEC CIM**: region (`GeographicalRegion`) > sub-region (`SubGeographicalRegion`) >
  substation > feeder. One level is gone: the utilities seen so far fill two levels above the substation, not three.
  Migration `0008` and the `.nahb` reader convert existing data; division and sub-division become one sub-region.
- **The grid is one model** (`gridwright.domain.grid.GridModel`), separate from the feeder networks and joined to them by
  id: `Structure`, `PowerTransformer`, `SubstationEquipment`, `HvLine`, `HvSegment`, `LvSegment`, `LvLoad`,
  `LoadProfile`. Each has one IEC CIM class (`CIM_CLASS`) and its own table. Feeders stay exactly as they were for
  the editor, rules and studies; a feeder node only gains `structure_id`.
- **Everything needed for 3D is stored as geometry and dimensions, not as a model.** Structures have position, ground
  elevation, height, material, shape and strength; every span has its path and the supports at both ends. No heights
  are invented: what the source does not say stays empty. `gridwright-3d` builds the scene from it
  ([plan](../gridwright-3d-plan.md)).
- **One importer per format, reading tables through a small interface** (`RowSource`). `VectorSource` reads the
  Esri geodatabase with pyogrio; tests use `TableSource` with made-up rows, so they need no file.
- **Data errors are corrected by stated rules and reported**, never silently. Each correction has a report code and a
  count ([bdgd.md](../../gridwright-etl/docs/bdgd.md#what-the-importer-corrects)).
- **No customer leaves the importer.** Customers are added up by node, phase and class as they are read. No
  identifier, address, registration or individual consumption is stored, logged or exported.
- **Defaults come from the data.** The design profile learns voltage, frequency, construction, transformer strategy,
  fuse sizing, power factor and typical equipment from the imported networks (`knowledge/profile.py`,
  `practice`), and rules, designs, sketches and new substations use them. The study service chooses prices and climate
  by where the feeder is.
- **Substation studies hold the bus.** Several feeders studied together share the substation transformer; its on-load tap
  changer keeps the bus at the utility's operating voltage
  ([multi-feeder.md](../../gridwright-study/docs/multi-feeder.md)).
- **`.nahb` 1.3.0** adds `grid.json`. Older files still open.

## Alternatives considered
- **SMART-DS** (NREL) is complete and OpenDSS-ready, but synthetic: it has no real poles, and none of the errors of real
  records that an importer and a rule book have to handle.
- **Storing the low-voltage network as feeder sections.** One data type less, but feeders would grow from hundreds to
  thousands of sections, and the editor, the rule book and the single-line diagram work at the level of the
  distribution transformer. Studies keep the load at the transformer's secondary for the same reason.
- **Keeping three levels above the substation** and leaving one empty for new utilities: every picker and tree would show
  a level without meaning.
- **A generic geodatabase or CIM importer driven by configuration.** The work is in the rules for what the data means
  (connection points, fuse sides, load curves), which no mapping table expresses.

## Consequences
- An older version of the application cannot read a database at revision `0008`: update the code and the database together,
  after a backup.
- The API changed: `/hierarchy/region`, `/hierarchy/sub_region`, `sub_region_code`. The old names are gone.
- A whole utility is large. One substation with 16 feeders adds about 24,000 structures, 20,000 low-voltage segments
  and 36,000 load records; reads are per substation or per feeder (`GET /api/v1/grid?substation=|feeder=`).
- Imported networks bring the errors of their source. The rule book and the import report show them; they are not
  hidden.
- The BDGD's terms of use are to be checked by whoever publishes data derived from it. No BDGD data is in this
  repository.
