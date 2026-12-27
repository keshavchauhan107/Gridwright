"""Command line: ``gridwright-etl --help``."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Annotated

import typer
from gridwright.core.errors import GridPlanError
from gridwright.core.logging import configure_logging

from gridwright_etl import check, load, pipeline
from gridwright_etl.elevation import ATTRIBUTION, ElevationModel
from gridwright_etl.settings import platform_settings
from gridwright_etl.sources import ADAPTERS, adapter_for

app = typer.Typer(
    help="Read utility network data, check it, and load it into Gridwright", no_args_is_help=True
)

PathArgument = Annotated[Path, typer.Argument(help="Source file or folder", exists=True)]
SourceOption = Annotated[
    str | None,
    typer.Option("--source", help="Kind of source (see 'sources'); found from the path when omitted"),
]


@app.callback()
def _main() -> None:
    settings = platform_settings()
    configure_logging(settings.log_level, settings.log_json)


@app.command()
def sources() -> None:
    """List the kinds of source this package can read."""
    for a in ADAPTERS:
        typer.echo(f"{a.name:<6} {a.title}")


@app.command()
def inspect(path: PathArgument, source: SourceOption = None) -> None:
    """List the substations in a source, to choose what to import. Changes nothing."""
    adapter = adapter_for(path, source)
    found = adapter.stations(path)
    typer.echo(f"{path.name} ({adapter.name}): {len(found)} substations")
    typer.echo(f"{'code':<12} {'feeders':>7}  name")
    for s in found:
        typer.echo(f"{s.code:<12} {s.feeders:>7}  {s.name}")


@app.command()
def run(
    path: PathArgument,
    substation: Annotated[
        list[str] | None, typer.Option("--substation", "-s", help="Substation code; repeat for several")
    ] = None,
    source: SourceOption = None,
    dem: Annotated[
        Path | None,
        typer.Option(help="Folder with Copernicus GLO-30 tiles, for the ground elevation", exists=True),
    ] = None,
    region_name: Annotated[str | None, typer.Option(help="Another name for the region (the utility)")] = None,
    out: Annotated[Path | None, typer.Option(help="Write the result as a .nahb file")] = None,
    report: Annotated[Path | None, typer.Option(help="Write the report as JSON")] = None,
    to_db: Annotated[bool, typer.Option("--db", help="Load into the database of the app")] = False,
    replace: Annotated[
        bool,
        typer.Option("--replace", help="With --db: remove every other network, substation and datasheet"),
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", help="Do not ask before replacing")] = False,
) -> None:
    """Read a source and print what was found. Only writes with --out, --report or --db."""
    if replace and not to_db:
        raise typer.BadParameter("--replace needs --db")
    tiles = sorted(dem.glob("*.tif")) if dem else []
    if dem and not tiles:
        raise typer.BadParameter(f"No .tif tiles in {dem}")
    settings = platform_settings()
    if to_db and replace and not yes:  # before the minutes a large source takes
        typer.confirm(
            f"Remove every network, substation, datasheet, diagram and edit from {load.database_name(settings)} "
            "once the import succeeds?",
            abort=True,
        )
    result = pipeline.extract(
        path,
        source=source,
        substations=substation or (),
        region_name=region_name,
        elevation=ElevationModel(tiles) if tiles else None,
    )
    typer.echo(result.report.to_text())
    if result.report.has_errors:
        if report:
            report.write_text(
                json.dumps({"import": result.report.model_dump(mode="json")}, indent=2), "utf-8"
            )
        load.refuse_errors(result)
    covered, rules = check.coverage(result.document), check.check_rules(result.document)
    typer.echo("Coverage")
    for c in covered:
        share = f"{c.percent:>5.1f} %" if c.total else "      -"
        typer.echo(f"  {c.data:<30} {share}  {c.present} of {c.total} ({c.needed_for})")
    typer.echo(f"Rule book: {rules.without_errors} of {rules.feeders} feeders without errors")
    for key, count in rules.findings.items():
        typer.echo(f"  {key:<20} {count:>6}")
    if tiles:
        typer.echo(ATTRIBUTION)
    if report:
        report.write_text(
            json.dumps(check.as_dict(result.report, covered, rules), indent=2, ensure_ascii=False), "utf-8"
        )
    if out:
        stats = load.to_file(result, out, settings)
        typer.echo(f"Wrote {out} ({out.stat().st_size / 1e6:.1f} MB, {stats})")
    if to_db:
        counts = asyncio.run(load.to_database(result, settings, replace=replace))
        typer.echo(f"Loaded into {load.database_name(settings)}: {counts}")


def main() -> None:
    """Expected problems (a missing layer, an unknown substation) are one line, not a traceback."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # names of places, on a Windows console
    try:
        app()
    except GridPlanError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
