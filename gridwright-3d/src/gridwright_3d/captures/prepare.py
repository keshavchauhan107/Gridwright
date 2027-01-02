"""Makes a capture out of a file with splats, in the background: upright, cropped, cleaned, cut into tiles, placed."""

from __future__ import annotations

import asyncio
import concurrent.futures as cf
import hashlib
import shutil
import time
import uuid
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, Literal

import numpy as np
import structlog
from pydantic import BaseModel, ConfigDict, Field, model_validator

from gridwright_3d.captures.clean import all_but_the_least, cropped, light, mass, pixel_size, widened
from gridwright_3d.captures.formats import read_splats
from gridwright_3d.captures.ground import ground, outline, shown_well
from gridwright_3d.captures.store import CaptureStore, PlaceRequest, middle
from gridwright_3d.captures.tiles import cut
from gridwright_3d.captures.upright import looks_down, rotation, upright
from gridwright_3d.config import Settings
from gridwright_3d.errors import InvalidRequest, NoRoom, SceneError, TooLarge
from gridwright_3d.log import configure_logging
from gridwright_3d.terrain import ElevationModel

log = structlog.get_logger("gridwright_3d.captures")

# Raise it when the same file gives other tiles than before: a browser keeps the tiles of a capture for ever
CAPTURE_FORMAT = 1
SOURCE = "source"  # the file as it came, without an extension: its content says what it is
FAINT = 0.001  # part of all visible light that the weakest splats together have, which are left out
SMALLEST, LARGEST = 0.5, 20_000.0  # metres across
WAITING = ("queued", "preparing")
Axis = Literal["auto", "x", "-x", "y", "-y", "z", "-z"]


class Options(BaseModel):
    """What is known about a file with splats."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(default="", max_length=200)
    credit: str = Field(default="", max_length=1000)  # who made it, as the licence wants it said
    licence: str = Field(default="", max_length=200)
    source_url: str = Field(default="", max_length=1000)
    up: Axis = "auto"
    scale: float = Field(default=1.0, gt=1e-6, lt=1e6)  # metres for a unit of the file
    pixel: float | None = Field(default=None, gt=0, lt=10)  # metres that a pixel of the photos covered
    lon: float | None = Field(default=None, ge=-180, le=180)
    lat: float | None = Field(default=None, ge=-85, le=85)
    # lon and lat are the place of the file's origin, and its axes look east, north and up
    georeferenced: bool = False

    @model_validator(mode="after")
    def _complete(self) -> Options:
        if (self.lon is None) != (self.lat is None):
            raise ValueError("Longitude and latitude belong together")
        if self.georeferenced and self.lon is None:
            raise ValueError("A georeferenced capture needs the longitude and latitude of its origin")
        return self


class About(BaseModel):
    """What can be said about a capture later on."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    credit: str | None = Field(default=None, max_length=1000)
    licence: str | None = Field(default=None, max_length=200)
    source_url: str | None = Field(default=None, max_length=1000)


# ---------------------------------------------------------------------- the work
def prepare(capture_id: str, settings: Settings) -> str:
    """Worker entry point: makes the capture whose file lies in its folder. Returns the final status."""
    store = CaptureStore(settings.captures_dir)
    started = time.perf_counter()

    def step(text: str, progress: float) -> None:
        store.set_status(capture_id, status="preparing", step=text, progress=progress)

    try:
        options = Options.model_validate(store.status(capture_id)["options"])
        found = _prepare(store, capture_id, options, step)
        store.set_status(capture_id, **found)
        if options.lon is not None and options.lat is not None:
            here = PlaceRequest(lon=options.lon, lat=options.lat)
            by = "photos" if options.georeferenced else "hand"
            store.place(capture_id, here, ElevationModel(settings.terrain_dir) or None, by)
        seconds = round(time.perf_counter() - started, 1)
        store.set_status(capture_id, status="done", step=None, progress=1.0, seconds=seconds)
        return "done"
    except SceneError as exc:
        store.set_status(capture_id, status="failed", step=None, error=exc.to_dict())
    except Exception as exc:  # a capture that fails must not stop the worker; the log has the details
        log.exception("capture failed", capture_id=capture_id)
        message = f"The capture could not be prepared ({type(exc).__name__})"
        store.set_status(capture_id, status="failed", step=None, error={"error": "internal", "message": message})
    return "failed"


