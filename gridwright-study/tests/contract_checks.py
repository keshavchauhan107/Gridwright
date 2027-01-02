"""Validate documents against docs/contracts. Shared by the test modules.

Import it as ``contract_checks``: pytest puts this folder on the path, whether started as ``pytest`` or
``python -m pytest``. ``tests.contract_checks`` would work with the second only.
"""

from __future__ import annotations

import json
from pathlib import Path

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = ROOT / "docs" / "contracts"


def registry() -> Registry:
    reg = Registry()
    for folder, base in (
        (CONTRACTS, "https://gridplan.local/gridwright_study/"),
        (ROOT / "schema", "https://gridplan.local/schema/"),
    ):
        for f in folder.glob("*.json"):
            doc = json.loads(f.read_text(encoding="utf-8"))
            reg = reg.with_resource(base + f.name, Resource.from_contents(doc))
    return reg


def validator(name: str) -> Draft202012Validator:
    schema = json.loads((CONTRACTS / name).read_text(encoding="utf-8"))
    return Draft202012Validator(schema, registry=registry())


def errors(v: Draft202012Validator, doc: dict) -> list[str]:
    return [f"{list(e.path)}: {e.message[:200]}" for e in v.iter_errors(doc)][:5]
