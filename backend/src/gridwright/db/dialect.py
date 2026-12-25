"""What differs between the two supported databases, PostgreSQL and SQLite, in one place.

The models and queries are shared. Only these pieces depend on the database: the ``INSERT ... ON CONFLICT``
construct (each dialect has its own), the bulk-insert batch size (SQLite allows at most 32,766 bound parameters
per statement) and the URL / connection setup.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession

SQLITE_MAX_PARAMS = 32_000  # SQLite's limit is 32,766 bound parameters per statement (since 3.32)


def dialect_name(session: AsyncSession) -> str:
    """``postgresql`` or ``sqlite``."""
    return session.get_bind().dialect.name


def is_sqlite(session: AsyncSession) -> bool:
    return dialect_name(session) == "sqlite"


def insert_for(session: AsyncSession, model: Any) -> Any:
    """An ``INSERT`` that supports ``on_conflict_do_update`` / ``on_conflict_do_nothing`` and ``.excluded`` on
    the session's database (both dialects offer the same API)."""
    return (sqlite.insert if is_sqlite(session) else postgresql.insert)(model)


def batch_rows(session: AsyncSession, columns: int, default: int) -> int:
    """Rows per multi-row ``INSERT``: ``default`` on PostgreSQL, within SQLite's parameter limit on SQLite."""
    if not is_sqlite(session):
        return default
    return max(1, min(default, SQLITE_MAX_PARAMS // max(1, columns)))


def is_sqlite_url(url: str) -> bool:
    return url.startswith("sqlite")
