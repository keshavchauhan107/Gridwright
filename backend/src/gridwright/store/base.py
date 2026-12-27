"""Persistence port. Services depend on this protocol, never on a concrete database."""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from typing import Any, Protocol

from pydantic import BaseModel, Field

from gridwright.domain.equipment import EquipmentLibrary
from gridwright.domain.grid import GridModel, LoadProfile
from gridwright.domain.hierarchy import Feeder, Hierarchy, Region, SubRegion, Substation
from gridwright.domain.network import FeederNetwork
from gridwright.sld.document import DiagramFile

HierarchyEntity = Region | SubRegion | Substation | Feeder


def hierarchy_entities(h: Hierarchy) -> list[HierarchyEntity]:
    """All entities, parents before children (safe insertion order)."""
    return [*h.regions, *h.sub_regions, *h.substations, *h.feeders]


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

    async def revision(self) -> str:
        """Changes whenever a network, the grid or the equipment library changes. The same revision means the same
        data, also after a restart, so what was made from the data can be kept under it."""
        ...

    async def get_diagram(self, feeder_code: str) -> DiagramFile | None:
        """The stored single-line diagram of a feeder, or None when none was stored yet."""
        ...

    async def save_diagram(self, diagram: DiagramFile) -> None: ...

    async def overview(self) -> tuple[str | None, dict[str, Any]]:
        """(ETag, GeoJSON) of the sections and sources of every georeferenced feeder. The ETag is
        ``None`` when the store cannot tell cheaply whether the network changed."""
        ...

    async def grid(self, *, substation: str | None = None, feeder: str | None = None) -> GridModel:
        """The grid at a feeder (LV network, structures, curves) or a substation (transformers, switchgear,
        HV lines); without either, the grid above all feeders."""
        ...

    async def surroundings(self, feeders: Sequence[str]) -> tuple[list[FeederNetwork], GridModel]:
        """Some feeders and what stands around them (:meth:`GridModel.around`), for the 3D view. For reading only: a
        store may hand out its own records."""
        ...

    async def sharing_poles(self, feeder_code: str) -> list[str]:
        """The other feeders with lines, also of low voltage, on poles of this one."""
        ...

    async def full_grid(self) -> GridModel: ...

    async def save_grid(self, grid: GridModel) -> None:
        """Add the records, replacing those with the same key."""
        ...

    async def load_profiles(self, feeders: list[str]) -> list[LoadProfile]:
        """Curves of the given feeders and of every consumer class."""
        ...

    async def library(self) -> EquipmentLibrary: ...

    async def save_equipment(self, library: EquipmentLibrary) -> None: ...

    async def append_commands(self, record: CommandRecord) -> CommandRecord: ...

    async def history(self, feeder_code: str, limit: int = 50) -> list[CommandRecord]: ...

    async def mark_undone(self, record_id: int) -> None: ...

    async def close(self) -> None: ...
