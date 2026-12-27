"""Gridwright's own ``.nahb`` files: load the result of an earlier run, or an export of the app."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import ClassVar

from gridwright.formats.nahb import NahbDocument, read_nahb
from gridwright.formats.nahb.crypto import NahbKeyring
from gridwright.importers.report import ImportReport

from gridwright_etl.model import Extract, Station
from gridwright_etl.selection import keep_substations
from gridwright_etl.settings import platform_settings


class NahbAdapter:
    name: ClassVar[str] = "nahb"
    title: ClassVar[str] = "Gridwright file (.nahb), sealed with a key of this installation"

    def recognises(self, path: Path) -> bool:
        return path.suffix.lower() == ".nahb"

    def _open(self, path: Path) -> NahbDocument:
        return read_nahb(path, keyring=NahbKeyring.from_settings(platform_settings()))

    def stations(self, path: Path) -> list[Station]:
        h = self._open(path).hierarchy
        feeders = Counter(f.substation_code for f in h.feeders)
        return [Station(s.code, s.name, feeders[s.code]) for s in h.substations]

    def read(self, path: Path, substations: Sequence[str]) -> Extract:
        document = keep_substations(self._open(path), substations)
        counts = {
            "substations": len(document.hierarchy.substations),
            "feeders": len(document.networks),
            "nodes": sum(len(n.nodes) for n in document.networks),
            "sections": sum(len(n.sections) for n in document.networks),
            "devices": sum(len(n.devices) for n in document.networks),
            "equipment": len(document.equipment),
            **document.grid.counts(),
        }
        return Extract(document, ImportReport(source=path.name, counts=counts))
