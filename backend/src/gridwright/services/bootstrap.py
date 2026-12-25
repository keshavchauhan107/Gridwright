"""First-run bootstrap: fill an empty workspace from the training data (CYME databases, CIM export)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from gridwright.core.logging import get_logger
from gridwright.services.container import Services
from gridwright.store.base import hierarchy_entities

CIM_DIR = "CIM"

log = get_logger(__name__)


async def ensure_seed_data(services: Services) -> bool:
    """Import EQP.mdb (+ NET.mdb) when the store has no equipment. Returns True when data was imported."""
    settings = services.settings
    if len(await services.store.library()) > 0 or not settings.auto_import_cyme:
        return False
    eqp, net = settings.training_data_dir / "EQP.mdb", settings.training_data_dir / "NET.mdb"
    if not eqp.is_file():
        log.warning(
            "no equipment library: put EQP.mdb in 'training data/' or import a .nahb file",
            training_data_dir=str(settings.training_data_dir),
        )
        return False
    try:
        from gridwright.importers.cyme import import_cyme

        result = await asyncio.to_thread(import_cyme, eqp, net if net.is_file() else None)
    except Exception:  # driver missing, unreadable file, ...
        log.exception("automatic CYME import failed")
        return False
    store = services.store
    await store.save_equipment(result.library)
    h = result.hierarchy
    for entity in hierarchy_entities(h):
        await store.save_entity(entity)
    for network in result.networks:
        await store.save_network(network)
    log.info("workspace seeded from CYME", feeders=len(result.networks), equipment=len(result.library))
    return True


async def ensure_cim_reference(services: Services) -> int:
    """Import the CIM reference feeders once (circle ``CIMREF``) and validate them against the rule book.

    Returns the number of feeders imported (0 when they exist already, the data is absent or import is off).
    """
    from gridwright.importers.cim.network import CIRCLE

    settings = services.settings
    folder = settings.training_data_dir / CIM_DIR
    if not settings.auto_import_cim or not folder.is_dir():
        return 0
    if any(c.code == CIRCLE for c in (await services.store.hierarchy()).circles):
        return 0
    try:
        return await import_cim_reference(services, folder)
    except Exception:  # unreadable export: the platform still works without the reference feeders
        log.exception("CIM reference import failed", folder=str(folder))
        return 0


async def import_cim_reference(services: Services, path: Path) -> int:
    """Import a CIM export into the store and record an ``import`` validation run for every feeder."""
    from gridwright.importers.cim import import_cim

    result = await asyncio.to_thread(import_cim, path)
    store = services.store
    await store.save_equipment(result.library)
    for entity in hierarchy_entities(result.hierarchy):
        await store.save_entity(entity)
    for network in result.networks:
        await store.save_network(network)
    failed = 0
    for network in result.networks:
        report = await services.networks.validate(
            network.feeder_code, net=network, trigger="import", actor="cim-import"
        )
        failed += not report.passed
    log.info(
        "CIM reference feeders imported",
        feeders=len(result.networks),
        equipment=len(result.library),
        with_errors=failed,
    )
    return len(result.networks)
