"""Alembic environment.

Two entry points:

* the application (``gridwright.db.session.upgrade_schema``) passes an open connection and the target schema
  through ``config.attributes``;
* the ``alembic`` command line builds an engine from the Gridwright settings.

The version table lives in the target schema, and migrations read the schema from
``op.get_context().version_table_schema``, so the platform only needs rights inside its own schema.

SQLite has no schemas: the version table is unqualified and ``render_as_batch`` lets migrations alter tables
(SQLite rebuilds them). Revisions 0001-0007 predate SQLite support and only ever run on PostgreSQL; a new SQLite
database is created from the models and stamped at the head (``gridwright.db.session.upgrade_sqlite``), so every
newer migration must work on both databases.
"""

from __future__ import annotations

import asyncio

from alembic import context
from sqlalchemy.engine import Connection

from gridwright.config import get_settings
from gridwright.db.models import Base

config = context.config
target_metadata = Base.metadata


def _include_object(obj: object, name: str | None, type_: str, reflected: bool, compare_to: object) -> bool:
    return not (type_ == "table" and reflected and getattr(obj, "schema", None) != _schema())


def _schema() -> str:
    return str(config.attributes.get("schema") or get_settings().database_schema)


def _run(connection: Connection) -> None:
    sqlite = connection.dialect.name == "sqlite"
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        version_table_schema=None if sqlite else _schema(),
        include_schemas=not sqlite,
        include_object=_include_object,
        compare_type=True,
        render_as_batch=sqlite,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_offline() -> None:
    from gridwright.db.session import async_url

    settings = get_settings()
    url = async_url(settings.database_url.get_secret_value()) if settings.database_url else "postgresql://"
    context.configure(
        url=url,
        target_metadata=target_metadata,
        version_table_schema=_schema(),
        literal_binds=True,
        include_schemas=True,
        include_object=_include_object,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    from gridwright.db.session import create_engine, ensure_schema

    def run(connection: Connection) -> None:
        if connection.dialect.name != "sqlite":
            ensure_schema(connection, _schema())  # Alembic's version table lives in it
        _run(connection)

    engine = create_engine(get_settings())
    async with engine.begin() as connection:
        await connection.run_sync(run)
    await engine.dispose()


connection = config.attributes.get("connection")
if connection is not None:
    _run(connection)
elif context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
