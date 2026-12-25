"""CYME (CYMDIST) database importers."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from gridwright.domain.equipment import EquipmentLibrary
from gridwright.domain.hierarchy import Hierarchy
from gridwright.domain.network import FeederNetwork
from gridwright.importers.cyme.equipment import import_equipment
from gridwright.importers.cyme.network import CymeNetworkImporter
from gridwright.importers.cyme.report import ImportReport
from gridwright.importers.cyme.source import AccessOdbcSource, InMemorySource, TableSource

__all__ = [
    "AccessOdbcSource",
    "CymeImportResult",
    "InMemorySource",
    "TableSource",
    "import_cyme",
    "import_cyme_sources",
]


@dataclass
class CymeImportResult:
    hierarchy: Hierarchy
    networks: list[FeederNetwork]
    library: EquipmentLibrary
    equipment_report: ImportReport
    network_report: ImportReport
    source_crs: str
    feeder_source_ids: dict[str, str]


def import_cyme_sources(
    equipment: TableSource,
    network: TableSource | None,
    equipment_name: str = "EQP.mdb",
    network_name: str = "NET.mdb",
) -> CymeImportResult:
    equipment_report = ImportReport(source=equipment_name)
    library = import_equipment(equipment, equipment_report)
    if network is None:
        return CymeImportResult(Hierarchy(), [], library, equipment_report, ImportReport(source="-"), "", {})
    imported = CymeNetworkImporter(network, library, network_name).run()
    return CymeImportResult(
        hierarchy=imported.hierarchy,
        networks=imported.networks,
        library=library,
        equipment_report=equipment_report,
        network_report=imported.report,
        source_crs=imported.source_crs,
        feeder_source_ids=imported.feeder_source_ids,
    )


def import_cyme(eqp_path: Path, net_path: Path | None) -> CymeImportResult:
    """Import an equipment database and (optionally) a network database from MDB files."""
    with AccessOdbcSource(eqp_path) as eqp:
        if net_path is None:
            return import_cyme_sources(eqp, None, eqp_path.name)
        with AccessOdbcSource(net_path) as net:
            return import_cyme_sources(eqp, net, eqp_path.name, net_path.name)
