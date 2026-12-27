"""Hierarchy management: region > sub-region > substation > feeder."""

from __future__ import annotations

from difflib import SequenceMatcher
from typing import Any

from pydantic import BaseModel

from gridwright.core.errors import ConflictError, NotFoundError, ValidationFailedError
from gridwright.domain.enums import HierarchyLevel, NetworkMode
from gridwright.domain.hierarchy import (
    UNASSIGNED,
    Feeder,
    Hierarchy,
    Region,
    SubRegion,
    Substation,
)
from gridwright.importers.cyme.naming import to_code
from gridwright.store.base import HierarchyEntity, Store

LEVEL_MODEL: dict[HierarchyLevel, type[HierarchyEntity]] = {
    HierarchyLevel.REGION: Region,
    HierarchyLevel.SUB_REGION: SubRegion,
    HierarchyLevel.SUBSTATION: Substation,
    HierarchyLevel.FEEDER: Feeder,
}
PARENT_FIELD: dict[HierarchyLevel, tuple[str, HierarchyLevel] | None] = {
    HierarchyLevel.REGION: None,
    HierarchyLevel.SUB_REGION: ("region_code", HierarchyLevel.REGION),
    HierarchyLevel.SUBSTATION: ("sub_region_code", HierarchyLevel.SUB_REGION),
    HierarchyLevel.FEEDER: ("substation_code", HierarchyLevel.SUBSTATION),
}
_ATTR = {
    HierarchyLevel.REGION: "regions",
    HierarchyLevel.SUB_REGION: "sub_regions",
    HierarchyLevel.SUBSTATION: "substations",
    HierarchyLevel.FEEDER: "feeders",
}


class SearchHit(BaseModel):
    level: HierarchyLevel
    code: str
    name: str
    score: float
    parent: str | None = None


