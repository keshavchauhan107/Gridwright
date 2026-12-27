"""The BDGD, the distribution network database Brazilian utilities file with their regulator (ANEEL).

A BDGD is an Esri File Geodatabase with the whole network of one distributor. :mod:`.importer` reads its
high-voltage grid and the substations asked for; see ``docs/bdgd.md``.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import ClassVar

from gridwright.core.errors import SourceDataError
from gridwright.formats.nahb import NahbDocument

from gridwright_etl.gis import VectorSource
from gridwright_etl.model import Extract, Station
from gridwright_etl.sources.bdgd.codes import text
from gridwright_etl.sources.bdgd.importer import BdgdImportResult, import_bdgd

__all__ = ["BdgdAdapter", "BdgdImportResult", "import_bdgd"]


class BdgdAdapter:
    name: ClassVar[str] = "bdgd"
    title: ClassVar[str] = "BDGD of a Brazilian distributor (ANEEL open data): .gdb folder or .gdb.zip"

    def recognises(self, path: Path) -> bool:
        return path.name.lower().endswith((".gdb", ".gdb.zip"))

    def stations(self, path: Path) -> list[Station]:
        source = VectorSource(path)
        feeders = Counter(text(r["SUB"]) for r in source.rows("CTMT", columns=["SUB"], geometry=False))
        found = [
            Station(code=text(r["COD_ID"]), name=text(r.get("NOME")), feeders=feeders[text(r["COD_ID"])])
            for r in source.rows("SUB", geometry=False)
        ]
        return sorted(found, key=lambda s: s.code)

    def read(self, path: Path, substations: Sequence[str]) -> Extract:
        if not substations:  # a distributor has a hundred thousand poles and more: never by accident
            raise SourceDataError(
                "A BDGD holds a whole distributor: name the substations to import. "
                "'gridwright-etl inspect' lists them"
            )
        result = import_bdgd(VectorSource(path), substations)
        return Extract(
            NahbDocument(
                title=f"BDGD import {', '.join(substations)}",
                hierarchy=result.hierarchy,
                networks=result.networks,
                equipment=result.library,
                grid=result.grid,
                provenance={"source": self.name, "database": path.name, "substations": list(substations)},
            ),
            result.report,
        )
