"""Equipment library model.

Every library record keeps its normalised key ratings as typed fields, and the remaining electrical
parameters in ``params``. The untouched source record is kept in ``raw`` for traceability.
"""

from __future__ import annotations

import math
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from gridwright.domain.enums import EquipmentType

PLACEHOLDER_IDS = frozenset({"DEFAULT", "NA", "XMER", ""})
_ZERO_VOLTAGE = re.compile(r"(^|_)0/0(_|$)")

ParamValue = float | int | str | bool


class Equipment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: EquipmentType
    id: str = Field(min_length=1, max_length=128)
    description: str | None = None
    rated_kv: float | None = Field(default=None, description="Rated/level voltage in kV (LL, or LN for 1P)")
    phases: int | None = Field(default=None, ge=1, le=3)
    rated_current_a: float | None = None
    rated_kva: float | None = None
    params: dict[str, ParamValue] = Field(default_factory=dict)
    raw: dict[str, Any] = Field(default_factory=dict)
    source: str = "cyme"

    @property
    def key(self) -> tuple[EquipmentType, str]:
        return (self.type, self.id)

    @property
    def is_placeholder(self) -> bool:
        """True for catch-all ids that should not appear in new designs (rule EQP-002)."""
        return self.id.upper() in PLACEHOLDER_IDS or bool(_ZERO_VOLTAGE.search(self.id))

    def primary_full_load_current_a(self) -> float | None:
        """Primary-side full-load current of a transformer, in amperes."""
        if self.type is not EquipmentType.TRANSFORMER or not self.rated_kva:
            return None
        kv = self.params.get("primary_kv")
        if not isinstance(kv, int | float) or kv <= 0:
            return None
        if self.phases == 1:
            return self.rated_kva / float(kv)
        return self.rated_kva / (math.sqrt(3) * float(kv))


class EquipmentLibrary(BaseModel):
    """An indexed collection of equipment, keyed by (type, id)."""

    model_config = ConfigDict(extra="forbid")

    items: list[Equipment] = Field(default_factory=list)
    _index: dict[tuple[EquipmentType, str], Equipment] = PrivateAttr(default_factory=dict)

    def model_post_init(self, __context: Any) -> None:
        self._index = {e.key: e for e in self.items}

    def add(self, item: Equipment) -> None:
        if item.key in self._index:
            self.items = [e for e in self.items if e.key != item.key]
        self.items.append(item)
        self._index[item.key] = item

    def get(self, type_: EquipmentType, id_: str) -> Equipment | None:
        return self._index.get((type_, id_))

    def __contains__(self, key: object) -> bool:
        return key in self._index

    def __len__(self) -> int:
        return len(self.items)

    def of_type(self, type_: EquipmentType) -> list[Equipment]:
        return [e for e in self.items if e.type is type_]

    def subset(self, keys: set[tuple[EquipmentType, str]]) -> EquipmentLibrary:
        return EquipmentLibrary(items=[e for e in self.items if e.key in keys])
