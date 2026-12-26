"""IEC CIM terminal exports, read by the platform's own importer."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import ClassVar

from gridwright.formats.nahb import NahbDocument
from gridwright.importers.cim import CimImportResult, import_cim
from gridwright.importers.cim.source import COMBINED, CONNECTIVITY

from gridwright_etl.model import Extract, Station
from gridwright_etl.selection import keep_substations


class CimAdapter:
    name: ClassVar[str] = "cim"
    title: ClassVar[str] = f"IEC CIM terminal export: a folder with {COMBINED} or {CONNECTIVITY}"

    def recognises(self, path: Path) -> bool:
        return path.name in (COMBINED, CONNECTIVITY) or any(
            (path / name).is_file() for name in (COMBINED, CONNECTIVITY)
        )

    def _import(self, path: Path) -> CimImportResult:
        return import_cim(path)

    def stations(self, path: Path) -> list[Station]:
        h = self._import(path).hierarchy
        feeders = Counter(f.substation_code for f in h.feeders)
        return [Station(s.code, s.name, feeders[s.code]) for s in h.substations]

    def read(self, path: Path, substations: Sequence[str]) -> Extract:
        result = self._import(path)
        document = NahbDocument(
            title=f"CIM import {path.name}",
            hierarchy=result.hierarchy,
            networks=result.networks,
            equipment=result.library,
            provenance={"source": self.name, "feeder_mrids": result.feeder_mrids},
        )
        return Extract(keep_substations(document, substations), result.report)
