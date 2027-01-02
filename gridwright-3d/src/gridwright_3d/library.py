"""Where the shapes come from: the project's own parts and published models, with author and licence."""

from __future__ import annotations

from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from gridwright_3d.config import Settings
from gridwright_3d.mesh import Mesh
from gridwright_3d.parts import get_part, part_names
from gridwright_3d.rules import Rules

ACCEPTED = {"CC0-1.0", "CC-BY-4.0", "own"}


@lru_cache(maxsize=4)
def load_library(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data


def problems(library: dict[str, Any]) -> list[str]:
    """What keeps the library from being passed on: unknown parts, missing authors, licences that forbid it."""
    found = [f"{n}: not in the library" for n in part_names() if n not in library["parts"]]
    found += [f"{n}: there is no such part" for n in library["parts"] if n not in part_names()]
    for name, entry in library["parts"].items():
        licence = entry.get("licence", "own")
        if licence not in ACCEPTED:
            found.append(f"{name}: licence {licence} is not accepted")
        if licence != "own":
            found += [f"{name}: {key} is missing" for key in ("author", "url", "retrieved") if not entry.get(key)]
    return found


def assets(library: dict[str, Any]) -> list[dict[str, Any]]:
    """The parts with an example of each, and how detailed they are."""
    found = []
    for name, entry in library["parts"].items():
        part = get_part(name, *entry["example"])
        far = part.far.triangles if isinstance(part.far, Mesh) else None
        item = {k: v for k, v in entry.items() if k != "example"}
        found.append({"name": name, "licence": "own"} | item | {"triangles": part.near.triangles, "triangles_far": far})
    return found


def credits(
    settings: Settings, rules: Rules, *, terrain: bool, captures: Iterable[dict[str, Any]] = ()
) -> list[dict[str, Any]]:
    """Everything that has to be named beside a scene."""
    found: list[dict[str, Any]] = []
    if terrain:
        found.append({"what": "Ground elevation", "text": settings.terrain_credit})
    if settings.surroundings_url:
        found.append({"what": "Buildings and streets", "text": settings.surroundings_credit})
    for capture in captures:
        if capture.get("credit") or capture.get("licence"):
            text = " ".join(filter(None, (capture["name"], capture["credit"], capture["licence"])))
            found.append({"what": "Photos", "text": text} | ({"url": u} if (u := capture.get("source_url")) else {}))
    for entry in load_library(settings.library_file)["parts"].values():
        if entry.get("licence", "own") != "own":
            text = f"{entry['title']} by {entry['author']}, {entry['licence']}"
            found.append({"what": "3D model", "text": text, "url": entry["url"]})
    for source in rules.sources.values():
        found.append({"what": "Dimensions", "text": f"{source['title']} ({source['publisher']})", "url": source["url"]})
    return found
