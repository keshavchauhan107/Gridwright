"""Photos to splats: COLMAP finds out where each photo was taken from, Brush trains the splats. The user installs both;
neither needs an NVIDIA card. Every step leaves a mark, so a run that was stopped goes on."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from gridwright_3d.captures.colmap import centres, pixel_on_ground, points, similarity
from gridwright_3d.errors import InvalidRequest
from gridwright_3d.geo import Frame

KINDS = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}
FEWEST = 10  # photos
FEW = 150  # photos without positions, of which each is still compared with every other
NEIGHBOURS = 20  # photos nearby that each is compared with
REFINE = 200  # steps after which Brush lets splats grow in number
PER_STEP = 100  # splats that a training can bring into shape for each of its steps
GPS, EXIF = 0x8825, 0x8769  # parts of the EXIF data
MODEL, FOCAL = 0x0110, 0x920A
Say = Callable[[str], None]


@dataclass(frozen=True)
class Photo:
    name: str
    camera: tuple[Any, ...]  # the same for photos of one camera at one zoom
    at: tuple[float, float, float] | None  # longitude, latitude, height


@dataclass(frozen=True)
class Plan:
    photos: Path
    work: Path
    colmap: str
    brush: str
    size: int = 1600  # pixels, the longer side of the photos in the training
    steps: int = 30_000
    splats: int = 3_000_000


@dataclass(frozen=True)
class Made:
    file: Path
    pixel: float | None  # metres that a pixel covers on the ground
    place: dict[str, Any] | None  # lon and lat of the origin, and how well the positions of the photos fit


def program(name: str, given: str) -> str:
    found = shutil.which(given or name)
    if not found:
        raise InvalidRequest(f"{name} was not found: install it (docs/captures.md) and give its path with --{name}")
    return found


# ---------------------------------------------------------------------- the photos
def look_at(folder: Path) -> list[Photo]:
    found = []
    for path in sorted(p for p in folder.rglob("*") if p.suffix.lower() in KINDS):
        try:
            with Image.open(path) as image:
                exif = image.getexif()
                camera = (image.size, exif.get(MODEL), exif.get_ifd(EXIF).get(FOCAL))
                found.append(Photo(path.relative_to(folder).as_posix(), camera, _position(exif.get_ifd(GPS))))
        except (OSError, Image.DecompressionBombError) as exc:
            raise InvalidRequest(f"{path.name} cannot be read as a photo") from exc
    if len(found) < FEWEST:
        raise InvalidRequest(f"There are {len(found)} photos in the folder; it takes {FEWEST} or more, better 100")
    return found


def _position(gps: dict[int, Any]) -> tuple[float, float, float] | None:
    """Where a photo was taken: 1 to 4 are latitude and longitude with their sides, 5 and 6 the height."""
    try:
        lat, lon = (sum(float(v) / 60**k for k, v in enumerate(gps[tag])) for tag in (2, 4))
        height = float(gps[6]) * (-1 if gps.get(5) in (1, b"\x01") else 1)
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return None
    lat, lon = -lat if gps.get(1) == "S" else lat, -lon if gps.get(3) == "W" else lon
    # a camera without reception writes zeros
    return (lon, lat, height) if (lat or lon) and np.isfinite([lat, lon, height]).all() else None


# ---------------------------------------------------------------------- the steps
class Steps:
    """Runs programs one after the other. One that ended well with the same arguments is not run again."""

    def __init__(self, work: Path, say: Say, photos: str) -> None:
        self.work, self.say = work, say
        work.mkdir(parents=True, exist_ok=True)
        known = work / "photos.txt"  # with other photos all is made again
        self.fresh = not known.is_file() or known.read_text(encoding="utf-8") != photos
        if self.fresh:
            for mark in work.glob("*.done"):
                mark.unlink()
            known.write_text(photos, encoding="utf-8")

    def run(self, name: str, text: str, command: list[Any], out: Path) -> None:
        """``out`` is what the program makes: a file, or a folder if it has no extension."""
        mark, log, command = self.work / f"{name}.done", self.work / f"{name}.log", [str(c) for c in command]
        told = json.dumps(command[1:])
        if not self.fresh and out.exists() and mark.is_file() and mark.read_text(encoding="utf-8") == told:
            self.say(f"{text}: done before")
            return
        self.fresh = True  # what comes after must be made again
        mark.unlink(missing_ok=True)
        if out.is_dir():
            shutil.rmtree(out)
        out.unlink(missing_ok=True)
        (out.parent if out.suffix else out).mkdir(parents=True, exist_ok=True)
        self.say(f"{text}… ({log.name} has what it says)")
        started = time.perf_counter()
        with log.open("wb") as file:
            code = subprocess.run(command, stdout=file, stderr=subprocess.STDOUT, check=False).returncode  # noqa: S603
        if code or not out.exists():
            last = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-3:]
            raise InvalidRequest(f"{text} failed ({Path(command[0]).stem}, code {code}): {' | '.join(last)[-600:]}")
        mark.write_text(told, encoding="utf-8")
        self.say(f"  {time.perf_counter() - started:.0f} s")


def make(plan: Plan, say: Say) -> Made:
    photos, work = look_at(plan.photos), plan.work
    say(f"{len(photos)} photos, {sum(p.at is not None for p in photos)} of them with a position")
    files = [(p.name, (plan.photos / p.name).stat()) for p in photos]
    steps = Steps(work, say, "".join(f"{name}\t{s.st_size}\t{s.st_mtime_ns}\n" for name, s in files))
    model = _put_together(plan, photos, steps)
    taken = centres(model)
    say(f"{len(taken)} of {len(photos)} photos were put together")
    if len(taken) < max(FEWEST, len(photos) // 2):
        raise InvalidRequest("Less than half of the photos fit together: they overlap too little, or are blurred")

    place = None
    if found := lay(photos, taken):
        place, transform = found
        say(f"Half of the photos lie within {place['median_m']:.2f} m of where they say; {place['odd']} are far off")
        (work / "place.txt").write_text(transform, encoding="utf-8")
        args = ["--input_path", model, "--output_path", work / "laid", "--transform_path", work / "place.txt"]
        steps.run("lay", "Laying it on the map", [plan.colmap, "model_transformer", *args], work / "laid")
        model = work / "laid"
    else:
        say("The photos do not tell where the place is: put it on the map with points, in the app")

    flat, out = work / "flat", work / "splats" / "capture.ply"
    args = ["--image_path", plan.photos, "--input_path", model, "--output_path", flat, "--max_image_size", plan.size]
    steps.run("undistort", "Removing the distortion", [plan.colmap, "image_undistorter", *args], flat)
    train = ["--total-steps", plan.steps, "--max-splats", plan.splats, *_growth(plan, len(points(flat / "sparse")))]
    train += ["--max-resolution", plan.size, "--export-every", plan.steps]
    train += ["--export-path", out.parent, "--export-name", out.name]
    steps.run("train", f"Training {plan.steps:,} steps", [plan.brush, flat, *train], out)
    return Made(out, pixel_on_ground(flat / "sparse") if place else None, place)


def _growth(plan: Plan, start: int) -> list[Any]:
    """How fast the splats grow in number. Brush is made for 30,000 steps; in a shorter training its splats would stay
    so few that the ground has holes."""
    until = max(plan.steps // 2, REFINE)
    wanted = min(plan.splats, PER_STEP * plan.steps) / max(start, 1)
    share = min(1.0, max(0.1, wanted ** (REFINE / until) - 1))
    return ["--refine-every", REFINE, "--growth-stop-iter", until, "--growth-select-fraction", f"{share:.3f}"]


def _put_together(plan: Plan, photos: list[Photo], steps: Steps) -> Path:
    """Where the photos were taken from, by COLMAP. It may find several groups that do not fit; the largest is taken."""
    work, colmap, threads = plan.work, plan.colmap, max(1, (os.cpu_count() or 2) - 2)
    said = subprocess.run([colmap, "help"], capture_output=True, check=False)  # noqa: S603
    gpu = int(not any(word in said.stdout + said.stderr for word in (b"without GPU", b"without CUDA")))
    db, models = work / "photos.db", work / "models"
    args = ["--database_path", db, "--image_path", plan.photos, "--ImageReader.camera_model", "OPENCV"]
    args += ["--ImageReader.single_camera", int(len({p.camera for p in photos}) == 1)]
    args += ["--FeatureExtraction.use_gpu", gpu, "--FeatureExtraction.max_image_size", 2000]
    args += ["--FeatureExtraction.num_threads", threads]
    steps.run("features", "Finding marks in the photos", [colmap, "feature_extractor", *args], db)

    if sum(p.at is not None for p in photos) >= 0.9 * len(photos):
        kind = ["spatial_matcher", "--SpatialMatching.max_num_neighbors", NEIGHBOURS]
        kind += ["--SpatialMatching.max_distance", 200]
    elif len(photos) <= FEW:
        kind = ["exhaustive_matcher"]
    else:  # each with those before and after it
        kind = ["sequential_matcher", "--SequentialMatching.overlap", NEIGHBOURS]
    args = ["--database_path", db, "--FeatureMatching.use_gpu", gpu, "--FeatureMatching.num_threads", threads]
    # what it finds goes into the same database
    steps.run("matches", "Comparing the photos", [colmap, *kind, *args], work / "matches")

    args = ["--database_path", db, "--image_path", plan.photos, "--output_path", models]
    args += ["--Mapper.num_threads", threads]
    steps.run("models", "Finding where they were taken from", [colmap, "mapper", *args], models)
    found = [p.parent for p in models.glob("*/images.bin")]
    if not found:
        raise InvalidRequest("The photos do not fit together: they overlap too little, or are blurred")
    return max(found, key=lambda p: (len(centres(p)), p.name))


def lay(photos: list[Photo], taken: dict[str, Any]) -> tuple[dict[str, Any], str] | None:
    """The place on the map, from where the photos say that they were taken: the origin amid them, axes to the east,
    north and up, metres. Heights are those of the cameras; on the map, the ground of the capture sets the height."""
    known = [p for p in photos if p.at and p.name in taken]
    if len(known) < 4:
        return None
    lon, lat, height = np.array([p.at for p in known]).T
    origin = round(float(np.median(lon)), 7), round(float(np.median(lat)), 7)
    x, y = Frame(*origin).to_local(lon, lat)
    found = similarity(np.array([taken[p.name] for p in known]), np.stack([x, y, height - np.median(height)], axis=-1))
    if not found:
        return None
    laid, off = found
    middle = float(np.median(off))
    odd = int((off > max(1.0, 4 * middle)).sum())
    return {"lon": origin[0], "lat": origin[1], "median_m": middle, "odd": odd}, laid.text()
