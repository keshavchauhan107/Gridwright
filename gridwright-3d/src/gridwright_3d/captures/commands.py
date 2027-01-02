"""``gridwright-3d capture``: captures from the command line. The service need not run; if it does, it sees them."""

from __future__ import annotations

import asyncio
import json
import time
import urllib.request
from collections.abc import AsyncIterator, Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Annotated, Any

import typer
import yaml
from pydantic import ValidationError

from gridwright_3d.captures.make import Plan, program
from gridwright_3d.captures.make import make as make_splats
from gridwright_3d.captures.prepare import WAITING, CaptureJobs, Options
from gridwright_3d.captures.store import CaptureStore
from gridwright_3d.config import PROJECT_DIR, Settings, get_settings
from gridwright_3d.errors import InvalidRequest, SceneError

app = typer.Typer(no_args_is_help=True, help="Captures of real places: Gaussian splats under the drawn network")
DEMO = PROJECT_DIR / "assets" / "demo-capture.yaml"
CHUNK = 1 << 20


@app.command()
def add(
    file: Annotated[Path, typer.Argument(help="Splats as PLY, SPZ or SOG", exists=True, dir_okay=False)],
    name: Annotated[str, typer.Option(help="What the capture is called in the app")] = "",
    credit: Annotated[str, typer.Option(help="Who made the photos, as the licence wants it said")] = "",
    licence: Annotated[str, typer.Option(help='For example "CC BY 4.0"')] = "",
    source_url: Annotated[str, typer.Option(help="Where the file comes from")] = "",
    up: Annotated[str, typer.Option(help="Axis of the file that is up: x, -x, y, -y, z, -z")] = "auto",
    scale: Annotated[float, typer.Option(help="Metres for a unit of the file")] = 1.0,
    pixel: Annotated[float | None, typer.Option(help="Metres on the ground that a pixel of the photos covers")] = None,
    lon: Annotated[float | None, typer.Option(help="Where the capture is, roughly")] = None,
    lat: Annotated[float | None, typer.Option()] = None,
    georeferenced: Annotated[
        bool, typer.Option(help="--lon and --lat are the file's origin, its axes look east, north and up")
    ] = False,
) -> None:
    """Prepare a file with splats, and put it on the map if its place is known."""
    given: dict[str, Any] = {"name": name or file.stem, "credit": credit, "licence": licence, "source_url": source_url}
    given |= {"up": up, "scale": scale, "pixel": pixel, "lon": lon, "lat": lat, "georeferenced": georeferenced}
    with _errors():
        _add(get_settings(), file, _options(given))


@app.command()
def make(
    photos: Annotated[Path, typer.Argument(help="Folder with the photos of one place", exists=True, file_okay=False)],
    name: Annotated[str, typer.Option(help="What the capture is called in the app")] = "",
    credit: Annotated[str, typer.Option(help="Who made the photos, as the licence wants it said")] = "",
    licence: Annotated[str, typer.Option(help='For example "CC BY 4.0"')] = "",
    work: Annotated[Path | None, typer.Option(help="Folder for all that is made on the way; beside the photos")] = None,
    size: Annotated[int, typer.Option(help="Pixels on the longer side of the photos", min=200, max=8000)] = 1600,
    steps: Annotated[int, typer.Option(help="Steps of the training: more is sharper and slower", min=100)] = 30_000,
    splats: Annotated[int, typer.Option(help="No more splats than this", min=10_000)] = 3_000_000,
    colmap: Annotated[str, typer.Option(help="The program COLMAP", envvar="GRIDWRIGHT_3D_COLMAP")] = "",
    brush: Annotated[str, typer.Option(help="The program Brush", envvar="GRIDWRIGHT_3D_BRUSH")] = "",
) -> None:
    """Make a capture out of photos, with COLMAP and Brush. It can be stopped, and goes on when it is started again.

    Faces and number plates must be blurred in the photos before, and the owner of the place has to agree."""
    with _errors():
        settings, photos = get_settings(), photos.resolve()
        folder = (work or photos.with_name(f"{photos.name}-capture")).resolve()
        if folder.is_relative_to(photos):
            raise InvalidRequest("The folder for the work must not lie in the one with the photos")
        plan = Plan(photos, folder, program("colmap", colmap), program("brush", brush), size, steps, splats)
        made = make_splats(plan, lambda text: typer.echo(text, err=True))
        given: dict[str, Any] = {"name": name or photos.name, "credit": credit, "licence": licence, "pixel": made.pixel}
        if made.place:
            given |= {"lon": made.place["lon"], "lat": made.place["lat"], "georeferenced": True}
        _add(settings, made.file, _options(given))


