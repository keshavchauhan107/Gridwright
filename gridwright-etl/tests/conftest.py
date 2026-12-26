from __future__ import annotations

import os
from pathlib import Path

# Before anything reads the settings: a fixed key, never the real key file, and never the real database.
TEST_NAHB_KEY = "test:" + "A" * 43  # an all-zero 32-byte key, base64url
os.environ["GRIDWRIGHT_NAHB_KEYS"] = TEST_NAHB_KEY
os.environ["GRIDWRIGHT_NAHB_KEYS_FILE"] = ""

import pytest  # noqa: E402
from gridwright.config import Settings  # noqa: E402
from gridwright.formats.nahb import NahbDocument  # noqa: E402

from gridwright_etl import cli  # noqa: E402
from gridwright_etl.sources import nahb  # noqa: E402
from gridwright_etl.sources.bdgd import BdgdImportResult, import_bdgd  # noqa: E402
from tests.fixtures import bdgd_tables  # noqa: E402


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    """Settings of a platform with an empty SQLite database, used by every command."""
    made = Settings(
        _env_file=None,  # type: ignore[call-arg]
        environment="test",
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'platform.db').as_posix()}",  # type: ignore[arg-type]
        workspace_file=tmp_path / "ws.nahb",
        knowledge_dir=tmp_path / "knowledge",
    )
    monkeypatch.setattr(cli, "platform_settings", lambda: made)
    monkeypatch.setattr(nahb, "platform_settings", lambda: made)
    return made


@pytest.fixture(scope="session")
def imported() -> BdgdImportResult:
    return import_bdgd(bdgd_tables.source(), ["RVS"])


@pytest.fixture
def document(imported: BdgdImportResult) -> NahbDocument:
    return NahbDocument(
        hierarchy=imported.hierarchy,
        networks=imported.networks,
        equipment=imported.library,
        grid=imported.grid,
    ).model_copy(deep=True)
