"""In-memory store with optional autosave to a .nahb workspace file.

Used for tests and for running the full application without PostgreSQL. Writes are serialised with a
lock and saved atomically (temp file + rename).
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from gridwright.core.errors import NotFoundError
from gridwright.core.logging import get_logger
from gridwright.domain.equipment import EquipmentLibrary
from gridwright.domain.grid import GridModel, LoadProfile, merge_grids
from gridwright.domain.hierarchy import Feeder, Hierarchy, Region, SubRegion, Substation
from gridwright.domain.network import FeederNetwork
from gridwright.formats.nahb import NahbDocument, NahbKeyring, nahb_bytes, read_nahb
from gridwright.sld.document import DiagramFile
from gridwright.store.base import CommandRecord, HierarchyEntity

log = get_logger(__name__)

_LISTS: dict[type, str] = {
    Region: "regions",
    SubRegion: "sub_regions",
    Substation: "substations",
    Feeder: "feeders",
}


class MemoryStore:
    def __init__(
        self,
        workspace: Path | None = None,
        document: NahbDocument | None = None,
        *,
        keyring: NahbKeyring | None = None,
    ) -> None:
        self.workspace = workspace
        self.keyring = keyring  # None: the keys in the application settings
        doc = document or NahbDocument()
        self._revision = uuid.uuid4().hex
        if document is None and workspace is not None and workspace.is_file():
            self._revision = hashlib.sha256(workspace.read_bytes()).hexdigest()  # the same after a restart
            doc = read_nahb(workspace, keyring=keyring)
            log.info("workspace loaded", path=str(workspace), feeders=len(doc.networks))
        self._hierarchy = doc.hierarchy
        self._networks: dict[str, FeederNetwork] = {n.feeder_code: n for n in doc.networks}
        self._diagrams: dict[str, DiagramFile] = {d.feeder_code: d for d in doc.diagrams}
        self._library = doc.equipment
        self._grid = doc.grid
        self._history: list[CommandRecord] = [
            CommandRecord.model_validate(r) for r in (doc.provenance or {}).get("history", [])
        ]
        self._lock = asyncio.Lock()
        self._overview: tuple[str, dict[str, Any]] | None = None  # (revision, collection)
        self._overview_parts: dict[str, tuple[FeederNetwork, list[dict[str, Any]]]] = {}
        self._overview_lock = asyncio.Lock()
        self._dirty = False
        self._flush_task: asyncio.Task[None] | None = None
        self.save_delay_s = 0.5

    # ------------------------------------------------------------------ persistence
    async def _save(self) -> None:
        """Mark the workspace dirty; writes are coalesced and happen shortly after the last change."""
        self._revision = uuid.uuid4().hex
        if self.workspace is None:
            return
        self._dirty = True
        if self._flush_task is None or self._flush_task.done():
            self._flush_task = asyncio.get_running_loop().create_task(self._delayed_flush())

    async def _delayed_flush(self) -> None:
        await asyncio.sleep(self.save_delay_s)
        await self.flush()

    async def flush(self) -> None:
        """Write the workspace now if it changed (serialised under the lock, written off the event loop)."""
        if self.workspace is None or not self._dirty:
            return
        locked = self._lock.locked()
        if not locked:
            await self._lock.acquire()
        try:
            doc = NahbDocument(
                title="Gridwright workspace",
                hierarchy=self._hierarchy,
                networks=list(self._networks.values()),
                diagrams=list(self._diagrams.values()),
                equipment=self._library,
                grid=self._grid,
                provenance={"history": [r.model_dump(mode="json") for r in self._history[-500:]]},
            )
            data = nahb_bytes(doc, prune_equipment=False, keyring=self.keyring)
            self._dirty = False
        finally:
            if not locked:
                self._lock.release()
        path = self.workspace

        def write() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, path)

        await asyncio.to_thread(write)

    # ------------------------------------------------------------------ hierarchy
    async def hierarchy(self) -> Hierarchy:
        return self._hierarchy.model_copy(deep=True)

    async def save_entity(self, entity: HierarchyEntity) -> None:
        async with self._lock:
            attr = _LISTS[type(entity)]
            items = [e for e in getattr(self._hierarchy, attr) if e.code != entity.code]
            items.append(entity)
            setattr(self._hierarchy, attr, sorted(items, key=lambda e: e.code))
            if isinstance(entity, Feeder) and entity.code not in self._networks:
                self._networks[entity.code] = FeederNetwork(feeder_code=entity.code, head_node_id="")
            await self._save()

    async def delete_entity(self, kind: type[HierarchyEntity], code: str) -> None:
        async with self._lock:
            attr = _LISTS[kind]
            items = getattr(self._hierarchy, attr)
            if not any(e.code == code for e in items):
                raise NotFoundError(f"{kind.__name__} {code!r} does not exist")
            setattr(self._hierarchy, attr, [e for e in items if e.code != code])
            if kind is Feeder:
                self._networks.pop(code, None)
                self._diagrams.pop(code, None)
                self._grid.lv_segments = [s for s in self._grid.lv_segments if s.feeder_code != code]
                self._grid.lv_loads = [ld for ld in self._grid.lv_loads if ld.feeder_code != code]
            await self._save()

    # ------------------------------------------------------------------ networks
    async def get_network(self, feeder_code: str) -> FeederNetwork:
        net = self._networks.get(feeder_code)
        if net is None:
            raise NotFoundError(f"Feeder {feeder_code!r} does not exist")
        return net.model_copy(deep=True)

    async def save_network(self, net: FeederNetwork) -> None:
        async with self._lock:
            if not any(f.code == net.feeder_code for f in self._hierarchy.feeders):
                raise NotFoundError(f"Feeder {net.feeder_code!r} does not exist")
            self._networks[net.feeder_code] = net.model_copy(deep=True)
            await self._save()

    async def overview(self) -> tuple[str | None, dict[str, Any]]:
        """Cached until the workspace changes; then only the feeders that were saved are converted again.

        A large network takes seconds. Other requests get their turn between feeders. A thread would make them
        wait longer: it competes with the event loop for the interpreter.
        """
        from gridwright.services.geojson import overview_collection, overview_features

        async with self._overview_lock:
            if self._overview is None or self._overview[0] != self._revision:
                revision, feeders, networks = (
                    self._revision,
                    list(self._hierarchy.feeders),
                    dict(self._networks),
                )
                parts: dict[str, tuple[FeederNetwork, list[dict[str, Any]]]] = {}
                for code, net in networks.items():
                    part = self._overview_parts.get(code)
                    if part is None or part[0] is not net:  # a save stores a new network object
                        await asyncio.sleep(0)
                        part = (net, overview_features(net))
                    parts[code] = part
                collection = overview_collection(feeders, networks, lambda net: parts[net.feeder_code][1])
                self._overview, self._overview_parts = (revision, collection), parts
            return self._overview

    async def node_index(self) -> dict[str, set[str]]:
        return {code: {n.id for n in net.nodes} for code, net in self._networks.items()}

    async def revision(self) -> str:
        return self._revision

    async def network_extent(self) -> dict[str, tuple[int, int]]:
        return {
            code: (len(net.nodes), sum(1 for n in net.nodes if n.lonlat is not None))
            for code, net in self._networks.items()
            if net.nodes
        }

    # ------------------------------------------------------------------ single-line diagrams
    async def get_diagram(self, feeder_code: str) -> DiagramFile | None:
        diagram = self._diagrams.get(feeder_code)
        return diagram.model_copy(deep=True) if diagram else None

    async def save_diagram(self, diagram: DiagramFile) -> None:
        async with self._lock:
            if diagram.feeder_code not in self._networks:
                raise NotFoundError(f"Feeder {diagram.feeder_code!r} does not exist")
            self._diagrams[diagram.feeder_code] = diagram.model_copy(deep=True)
            await self._save()

    # ------------------------------------------------------------------ grid around the feeders
    async def grid(self, *, substation: str | None = None, feeder: str | None = None) -> GridModel:
        if feeder is not None:
            net = self._networks.get(feeder)
            used = {n.structure_id for n in net.nodes if n.structure_id} if net else set()
            part = self._grid.for_feeder(feeder, used)
        elif substation is not None:
            part = self._grid.for_substation(substation)
        else:
            part = self._grid.upper()
        return part.model_copy(deep=True)

    async def surroundings(self, feeders: Sequence[str]) -> tuple[list[FeederNetwork], GridModel]:
        if missing := next((code for code in feeders if code not in self._networks), None):
            raise NotFoundError(f"Feeder {missing!r} does not exist")
        networks = [self._networks[code] for code in feeders]
        nodes = {net.feeder_code: [(n.lonlat, n.structure_id) for n in net.nodes] for net in networks}
        substations = {f.substation_code for f in self._hierarchy.feeders if f.code in nodes}
        return networks, self._grid.around(nodes, substations)

    async def sharing_poles(self, feeder_code: str) -> list[str]:
        poles = {code: {n.structure_id for n in net.nodes} for code, net in self._networks.items()}
        for s in self._grid.lv_segments:
            poles.setdefault(s.feeder_code, set()).update((s.from_structure, s.to_structure))
        own = poles.pop(feeder_code, set()) - {None}
        return sorted(code for code, used in poles.items() if not own.isdisjoint(used))

    async def full_grid(self) -> GridModel:
        return self._grid.model_copy(deep=True)

    async def save_grid(self, grid: GridModel) -> None:
        async with self._lock:
            self._grid = merge_grids([self._grid, grid])
            await self._save()

    async def load_profiles(self, feeders: list[str]) -> list[LoadProfile]:
        return [p for p in self._grid.load_profiles if p.owner_kind == "consumer_class" or p.owner in feeders]

    # ------------------------------------------------------------------ equipment
    async def library(self) -> EquipmentLibrary:
        return self._library

    async def save_equipment(self, library: EquipmentLibrary) -> None:
        async with self._lock:
            for item in library.items:
                self._library.add(item)
            await self._save()

    # ------------------------------------------------------------------ command log
    async def append_commands(self, record: CommandRecord) -> CommandRecord:
        async with self._lock:
            stored = record.model_copy(update={"id": (self._history[-1].id + 1) if self._history else 1})
            self._history.append(stored)
            await self._save()
            return stored

    async def history(self, feeder_code: str, limit: int = 50) -> list[CommandRecord]:
        return [r for r in reversed(self._history) if r.feeder_code == feeder_code][:limit]

    async def mark_undone(self, record_id: int) -> None:
        async with self._lock:
            self._history = [
                r.model_copy(update={"undone": True}) if r.id == record_id else r for r in self._history
            ]
            await self._save()

    async def close(self) -> None:
        if self._flush_task is not None and not self._flush_task.done():
            self._flush_task.cancel()
        await self.flush()
