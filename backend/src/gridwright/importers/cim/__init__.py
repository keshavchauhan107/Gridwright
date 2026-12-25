"""Importer for IEC CIM terminal exports (``training data/CIM``): reference feeders and their equipment."""

from __future__ import annotations

from pathlib import Path

from gridwright.importers.cim.network import CimImportResult, build_networks, feeder_code
from gridwright.importers.cim.source import locate, read_terminals

__all__ = ["CimImportResult", "build_networks", "feeder_code", "import_cim"]


def import_cim(path: Path) -> CimImportResult:
    """Import a CIM export folder (or one of its terminal CSV files)."""
    file = locate(path) if path.is_dir() else path
    return build_networks(read_terminals(file), source_name=file.name)
