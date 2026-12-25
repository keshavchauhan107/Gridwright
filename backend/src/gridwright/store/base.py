"""Persistence port. Services depend on this protocol, never on a concrete database."""

from __future__ import annotations

import datetime as dt
from typing import Any, Protocol

from pydantic import BaseModel, Field

from gridwright.domain.equipment import EquipmentLibrary
from gridwright.domain.hierarchy import Circle, Division, Feeder, Hierarchy, SubDivision, Substation
from gridwright.domain.network import FeederNetwork
from gridwright.sld.document import DiagramFile

HierarchyEntity = Circle | Division | SubDivision | Substation | Feeder


def hierarchy_entities(h: Hierarchy) -> list[HierarchyEntity]:
    """All entities, parents before children (safe insertion order)."""
    return [*h.circles, *h.divisions, *h.sub_divisions, *h.substations, *h.feeders]


class CommandRecord(BaseModel):
    id: int
    feeder_code: str
    thread_id: str | None = None
    actor: str = "system"
    summary: str = ""
    commands: list[dict[str, Any]] = Field(default_factory=list)
    inverse: list[dict[str, Any]] = Field(default_factory=list)
    created_at: dt.datetime = Field(default_factory=lambda: dt.datetime.now(dt.UTC))
    undone: bool = False


class Store(Protocol):
    async def hierarchy(self) -> Hierarchy: ...

    async def save_entity(self, entity: HierarchyEntity) -> None: ...

    async def delete_entity(self, kind: type[HierarchyEntity], code: str) -> None: ...

    async def get_network(self, feeder_code: str) -> FeederNetwork: ...

    async def save_network(self, net: FeederNetwork) -> None: ...

    async def node_index(self) -> dict[str, set[str]]: ...

    async def network_extent(self) -> dict[str, tuple[int, int]]:
        """Feeder code -> (nodes, nodes with map coordinates); feeders without nodes are left out."""
        ...

    async def get_diagram(self, feeder_code: str) -> DiagramFile | None:
        """The stored single-line diagram of a feeder, or None when none was stored yet."""
        ...

    async def save_diagram(self, diagram: DiagramFile) -> None: ...

    async def overview(self) -> tuple[str | None, dict[str, Any]]:
        """(ETag, GeoJSON) of the sections and sources of every georeferenced feeder. The ETag is
        ``None`` when the store cannot tell cheaply whether the network changed."""
        ...

    async def library(self) -> EquipmentLibrary: ...

    async def save_equipment(self, library: EquipmentLibrary) -> None: ...

    async def append_commands(self, record: CommandRecord) -> CommandRecord: ...

    async def history(self, feeder_code: str, limit: int = 50) -> list[CommandRecord]: ...

    async def mark_undone(self, record_id: int) -> None: ...

    async def close(self) -> None: ...
