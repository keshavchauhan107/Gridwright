"""Photos to splats: what is read from photos and from COLMAP, the place that follows, and the order of the steps.
COLMAP and Brush themselves are replaced: they are large, and the user installs them."""

from __future__ import annotations

import itertools
import json
import struct
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image
from typer.testing import CliRunner

from gridwright_3d.captures import make as made
from gridwright_3d.captures.colmap import (
    Similarity,
    centres,
    matrix,
    pixel_on_ground,
    points,
    quaternion,
    similarity,
)
from gridwright_3d.captures.make import Photo, Plan, lay, look_at, make
from gridwright_3d.captures.upright import rotation
from gridwright_3d.cli import app
from gridwright_3d.config import get_settings
from gridwright_3d.errors import InvalidRequest
from gridwright_3d.geo import Frame
from tests import riverside
from tests.yard_splats import write_ply, yard

HERE = riverside.ORIGIN
TURN = rotation(np.array([0.3, 0.8, -0.4]))
FOCAL = 800.0


def flight(n: int = 24) -> Any:
    """Where a drone took photos, metres: two rounds at different heights."""
    a = np.linspace(0, 4 * np.pi, n, endpoint=False)
    high = np.where(np.arange(n) < n // 2, 40.0, 55.0)
    return np.stack([50 * np.cos(a), 35 * np.sin(a), high], axis=-1)


def write_model(folder: Path, at: Any, names: list[str], seen: Any) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    q = quaternion(rotation(np.array([0.1, 0.2, -1.0])))
    images = [struct.pack("<Q", len(at))]
    for k, (c, name) in enumerate(zip(at, names, strict=True)):
        head = struct.pack("<I4d3dI", k + 1, *q, *(-matrix(q) @ c), 1) + name.encode() + b"\0"
        images.append(head + struct.pack("<Q", 2) + struct.pack("<ddq", 1, 2, 3) * 2)
    (folder / "images.bin").write_bytes(b"".join(images))
    row = [struct.pack("<Q3d3BdQ", k, *p, 1, 2, 3, 0.5, 2) + struct.pack("<4I", 1, 0, 2, 0) for k, p in enumerate(seen)]
    (folder / "points3D.bin").write_bytes(struct.pack("<Q", len(seen)) + b"".join(row))
    camera = struct.pack("<QIiQQ4d", 1, 1, 1, 1000, 750, FOCAL, FOCAL, 500, 375)
    (folder / "cameras.bin").write_bytes(camera)


def write_photo(path: Path, at: tuple[float, float, float] | None) -> None:
    def parts(v: float) -> tuple[float, float, float]:
        minutes = abs(v) % 1 * 60
        return float(int(abs(v))), float(int(minutes)), minutes % 1 * 60

    exif = Image.Exif()
    exif[0x0110] = "Camera"
    if at:
        lon, lat, height = at
        gps = {1: "N" if lat >= 0 else "S", 2: parts(lat), 3: "E" if lon >= 0 else "W", 4: parts(lon)}
        exif.get_ifd(0x8825).update(gps | {5: b"\0" if height >= 0 else b"\1", 6: abs(height)})
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (40, 30)).save(path, exif=exif)


# ---------------------------------------------------------------------- what is read
def test_a_rotation_as_a_quaternion_and_back() -> None:
    rng = np.random.default_rng(1)
    for _ in range(50):
        q = rng.normal(size=4)
        q /= np.linalg.norm(q) * (1 if q[0] >= 0 else -1)
        assert quaternion(matrix(q)) == pytest.approx(q, abs=1e-9)


def test_what_colmap_writes_is_read(tmp_path: Path) -> None:
    at, seen = flight(), np.random.default_rng(2).uniform(-20, 20, (300, 3)) * [1, 1, 0.01]
    write_model(tmp_path, at, [f"{k}.jpg" for k in range(len(at))], seen)
    found = centres(tmp_path)
    assert np.array(list(found.values())) == pytest.approx(at)
    assert list(found)[3] == "3.jpg"
    assert points(tmp_path) == pytest.approx(seen)
    covered = pixel_on_ground(tmp_path)
    assert covered is not None
    assert 40 / FOCAL < covered < 75 / FOCAL
    with pytest.raises(InvalidRequest, match="could not be put together"):
        centres(tmp_path / "nothing")


