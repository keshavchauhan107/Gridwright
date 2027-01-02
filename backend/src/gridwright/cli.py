"""Command-line interface: ``uv run gridwright --help``."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer

from gridwright.config import get_settings
from gridwright.core.logging import configure_logging

if TYPE_CHECKING:
    from gridwright.importers.cim import CimImportResult

app = typer.Typer(help="Gridwright: conversational distribution-network planning", no_args_is_help=True)

EqpOption = Annotated[Path, typer.Option("--eqp", help="CYME equipment database (EQP.mdb)", exists=True)]
NetOption = Annotated[Path | None, typer.Option("--net", help="CYME network database (NET.mdb)", exists=True)]


@app.callback()
def _main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)


@app.command("import-cyme")
def import_cyme_cmd(
    eqp: EqpOption,
    net: NetOption = None,
    out: Annotated[Path | None, typer.Option(help="Write the result as a .nahb file")] = None,
    report: Annotated[Path | None, typer.Option(help="Write the import report as JSON")] = None,
    to_db: Annotated[
        bool, typer.Option("--db", help="Persist into PostgreSQL (GRIDWRIGHT_DATABASE_URL)")
    ] = False,
) -> None:
    """Import CYME equipment and network databases."""
    from gridwright.formats.nahb import NahbDocument, write_nahb
    from gridwright.importers.cyme import import_cyme

    result = import_cyme(eqp, net)
    typer.echo(result.equipment_report.to_text())
    typer.echo(result.network_report.to_text())
    if report:
        report.write_text(
            json.dumps(
                {
                    "equipment": result.equipment_report.model_dump(mode="json"),
                    "network": result.network_report.model_dump(mode="json"),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    if out:
        doc = NahbDocument(
            title=f"CYME import {net.name if net else eqp.name}",
            hierarchy=result.hierarchy,
            networks=result.networks,
            equipment=result.library,
            provenance={
                "source": "cyme",
                "equipment_db": eqp.name,
                "network_db": net.name if net else None,
                "source_crs": result.source_crs,
                "feeder_source_ids": result.feeder_source_ids,
            },
        )
        manifest = write_nahb(doc, out, prune_equipment=net is not None)
        typer.echo(f"Wrote {out} ({out.stat().st_size / 1e6:.1f} MB, {manifest.stats})")
    if to_db:
        from gridwright.services.import_service import persist_import

        counts = asyncio.run(persist_import(get_settings(), result))
        typer.echo(f"Persisted to PostgreSQL: {counts}")


@app.command("import-cim")
def import_cim_cmd(
    path: Annotated[
        Path, typer.Argument(help="CIM export folder (combined.csv) or terminal CSV", exists=True)
    ],
    out: Annotated[Path | None, typer.Option(help="Write the result as a .nahb file")] = None,
    validate: Annotated[bool, typer.Option(help="Validate every feeder and print a summary")] = True,
    to_db: Annotated[
        bool,
        typer.Option("--db", help="Persist into PostgreSQL with validation runs (GRIDWRIGHT_DATABASE_URL)"),
    ] = False,
) -> None:
    """Import IEC CIM reference feeders (terminal export) with their equipment."""
    from gridwright.formats.nahb import NahbDocument, write_nahb
    from gridwright.importers.cim import import_cim

    result = import_cim(path)
    typer.echo(result.report.to_text())
    if validate:
        _print_validation(result)
    if out:
        doc = NahbDocument(
            title=f"CIM import {path.name}",
            hierarchy=result.hierarchy,
            networks=result.networks,
            equipment=result.library,
            provenance={"source": "cim", "feeder_mrids": result.feeder_mrids},
        )
        manifest = write_nahb(doc, out, prune_equipment=True)
        typer.echo(f"Wrote {out} ({out.stat().st_size / 1e6:.1f} MB, {manifest.stats})")
    if to_db:
        feeders = asyncio.run(_persist_cim(path))
        typer.echo(f"Persisted {feeders} feeders with their validation runs to PostgreSQL")


def _print_validation(result: CimImportResult) -> None:
    from collections import Counter

    from gridwright.rules.base import RuleContext, RuleParams
    from gridwright.rules.engine import validate as run_rules

    by_rule: Counter[str] = Counter()
    passed = 0
    feeders = {f.code: f for f in result.hierarchy.feeders}
    for net in result.networks:
        feeder = feeders[net.feeder_code]
        params = RuleParams(nominal_kv=feeder.voltage_kv)
        ctx = RuleContext(net=net, library=result.library, feeder=feeder, params=params)
        report = run_rules(ctx)
        passed += report.passed
        by_rule.update(f"{f.rule_id} {f.severity.value}" for f in report.findings)
    typer.echo(f"Validation: {passed}/{len(feeders)} feeders without errors")
    for key, count in sorted(by_rule.items()):
        typer.echo(f"  {key:<20} {count:>6}")


async def _persist_cim(path: Path) -> int:
    from gridwright.services.bootstrap import import_cim_reference
    from gridwright.services.container import build_services
    from gridwright.services.database import load_database_profile, postgres_store, prepare_database

    settings = get_settings()
    if not settings.database_enabled:
        raise typer.BadParameter("GRIDWRIGHT_DATABASE_URL is not set")
    services = build_services(settings)
    try:
        await prepare_database(services)
        assert postgres_store(services) is not None
        await services.rulebook.sync()
        await load_database_profile(services)
        return await import_cim_reference(services, path)
    finally:
        await services.close()


rulebook_app = typer.Typer(help="The network creation rule book (rules/rulebook.yaml)", no_args_is_help=True)
app.add_typer(rulebook_app, name="rulebook")


@rulebook_app.command("list")
def rulebook_list() -> None:
    """List the built-in rules."""
    from gridwright.rules.rulebook import builtin_rulebook

    book = builtin_rulebook()
    typer.echo(f"{book.title} {book.version}: {len(book.rules)} rules")
    for r in book.rules:
        typer.echo(f"  {r.id:<9} {r.severity.value:<8} {r.category:<13} {r.title}")


@rulebook_app.command("export")
def rulebook_export(
    out: Annotated[
        Path, typer.Option(help="Markdown document whose catalogue section is regenerated")
    ] = Path("../docs/rulebook.md"),
) -> None:
    """Regenerate the rule catalogue in docs/rulebook.md from rulebook.yaml."""
    from gridwright.rules.rulebook import builtin_rulebook
    from gridwright.rules.rulebook_doc import render_catalogue, replace_catalogue

    document = out.read_text(encoding="utf-8") if out.is_file() else "# Network creation rule book\n"
    out.write_text(replace_catalogue(document, render_catalogue(builtin_rulebook())), encoding="utf-8")
    typer.echo(f"Wrote the rule catalogue to {out}")


@rulebook_app.command("sync")
def rulebook_sync() -> None:
    """Synchronise the built-in rule book into the database (also done on every start)."""
    from gridwright.db.session import create_engine, migrate, session_factory
    from gridwright.services.rulebook_service import RulebookService
    from gridwright.store.postgres_rules import PostgresRulebookRepository

    async def run() -> list[str]:
        settings = get_settings()
        engine = create_engine(settings)
        try:
            await migrate(engine, settings.database_schema)
            return await RulebookService(PostgresRulebookRepository(session_factory(engine))).sync()
        finally:
            await engine.dispose()

    changed = asyncio.run(run())
    typer.echo(f"Rule book synchronised; {len(changed)} rule(s) changed: {', '.join(changed) or '-'}")


@app.command()
def profile(
    eqp: EqpOption,
    net: Annotated[Path, typer.Option("--net", exists=True)],
    out: Annotated[Path, typer.Option(help="Output JSON")] = Path("../knowledge/design_profile.json"),
    to_db: Annotated[bool, typer.Option("--db", help="Store it in the database instead of a file")] = False,
) -> None:
    """Learn the design profile (envelopes, typical equipment, patterns) from a CYME network database."""
    from gridwright.importers.cyme import import_cyme
    from gridwright.knowledge.profile import build_design_profile

    result = import_cyme(eqp, net)
    data = build_design_profile(result.networks, result.library, source=net.name)
    if to_db:
        asyncio.run(_store_profile(data))
        typer.echo(f"Stored the design profile in the database: {data['feeders']} feeders")
        return
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, indent=2, sort_keys=False), encoding="utf-8")
    typer.echo(f"Wrote {out}: {data['feeders']} feeders; typical equipment {data['typical']}")


async def _store_profile(data: dict[str, object]) -> None:
    from gridwright.db.session import create_engine, migrate, session_factory
    from gridwright.knowledge.repository import PostgresKnowledgeRepository
    from gridwright.services.database import PROFILE_KEY

    settings = get_settings()
    engine = create_engine(settings)
    try:
        await migrate(engine, settings.database_schema)
        await PostgresKnowledgeRepository(session_factory(engine)).put_document(PROFILE_KEY, data)
    finally:
        await engine.dispose()


db_app = typer.Typer(
    help="Database: GRIDWRIGHT_DATABASE_URL and GRIDWRIGHT_DATABASE_SCHEMA", no_args_is_help=True
)
app.add_typer(db_app, name="db")


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


@db_app.command("upgrade")
def db_upgrade() -> None:
    """Create or upgrade the tables in the configured schema."""
    from gridwright.db.session import create_engine, migrate

    async def run() -> None:
        settings = get_settings()
        engine = create_engine(settings)
        try:
            await migrate(engine, settings.database_schema)
        finally:
            await engine.dispose()

    asyncio.run(run())
    typer.echo(f"Schema {get_settings().database_schema} is up to date")


@db_app.command("status")
def db_status() -> None:
    """Row counts of every table (the SQLite file, or the configured PostgreSQL schema)."""
    from sqlalchemy import text

    from gridwright.db.session import create_engine

    async def run() -> dict[str, int]:
        settings = get_settings()
        engine = create_engine(settings)
        try:
            async with engine.connect() as conn:
                sqlite = engine.dialect.name == "sqlite"
                if sqlite:
                    query = text("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
                    tables = (await conn.execute(query)).scalars()
                else:
                    query = text("SELECT tablename FROM pg_tables WHERE schemaname = :s ORDER BY tablename")
                    tables = (await conn.execute(query, {"s": settings.database_schema})).scalars()
                counts: dict[str, int] = {}
                for t in list(tables):
                    # Identifiers come from the catalogue and the validated schema setting, quoted.
                    where = _quote(t) if sqlite else f"{_quote(settings.database_schema)}.{_quote(t)}"
                    sql = f"SELECT count(*) FROM {where}"  # noqa: S608
                    counts[t] = int((await conn.execute(text(sql))).scalar() or 0)
                return counts
        finally:
            await engine.dispose()

    for table, count in asyncio.run(run()).items():
        typer.echo(f"{table:<16} {count:>9}")


@db_app.command("import-files")
def db_import_files(
    var: Annotated[
        Path | None, typer.Option(help="Folder with workspace.nahb, threads.json, memories.json")
    ] = None,
) -> None:
    """Copy the file-based workspace (networks, chats, memories) into the database."""
    from gridwright.services.file_migration import import_workspace_files

    counts = asyncio.run(import_workspace_files(get_settings(), var))
    typer.echo(f"Imported into the database: {counts}")


@app.command()
def schemas(
    out: Annotated[Path, typer.Option(help="Output directory")] = Path("../docs/nahb-schema"),
) -> None:
    """Export the JSON Schemas of the .nahb format and the equipment property registry."""
    from gridwright.domain.properties import registry_json
    from gridwright.formats.nahb import json_schemas

    out.mkdir(parents=True, exist_ok=True)
    documents = {**json_schemas(), "equipment-properties.json": registry_json()}
    for name, schema in documents.items():
        (out / name).write_text(json.dumps(schema, indent=2), encoding="utf-8")
        typer.echo(f"Wrote {out / name}")


@app.command()
def inspect(path: Annotated[Path, typer.Argument(exists=True)]) -> None:
    """Show the manifest and summary of a .nahb file."""
    from gridwright.formats.nahb import read_manifest, read_nahb

    manifest = read_manifest(path)
    typer.echo(json.dumps(manifest.model_dump(mode="json", exclude={"entries"}), indent=2))
    doc = read_nahb(path)
    for net in doc.networks[:10]:
        typer.echo(json.dumps(net.summary()))
    if len(doc.networks) > 10:
        typer.echo(f"... and {len(doc.networks) - 10} more feeders")


@app.command("demo-network")
def demo_network(
    out: Annotated[Path, typer.Option(help="The .nahb file to write")] = Path("demo-network.nahb"),
) -> None:
    """Write a small made-up network for the demonstration capture of the 3D view; import it in the app."""
    from gridwright.demo import demo_document
    from gridwright.formats.nahb import write_nahb

    write_nahb(demo_document(), out)
    typer.echo(f"Wrote {out}")


nahb_app = typer.Typer(
    help="Encryption of .nahb files (ADR 0013): keys, sealing, unpacking", no_args_is_help=True
)
app.add_typer(nahb_app, name="nahb")


@nahb_app.command("keygen")
def nahb_keygen(
    key_id: Annotated[str | None, typer.Option("--id", help="Key id; default k<YYYYMMDD>")] = None,
    file: Annotated[Path, typer.Option(help="Key file (relative to backend/)")] = Path(
        "secrets/nahb_keys.txt"
    ),
) -> None:
    """Create a new key and make it the active one (older keys stay in the file to open older files)."""
    import datetime as dt

    from gridwright.config import BACKEND_DIR
    from gridwright.formats.nahb.crypto import NahbKeyring, generate_key_entry

    path = file if file.is_absolute() else BACKEND_DIR / file
    existing = path.read_text(encoding="utf-8-sig").splitlines() if path.is_file() else []
    kid = key_id or f"k{dt.datetime.now(dt.UTC):%Y%m%d}"
    entries = [line.split("#", 1)[0].strip() for line in existing]
    if any(e.partition(":")[0].strip() == kid for e in entries if e):
        raise typer.BadParameter(f"Key id {kid!r} already exists in {path}; pass --id")
    entry = generate_key_entry(kid)
    NahbKeyring.parse([entry, *entries])  # validates the whole ring before writing
    header = [line for line in existing if line.lstrip().startswith("#")] or [
        "# .nahb encryption keys (ADR 0013). First entry seals new files; keep older ones to open older files.",
        "# BACK THIS FILE UP. Without these keys every .nahb file is unreadable.",
    ]
    body = [line for line in existing if line.strip() and not line.lstrip().startswith("#")]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join([*header, entry, *body]) + "\n", encoding="utf-8")
    typer.echo(f"Active .nahb key {kid!r} written to {path}")
    typer.echo("Set GRIDWRIGHT_NAHB_KEYS_FILE to this file (backend/.env) and back it up somewhere safe.")


@nahb_app.command("seal")
def nahb_seal(
    paths: Annotated[list[Path], typer.Argument(help=".nahb files to seal in place", exists=True)],
) -> None:
    """Encrypt files with the active key: old plain .nahb files are converted after validation, sealed files
    are re-sealed with the active key (key rotation)."""
    import io
    import os

    from gridwright.formats.nahb.codec import read_inner_zip
    from gridwright.formats.nahb.crypto import default_keyring, is_plain_zip, is_sealed, seal, unseal

    keyring = default_keyring()
    kid = keyring.active[0]
    for path in paths:
        data = path.read_bytes()
        if is_sealed(data):
            inner = unseal(data, keyring)
            action = "re-sealed"
        elif is_plain_zip(data):
            inner = data
            action = "sealed"
        else:
            typer.echo(f"skip {path}: not a .nahb file", err=True)
            continue
        read_inner_zip(io.BytesIO(inner))  # refuse to seal anything that is not a valid document
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(seal(inner, keyring))
        os.replace(tmp, path)
        typer.echo(f"{action} {path} with key {kid!r}")


@nahb_app.command("unpack")
def nahb_unpack(
    path: Annotated[Path, typer.Argument(exists=True)],
    out: Annotated[Path, typer.Option(help="Where to write the plain ZIP")],
) -> None:
    """Decrypt a .nahb file to its plain inner ZIP for debugging. The output is NOT protected: delete it after use;
    the application will not open it again."""
    from gridwright.formats.nahb.codec import open_inner

    out.write_bytes(open_inner(path).getvalue())
    typer.echo(f"Wrote the unencrypted inner ZIP to {out}")


@app.command()
def mcp(transport: Annotated[str, typer.Option(help="stdio, sse or streamable-http")] = "stdio") -> None:
    """Run the MCP server exposing Gridwright tools to external MCP clients."""
    from gridwright.mcp_server import build_mcp_server

    server = build_mcp_server(settings=get_settings())
    if transport == "sse":
        server.run("sse")
    elif transport == "streamable-http":
        server.run("streamable-http")
    else:
        server.run("stdio")


sketch_app = typer.Typer(help="Hand-drawn SLD import (docs/sld-sketch-import.md)", no_args_is_help=True)
app.add_typer(sketch_app, name="sketch")


def _vision_detector() -> object:
    from gridwright.llm.gateway import LLMGateway
    from gridwright.sketch.detect import VlmDetector

    settings = get_settings()
    if not settings.llm_enabled:
        raise typer.BadParameter(
            "Reading drawings needs the vision model: set GRIDWRIGHT_OPENROUTER_API_KEYS or GRIDWRIGHT_HUGGINGFACE_API_KEYS"
        )
    return VlmDetector(
        LLMGateway(settings),
        tile_px=settings.sketch_vlm_tile_px,
        max_tokens=settings.sketch_vlm_max_tokens,
    )


@sketch_app.command("read")
def sketch_read(
    path: Annotated[Path, typer.Argument(exists=True, dir_okay=False)],
    page: Annotated[int, typer.Option(min=1)] = 1,
    out: Annotated[Path | None, typer.Option(help="Write the intermediate representation as JSON")] = None,
) -> None:
    """Read one drawing with the vision model and print what was recognised (nothing is stored)."""
    from gridwright.sketch.catalogue import builtin_catalogue
    from gridwright.sketch.preprocess import validate_upload
    from gridwright.sketch.service import prepare_drawing, recognise

    data = path.read_bytes()
    media_type = validate_upload("", data)

    async def run() -> None:
        prepared = await prepare_drawing(data, media_type, page)
        ir, detections, timings = await recognise(prepared, _vision_detector(), builtin_catalogue())  # type: ignore[arg-type]
        typer.echo(
            json.dumps(
                {"model": detections.model, "usage": detections.usage, "timings": timings, **ir.stats()},
                indent=2,
            )
        )
        for e in ir.equipment:
            typer.echo(
                f"  {e.id:5} {e.symbol:18} {e.name or '':12} {', '.join(f'{k}={a.value}' for k, a in e.attributes.items())}"
            )
        for i in ir.open_issues():
            typer.echo(f"  ! {i.severity}: {i.message}")
        if out:
            out.write_text(ir.model_dump_json(indent=1), encoding="utf-8")

    asyncio.run(run())


@sketch_app.command("eval")
def sketch_eval(
    folder: Annotated[
        Path, typer.Argument(exists=True, file_okay=False, help="Drawings with <name>.golden.json")
    ],
) -> None:
    """Measure recognition against golden networks (symbol and connection precision / recall)."""
    from gridwright.sketch.catalogue import builtin_catalogue
    from gridwright.sketch.evaluate import Score, load_dataset, score
    from gridwright.sketch.preprocess import validate_upload
    from gridwright.sketch.service import prepare_drawing, recognise

    dataset = load_dataset(folder)
    if not dataset:
        raise typer.BadParameter(f"No <name>.golden.json files with drawings in {folder}")
    detector = _vision_detector()

    async def run() -> None:
        total = Score(name="total")
        for image, golden in dataset:
            data = image.read_bytes()
            prepared = await prepare_drawing(data, validate_upload("", data))
            ir, _, _ = await recognise(prepared, detector, builtin_catalogue())  # type: ignore[arg-type]
            result = score(golden, ir, image.name)
            total = total.add(result)
            typer.echo(json.dumps(result.report()))
        typer.echo(json.dumps(total.report()))

    asyncio.run(run())


@sketch_app.command("fetch-samples")
def sketch_fetch_samples(
    dest: Annotated[
        Path | None, typer.Option(help="Folder for the images (default: training data/SLD)")
    ] = None,
    overwrite: bool = False,
) -> None:
    """Download the curated, freely licensed SLDs from Wikimedia Commons (licences go to SOURCES.json)."""
    from gridwright.sketch.samples import fetch_commons_slds

    settings = get_settings()
    folder = dest or settings.training_data_dir / "SLD"
    samples = fetch_commons_slds(folder, f"{settings.osm_user_agent} sld-sample-fetch", overwrite=overwrite)
    typer.echo(f"{len(samples)} drawings in {folder} (licences in SOURCES.json)")


@sketch_app.command("convert")
def sketch_convert(
    folder: Annotated[
        Path | None, typer.Argument(file_okay=False, help="Drawings to convert (default: training data/SLD)")
    ] = None,
    out: Annotated[Path | None, typer.Option(help="Output folder (default: <folder>/nahb)")] = None,
    limit: Annotated[int | None, typer.Option(min=1, help="Convert at most this many drawings")] = None,
    skip_done: Annotated[bool, typer.Option(help="Skip drawings that already have a .nahb")] = True,
) -> None:
    """Read every drawing in a folder with the vision model and write one unreviewed .nahb per drawing."""
    from gridwright.importers.cyme import import_cyme
    from gridwright.sketch.batch import IMAGE_SUFFIXES, Converted, convert_drawing
    from gridwright.sketch.catalogue import builtin_catalogue
    from gridwright.sketch.samples import SOURCES

    settings = get_settings()
    folder = folder or settings.training_data_dir / "SLD"
    out = out or folder / "nahb"
    sources: dict[str, dict[str, str]] = {}
    if (folder / SOURCES).exists():
        sources = {s["file"]: s for s in json.loads((folder / SOURCES).read_text("utf-8"))["files"]}
    drawings = sorted(p for p in folder.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES)
    if skip_done:
        drawings = [p for p in drawings if not (out / f"{p.stem}.nahb").exists()]
    drawings = drawings[:limit]
    if not drawings:
        typer.echo("Nothing to convert")
        return
    detector = _vision_detector()
    library = import_cyme(settings.training_data_dir / "EQP.mdb", None).library
    catalogue = builtin_catalogue()

    async def run() -> list[Converted]:
        done = []
        for i, path in enumerate(drawings, 1):
            typer.echo(f"[{i}/{len(drawings)}] {path.name}")
            try:
                extra = {"licence": sources[path.name]} if path.name in sources else None
                c = await convert_drawing(path, detector, catalogue, library, out, provenance=extra)  # type: ignore[arg-type]
                typer.echo(f"    -> {c.nahb}: {c.stats.get('devices', 0)} devices, {c.issues} open issues")
            except Exception as exc:  # one bad drawing must not stop the batch
                c = Converted(file=path.name, error=f"{type(exc).__name__}: {exc}")
                typer.echo(f"    !! {c.error}")
            done.append(c)
        return done

    results = asyncio.run(run())
    out.mkdir(parents=True, exist_ok=True)
    report = out / "report.json"
    previous = json.loads(report.read_text("utf-8")) if report.exists() else {}
    previous.update({c.file: c.__dict__ for c in results})
    report.write_text(json.dumps(previous, indent=1), encoding="utf-8")
    ok = sum(1 for c in results if c.nahb)
    typer.echo(f"{ok}/{len(results)} converted into {out} (details in report.json)")


@app.command()
def serve(reload: bool = False) -> None:
    """Run the API server."""
    import uvicorn

    settings = get_settings()
    uvicorn.run(
        "gridwright.main:create_app", factory=True, host=settings.host, port=settings.port, reload=reload
    )


if __name__ == "__main__":
    app()