@app.command()
def demo() -> None:
    """Fetch a freely licensed capture (73 MB) and put it where it was made: houses in Plymouth, Minnesota."""
    about: dict[str, Any] = yaml.safe_load(DEMO.read_text(encoding="utf-8"))
    settings = get_settings()
    with _errors():
        file = settings.captures_dir / "incoming" / Path(about["url"]).name
        _download(about["url"], file, about["bytes"])
        try:
            _add(
                settings, file, _options({k: v for k, v in about.items() if k in Options.model_fields}), about["sha256"]
            )
        finally:
            file.unlink(missing_ok=True)


@app.command("list")
def list_() -> None:
    """List the captures."""
    settings = get_settings()
    for c in CaptureStore(settings.captures_dir).all():
        placed = c.get("placement")
        where = f"{placed['lat']:.5f}, {placed['lon']:.5f} ({placed['by']})" if placed else "not placed"
        typer.echo(f"{c['id']}  {c['status']:<9} {c['name']}  {where}  {c.get('bytes', 0) / 1e6:.0f} MB")


@app.command()
def delete(capture_id: str) -> None:
    """Delete a capture. It cannot be made again without its file."""
    with _errors():
        CaptureStore(get_settings().captures_dir).delete(capture_id)


# ---------------------------------------------------------------------- the work
@contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except SceneError as exc:
        typer.echo(json.dumps(exc.to_dict(), indent=1, ensure_ascii=False), err=True)
        raise typer.Exit(2) from exc


def _options(given: dict[str, Any]) -> Options:
    try:
        return Options.model_validate(given)
    except ValidationError as exc:
        raise InvalidRequest("; ".join(e["msg"] for e in exc.errors())) from exc


def _add(settings: Settings, file: Path, options: Options, digest: str = "") -> str:
    """Takes over a copy of the file and shows how far it is. Returns the capture's id."""

    async def chunks() -> AsyncIterator[bytes]:
        with file.open("rb") as source:
            while data := source.read(CHUNK):
                yield data

    store = CaptureStore(settings.captures_dir)
    jobs = CaptureJobs(store, settings, inline=True)
    path, found = asyncio.run(jobs.receive(chunks(), file.stat().st_size))
    if digest and found != digest:
        path.unlink()
        raise InvalidRequest("The file is not the one that was expected: its content has changed")
    capture_id, reused = jobs.submit(path, found, options)
    said = None
    while (now := jobs.status(capture_id))["status"] in WAITING:
        if now.get("step") not in (None, said):
            said = now["step"]
            typer.echo(said, err=True)
        time.sleep(0.3)
    jobs.shutdown()
    if now["status"] == "failed":
        raise InvalidRequest(now["error"]["message"])
    keys = ("id", "name", "counts", "bytes", "placement", "seconds")
    typer.echo(json.dumps({k: now.get(k) for k in keys} | {"reused": reused}, indent=1, ensure_ascii=False))
    return capture_id


def _download(url: str, file: Path, size: int) -> None:
    if not url.startswith("https://"):
        raise InvalidRequest("Captures are only fetched from addresses that begin with https://")
    file.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": "grid-planner"})  # noqa: S310 - checked above
    typer.echo(f"Fetching {url} ({size / 1e6:.0f} MB)", err=True)
    try:
        with closing(urllib.request.urlopen(request, timeout=30)) as answer, file.open("wb") as out:  # noqa: S310
            got = 0
            while data := answer.read(CHUNK):
                got += len(data)
                if got > size:
                    raise InvalidRequest("The file is larger than expected")
                out.write(data)
    except OSError as exc:
        file.unlink(missing_ok=True)
        raise InvalidRequest(f"The file could not be fetched ({exc})") from exc
