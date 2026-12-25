"""The symbol catalogue: what each hand-drawn shape means electrically (``symbols.yaml``)."""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

CATALOGUE_FILE = Path(__file__).with_name("symbols.yaml")
Platform = Literal[
    "breaker",
    "switch",
    "fuse",
    "recloser",
    "sectionalizer",
    "transformer",
    "cable",
    "overhead_line",
    "spot_load",
    "shunt_capacitor",
    "source",
    "bus",
    "rmu",
    "generator",
    "none",
]
UNKNOWN = "unknown"


class Symbol(BaseModel):
    model_config = ConfigDict(frozen=True)

    key: str
    label: str
    cim_class: str
    platform: Platform
    terminals: int | Literal["many"]
    required: tuple[str, ...] = ()
    synonyms: tuple[str, ...] = ()
    description: str = ""

    @property
    def multi_terminal(self) -> bool:
        return self.terminals == "many"

    @property
    def terminal_count(self) -> int:
        """Fixed terminal count (multi-terminal symbols start with one and grow per connected wire)."""
        return 1 if self.terminals == "many" else int(self.terminals)

    @property
    def series(self) -> bool:
        """Two-terminal equipment that sits in the line (becomes a section)."""
        return self.terminals == 2

    @property
    def conductor(self) -> bool:
        return self.platform in ("cable", "overhead_line")

    @property
    def modelled(self) -> bool:
        return self.platform != "none"


class Catalogue(BaseModel):
    model_config = ConfigDict(frozen=True)

    version: str
    symbols: dict[str, Symbol] = Field(default_factory=dict)

    def get(self, key: str) -> Symbol | None:
        return self.symbols.get(key)

    def keys(self) -> list[str]:
        return list(self.symbols)

    def match_word(self, text: str) -> str | None:
        """The symbol whose synonym appears as a word in ``text`` (longest synonym wins)."""
        words = f" {' '.join(text.upper().replace('-', ' ').split())} "
        best: tuple[int, str] | None = None
        for key, s in self.symbols.items():
            for syn in s.synonyms:
                if f" {syn.upper()} " in words and (best is None or len(syn) > best[0]):
                    best = (len(syn), key)
        return best[1] if best else None


def parse_catalogue(data: dict[str, object]) -> Catalogue:
    raw = data.get("symbols") or {}
    assert isinstance(raw, dict)
    symbols = {key: Symbol.model_validate({"key": key, **value}) for key, value in raw.items()}
    return Catalogue(version=str(data.get("version", "0")), symbols=symbols)


@cache
def builtin_catalogue() -> Catalogue:
    return parse_catalogue(yaml.safe_load(CATALOGUE_FILE.read_text(encoding="utf-8")))