def _prepare(
    store: CaptureStore, capture_id: str, options: Options, step: Callable[[str, float], None]
) -> dict[str, Any]:
    folder = store.folder(capture_id)
    step("Reading the file", 0.0)
    file = read_splats(folder / SOURCE)
    in_file = len(file.splats)

    step("Finding out where up is", 0.05)
    turned = _turned(options, file)
    s = file.seen(looks_down() @ turned).moved(options.scale, turned, np.zeros(3))
    del file
    size = np.ptp(np.percentile(s.at, [1, 99], axis=0), axis=0)
    if not SMALLEST < float(size[:2].max()) < LARGEST:
        across = f"{float(size[:2].max()):.3g}"
        raise InvalidRequest(f"The place would be {across} m across. Give the metres for a unit of the file (scale)")

    step("Finding the ground", 0.12)
    s = widened(s, options.pixel or pixel_size(s))
    area, floor = shown_well(s), ground(s)
    edge, hull = outline(area)
    s = cropped(s, area, floor)
    if not len(s):
        raise InvalidRequest("Nothing of the capture is shown well enough")
    shift = np.zeros(3)
    if not options.georeferenced:  # its own origin is anywhere: the middle of the place, on the ground, is better
        x, y = middle(edge)
        shift = -np.array([x, y, float(floor.at(np.array(x), np.array(y)))])
        s = s.moved(1.0, np.eye(3), shift)
        floor.west, floor.south, floor.values = floor.west - x, floor.south - y, floor.values + shift[2]
        edge, hull = ([(a - x, b - y) for a, b in ring] for ring in (edge, hull))

    step("Looking for what cannot be seen", 0.28)
    visible = light(s)
    keep = all_but_the_least(mass(s) * visible, FAINT)
    s, visible = s.take(keep), visible[keep]

    step("Cutting tiles", 0.45)
    shutil.rmtree(folder / "t", ignore_errors=True)
    (folder / "t").mkdir()
    done = bytes_ = 0
    for tile, data in cut(s, visible):
        (folder / "t" / f"{tile.name}.glb").write_bytes(data)
        bytes_ += len(data)
        if not tile.children:
            done += tile.count
            step("Cutting tiles", round(0.45 + 0.54 * done / len(s), 2))
    store.save(capture_id, tile, floor)
    tiles = sum(1 for _ in tile)
    return {
        "counts": {"in_file": in_file, "splats": len(s), "tiles": tiles},
        "bytes": bytes_,
        "outline": _rounded(edge),
        "area": _rounded(hull),
        "box": tile.box,
        "axes": {"rotation": turned.round(9).tolist(), "scale": options.scale, "shift": shift.round(4).tolist()},
    }


def _turned(options: Options, file: Any) -> Any:
    if options.georeferenced:
        return np.eye(3)
    if options.up == "auto":
        return upright(file.splats)
    axis = np.zeros(3)
    axis["xyz".index(options.up[-1])] = -1.0 if options.up.startswith("-") else 1.0
    return rotation(axis)


def _rounded(ring: list[tuple[float, float]]) -> list[list[float]]:
    return [[round(x, 3), round(y, 3)] for x, y in ring]