def test_photos_say_where_they_were_taken(tmp_path: Path) -> None:
    places: list[Any] = [(HERE[0] + k * 1e-4, HERE[1] - k * 1e-4, 800.0 - k) for k in range(9)]
    for k, at in enumerate([*places, None, (0.0, 0.0, 0.0)]):
        write_photo(tmp_path / "round 1" / f"{k:02}.JPG", at)
    (tmp_path / "notes.txt").write_text("no photo")
    found = look_at(tmp_path)
    assert [p.name for p in found][:2] == ["round 1/00.JPG", "round 1/01.JPG"]
    assert [p.at for p in found[:9]] == [pytest.approx(at, abs=1e-6) for at in places]
    assert found[9].at is None
    assert found[10].at is None  # a camera without reception
    assert len({p.camera for p in found}) == 1
    (tmp_path / "round 1" / "00.JPG").write_bytes(b"broken")
    with pytest.raises(InvalidRequest, match="cannot be read"):
        look_at(tmp_path)


def test_too_few_photos(tmp_path: Path) -> None:
    write_photo(tmp_path / "1.jpg", None)
    with pytest.raises(InvalidRequest, match="10 or more"):
        look_at(tmp_path)


# ---------------------------------------------------------------------- the place
def test_positions_that_are_far_off_do_not_move_the_place() -> None:
    real = Similarity(3.7, TURN, np.array([5.0, -8.0, 2.0]))
    rng = np.random.default_rng(3)
    here = (flight(40) - real.shift) @ TURN / real.scale
    there = real(here) + rng.normal(0, 0.05, (40, 3))
    there[:12] += rng.uniform(20, 90, (12, 3))
    found = similarity(here, there)
    assert found is not None
    laid, off = found
    assert laid.scale == pytest.approx(3.7, rel=0.002)
    assert np.abs(laid.rotation - TURN).max() < 0.003
    assert off[12:].max() < 0.3
    assert off[:12].min() > 15
    scale, *q = (float(v) for v in laid.text().split()[:5])
    assert scale == laid.scale
    assert matrix(np.array(q)) == pytest.approx(laid.rotation)


def test_photos_on_one_line_do_not_tell_the_place() -> None:
    line = np.stack([np.arange(20.0), 2 * np.arange(20.0), np.zeros(20)], axis=-1)
    assert similarity(line, line + 5) is None
    assert similarity(flight(3), flight(3)) is None


def test_the_place_from_the_positions_of_photos() -> None:
    at = flight()
    lon, lat = Frame(*HERE).to_lonlat(at[:, 0], at[:, 1])
    photos = [Photo(f"{k}.jpg", (), (lon[k], lat[k], 700 + at[k, 2])) for k in range(len(at))]
    found = lay(photos, {f"{k}.jpg": at[k] @ TURN / 5 for k in range(len(at))})
    assert found is not None
    place, text = found
    assert place["median_m"] < 0.02
    assert place["odd"] == 0
    assert float(text.split()[0]) == pytest.approx(5, rel=1e-3)
    assert lay([Photo(p.name, (), None) for p in photos], {p.name: at[0] for p in photos}) is None


# ---------------------------------------------------------------------- the whole way
@pytest.fixture
def programs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """COLMAP and Brush, that do nothing but write what the real ones would. Returns the list of what was run."""
    ran: list[str] = []
    at = flight()
    lon, lat = Frame(*HERE).to_lonlat(at[:, 0], at[:, 1])
    names = [f"{k:02}.jpg" for k in range(len(at))]
    for name, x, y, z in zip(names, lon, lat, at[:, 2], strict=True):
        write_photo(tmp_path / "photos" / name, (float(x), float(y), 700 + float(z)))

    def run(command: list[str], **how: Any) -> subprocess.CompletedProcess[bytes]:
        what = "brush" if command[0] == "brush" else command[1]
        if what == "help":
            return subprocess.CompletedProcess(command, 0, b"COLMAP 4 (without GPU support)", b"")
        ran.append(what)
        given = dict(itertools.pairwise(command))
        seen = np.random.default_rng(5).uniform(-20, 20, (50, 3)) * [1, 1, 0]
        if what == "feature_extractor":
            assert given["--FeatureExtraction.use_gpu"] == "0"
            assert given["--ImageReader.single_camera"] == "1"
            Path(given["--database_path"]).write_bytes(b"db")
        elif what == "mapper":
            write_model(Path(given["--output_path"]) / "0", at[:3] / 5, names[:3], seen)
            write_model(Path(given["--output_path"]) / "1", at / 5, names, seen / 5)
        elif what == "model_transformer":
            assert Path(given["--input_path"]).name == "1"  # the larger one
            assert float(Path(given["--transform_path"]).read_text().split()[0]) == pytest.approx(5, rel=1e-3)
        elif what == "image_undistorter":
            write_model(Path(given["--output_path"]) / "sparse", at, names, seen)
        elif what == "brush":
            write_ply(Path(given["--export-path"]) / given["--export-name"], yard())
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(made.subprocess, "run", run)
    monkeypatch.setattr(made.shutil, "which", lambda name: None if name == "missing" else name)
    return ran


