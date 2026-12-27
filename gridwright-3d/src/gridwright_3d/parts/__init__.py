"""The parts scenes are built from, made in their real size (README.md, "Parts").

Every part is a function of its sizes and returns a :class:`Part`: its shape seen from near and from far, and named
points where conductors attach. Parts look along x: x is outward from the pole or along the line, y left, z up.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, NamedTuple

from gridwright_3d.mesh import Builder, Mesh, Vec

# Colours (sRGB): muted and natural, so that phase and study colours stand out.
CONCRETE, CONCRETE_DARK = "#b8b5ac", "#99968d"
WOOD, STEEL, STEEL_DARK = "#8a6d4d", "#a7aeb3", "#6d757b"
POLYMER, PORCELAIN, GLAZE, GLASS = "#7f8a94", "#6f3f2b", "#c9c2b4", "#8fb5a8"
TANK, TANK_DARK, LID = "#a4adab", "#8b9593", "#939d9b"
ALUMINIUM, COPPER, BLACK = "#c4c9cd", "#b0703d", "#26292d"
CABINET, FIBRE = "#c9cdca", "#c8b283"
OPEN, CLOSED = "#2f9e44", "#d9480f"  # position indicators of switches


class Post(NamedTuple):
    """A pole seen from far: an upright line of its average width, which a viewer can draw without flicker."""

    height: float
    width: float
    surface: str  # scene.SURFACES


@dataclass(frozen=True)
class Part:
    near: Mesh
    far: Mesh | Post | None = None
    points: dict[str, Vec] = field(default_factory=dict)


Maker = Callable[..., tuple[Builder, Builder | Post | None, dict[str, Vec]]]
_MAKERS: dict[str, Maker] = {}


def part(maker: Maker) -> Maker:
    """Registers a function that draws a part under its own name."""
    _MAKERS[maker.__name__] = maker
    return maker


@lru_cache(maxsize=1024)
def get_part(name: str, *sizes: Any) -> Part:
    near, far, points = _MAKERS[name](*sizes)
    return Part(near.build(), far.build() if isinstance(far, Builder) else far, points)


def part_names() -> list[str]:
    return sorted(_MAKERS)


from gridwright_3d.parts import equipment, lines, poles, street, towers, yard  # noqa: E402, F401  (they register their parts)
