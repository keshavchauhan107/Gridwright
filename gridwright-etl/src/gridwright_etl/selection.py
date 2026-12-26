"""Changes to a document that every source can use."""

from __future__ import annotations

from collections.abc import Sequence

from gridwright.core.errors import NotFoundError, SourceDataError
from gridwright.domain.grid import merge_grids
from gridwright.formats.nahb import NahbDocument

from gridwright_etl.naming import slug


def keep_substations(document: NahbDocument, codes: Sequence[str]) -> NahbDocument:
    """Only the named substations, with their feeders and parents; the whole document when none is named."""
    if not codes:
        return document
    h = document.hierarchy
    if unknown := sorted(set(codes) - {s.code for s in h.substations}):
        raise NotFoundError(f"Substation {', '.join(unknown)} is not in this source")
    feeders = [f for f in h.feeders if f.substation_code in codes]
    stations = [s for s in h.substations if s.code in codes]
    sub_regions = [d for d in h.sub_regions if d.code in {s.sub_region_code for s in stations}]
    regions = [r for r in h.regions if r.code in {d.region_code for d in sub_regions}]
    wanted = {f.code for f in feeders}
    networks = [n for n in document.networks if n.feeder_code in wanted]
    grid = merge_grids(
        [document.grid.for_substation(code) for code in codes]
        + [
            document.grid.for_feeder(n.feeder_code, [x.structure_id for x in n.nodes if x.structure_id])
            for n in networks
        ]
    )
    return document.model_copy(
        update={
            "hierarchy": h.model_copy(
                update={
                    "regions": regions,
                    "sub_regions": sub_regions,
                    "substations": stations,
                    "feeders": feeders,
                }
            ),
            "networks": networks,
            "diagrams": [d for d in document.diagrams if d.feeder_code in wanted],
            "grid": grid,
        }
    )


def rename_region(document: NahbDocument, name: str) -> None:
    """Give the only region of ``document`` another name, and the code that goes with it."""
    h = document.hierarchy
    if len(h.regions) != 1:
        raise SourceDataError(f"A region name needs a source with one region; this one has {len(h.regions)}")
    old = h.regions[0]
    code = slug(name)[:64]
    h.regions = [old.model_copy(update={"code": code, "name": name})]
    h.sub_regions = [
        d.model_copy(update={"region_code": code}) if d.region_code == old.code else d for d in h.sub_regions
    ]
