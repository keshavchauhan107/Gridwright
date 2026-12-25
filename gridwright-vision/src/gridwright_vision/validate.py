"""Output checks: JSON Schema (network.schema.json) plus the references the schema cannot express."""

from __future__ import annotations

import json
from collections import Counter
from functools import cache
from importlib import resources
from typing import Any

from jsonschema import Draft202012Validator


@cache
def schema() -> dict[str, Any]:
    return json.loads(resources.files("gridwright_vision.schema").joinpath("network.schema.json").read_text(encoding="utf-8"))


def validate(network: dict[str, Any]) -> list[str]:
    errors = [
        f"{'/'.join(map(str, e.absolute_path)) or '(root)'}: {e.message}"
        for e in Draft202012Validator(schema()).iter_errors(network)
    ]
    nodes = [n["id"] for n in network.get("nodes", [])]
    node_set = set(nodes)
    errors += [f"duplicate node id {k}" for k, v in Counter(nodes).items() if v > 1]
    sections = {s["id"]: s for s in network.get("sections", [])}
    if len(sections) != len(network.get("sections", [])):
        errors.append("duplicate section id")
    for s in sections.values():
        for end in ("from_node", "to_node"):
            if s.get(end) not in node_set:
                errors.append(f"section {s['id']}: {end} {s.get(end)} is not a node")
    if network.get("head_node_id") not in node_set:
        errors.append(f"head node {network.get('head_node_id')} is not a node")
    src = network.get("source")
    if src and src.get("node_id") not in node_set:
        errors.append(f"source node {src.get('node_id')} is not a node")
    dev_keys = [(d["type"], d["id"]) for d in network.get("devices", [])]
    errors += [f"duplicate device {t} {i}" for (t, i), v in Counter(dev_keys).items() if v > 1]
    dev_ids = {d["id"] for d in network.get("devices", [])}
    for d in network.get("devices", []):
        if d.get("section_id") not in sections:
            errors.append(f"device {d['id']}: section {d.get('section_id')} does not exist")
    for ld in network.get("loads", []):
        if ld.get("device_id") not in dev_ids:
            errors.append(f"load {ld.get('customer_id')}: device {ld.get('device_id')} does not exist")
    return errors
