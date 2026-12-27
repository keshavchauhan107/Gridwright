"""What differs between the two supported databases, PostgreSQL and SQLite, in one place.

The models and queries are shared. Only these pieces depend on the database: the ``INSERT ... ON CONFLICT``
construct (each dialect has its own), the bulk-insert batch size (SQLite allows at most 32,766 bound parameters
per statement) and the URL / connection setup.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import JSON, aggregate_order_by, func, literal_column, select, text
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


def rows_json(session: AsyncSession, columns: list[Any], order_by: list[Any], *where: Any) -> Any:
    """Scalar subquery: the selected columns of every matching row as one JSON array of arrays (see
    :func:`from_json`).

    Lets a single statement return a feeder (or the hierarchy) with all its child rows, so a read costs
    one database round trip instead of one per table (the database may be far away: ~0.5 s per trip).
    PostgreSQL: ``json_agg(json_build_array(...) ORDER BY ...)``; SQLite: ``json_group_array(json_array(...)
    ORDER BY ...)``, with JSON columns passed through ``json()`` so they nest instead of becoming strings.
    """
    empty: Any
    if is_sqlite(session):
        row = func.json_array(
            *(func.json(c) if isinstance(getattr(c, "type", None), JSON) else c for c in columns)
        )
        agg, empty = aggregate_order_by(func.json_group_array(row), *order_by), literal_column("'[]'")
    else:
        row = func.json_build_array(*columns)
        agg, empty = aggregate_order_by(func.json_agg(row), *order_by), text("'[]'::json")
    return select(func.coalesce(agg, empty)).where(*where).scalar_subquery()


def from_json(value: Any) -> Any:
    """A JSON value of the database: PostgreSQL's arrive parsed, SQLite's as text."""
    return json.loads(value) if isinstance(value, str) else value


def is_sqlite_url(url: str) -> bool:
    return url.startswith("sqlite")
