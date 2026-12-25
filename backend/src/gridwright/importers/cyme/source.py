"""Table sources for CYME databases.

``TableSource`` abstracts row access so importers can be tested with in-memory tables and can run on
Linux (mdbtools export) or Windows (Microsoft Access ODBC driver) without code changes.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol, Self

from gridwright.core.errors import DependencyUnavailableError, SourceDataError

Row = dict[str, Any]


class TableSource(Protocol):
    def tables(self) -> list[str]: ...

    def rows(self, table: str) -> Iterator[Row]: ...


def clean_value(value: Any) -> Any:
    """Convert driver values into JSON-friendly Python values."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dt.datetime | dt.date):
        return value.isoformat()
    if isinstance(value, bytes | bytearray | memoryview):
        return None
    if isinstance(value, str):
        return value.strip()
    return value


class InMemorySource:
    """A ``TableSource`` backed by Python lists. Used in tests and for pre-extracted data."""

    def __init__(self, tables: dict[str, list[Row]]) -> None:
        self._tables = tables

    def tables(self) -> list[str]:
        return list(self._tables)

    def rows(self, table: str) -> Iterator[Row]:
        yield from self._tables.get(table, [])


class AccessOdbcSource:
    """Read-only access to an .mdb/.accdb file through the Microsoft Access ODBC driver."""

    DRIVER = "Microsoft Access Driver (*.mdb, *.accdb)"

    def __init__(self, path: Path) -> None:
        if not path.is_file():
            raise SourceDataError(f"Database file not found: {path}")
        self.path = path
        self._conn: Any = None
        self._tables: list[str] | None = None

    def __enter__(self) -> Self:
        try:
            import pyodbc
        except ImportError as exc:  # pragma: no cover - depends on platform
            raise DependencyUnavailableError("pyodbc is not installed; MDB import needs it") from exc
        if self.DRIVER not in pyodbc.drivers():  # pragma: no cover - depends on platform
            raise DependencyUnavailableError(f"ODBC driver {self.DRIVER!r} is not installed")
        self._conn = pyodbc.connect(f"DRIVER={{{self.DRIVER}}};DBQ={self.path.resolve()};ReadOnly=1")
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def _cursor(self) -> Any:
        if self._conn is None:
            raise RuntimeError("AccessOdbcSource must be used as a context manager")
        return self._conn.cursor()

    def tables(self) -> list[str]:
        if self._tables is None:
            self._tables = [t.table_name for t in self._cursor().tables(tableType="TABLE")]
        return self._tables

    def rows(self, table: str) -> Iterator[Row]:
        if table not in self.tables():
            return
        cursor = self._cursor()
        cursor.execute(f"SELECT * FROM [{table}]")  # noqa: S608 - table name checked against catalogue
        columns = [d[0] for d in cursor.description]
        while batch := cursor.fetchmany(5000):
            for record in batch:
                yield {c: clean_value(v) for c, v in zip(columns, record, strict=True)}
