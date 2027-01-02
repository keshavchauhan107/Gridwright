"""``gridwright-3d`` command line."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Annotated

import typer

from gridwright_3d.captures.commands import app as captures

app = typer.Typer(no_args_is_help=True, help="Gridwright 3D: feeders as 3D Tiles scenes")
app.add_typer(captures, name="capture")


@app.command()
def serve(
    port: Annotated[int | None, typer.Option()] = None, host: Annotated[str | None, typer.Option()] = None
) -> None:
    """Run the HTTP API."""
    import uvicorn

    from gridwright_3d.config import get_settings

    s = get_settings()
    uvicorn.run(
        "gridwright_3d.api:create_app",
        factory=True,
        host=host or s.host,
        port=port or s.port,
        log_level=s.log_level.lower(),
    )


@app.command()
def build(
    request: Annotated[Path, typer.Argument(help="Scene request as JSON (docs/api.md)")],
    out: Annotated[Path, typer.Argument(help="Folder for tileset.json and its tiles")],
) -> None:
    """Build a scene from a file, for any viewer of 3D Tiles."""
    from gridwright_3d.assemble import build_scene
    from gridwright_3d.captures.store import CaptureStore
    from gridwright_3d.config import get_settings
    from gridwright_3d.errors import SceneError
    from gridwright_3d.jobs import parse
    from gridwright_3d.rules import Rules
    from gridwright_3d.store import summary
    from gridwright_3d.terrain import ElevationModel
    from gridwright_3d.tiles import cut

    s = get_settings()
    started = time.perf_counter()
    try:
        ground = ElevationModel(s.terrain_dir, CaptureStore(s.captures_dir).grounds())
        scene = build_scene(parse(request.read_bytes()), Rules(s.rules_file), ground or None)
    except SceneError as exc:
        typer.echo(json.dumps(exc.to_dict(), indent=1), err=True)
        raise typer.Exit(2) from exc
    tiles = cut(scene)
    for name, data in tiles.files.items():
        path = out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    info = summary(scene, tiles, terrain=bool(ground)) | {"seconds": round(time.perf_counter() - started, 1)}
    typer.echo(json.dumps(info, indent=1))


@app.command()
def parts() -> None:
    """List the parts with their triangles, sources and licences, and check the library."""
    from gridwright_3d.config import get_settings
    from gridwright_3d.library import assets, load_library, problems

    library = load_library(get_settings().library_file)
    for a in assets(library):
        far = "-" if a["triangles_far"] is None else a["triangles_far"]
        typer.echo(f"{a['name']:<18} {a['triangles']:>5} {far:>5}  {a['licence']:<10} {a['title']}")
    if found := problems(library):
        typer.echo("\n".join(found), err=True)
        raise typer.Exit(1)


if __name__ == "__main__":
    app()
