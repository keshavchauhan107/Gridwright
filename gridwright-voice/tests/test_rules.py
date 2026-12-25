"""The non-negotiables of .claude/CLAUDE.md, checked on the source tree."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "gridwright_voice"
MODULES = sorted(SRC.rglob("*.py"))

# Speech only: no main-app code and no language models.
FORBIDDEN = (
    "gridwright",
    "openai",
    "anthropic",
    "langchain",
    "langgraph",
    "transformers",
    "torch",
    "llama_cpp",
    "ollama",
)


def imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.name)
def test_no_main_app_or_language_model_imports(path: Path) -> None:
    bad = {name for name in imports(path) if name.split(".")[0] in FORBIDDEN}
    assert not bad, f"{path.name} imports {sorted(bad)}"


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.name)
def test_no_print_in_library_code(path: Path) -> None:
    calls = [
        node.lineno
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "print"
    ]
    assert not calls, f"print() in {path.name} at lines {calls}: log with structlog, or typer.echo in cli.py"


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.name)
def test_future_annotations_everywhere(path: Path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    if not tree.body:
        return
    has = any(
        isinstance(node, ast.ImportFrom)
        and node.module == "__future__"
        and any(a.name == "annotations" for a in node.names)
        for node in tree.body
    )
    assert has or path.name == "__init__.py", f"{path.name} lacks 'from __future__ import annotations'"
