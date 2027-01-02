"""Builds scenes in the background. The same content gives the same scene, which is then built only once."""

from __future__ import annotations

import asyncio
import concurrent.futures as cf
import gc
import hashlib
import time
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import structlog
from pydantic import ValidationError

from gridwright_3d import __version__
from gridwright_3d.assemble import build_scene
from gridwright_3d.captures.store import CaptureStore
from gridwright_3d.config import Settings
from gridwright_3d.errors import InvalidRequest, NotFound, SceneError
from gridwright_3d.log import configure_logging
from gridwright_3d.model import SceneRequest
from gridwright_3d.rules import Rules
from gridwright_3d.store import REQUEST, SceneStore, summary
from gridwright_3d.terrain import ElevationModel, terrain_signature
from gridwright_3d.tiles import cut

log = structlog.get_logger("gridwright_3d.jobs")

# Raise it when the same request gives other files than before: stored scenes are then built again
SCENE_FORMAT = 9
KEYS = 20  # that a scene remembers


def parse(body: bytes) -> SceneRequest:
    try:
        return SceneRequest.model_validate_json(body)
    except ValidationError as exc:
        found = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors(include_url=False)[:10]]
        raise InvalidRequest("The scene request is not valid", errors=found) from exc


def extent(request: SceneRequest) -> list[float] | None:
    """West, south, east and north of everything in a request."""
    grid = request.grid
    at = [n.lonlat for net in request.networks for n in net.nodes if n.lonlat]
    at += [v for net in request.networks for s in net.sections for v in s.vertices]
    at += [s.lonlat for s in grid.structures]
    at += [v for lv in grid.lv_segments for v in lv.path] + [v for hv in grid.hv_segments for v in hv.path]
    at += [t.lonlat for t in grid.power_transformers if t.lonlat]
    at += [e.lonlat for e in grid.substation_equipment if e.lonlat]
    if not at:
        return None
    lon, lat = zip(*at, strict=True)
    return [min(lon), min(lat), max(lon), max(lat)]


@contextmanager
def _keeping_everything() -> Iterator[None]:
    """A scene is a million small objects that all stay until the end: looking for garbage among them again and again
    would take a tenth of the time."""
    gc.disable()
    try:
        yield
    finally:
        gc.enable()


def build(scene_id: str, settings: Settings) -> str:
    """Worker entry point: builds the scene whose request lies in its folder. Returns the final status."""
    store = SceneStore(settings.scenes_dir, settings.scenes_keep)
    path = store.folder(scene_id) / REQUEST
    started = time.perf_counter()
    try:
        store.set_status(scene_id, status="building")
        with _keeping_everything():
            request = parse(path.read_bytes())
            rules = Rules(settings.rules_file)
            ground = ElevationModel(settings.terrain_dir, CaptureStore(settings.captures_dir).grounds())
            scene = build_scene(request, rules, ground or None)
            tiles = cut(scene)
            store.save(scene_id, scene, tiles, rules)
            info = summary(scene, tiles, terrain=bool(ground))
        store.set_status(scene_id, status="done", seconds=round(time.perf_counter() - started, 1), **info)
        return "done"
    except SceneError as exc:
        store.set_status(scene_id, status="failed", error=exc.to_dict())
        return "failed"
    except Exception as exc:  # a scene that fails must not stop the worker; the log has the details
        log.exception("scene failed", scene_id=scene_id)
        message = f"The scene could not be built ({type(exc).__name__})"
        store.set_status(scene_id, status="failed", error={"error": "internal", "message": message})
        return "failed"
    finally:
        path.unlink(missing_ok=True)


