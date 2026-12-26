"""Write a checked import: to a ``.nahb`` file, or to the database of the app."""

from __future__ import annotations

from pathlib import Path

from gridwright.config import Settings
from gridwright.core.errors import SourceDataError
from gridwright.db.session import create_engine, migrate
from gridwright.formats.nahb import write_nahb
from gridwright.formats.nahb.crypto import NahbKeyring
from gridwright.services.import_service import persist_document
from sqlalchemy.engine import make_url

from gridwright_etl.model import Extract


def refuse_errors(result: Extract) -> None:
    if result.report.has_errors:
        raise SourceDataError("The import has errors: nothing is written")


def to_file(result: Extract, target: Path, settings: Settings) -> dict[str, int]:
    refuse_errors(result)
    # Equipment nobody refers to is dropped, except when the source is only an equipment library.
    manifest = write_nahb(
        result.document,
        target,
        prune_equipment=bool(result.document.networks),
        keyring=NahbKeyring.from_settings(settings),
    )
    return manifest.stats


def database_name(settings: Settings) -> str:
    """Where ``to_database`` writes, without user or password."""
    if settings.database_url is None:
        raise SourceDataError("No database is configured (GRIDWRIGHT_DATABASE_URL in backend/.env)")
    url = make_url(settings.database_url.get_secret_value())
    if settings.database_is_sqlite:
        return f"SQLite file {url.database}"
    return f"PostgreSQL {url.host}/{url.database}, schema {settings.database_schema}"


async def to_database(result: Extract, settings: Settings, *, replace: bool = False) -> dict[str, int]:
    """All or nothing. With ``replace`` the import becomes the only network in the database."""
    refuse_errors(result)
    if settings.database_auto_migrate:  # as the app does when it starts
        engine = create_engine(settings)
        try:
            await migrate(engine, settings.database_schema)
        finally:
            await engine.dispose()
    return await persist_document(settings, result.document, result.report, replace=replace)
