# Adding a source

An **adapter** reads one kind of source and returns it in the platform's data model. The commands, checks, report,
`.nahb` file and database are the same for every source and need no change.

## The adapter

```python
class SpansAdapter:
    name = "spans"  # for --source, and in the provenance
    title = "Line spans in a CSV file"  # for `gridwright-etl sources`

    def recognises(self, path: Path) -> bool:
        return path.name == "spans.csv"

    def stations(self, path: Path) -> list[Station]:
        return [Station("HLT", "Hilltop", feeders=1)]

    def read(self, path: Path, substations: Sequence[str]) -> Extract:
        ...
        return Extract(NahbDocument(hierarchy=..., networks=..., equipment=..., grid=...), report)
```

| Method | Rule |
|---|---|
| `recognises` | Looks at names only, never at data: it runs for every adapter |
| `stations` | What `inspect` lists. Read as little as possible |
| `read` | The named substations, or everything when none is named. A source that is too large for "everything" says so with a `SourceDataError`. A source that always reads everything can end with `keep_substations(document, substations)` |

Then add it to `ADAPTERS` in [`sources/__init__.py`](../src/gridwright_etl/sources/__init__.py). A complete small adapter
is `SpansAdapter` in [`tests/test_pipeline.py`](../tests/test_pipeline.py), which runs through the whole pipeline. A large
one is [`sources/bdgd/`](../src/gridwright_etl/sources/bdgd/importer.py).

## What to fill

| Part of the document | Needed for | Model |
|---|---|---|
| `hierarchy`: region > sub-region > substation > feeder | everything | `gridwright.domain.hierarchy` |
| `networks`: one `FeederNetwork` per feeder, with nodes, sections, devices, loads and source | map, diagram, rules, studies | `gridwright.domain.network` |
| `equipment`: a datasheet for every type in use, once | rules, studies, new designs | `gridwright.domain.equipment` |
| `grid`: substation equipment, high and low voltage, structures, load curves | 3D, substation studies, energy studies | `gridwright.domain.grid` |

The meaning of each field and its IEC CIM class are in [data-model.md](../../docs/data-model.md). Fill what the source
has and leave the rest empty. After a run, **Coverage** shows what studies and 3D will miss.

## What to reuse

| Need | Use |
|---|---|
| Read a geodatabase, GeoPackage, Shapefile or GeoJSON | `VectorSource(path).rows(layer, columns=, where=)`: dictionaries, with `geometry` as WGS84 points whatever the file uses |
| Convert coordinates from a table | `gridwright.geo.crs.CoordinateTransformer(crs).to_lonlat(x, y)` |
| Test without a file | `TableSource({"LAYER": [{...}]})`: the same interface, rows in memory |
| Feeder codes, codes from names | `feeder_code`, `free_code`, `slug` in `naming.py` |
| Ground elevation | nothing: `--dem` fills it for every source |

## Rules for a good adapter

1. **Never repair silently.** Call `report.add(code, severity, message, sample)` for whatever you correct, assume or
   leave out. Equal codes are counted, with up to ten examples.
2. **Do not invent values.** Leave a missing impedance or height empty. If a power flow cannot work without a value, assume
   one, report it, and mark the equipment with `attributes`.
3. **Keep the source's own ids** as names or aliases, so people find their equipment again.
4. **Add up customers while reading.** No customer number, name, address or single consumption may reach the result.
5. **One datasheet per type.** Two records share an id only when all electrical values agree.
6. **Test with made-up data.** Names, ids and coordinates of a real network never go into this repository.

## Before you call it done

- `inspect` lists the substations, and `run` without a target ends without `INTEGRITY` errors.
- Coverage is what you expect from the source.
- Rule-book errors are in the source, not made by the adapter: check a few by hand.
- A power flow on one feeder converges, with a plausible lowest voltage and losses.
- The map shows the feeders in the right place.
- The table of sources in the [README](../README.md) and a page here say what is read, corrected and assumed.