class HierarchyService:
    def __init__(self, store: Store, nominal_kv: float | None = None) -> None:
        self.store = store
        self.nominal_kv = nominal_kv  # feeder voltage of the utility, for substations created without one

    async def get(self) -> Hierarchy:
        return await self.store.hierarchy()

    async def centre(self) -> tuple[float, float] | None:
        """Centre of the utility's network (mean of the substation locations): where place search looks first."""
        points = [s.location for s in (await self.get()).substations if s.location]
        if not points:
            return None
        return (sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points))

    @staticmethod
    def items(h: Hierarchy, level: HierarchyLevel) -> list[Any]:
        return list(getattr(h, _ATTR[level]))

    async def find(self, level: HierarchyLevel, code: str) -> HierarchyEntity:
        h = await self.get()
        item = next((e for e in self.items(h, level) if e.code == code), None)
        if item is None:
            raise NotFoundError(f"{level.value.replace('_', '-')} {code!r} does not exist")
        return item

    async def ensure_placeholder(self, level: HierarchyLevel) -> str:
        """Code of the 'Unassigned' element at ``level``, created (with its own parents) when missing.

        Elements can be created before their place in the hierarchy is known; they hang under these
        placeholders until a planner assigns the real parent (``update`` with a new parent code).
        """
        h = await self.get()
        if any(e.code == UNASSIGNED for e in self.items(h, level)):
            return UNASSIGNED
        payload: dict[str, Any] = {"code": UNASSIGNED, "name": f"Unassigned {level.value.replace('_', '-')}"}
        parent = PARENT_FIELD[level]
        if parent is not None:
            payload[parent[0]] = await self.ensure_placeholder(parent[1])
        if level is HierarchyLevel.SUBSTATION and self.nominal_kv:
            payload["voltage_secondary_kv"] = self.nominal_kv
        await self.store.save_entity(LEVEL_MODEL[level].model_validate(payload))
        return UNASSIGNED

    async def create(
        self, level: HierarchyLevel, data: dict[str, Any], *, upsert: bool = False
    ) -> HierarchyEntity:
        payload = dict(data)
        parent_spec = PARENT_FIELD[level]
        if parent_spec is not None and not payload.get(parent_spec[0]):
            payload[parent_spec[0]] = await self.ensure_placeholder(parent_spec[1])
        payload.setdefault("code", to_code(str(payload.get("name", ""))))
        payload["name"] = str(payload.get("name") or payload["code"]).strip().upper()
        payload["code"] = str(payload["code"]).strip().upper()
        h = await self.get()
        if level is HierarchyLevel.SUBSTATION and self.nominal_kv:
            payload.setdefault("voltage_secondary_kv", self.nominal_kv)
        elif level is HierarchyLevel.FEEDER:  # a feeder leaves at its substation's voltage
            home = next((s for s in h.substations if s.code == payload.get("substation_code")), None)
            payload.setdefault("voltage_kv", home.voltage_secondary_kv if home else self.nominal_kv or 11.0)
        try:
            entity = LEVEL_MODEL[level].model_validate(payload)
        except Exception as exc:
            raise ValidationFailedError(f"Invalid {level.value}: {exc}") from exc
        if not upsert and any(e.code == entity.code for e in self.items(h, level)):
            raise ConflictError(f"{level.value.replace('_', '-')} {entity.code!r} already exists")
        parent = PARENT_FIELD[level]
        if parent is not None:
            field, parent_level = parent
            parent_code = getattr(entity, field)
            if not any(e.code == parent_code for e in self.items(h, parent_level)):
                raise NotFoundError(
                    f"Parent {parent_level.value.replace('_', '-')} {parent_code!r} does not exist"
                )
        await self.store.save_entity(entity)
        return entity

    async def update(self, level: HierarchyLevel, code: str, changes: dict[str, Any]) -> HierarchyEntity:
        current = await self.find(level, code)
        changes = {k: v for k, v in changes.items() if k != "code"}
        merged = current.model_copy(update=changes)
        validated = LEVEL_MODEL[level].model_validate(merged.model_dump())
        return await self.create(level, validated.model_dump(), upsert=True)

    def children(self, h: Hierarchy, level: HierarchyLevel, code: str) -> list[tuple[HierarchyLevel, str]]:
        result: list[tuple[HierarchyLevel, str]] = []
        for child_level, parent in PARENT_FIELD.items():
            if parent and parent[1] is level:
                for e in self.items(h, child_level):
                    if getattr(e, parent[0]) == code:
                        result.append((child_level, e.code))
        return result

    async def delete(self, level: HierarchyLevel, code: str, *, cascade: bool = False) -> list[str]:
        h = await self.get()
        await self.find(level, code)
        todo = [(level, code)]
        ordered: list[tuple[HierarchyLevel, str]] = []
        while todo:
            item = todo.pop()
            ordered.append(item)
            kids = self.children(h, *item)
            if kids and not cascade:
                raise ConflictError(
                    f"{item[0].value} {item[1]!r} has {len(kids)} child element(s); use cascade"
                )
            todo.extend(kids)
        for lvl, c in reversed(ordered):
            await self.store.delete_entity(LEVEL_MODEL[lvl], c)
        return [f"{lvl.value}:{c}" for lvl, c in ordered]

    async def search(
        self, query: str, level: HierarchyLevel | None = None, limit: int = 10
    ) -> list[SearchHit]:
        q = query.strip().upper()
        if not q:
            return []
        h = await self.get()
        hits: list[SearchHit] = []
        for lvl in [level] if level else list(HierarchyLevel):
            parent = PARENT_FIELD[lvl]
            for e in self.items(h, lvl):
                names = [e.code, e.name, *e.aliases]
                score = max(_similarity(q, n.upper()) for n in names)
                if score >= 0.45:
                    hits.append(
                        SearchHit(
                            level=lvl,
                            code=e.code,
                            name=e.name,
                            score=round(score, 3),
                            parent=getattr(e, parent[0]) if parent else None,
                        )
                    )
        return sorted(hits, key=lambda x: -x.score)[:limit]

    async def tree(self) -> list[dict[str, Any]]:
        """Nested tree for the UI (region -> sub-region -> substation -> feeder).

        Each feeder says where it can be drawn (:func:`feeder_views`): ``has_map`` and ``has_sld``.
        """
        h = await self.get()
        extent = await self.store.network_extent()

        def node(level: HierarchyLevel, e: Any) -> dict[str, Any]:
            kids = [
                node(lvl, next(x for x in self.items(h, lvl) if x.code == c))
                for lvl, c in self.children(h, level, e.code)
            ]
            out: dict[str, Any] = {"level": level.value, "code": e.code, "name": e.name, "children": kids}
            if isinstance(e, Feeder):
                has_map, has_sld = feeder_views(e, *extent.get(e.code, (0, 0)))
                out |= {
                    "mode": e.mode.value,
                    "status": e.status.value,
                    "has_map": has_map,
                    "has_sld": has_sld,
                }
            if isinstance(e, Substation) and e.location:
                out["location"] = list(e.location)
            return out

        return [node(HierarchyLevel.REGION, c) for c in h.regions]


def feeder_views(feeder: Feeder, nodes: int, located: int) -> tuple[bool, bool]:
    """(has_map, has_sld): which views can draw the feeder.

    The map draws georeferenced feeders (the overview layer skips schematic-mode ones), and a geo-mode feeder
    with no network yet is started on the map. Any network can be drawn as an SLD (a stored diagram, else the
    automatic layout), and a schematic-mode feeder is started on the SLD. So a feeder is map-only while it is
    empty, and SLD-only when it has no map coordinates (drawings, CIM imports).
    """
    schematic = feeder.mode == NetworkMode.SCHEMATIC
    has_map = not schematic and (located > 0 or nodes == 0)
    has_sld = schematic or nodes > 0
    return has_map, has_sld


def _similarity(query: str, text: str) -> float:
    if query == text:
        return 1.0
    if query in text:
        return 0.75 + 0.25 * len(query) / max(len(text), 1)
    words = set(query.split())
    overlap = len(words & set(text.replace("-", " ").replace("_", " ").split())) / max(len(words), 1)
    return max(SequenceMatcher(None, query, text).ratio(), 0.4 + 0.5 * overlap if overlap else 0.0)
