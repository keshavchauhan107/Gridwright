"""The parts can be drawn, are light enough, and may be passed on."""

from __future__ import annotations

import copy
from typing import Any

import numpy as np
import pytest

from gridwright_3d.config import PROJECT_DIR
from gridwright_3d.library import load_library, problems
from gridwright_3d.mesh import Builder, Mesh
from gridwright_3d.parts import Post, get_part
from gridwright_3d.parts.equipment import lettering

LIBRARY = load_library(PROJECT_DIR / "assets" / "library.yaml")
EXAMPLES = {name: entry["example"] for name, entry in LIBRARY["parts"].items()}


def test_every_part_has_an_entry_with_an_accepted_licence() -> None:
    assert problems(LIBRARY) == []


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"licence": "CC-BY-NC-4.0"}, "licence CC-BY-NC-4.0 is not accepted"),
        ({"licence": "CC-BY-4.0", "url": "https://example.org"}, "author is missing"),
    ],
)
def test_a_part_without_rights_or_author_is_found(change: dict[str, Any], expected: str) -> None:
    library = copy.deepcopy(LIBRARY)
    library["parts"]["cutout"] |= change
    assert any(expected in p for p in problems(library))


def test_a_part_without_an_entry_is_found() -> None:
    library = copy.deepcopy(LIBRARY)
    del library["parts"]["cutout"]
    assert problems(library) == ["cutout: not in the library"]


@pytest.mark.parametrize("name", EXAMPLES)
def test_shape(name: str) -> None:
    part = get_part(name, *EXAMPLES[name])
    check_mesh(part.near, limit=5000)
    if isinstance(part.far, Mesh):
        check_mesh(part.far, limit=500)
    elif isinstance(part.far, Post):
        assert part.far.height > 1
        assert 0.05 < part.far.width < 1.5
    for point in part.points.values():  # connections are made on or near the part, not in the air
        low, high = part.near.positions.min(axis=0), part.near.positions.max(axis=0)
        assert np.all(np.array(point) >= low - 0.35)
        assert np.all(np.array(point) <= high + 0.35)


def check_mesh(mesh: Mesh, limit: int) -> None:
    assert 0 < mesh.triangles <= limit
    assert np.isfinite(mesh.positions).all()
    assert np.allclose(np.linalg.norm(mesh.normals, axis=1), 1, atol=1e-3)
    a, b, c = (mesh.positions[mesh.indices[k::3]].astype(float) for k in range(3))
    face = np.cross(b - a, c - a)
    area = np.linalg.norm(face, axis=1)
    lit = mesh.normals[mesh.indices[0::3]] + mesh.normals[mesh.indices[1::3]] + mesh.normals[mesh.indices[2::3]]
    solid = area > 1e-9
    # Counter-clockwise from outside: else a viewer leaves the front away and shows the back
    assert np.all(np.einsum("ij,ij->i", face, lit)[solid] > 0)


def test_lettering_is_not_mirrored() -> None:
    """Who looks at a face from outside has its +y on the right, where the upright stroke of a 7 is."""
    b = Builder()
    lettering(b, "7", (0.0, 0.0, 0.0), height=1.0)
    corners = b.build().positions
    below_the_bar = corners[corners[:, 2] < 0.4]
    assert below_the_bar[:, 1].min() > 0.1
