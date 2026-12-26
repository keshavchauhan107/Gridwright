"""Composition root: builds the store and services from settings."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from gridwright.config import Settings
from gridwright.core.logging import get_logger
from gridwright.rules.base import RuleParams
from gridwright.services.equipment_service import EquipmentService
from gridwright.services.hierarchy_service import HierarchyService
from gridwright.services.network_service import NetworkService
from gridwright.services.rulebook_service import RulebookService
from gridwright.services.sld_service import SldService
from gridwright.store.base import Store
from gridwright.store.memory import MemoryStore

log = get_logger(__name__)


def load_profile(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.warning("design profile unreadable", path=str(path))
        return {}


def params_from_profile(profile: dict[str, Any]) -> RuleParams:
    env = profile.get("envelope", {})
    overrides: dict[str, Any] = {}
    if env.get("transformers", {}).get("max"):
        overrides["max_transformers"] = int(env["transformers"]["max"])
    if env.get("installed_kva", {}).get("max"):
        overrides["max_installed_kva"] = float(env["installed_kva"]["max"])
    if env.get("length_3p_m", {}).get("max"):
        overrides["max_conductor_length_3p_m"] = float(env["length_3p_m"]["max"])
    practice = profile.get("practice", {})
    if practice.get("voltage_kv"):
        overrides["nominal_kv"] = float(practice["voltage_kv"])
    if ratio := practice.get("fuse_ratio"):
        # Practice widens the usual window upwards; a link below full-load current is a defect, not a practice.
        overrides["fuse_ratio_min"] = min(1.5, max(1.0, float(ratio["p10"])))
        overrides["fuse_ratio_max"] = max(3.0, float(ratio["p90"]))
    return RuleParams(**overrides)


@dataclass
class Services:
    settings: Settings
    store: Store
    profile: dict[str, Any]
    hierarchy: HierarchyService
    networks: NetworkService
    equipment: EquipmentService
    rulebook: RulebookService = field(default_factory=RulebookService)
    sld: SldService | None = None  # set in __post_init__
    extras: dict[str, Any] = field(default_factory=dict)  # geo, knowledge, agents (attached later)

    def __post_init__(self) -> None:
        if self.sld is None:
            self.sld = SldService(self.store, lambda: self.networks)

    def apply_profile(self, profile: dict[str, Any]) -> None:
        """Use a design profile (rule limits, typical equipment), e.g. the one stored in the database."""
        typical = {k: v for k, v in profile.get("typical", {}).items() if v}
        self.profile = profile
        params = params_from_profile(profile)
        self.hierarchy.nominal_kv = params.nominal_kv
        self.networks = NetworkService(
            self.store,
            self.hierarchy,
            params,
            typical,
            self.rulebook,
            practice=profile.get("practice", {}),
        )
        self.equipment = EquipmentService(self.store, typical, self.networks.params.nominal_kv)

    async def close(self) -> None:
        await self.store.close()


def build_services(settings: Settings, store: Store | None = None) -> Services:
    # With a database the profile is replaced by the stored one at startup (services.database).
    profile = load_profile(settings.knowledge_dir / "design_profile.json")
    if store is None:
        if settings.database_enabled:
            from gridwright.db.session import create_engine, session_factory
            from gridwright.store.postgres import PostgresStore

            engine = create_engine(settings)
            store = PostgresStore(engine, session_factory(engine))
        else:
            from gridwright.formats.nahb import NahbKeyring

            store = MemoryStore(settings.workspace_file, keyring=NahbKeyring.from_settings(settings))
    rulebook = _rulebook_service(store)
    typical = {k: v for k, v in profile.get("typical", {}).items() if v}
    params = params_from_profile(profile)
    hierarchy = HierarchyService(store, params.nominal_kv)
    return Services(
        settings=settings,
        store=store,
        profile=profile,
        hierarchy=hierarchy,
        networks=NetworkService(
            store, hierarchy, params, typical, rulebook, practice=profile.get("practice", {})
        ),
        equipment=EquipmentService(store, typical, params.nominal_kv),
        rulebook=rulebook,
    )


def _rulebook_service(store: Store) -> RulebookService:
    """Rule book and validation history in the database when there is one, else in memory."""
    from gridwright.store.postgres import PostgresStore

    if isinstance(store, PostgresStore):
        from gridwright.store.postgres_rules import (
            PostgresRulebookRepository,
            PostgresValidationRunRepository,
        )

        return RulebookService(
            PostgresRulebookRepository(store.sessions), PostgresValidationRunRepository(store.sessions)
        )
    return RulebookService()
