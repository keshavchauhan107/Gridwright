"""Equipment library queries and rule-based recommendations."""

from __future__ import annotations

import math
from typing import Any

from pydantic import BaseModel

from gridwright.domain.enums import EquipmentType
from gridwright.domain.equipment import Equipment
from gridwright.store.base import Store


class Recommendation(BaseModel):
    equipment: Equipment
    reason: str
    score: float


class EquipmentService:
    def __init__(self, store: Store, typical: dict[str, str] | None = None, nominal_kv: float = 11.0) -> None:
        self.store = store
        self.typical = typical or {}
        self.nominal_kv = nominal_kv

    async def search(
        self,
        type_: EquipmentType | None = None,
        query: str | None = None,
        *,
        kv: float | None = None,
        phases: int | None = None,
        min_current_a: float | None = None,
        min_kva: float | None = None,
        include_placeholders: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Equipment]:
        lib = await self.store.library()
        q = (query or "").upper().replace(" ", "")
        result = []
        for e in lib.items:
            if type_ is not None and e.type is not type_:
                continue
            if not include_placeholders and e.is_placeholder:
                continue
            if q and q not in e.id.upper().replace(" ", ""):
                continue
            if kv is not None and e.rated_kv is not None and abs(e.rated_kv - kv) / kv > 0.15:
                continue
            if phases is not None and e.phases is not None and e.phases != phases:
                continue
            if min_current_a is not None and (e.rated_current_a or 0) < min_current_a:
                continue
            if min_kva is not None and (e.rated_kva or 0) < min_kva:
                continue
            result.append(e)
        result.sort(key=lambda e: (e.type.value, e.rated_kva or 0, e.rated_current_a or 0, e.id))
        return result[offset : offset + limit]

    async def get(self, type_: EquipmentType, equipment_id: str) -> Equipment | None:
        return (await self.store.library()).get(type_, equipment_id)

    async def recommend(
        self,
        type_: EquipmentType,
        *,
        load_kva: float | None = None,
        kv: float | None = None,
        phases: int | None = None,
        limit: int = 3,
    ) -> list[Recommendation]:
        """Smallest adequate items first; the utility's typical choice gets a bonus."""
        kv = kv or self.nominal_kv
        candidates = await self.search(
            type_, kv=kv if type_ is not EquipmentType.TRANSFORMER else None, phases=phases, limit=1000
        )
        needed_a = (
            (load_kva / (math.sqrt(3) * kv))
            if load_kva and (phases or 3) == 3
            else (load_kva / (kv / math.sqrt(3)) if load_kva else None)
        )
        typical = set(self.typical.values())
        recs: list[Recommendation] = []
        for e in candidates:
            if type_ is EquipmentType.TRANSFORMER:
                if load_kva and (e.rated_kva or 0) < load_kva:
                    continue
                margin = (e.rated_kva or 0) / load_kva if load_kva else 1.0
                reason = f"{e.rated_kva:.0f} kVA" + (
                    f" for {load_kva:.0f} kVA load ({100 / margin:.0f} % loaded)" if load_kva else ""
                )
            else:
                if needed_a and (e.rated_current_a or 0) < needed_a:
                    continue
                margin = (e.rated_current_a or 0) / needed_a if needed_a else 1.0
                reason = f"{e.rated_current_a or 0:.0f} A" + (f" for {needed_a:.0f} A" if needed_a else "")
            score = 1.0 / max(margin, 1.0) + (0.5 if e.id in typical else 0.0)
            if e.id in typical:
                reason += "; utility's typical choice"
            recs.append(Recommendation(equipment=e, reason=reason, score=round(score, 3)))
        return sorted(recs, key=lambda r: -r.score)[:limit]

    async def stats(self) -> dict[str, Any]:
        lib = await self.store.library()
        counts: dict[str, int] = {}
        for e in lib.items:
            counts[e.type.value] = counts.get(e.type.value, 0) + 1
        return {"total": len(lib), "by_type": counts, "typical": self.typical}
