"""Knowledge corpus: rules, equipment, learned design practice, feeder archetypes and skills as text chunks.

Every chunk carries graph references (``refs``) that link it to the knowledge graph, which is what makes
retrieval *graph*-augmented: a hit on a rule pulls in the equipment it governs, a hit on a feeder pulls in
its substation and the equipment it uses.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from gridwright.domain.enums import DeviceType, EquipmentType
from gridwright.domain.equipment import Equipment, EquipmentLibrary
from gridwright.domain.hierarchy import Hierarchy
from gridwright.domain.network import FeederNetwork
from gridwright.knowledge.profile import feeder_metrics
from gridwright.rules.engine import RuleInfo


class Chunk(BaseModel):
    id: str
    kind: str  # rule | cim | equipment | practice | feeder | skill | substation | memory
    title: str
    text: str
    refs: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


def equipment_text(e: Equipment) -> str:
    parts = [f"{e.type.value.replace('_', ' ')} {e.id}"]
    if e.rated_kv:
        parts.append(f"{e.rated_kv:g} kV")
    if e.phases:
        parts.append(f"{e.phases}-phase" if e.phases > 1 else "single-phase")
    if e.rated_current_a:
        parts.append(f"rated {e.rated_current_a:g} A")
    if e.rated_kva:
        parts.append(f"{e.rated_kva:g} kVA")
    for key in (
        "primary_kv",
        "secondary_kv",
        "z1_pct",
        "r1_ohm_per_km",
        "x1_ohm_per_km",
        "interrupting_ka",
        "capacity_mva",
        "kvar",
        "size_mm2",
    ):
        if key in e.params:
            parts.append(f"{key.replace('_', ' ')} {e.params[key]}")
    return ", ".join(parts)


def rule_text(r: RuleInfo) -> str:
    parts = [f"Rule {r.id} ({r.severity.value}, {r.category}): {r.title}. {r.description}"]
    if r.rationale:
        parts.append(f"Why: {r.rationale}")
    if r.evidence:
        parts.append(f"Evidence: {r.evidence}")
    if r.parameters:
        parts.append("Parameters: " + ", ".join(f"{k}={v}" for k, v in r.parameters.items()) + ".")
    if r.references:
        parts.append(f"CIM classes: {', '.join(x.removeprefix('cim:') for x in r.references)}.")
    if r.sources:
        parts.append(
            "Sources: " + "; ".join(s.title + (f" ({s.clause})" if s.clause else "") for s in r.sources) + "."
        )
    if not r.enabled:
        parts.append("This rule is disabled in the active rule book.")
    return " ".join(parts)


def rule_chunks(rules: list[RuleInfo]) -> list[Chunk]:
    return [
        Chunk(
            id=f"rule:{r.id}",
            kind="rule",
            title=f"{r.id} {r.title}",
            text=rule_text(r),
            refs=[
                f"rule:{r.id}",
                f"category:{r.category}",
                *(f"etype:{t}" for t in r.equipment_types),
                *r.references,
            ],
            metadata={"severity": r.severity.value, "enabled": r.enabled},
        )
        for r in rules
    ]


USEFUL_TYPES = {
    EquipmentType.CABLE,
    EquipmentType.OVERHEAD_LINE,
    EquipmentType.TRANSFORMER,
    EquipmentType.FUSE,
    EquipmentType.BREAKER,
    EquipmentType.SWITCH,
    EquipmentType.RECLOSER,
    EquipmentType.SOURCE,
    EquipmentType.SHUNT_CAPACITOR,
    EquipmentType.REGULATOR,
    EquipmentType.SECTIONALIZER,
}


def equipment_chunks(library: EquipmentLibrary, usage: Counter[str] | None = None) -> list[Chunk]:
    usage = usage or Counter()
    chunks = []
    for e in library.items:
        if e.type not in USEFUL_TYPES or e.is_placeholder:
            continue
        used = usage.get(f"{e.type.value}:{e.id}", 0)
        text = equipment_text(e) + (f". Used {used} times in existing networks." if used else ".")
        chunks.append(
            Chunk(
                id=f"equipment:{e.type.value}:{e.id}",
                kind="equipment",
                title=e.id,
                text=text,
                refs=[f"equipment:{e.type.value}:{e.id}", f"etype:{e.type.value}"],
                metadata={"type": e.type.value, "id": e.id, "used": used},
            )
        )
    return chunks


def practice_chunks(profile: dict[str, Any]) -> list[Chunk]:
    if not profile:
        return []
    chunks: list[Chunk] = []
    typical = profile.get("typical", {})
    if typical:
        lines = [f"{role.replace('_', ' ')}: {eid}" for role, eid in typical.items() if eid]
        chunks.append(
            Chunk(
                id="practice:typical",
                kind="practice",
                title="Typical equipment choices",
                text="Utility practice learned from existing networks. " + "; ".join(lines),
                refs=[f"equipment_id:{eid}" for eid in typical.values() if eid],
            )
        )
    env = profile.get("envelope", {})
    if env:
        lines = [
            f"{k}: median {v.get('median')}, p90 {v.get('p90')}, max {v.get('max')}" for k, v in env.items()
        ]
        chunks.append(
            Chunk(
                id="practice:envelope",
                kind="practice",
                title="Feeder size envelope",
                text="Feeder metrics across existing networks. " + "; ".join(lines),
            )
        )
    patterns = profile.get("section_patterns", [])[:10]
    if patterns:
        text = "Most common device combinations on a section: " + "; ".join(
            f"{p['pattern']} ({p['count']})" for p in patterns
        )
        chunks.append(
            Chunk(id="practice:patterns", kind="practice", title="Construction patterns", text=text)
        )
    pairs = profile.get("fuse_transformer_pairs", [])[:8]
    if pairs:
        text = "Fuse and transformer pairs used together: " + "; ".join(
            f"{p['fuse']} protects {p['transformer']} ({p['count']}x)" for p in pairs
        )
        chunks.append(
            Chunk(
                id="practice:protection",
                kind="practice",
                title="Transformer protection practice",
                text=text,
                refs=["etype:fuse", "etype:transformer"],
            )
        )
    chunks.append(
        Chunk(
            id="practice:construction",
            kind="practice",
            title="How an 11 kV feeder is built",
            text=(
                "An 11 kV feeder starts at the grid substation 11 kV bus with a feeder breaker (11KV_3P_1250A), "
                "runs an underground trunk (11KV_3P_300_AL_XLPE) through ring main units (RMU) with ring-in and "
                "ring-out switches, and ends at a normally-open tie switch to a neighbouring feeder. HVDS practice: "
                "single-phase taps (6.35KV_1P_1C X 95 SQ.MM) on phases A, B, C in rotation, each with a 10 A fuse "
                "at the from-end and a 1P 25 kVA 6.35/0.24 kV transformer at the to-end feeding mixed loads. "
                "Three-phase DTs (100-1600 kVA) are teed from RMUs through a breaker or fuse and a lateral cable."
            ),
            refs=["etype:breaker", "etype:cable", "etype:switch", "etype:fuse", "etype:transformer"],
        )
    )
    return chunks


def feeder_chunk(
    net: FeederNetwork, library: EquipmentLibrary, substation: str, name: str, substation_name: str = ""
) -> Chunk:
    m = feeder_metrics(net, library)
    used: Counter[str] = Counter()
    for d in net.devices:
        if d.equipment_id and d.type is not DeviceType.SPOT_LOAD:
            used[f"{d.type.value}:{d.equipment_id}"] += 1
    top = ", ".join(f"{k.split(':', 1)[1]} x{v}" for k, v in used.most_common(6))
    one_phase = sum(
        1
        for d in net.devices_of_type(DeviceType.TRANSFORMER)
        if (e := library.get(EquipmentType.TRANSFORMER, d.equipment_id or "")) and e.phases == 1
    )
    style = (
        "HVDS single-phase" if one_phase > m["transformers"] / 2 and m["transformers"] else "three-phase DT"
    )
    text = (
        f"Feeder {net.feeder_code} {name} from substation {substation} {substation_name}: {style} design with "
        f"{m['transformers']:.0f} transformers ({m['installed_kva']:.0f} kVA installed), "
        f"{m['connected_kva']:.0f} kVA connected load, {m['length_3p_m'] / 1000:.1f} km 3-phase and "
        f"{m['length_1p_m'] / 1000:.1f} km single-phase conductor, {m['switches']:.0f} switches, "
        f"{m['open_points']:.0f} open points. Main equipment: {top}."
    )
    return Chunk(
        id=f"feeder:{net.feeder_code}",
        kind="feeder",
        title=f"{net.feeder_code} {name}",
        text=text,
        refs=[f"feeder:{net.feeder_code}", f"substation:{substation}", *(f"equipment:{k}" for k in used)],
        metadata={"feeder": net.feeder_code, "substation": substation, "style": style, **m},
    )


def hierarchy_chunks(h: Hierarchy) -> list[Chunk]:
    chunks = []
    for s in h.substations:
        feeders = h.feeders_of(s.code)
        loc = f" located at {s.location[1]:.5f} N, {s.location[0]:.5f} E" if s.location else ""
        chunks.append(
            Chunk(
                id=f"substation:{s.code}",
                kind="substation",
                title=s.name,
                text=(
                    f"Substation {s.code} {s.name} ({', '.join(s.aliases) or 'no aliases'}){loc} in sub-division "
                    f"{s.sub_division_code}, feeding {len(feeders)} feeders: "
                    + ", ".join(f"{f.code} {f.name}" for f in feeders[:30])
                ),
                refs=[f"substation:{s.code}", f"subdivision:{s.sub_division_code}"],
                metadata={"code": s.code},
            )
        )
    return chunks


def skill_chunks(skills_dir: Path) -> list[Chunk]:
    chunks = []
    for path in sorted(skills_dir.glob("*/SKILL.md")):
        text = path.read_text(encoding="utf-8")
        chunks.append(
            Chunk(
                id=f"skill:{path.parent.name}",
                kind="skill",
                title=path.parent.name,
                text=text[:4000],
                metadata={"path": str(path)},
            )
        )
    return chunks
