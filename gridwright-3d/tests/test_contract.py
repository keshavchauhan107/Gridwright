"""The service stands on its own, and its documents say what it does."""

from __future__ import annotations

import ast
import json
import re
import runpy
from pathlib import Path

import pytest

from gridwright_3d.api import create_app
from gridwright_3d.config import PROJECT_DIR, Settings
from gridwright_3d.model import SceneRequest

MODULES = sorted((PROJECT_DIR / "src" / "gridwright_3d").rglob("*.py"))
API = (PROJECT_DIR / "docs" / "api.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.name)
def test_nothing_of_the_app_is_imported(path: Path) -> None:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    assert "gridwright" not in {name.split(".")[0] for name in names}


def test_the_contract_is_up_to_date() -> None:
    tool = runpy.run_path(str(PROJECT_DIR / "tools" / "contracts.py"))
    assert tool["FILE"].read_text(encoding="utf-8") == tool["content"](), "run: uv run python tools/contracts.py"


def test_the_smallest_request_of_the_documents_is_valid() -> None:
    example = next(block for block in re.findall(r"```json\n(.*?)```", API, re.S) if '"networks"' in block)
    request = SceneRequest.model_validate(json.loads(example))
    assert [len(n.sections) for n in request.networks] == [1]


def test_every_endpoint_is_in_the_documents(settings: Settings) -> None:
    paths = create_app(settings, inline=True).openapi()["paths"]
    assert len(paths) > 10
    for path in paths:
        short = path.replace("{scene_id}", "{id}").replace("{element_id}", "{id}").removeprefix("/v1/scenes/{id}")
        assert short in API or path in API, path


def test_every_setting_is_in_the_documents() -> None:
    example = (PROJECT_DIR / ".env.example").read_text(encoding="utf-8")
    for name in Settings.model_fields:
        variable = f"GRIDWRIGHT_3D_{name.upper()}"
        assert f"`{variable}`" in API, variable
        assert re.search(rf"^(# )?{variable}=", example, re.M), variable
    known = set(re.findall(r"^(?:# )?(GRIDWRIGHT_3D_\w+)=", example, re.M))
    assert known == {f"GRIDWRIGHT_3D_{name.upper()}" for name in Settings.model_fields}
