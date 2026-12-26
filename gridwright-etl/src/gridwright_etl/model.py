"""What a source adapter takes and returns."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, Protocol

from gridwright.formats.nahb import NahbDocument
from gridwright.importers.report import ImportReport


@dataclass(frozen=True)
class Station:
    """A substation that can be imported from a source."""

    code: str
    name: str
    feeders: int


@dataclass
class Extract:
    """A source in the platform's model, with everything that was corrected, assumed or left out."""

    document: NahbDocument
    report: ImportReport


class SourceAdapter(Protocol):
    """One kind of source. An adapter reads and translates; checks and loading are the same for all."""

    name: ClassVar[str]
    title: ClassVar[str]

    def recognises(self, path: Path) -> bool:
        """Whether ``path`` looks like this kind of source. Must be cheap: it looks at names, not at data."""
        ...

    def stations(self, path: Path) -> list[Station]:
        """The substations in the source, for ``gridwright-etl inspect``."""
        ...

    def read(self, path: Path, substations: Sequence[str]) -> Extract:
        """Read the named substations, or everything when none is named."""
        ...
