"""IEC CIM as knowledge: one chunk per CIM class, and typed graph edges between classes, rules and platform types.

Edges (``relation``):

* ``subclass_of``  cim:Breaker -> cim:ProtectedSwitch
* ``association``  cim:Terminal -> cim:ConnectivityNode (role and multiplicity in properties)
* ``maps_to``      etype:cable -> cim:ACLineSegment, level:feeder -> cim:Feeder
* ``governs``      rule:CIM-003 -> cim:ACLineSegment
"""

from __future__ import annotations

from collections import defaultdict

from gridwright.cim.mapping import CONCEPTS, HIERARCHY_CLASS
from gridwright.cim.ontology import all_attributes, ancestors, cim_classes
from gridwright.domain.enums import DeviceType
from gridwright.knowledge.corpus import Chunk
from gridwright.knowledge.repository import GraphEdge
from gridwright.rules.engine import RuleInfo

_DEVICE_TYPES = {t.value for t in DeviceType}


def _platform_ref(concept: str) -> str:
    if concept in _DEVICE_TYPES:
        return f"etype:{concept}"
    if concept in HIERARCHY_CLASS:
        return f"level:{concept}"
    return f"concept:{concept.replace(' ', '_')}"


def cim_chunks(rules: list[RuleInfo]) -> list[Chunk]:
    governed: dict[str, list[RuleInfo]] = defaultdict(list)
    for r in rules:
        for ref in r.references:
            governed[ref].append(r)
    concepts: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for concept, cls, note in CONCEPTS:
        concepts[cls].append((concept, note))

    chunks: list[Chunk] = []
    for c in cim_classes().values():
        lines = [f"CIM class {c.name} ({c.standard}, package {c.package}). {c.description}"]
        chain = ancestors(c.name)
        if len(chain) > 1:
            lines.append("Inherits from " + " -> ".join(chain[1:]) + ".")
        attrs = all_attributes(c.name)
        if attrs:
            lines.append("Attributes: " + "; ".join(f"{k}: {v}" for k, v in attrs.items()) + ".")
        if c.associations:
            lines.append(
                "Associations: "
                + "; ".join(f"{a.role} -> {a.target} [{a.multiplicity}]" for a in c.associations)
                + "."
            )
        if c.enumeration:
            lines.append("Literals: " + ", ".join(c.enumeration) + ".")
        for concept, note in concepts.get(c.name, []):
            lines.append(f"In Gridwright, {concept.replace('_', ' ')} maps to {c.name}: {note}")
        rule_list = governed.get(c.uri, [])
        if rule_list:
            lines.append("Rules: " + "; ".join(f"{r.id} {r.title}" for r in rule_list) + ".")
        chunks.append(
            Chunk(
                id=c.uri,
                kind="cim",
                title=f"CIM {c.name}",
                text=" ".join(lines),
                refs=[
                    c.uri,
                    *(f"cim:{p}" for p in chain[1:2]),
                    *(f"cim:{a.target}" for a in c.associations),
                    *(_platform_ref(concept) for concept, _ in concepts.get(c.name, [])),
                    *(f"rule:{r.id}" for r in rule_list),
                ],
                metadata={"package": c.package, "standard": c.standard, "parent": c.parent},
            )
        )
    return chunks


def cim_edges(rules: list[RuleInfo]) -> list[GraphEdge]:
    edges: list[GraphEdge] = []
    for c in cim_classes().values():
        if c.parent:
            edges.append(GraphEdge(c.uri, f"cim:{c.parent}", "subclass_of"))
        for a in c.associations:
            edges.append(
                GraphEdge(
                    c.uri, f"cim:{a.target}", "association", {"role": a.role, "multiplicity": a.multiplicity}
                )
            )
    for concept, cls, note in CONCEPTS:
        edges.append(GraphEdge(_platform_ref(concept), f"cim:{cls}", "maps_to", {"note": note}))
    for r in rules:
        for ref in r.references:
            edges.append(GraphEdge(f"rule:{r.id}", ref, "governs"))
    return edges
