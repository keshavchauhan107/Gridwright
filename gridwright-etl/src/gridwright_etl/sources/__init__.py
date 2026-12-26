"""The kinds of source this package can read. Add an adapter to ``ADAPTERS`` and every command knows it."""

from __future__ import annotations

from pathlib import Path

from gridwright.core.errors import SourceDataError

from gridwright_etl.model import SourceAdapter
from gridwright_etl.sources.bdgd import BdgdAdapter
from gridwright_etl.sources.cim import CimAdapter
from gridwright_etl.sources.cyme import CymeAdapter
from gridwright_etl.sources.nahb import NahbAdapter

ADAPTERS: list[SourceAdapter] = [BdgdAdapter(), CymeAdapter(), CimAdapter(), NahbAdapter()]


def adapter_for(path: Path, name: str | None = None) -> SourceAdapter:
    """The adapter called ``name``, or the one that recognises ``path``."""
    if name is not None:
        found = [a for a in ADAPTERS if a.name == name]
        problem = f"There is no source {name!r}"
    else:
        found = [a for a in ADAPTERS if a.recognises(path)]
        problem = f"{path.name} is no source this package knows"
    if not found:
        raise SourceDataError(f"{problem}. Known: {', '.join(a.name for a in ADAPTERS)}")
    return found[0]