# ---------------------------------------------------------------------- the queue
class CaptureJobs:
    def __init__(self, store: CaptureStore, settings: Settings, *, inline: bool = False) -> None:
        self.store, self.settings, self.inline = store, settings, inline
        self._pool: cf.Executor | None = None
        self.running: dict[str, cf.Future[str]] = {}

    @property
    def pool(self) -> cf.Executor:
        """One at a time: a large capture takes some gigabytes of memory. The process starts with the first one."""
        if self._pool is None:
            workers = cf.ThreadPoolExecutor(1) if self.inline else None
            self._pool = workers or cf.ProcessPoolExecutor(1, None, configure_logging, (self.settings.log_level,))
        return self._pool

    async def receive(self, body: AsyncIterator[bytes], announced: int = 0) -> tuple[Path, str]:
        """Writes an upload to disk, never more of it than is allowed. Returns the file and the hash of its content."""
        self.room_for(announced)
        folder = self.store.root / "incoming"
        folder.mkdir(parents=True, exist_ok=True)
        path, digest, size = folder / uuid.uuid4().hex, hashlib.sha256(), 0
        try:
            with path.open("wb") as file:
                async for chunk in body:
                    size += len(chunk)
                    if size > self.settings.capture_mb * 1_000_000:
                        self.room_for(size)
                    digest.update(chunk)
                    await asyncio.to_thread(file.write, chunk)
            if not size:
                raise InvalidRequest("The file is empty")
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return path, digest.hexdigest()

    def room_for(self, size: int) -> None:
        """An error if a file of this size cannot be taken."""
        if size > self.settings.capture_mb * 1_000_000:
            limit = f"{self.settings.capture_mb:,} MB (GRIDWRIGHT_3D_CAPTURE_MB)"
            raise TooLarge(
                f"The file is larger than {limit}. SOG and SPZ files are about 15 times smaller than PLY files"
            )
        self.store.root.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(self.store.root).free
        if free < 5 * size + 500_000_000:
            raise NoRoom(f"There is too little room on the disk: {free / 1e9:.1f} GB are free")

    def submit(self, path: Path, digest: str, options: Options) -> tuple[str, bool]:
        """Takes over a file and queues it. Returns the capture's id and whether it was there already."""
        how = options.model_dump_json(include={"up", "scale", "pixel", "georeferenced"})
        capture_id = hashlib.sha256(f"{CAPTURE_FORMAT}\n{digest}\n{how}".encode()).hexdigest()[:20]
        old = self.store.status(capture_id) if self.store.exists(capture_id) else {}
        job = self.running.get(capture_id)
        if old.get("status") == "done" or (job and not job.done()):
            path.unlink(missing_ok=True)
            return capture_id, True
        folder = self.store.folder(capture_id)
        folder.mkdir(parents=True, exist_ok=True)
        path.replace(folder / SOURCE)
        self.store.set_status(
            capture_id,
            status="queued",
            step=None,
            progress=0.0,
            error=None,
            name=options.name or "Capture",
            credit=options.credit,
            licence=options.licence,
            source_url=options.source_url,
            source={"sha256": digest, "bytes": (folder / SOURCE).stat().st_size},
            options=options.model_dump(exclude={"name", "credit", "licence", "source_url"}),
            placement=None,
        )
        self.running = {k: job for k, job in self.running.items() if not job.done()}
        self.running[capture_id] = self.pool.submit(prepare, capture_id, self.settings)
        log.info("capture queued", capture_id=capture_id)
        return capture_id, False

    def rename(self, capture_id: str, about: About) -> dict[str, Any]:
        """Changes what is said about a capture, not the capture."""
        self.store.set_status(capture_id, **about.model_dump(exclude_none=True))
        return self.status(capture_id)

    async def wait(self, capture_id: str, seconds: float) -> None:
        job = self.running.get(capture_id)
        if job is None or seconds <= 0:
            return
        try:
            await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(job)), timeout=seconds)
        except TimeoutError:
            return

    def status(self, capture_id: str) -> dict[str, Any]:
        return self.now(self.store.status(capture_id))

    def all(self) -> list[dict[str, Any]]:
        return [self.now(found) for found in self.store.all()]

    def now(self, found: dict[str, Any]) -> dict[str, Any]:
        """A capture whose worker was stopped is reported as failed instead of being prepared forever."""
        job = self.running.get(found["id"])
        if found.get("status") in WAITING and (job is None or job.done()):
            found = self.store.status(found["id"]) if job else found  # it may have ended in between
            if found.get("status") in WAITING and not _worked_on(found, self.store):
                message = "Preparing the capture was interrupted; add it again"
                found |= {"status": "failed", "error": {"error": "interrupted", "message": message}}
        found.pop("options", None)
        return found

    def delete(self, capture_id: str) -> None:
        job = self.running.get(capture_id)
        if job and not job.done() and not job.cancel():
            raise InvalidRequest("The capture is being prepared: delete it when that is done")
        self.store.delete(capture_id)

    def shutdown(self) -> None:
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)


def _worked_on(found: dict[str, Any], store: CaptureStore) -> bool:
    """Whether another program, the command line, is busy with it: then its file changed a short while ago."""
    path = store.folder(found["id"]) / store.status_file
    return found.get("status") == "preparing" and time.time() - path.stat().st_mtime < 120