class Jobs:
    def __init__(self, store: SceneStore, settings: Settings, *, inline: bool = False) -> None:
        self.store, self.settings = store, settings
        self.captures = CaptureStore(settings.captures_dir)
        self.pool: cf.Executor = (
            cf.ThreadPoolExecutor(1)
            if inline
            else cf.ProcessPoolExecutor(max(1, settings.workers), None, configure_logging, (settings.log_level,))
        )
        self.running: OrderedDict[str, cf.Future[str]] = OrderedDict()
        versions = (__version__, SCENE_FORMAT, Rules(settings.rules_file).version)
        self.salt = "|".join(map(str, (*versions, terrain_signature(settings.terrain_dir))))
        self.version = hashlib.sha256(self.salt.encode()).hexdigest()[:12]

    def submit(self, body: bytes, key: str | None = None) -> tuple[str, bool]:
        """Checks a request and queues it. Returns the scene's id and whether it was there already. ``key``: a name by
        which the client can :meth:`find` the scene again."""
        request = parse(body)
        content = request.model_dump_json(exclude={"name"}, exclude_defaults=True).encode()
        around = extent(request)
        captures = self.captures.signature(around)
        scene_id = hashlib.sha256((self.salt + captures).encode() + b"\n" + content).hexdigest()[:20]
        made_with = self.version + captures
        old = self.store.status(scene_id) if self.store.exists(scene_id) else {}
        keys = [key, *(k for k in old.get("keys", []) if k != key)][:KEYS] if key else old.get("keys", [])
        if scene_id in self.running and not self.running[scene_id].done():
            return scene_id, True
        if old.get("status") == "done":
            # the id contains the version, so a scene found under it was made with the present one
            self.store.set_status(scene_id, opened_at=int(time.time()), made_with=made_with, keys=keys)
            return scene_id, True
        feeders = [n.feeder_code for n in request.networks]
        self.store.set_status(
            scene_id,
            status="queued",
            error=None,  # of an attempt before
            made_with=made_with,
            extent=around,
            name=request.name or ", ".join(feeders[:3]),
            feeders=feeders,
            keys=keys,
            previous=self._previous(feeders),
        )
        (self.store.folder(scene_id) / REQUEST).write_bytes(content)
        self.running[scene_id] = self.pool.submit(build, scene_id, self.settings)
        while len(self.running) > 100:
            self.running.popitem(last=False)
        self.store.prune()
        log.info("scene queued", scene_id=scene_id, feeders=len(feeders))
        return scene_id, False

    async def wait(self, scene_id: str, seconds: float) -> None:
        job = self.running.get(scene_id)
        if job is None or seconds <= 0:
            return
        try:
            await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(job)), timeout=seconds)
        except TimeoutError:
            return

    def _previous(self, feeders: list[str]) -> str | None:
        """The last finished scene of the same feeders: something to look at while a new one is built. It may have been
        made without the ground of a capture that has its place since."""
        fits = {"status": "done", "feeders": feeders}
        done = (s for s in self.store.all() if fits.items() <= s.items())
        return next((s["id"] for s in done if s.get("made_with", "").startswith(self.version)), None)

    def find(self, key: str) -> dict[str, Any]:
        """The status of the scene that was ordered under a key, if the same order would give the same scene now."""
        for scene in self.store.all():
            if key in scene.get("keys", []):
                found = self.status(scene["id"])
                if found["status"] != "failed" and not found["outdated"]:
                    return found
        raise NotFound("No scene was ordered under this key")

    def status(self, scene_id: str) -> dict[str, Any]:
        """The stored status; a scene whose worker was stopped is reported as failed instead of building forever.
        ``outdated``: with the present rules, elevation model and captures, the same request would give another scene.
        ``previous``: while it is built, the last scene of the same feeders."""
        waiting = ("queued", "building")
        job = self.running.get(scene_id)
        stopped = job is None or job.done()  # asked before the file is read: a build may end in between
        found = self.store.status(scene_id)
        if found.get("status") in waiting and stopped:
            message = "Building the scene was interrupted; open it again"
            found |= {"status": "failed", "error": {"error": "interrupted", "message": message}}
        present = self.version + self.captures.signature(found.pop("extent", None))
        found["outdated"] = found.pop("made_with", None) != present
        found.pop("keys", None)
        if found.get("status") not in waiting or not found.get("previous"):
            found.pop("previous", None)
        return found

    def shutdown(self) -> None:
        self.pool.shutdown(wait=False, cancel_futures=True)
