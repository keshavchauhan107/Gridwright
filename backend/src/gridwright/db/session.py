"""Async engine, session factory and schema migrations, for PostgreSQL and SQLite (see ``db/dialect.py``)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from sqlalchemy import event, insert, inspect, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from gridwright.config import Settings
from gridwright.core.errors import DependencyUnavailableError
from gridwright.core.logging import get_logger
from gridwright.db.dialect import is_sqlite_url
from gridwright.db.models import COORDINATE_SYSTEMS, SCHEMA, Base, CoordinateSystemRow

log = get_logger(__name__)
MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def async_url(url: str) -> str:
    """Normalise ``postgres://`` / ``postgresql://`` URLs to asyncpg and ``sqlite://`` URLs to aiosqlite."""
    for prefix in ("postgresql+asyncpg://", "postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+asyncpg://" + url[len(prefix) :]
    for prefix in ("sqlite+aiosqlite://", "sqlite://"):
        if url.startswith(prefix):
            return "sqlite+aiosqlite://" + url[len(prefix) :]
    return url


def _sqlite_pragmas(dbapi_connection: object, _record: object) -> None:
    """Per connection: enforce foreign keys (cascades), WAL for concurrent readers, wait instead of failing on a lock."""
    cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
    for pragma in ("foreign_keys = ON", "journal_mode = WAL", "synchronous = NORMAL", "busy_timeout = 30000"):
        cursor.execute(f"PRAGMA {pragma}")
    cursor.close()


def _create_sqlite_engine(url: str, echo: bool) -> AsyncEngine:
    path = url.split(":///", 1)[1] if ":///" in url else ""
    if path and path != ":memory:" and not path.startswith("file:"):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    engine = create_async_engine(url, echo=echo, execution_options={"schema_translate_map": {SCHEMA: None}})
    event.listen(engine.sync_engine, "connect", _sqlite_pragmas)
    return engine


def create_engine(settings: Settings) -> AsyncEngine:
    if settings.database_url is None:
        raise DependencyUnavailableError("GRIDWRIGHT_DATABASE_URL is not configured")
    url = async_url(settings.database_url.get_secret_value())
    if is_sqlite_url(url):
        return _create_sqlite_engine(url, settings.db_echo)
    return create_async_engine(
        url,
        pool_size=settings.db_pool_size,
        pool_pre_ping=settings.db_pool_pre_ping,
        pool_recycle=settings.db_pool_recycle_s,
        echo=settings.db_echo,
        # Models are declared in the placeholder schema; every statement targets the configured one.
        execution_options={"schema_translate_map": {SCHEMA: settings.database_schema}},
    )


def session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


@asynccontextmanager
async def transaction(factory: async_sessionmaker[AsyncSession]) -> AsyncIterator[AsyncSession]:
    async with factory() as session, session.begin():
        yield session


async def ping(engine: AsyncEngine) -> bool:
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))
    return True


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def ensure_schema(connection: Connection, schema: str) -> None:
    """Create the schema when it is missing (an existing schema needs no database-level rights)."""
    exists = connection.execute(
        text("SELECT 1 FROM information_schema.schemata WHERE schema_name = :s"), {"s": schema}
    ).scalar()
    if not exists:
        connection.execute(text(f"CREATE SCHEMA {_quote(schema)}"))


def _alembic_config(connection: Connection, schema: str | None) -> object:
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.attributes["connection"] = connection
    cfg.attributes["schema"] = schema
    return cfg


def upgrade_schema(connection: Connection, schema: str, revision: str = "head") -> None:
    """Create the schema if it is missing and bring its tables to ``revision`` (Alembic)."""
    from alembic import command

    ensure_schema(connection, schema)
    command.upgrade(_alembic_config(connection, schema), revision)  # type: ignore[arg-type]


def upgrade_sqlite(connection: Connection) -> None:
    """SQLite: a new database gets every table from the models and is stamped at the newest migration (the
    existing migrations predate SQLite support and target PostgreSQL); an existing one runs newer migrations,
    which must therefore work on both databases."""
    from alembic import command

    cfg = _alembic_config(connection, None)
    if not inspect(connection).has_table("alembic_version"):
        Base.metadata.create_all(connection)
        connection.execute(insert(CoordinateSystemRow), COORDINATE_SYSTEMS)  # what the migrations seed
        command.stamp(cfg, "head")  # type: ignore[arg-type]
    else:
        command.upgrade(cfg, "head")  # type: ignore[arg-type]


async def _migrate_sqlite(engine: AsyncEngine) -> None:
    """Migrations that rebuild a table must run with foreign keys off (https://sqlite.org/lang_altertable.html,
    section 7): dropping the old table would otherwise delete the rows that refer to it. The pragma has no effect
    inside a transaction, so it is set before the transaction starts and the references are checked before commit."""
    async with engine.connect() as conn:
        await conn.exec_driver_sql("PRAGMA foreign_keys = OFF")
        await conn.commit()
        try:
            async with conn.begin():
                await conn.run_sync(upgrade_sqlite)
                broken = (await conn.exec_driver_sql("PRAGMA foreign_key_check")).fetchall()
                if broken:
                    raise RuntimeError(f"migration left {len(broken)} broken references, e.g. {broken[0]}")
        finally:
            await conn.exec_driver_sql("PRAGMA foreign_keys = ON")
            await conn.commit()


async def migrate(engine: AsyncEngine, schema: str) -> None:
    if engine.dialect.name == "sqlite":
        await _migrate_sqlite(engine)
        log.info("database ready", database="sqlite", file=engine.url.database)
        return
    async with engine.begin() as conn:
        await conn.run_sync(upgrade_schema, schema)
    log.info("database schema ready", schema=schema)