ALL = ["feature_extractor", "spatial_matcher", "mapper", "model_transformer", "image_undistorter", "brush"]


def test_every_step_is_done_once(tmp_path: Path, programs: list[str]) -> None:
    said: list[str] = []
    plan = Plan(tmp_path / "photos", tmp_path / "work", "colmap", "brush", steps=1000)
    found = make(plan, said.append)
    assert programs == ALL
    assert found.place is not None
    assert (found.place["lon"], found.place["lat"]) == pytest.approx(HERE, abs=1e-3)
    assert found.pixel == pytest.approx(60 / FOCAL, rel=0.4)
    assert "24 of 24 photos were put together" in said
    programs.clear()
    assert make(plan, said.append).file == found.file
    assert programs == []
    make(Plan(tmp_path / "photos", tmp_path / "work", "colmap", "brush", steps=2000), said.append)
    assert programs == ["brush"]


def test_a_short_training_lets_splats_grow_faster() -> None:
    def share(steps: int, start: int = 30_000) -> float:
        given = made._growth(Plan(Path(), Path(), "", "", steps=steps), start)
        assert given[3] == max(steps // 2, 200)
        return float(given[-1])

    assert share(30_000) == 0.1  # as Brush does it
    assert 0.1 < share(7000) < share(3000) < share(500) <= 1
    assert share(7000, 5_000_000) == 0.1


def test_other_photos_are_not_taken_for_the_old_ones(tmp_path: Path, programs: list[str]) -> None:
    plan = Plan(tmp_path / "photos", tmp_path / "work", "colmap", "brush")
    make(plan, lambda _: None)
    programs.clear()
    write_photo(tmp_path / "photos" / "new.jpg", (*HERE, 740.0))
    make(plan, lambda _: None)
    assert programs == ALL


def test_a_program_that_fails_is_told_and_run_again(
    tmp_path: Path, programs: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    plan, works = Plan(tmp_path / "photos", tmp_path / "work", "colmap", "brush"), made.subprocess.run

    def fails(command: list[str], **how: Any) -> Any:
        if command[1] != "mapper":
            return works(command, **how)
        how["stdout"].write(b"line 1\nthere was no memory left\n")
        return subprocess.CompletedProcess(command, 3)

    monkeypatch.setattr(made.subprocess, "run", fails)
    with pytest.raises(InvalidRequest, match="no memory left"):
        make(plan, lambda _: None)
    monkeypatch.setattr(made.subprocess, "run", works)
    programs.clear()
    make(plan, lambda _: None)
    assert programs == ALL[2:]


def test_the_command(tmp_path: Path, programs: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GRIDWRIGHT_3D_CAPTURES_DIR", str(tmp_path / "captures"))
    monkeypatch.setenv("GRIDWRIGHT_3D_TERRAIN_DIR", str(tmp_path / "terrain"))
    photos, run = str(tmp_path / "photos"), CliRunner().invoke
    get_settings.cache_clear()
    try:
        refused = run(app, ["capture", "make", photos, "--work", f"{photos}/work"])
        assert refused.exit_code == 2
        assert "must not lie in" in refused.output
        assert run(app, ["capture", "make", photos, "--colmap", "missing"]).exit_code == 2
        done = run(app, ["capture", "make", photos, "--name", "Yard"])
        assert done.exit_code == 0, done.output
        said = json.loads(done.stdout[done.stdout.index("{\n") :])
        assert said["name"] == "Yard"
        assert said["placement"]["by"] == "photos"
        assert (tmp_path / "photos-capture").is_dir()
        assert "Yard" in run(app, ["capture", "list"]).stdout
        assert run(app, ["capture", "delete", said["id"]]).exit_code == 0
    finally:
        get_settings.cache_clear()
