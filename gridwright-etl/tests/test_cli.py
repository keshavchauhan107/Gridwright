"""The commands, from a source to a file and to the database."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from gridwright.config import BACKEND_DIR, Settings
from gridwright.core.errors import SourceDataError
from gridwright.formats.nahb import NahbDocument, read_nahb
from gridwright.importers.report import ImportReport, IssueSeverity
from gridwright.services.container import build_services
from typer.testing import CliRunner, Result

from gridwright_etl import cli, load
from gridwright_etl.model import Extract
from gridwright_etl.settings import platform_settings
from gridwright_etl.sources import bdgd
from tests.fixtures import bdgd_tables


def call(*args: object, answer: str | None = None) -> Result:
    return CliRunner().invoke(cli.app, [str(a) for a in args], input=answer)


@pytest.fixture
def geodatabase(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: Settings) -> Path:
    """A path the BDGD adapter accepts, with the made-up tables behind it."""
    monkeypatch.setattr(bdgd, "VectorSource", lambda _path: bdgd_tables.source())
    path = tmp_path / "Utility.gdb"
    path.mkdir()
    return path


async def stored(settings: Settings) -> set[str]:
    services = build_services(settings)
    try:
        return {f.code for f in (await services.store.hierarchy()).feeders}
    finally:
        await services.close()


def test_sources_and_inspect(geodatabase: Path) -> None:
    listed = call("sources")
    assert listed.exit_code == 0 and {"bdgd", "cyme", "cim", "nahb"} <= set(listed.output.split())
    found = call("inspect", geodatabase)
    assert found.exit_code == 0, found.output
    assert "RVS                2" in found.output


def test_a_run_without_a_target_only_reports(geodatabase: Path, settings: Settings, tmp_path: Path) -> None:
    report = tmp_path / "report.json"
    done = call("run", geodatabase, "-s", "RVS", "--report", report)
    assert done.exit_code == 0, done.output
    for part in ("LOOP_SPLIT", "Line impedance", "Rule book: 2 of 2 feeders without errors"):
        assert part in done.output
    written = json.loads(report.read_text("utf-8"))
    assert written["import"]["counts"]["feeders"] == 2 and written["rules"]["feeders"] == 2
    assert {c["data"] for c in written["coverage"]} >= {"Line impedance", "Ground elevation"}
    assert not (tmp_path / "platform.db").exists()


def test_from_a_source_to_a_file_to_the_database(
    geodatabase: Path, settings: Settings, tmp_path: Path
) -> None:
    file = tmp_path / "rvs.nahb"
    done = call("run", geodatabase, "-s", "RVS", "--region-name", "Vale", "--out", file)
    assert done.exit_code == 0, done.output
    assert read_nahb(file).hierarchy.regions[0].code == "VALE"
    assert "RVS" in call("inspect", file).output

    loaded = call("run", file, "--db")  # into a database that does not exist yet
    assert loaded.exit_code == 0, loaded.output
    assert "Loaded into SQLite file" in loaded.output
    expected = {"RVS-13.8KV-000001", "RVS-13.8KV-000002"}
    assert asyncio.run(stored(settings)) == expected
    again = call("run", file, "--db", "--replace", "--yes")
    assert again.exit_code == 0 and asyncio.run(stored(settings)) == expected


def test_replacing_asks_before_it_reads(geodatabase: Path, settings: Settings, tmp_path: Path) -> None:
    refused = call("run", geodatabase, "-s", "RVS", "--db", "--replace", answer="n\n")
    assert refused.exit_code == 1 and "SQLite file" in refused.output
    assert "Coverage" not in refused.output and not (tmp_path / "platform.db").exists()
    assert call("run", geodatabase, "-s", "RVS", "--replace").exit_code == 2


def test_an_import_with_errors_writes_nothing(
    document: NahbDocument, settings: Settings, tmp_path: Path
) -> None:
    report = ImportReport(source="test")
    report.add("INTEGRITY", IssueSeverity.ERROR, "broken")
    with pytest.raises(SourceDataError, match="nothing is written"):
        load.to_file(Extract(document, report), tmp_path / "x.nahb", settings)
    with pytest.raises(SourceDataError, match="nothing is written"):
        asyncio.run(load.to_database(Extract(document, report), settings))
    assert not (tmp_path / "x.nahb").exists() and not (tmp_path / "platform.db").exists()


def test_the_database_is_named_without_its_password() -> None:
    made = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url="postgresql+asyncpg://someone:hidden@db.example/grid",  # type: ignore[arg-type]
        database_schema="plan",
    )
    assert load.database_name(made) == "PostgreSQL db.example/grid, schema plan"


def test_settings_come_from_the_app_whatever_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[object] = []
    monkeypatch.setattr("gridwright_etl.settings.Settings", lambda **k: seen.append(k["_env_file"]))
    monkeypatch.chdir(tmp_path)
    platform_settings.cache_clear()
    platform_settings()
    platform_settings.cache_clear()
    assert seen == [BACKEND_DIR / ".env"]


def test_an_expected_problem_is_one_line(
    tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "Utility.gdb").mkdir()
    monkeypatch.setattr("sys.argv", ["gridwright-etl", "run", str(tmp_path / "Utility.gdb")])
    with pytest.raises(SystemExit) as stop:
        cli.main()
    error = capsys.readouterr().err
    assert stop.value.code == 1 and "name the substations" in error and "Traceback" not in error
