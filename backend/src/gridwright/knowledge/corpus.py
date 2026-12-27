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
    if practice := profile.get("practice"):
        chunks.append(
            Chunk(
                id="practice:construction",
                kind="practice",
                title="How a feeder is built",
                text=_construction_text(practice, typical),
                refs=["etype:breaker", "etype:cable", "etype:switch", "etype:fuse", "etype:transformer"],
            )
        )
    return chunks


def _construction_text(practice: dict[str, Any], typical: dict[str, Any]) -> str:
    overhead = practice.get("construction") == "overhead"
    one_phase = practice.get("dt_strategy") == "hvds_1p"
    trunk = typical.get("trunk_overhead" if overhead else "trunk_cable_3p")
    parts = [f"Feeders run at {practice['voltage_kv']:g} kV" if practice.get("voltage_kv") else "Feeders run"]
    if practice.get("frequency_hz"):
        parts.append(f"and {practice['frequency_hz']:g} Hz")
    parts.append(f"with mostly {'overhead lines' if overhead else 'underground cables'}")
    text = " ".join(parts) + (f" (trunk {trunk})." if trunk else ".")
    text += " A feeder starts at the substation bus with a breaker"
    text += f" ({typical['feeder_breaker']})" if typical.get("feeder_breaker") else ""
    text += " and can end at a normally-open tie switch to a neighbouring feeder."
    unit = typical.get("dt_1p" if one_phase else "dt_3p")
    text += f" Most distribution transformers are {'single' if one_phase else 'three'}-phase"
    text += f" (typically {unit})." if unit else "."
    if ratio := practice.get("fuse_ratio"):
        text += (
            f" Transformer fuses are rated {ratio['median']:g} times the full-load current at the median "
            f"({ratio['p10']:g} to {ratio['p90']:g} for most of {ratio['pairs']})."
        )
    if practice.get("power_factor_pct"):
        text += f" Loads are modelled at a power factor of {practice['power_factor_pct']:g} %."
    return text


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
                    f"Substation {s.code} {s.name} ({', '.join(s.aliases) or 'no aliases'}){loc} in sub-region "
                    f"{s.sub_region_code}, feeding {len(feeders)} feeders: "
                    + ", ".join(f"{f.code} {f.name}" for f in feeders[:30])
                ),
                refs=[f"substation:{s.code}", f"sub_region:{s.sub_region_code}"],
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
