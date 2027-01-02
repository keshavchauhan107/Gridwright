"""``gridwright_study`` command line."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Annotated

import typer

app = typer.Typer(no_args_is_help=True, help="Gridwright Study Service: OpenDSS studies and what-if scenarios")


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


@app.command()
def serve(
    port: Annotated[int | None, typer.Option()] = None, host: Annotated[str | None, typer.Option()] = None
) -> None:
    """Run the HTTP API."""
    import uvicorn

    from gridwright_study.config import get_settings

    s = get_settings()
    uvicorn.run("gridwright_study.api:create_app", factory=True, host=host or s.host, port=port or s.port)


@app.command()
def mcp(transport: Annotated[str, typer.Option()] = "stdio") -> None:
    """Run the MCP server (stdio, sse or streamable-http)."""
    from gridwright_study.mcp_server import build_mcp_server

    server = build_mcp_server()
    server.run(transport if transport in ("stdio", "sse", "streamable-http") else "stdio")


@app.command()
def run(
    request: Path,
    out: Annotated[Path | None, typer.Option(help="write the full result here")] = None,
    store: Annotated[bool, typer.Option(help="also keep it in the result store")] = False,
) -> None:
    """Run one study request file and print its digest."""
    from gridwright_study.config import get_settings
    from gridwright_study.digest import digest
    from gridwright_study.errors import StudyError
    from gridwright_study.model import StudyRequest
    from gridwright_study.results import ResultStore, new_study_id
    from gridwright_study.studies import run as run_study

    body = _load(request)
    study_id = new_study_id()
    try:
        req = StudyRequest.model_validate(body)
        reference = None
        if req.compare_with != "base":
            reference = ResultStore(get_settings().results_dir).reference(req.compare_with)
        outcome = run_study(req, study_id, reference)
    except StudyError as exc:
        typer.echo(json.dumps(exc.to_dict(), indent=1), err=True)
        raise typer.Exit(2) from exc
    if store:
        rs = ResultStore(get_settings().results_dir)
        rs.create(study_id, req.model_dump(mode="json", exclude_none=True), req.feeder_code, req.kinds())
        rs.save(study_id, outcome.result, outcome.overlays, outcome.artifacts, outcome.tables)
    if out:
        out.write_text(json.dumps(outcome.result, indent=1, default=str), encoding="utf-8")
    typer.echo(json.dumps(digest(outcome.result), indent=1, default=str))


@app.command()
def export(
    network: Path,
    library: Annotated[Path | None, typer.Option(help="equipment list JSON")] = None,
    out: Annotated[Path | None, typer.Option()] = None,
    check: bool = True,
    frequency: Annotated[float | None, typer.Option(help="Hz (default: the network's own)")] = None,
) -> None:
    """Export a feeder to an OpenDSS script. NETWORK may also be {network, equipment} in one file."""
    from gridwright_study.core.engine import Engine
    from gridwright_study.core.export import export_feeder
    from gridwright_study.core.feeder import build_feeder

    data = _load(network)
    net, eq = (data["network"], data.get("equipment", [])) if "network" in data else (data, [])
    if library:
        eq = _load(library)
    feeder = build_feeder(net, eq)
    ex = export_feeder(feeder, frequency)
    if out:
        out.write_text(ex.script, encoding="utf-8")
    typer.echo(f"{feeder.code}: {json.dumps(ex.counts)}")
    by_field: dict[str, int] = {}
    for a in feeder.assumptions:
        by_field[a.field] = by_field.get(a.field, 0) + 1
    typer.echo(f"assumptions: {json.dumps(by_field) if by_field else 'none'}")
    if feeder.unreachable_sections:
        typer.echo(f"unreachable sections: {len(feeder.unreachable_sections)}")
    if check:
        eng = Engine(ex)
        eng.compile()
        s = eng.solve()
        m = s.metrics()
        typer.echo(
            f"check: converged={s.converged} min={m.get('min_voltage_pu')} pu "
            f"dead={len(s.dead_nodes)} deenergised={len(s.off_nodes)}"
        )
        if not s.converged or s.dead_nodes:
            raise typer.Exit(1)


@app.command()
def catalogue() -> None:
    """Print what the service can do."""
    from gridwright_study.catalogue import catalogue as cat

    typer.echo(json.dumps(cat(), indent=1))


def main() -> None:  # pragma: no cover
    sys.exit(app())


if __name__ == "__main__":  # pragma: no cover
    main()
