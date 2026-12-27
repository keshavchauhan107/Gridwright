"""CYME (CYMDIST) databases, read by the platform's own importer."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import ClassVar

from gridwright.core.errors import SourceDataError
from gridwright.formats.nahb import NahbDocument
from gridwright.importers.cyme import CymeImportResult, import_cyme
from gridwright.importers.report import ImportReport

from gridwright_etl.model import Extract, Station
from gridwright_etl.selection import keep_substations

EQUIPMENT, NETWORK = "EQP.mdb", "NET.mdb"


class CymeAdapter:
    name: ClassVar[str] = "cyme"
    title: ClassVar[str] = f"CYME databases: a folder with {EQUIPMENT} and {NETWORK} (Windows, Access driver)"

    def recognises(self, path: Path) -> bool:
        return (path / EQUIPMENT).is_file()

    def _import(self, path: Path) -> CymeImportResult:
        network = path / NETWORK
        if not (path / EQUIPMENT).is_file():
            raise SourceDataError(f"No {EQUIPMENT} in {path}")
        return import_cyme(path / EQUIPMENT, network if network.is_file() else None)

    def stations(self, path: Path) -> list[Station]:
        h = self._import(path).hierarchy
        feeders = Counter(f.substation_code for f in h.feeders)
        return [Station(s.code, s.name, feeders[s.code]) for s in h.substations]

    def read(self, path: Path, substations: Sequence[str]) -> Extract:
        result = self._import(path)
        equipment, network = result.equipment_report, result.network_report
        report = ImportReport(
            source=f"{equipment.source}, {network.source}",
            counts={**equipment.counts, **network.counts},
            issues=[*equipment.issues, *network.issues],
        )
        document = NahbDocument(
            title=f"CYME import {path.name}",
            hierarchy=result.hierarchy,
            networks=result.networks,
            equipment=result.library,
            provenance={
                "source": self.name,
                "source_crs": result.source_crs,
                "feeder_source_ids": result.feeder_source_ids,
            },
        )
        return Extract(keep_substations(document, substations), report)
