"""Design-profile extraction: learn the utility's construction practice from existing networks.

The profile feeds default rule parameters (envelopes, typical equipment, protection pairs) and gives the
agents grounded facts ("trunks are usually 13.8KV_3P_AL_185MM2_COVERED"). ``practice`` holds how the utility
builds: voltage, frequency, overhead or underground, single- or three-phase transformers, fuse sizing. It is
regenerated from data, never hand-edited.
"""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from typing import Any

from gridwright.domain.enums import DeviceLocation, DeviceType, EquipmentType
from gridwright.domain.equipment import EquipmentLibrary
from gridwright.domain.network import FeederNetwork

PROFILE_VERSION = 2
#: Fewer fuse/transformer pairs than this say nothing about how fuses are sized.
MIN_FUSE_PAIRS = 30


def _quantiles(values: list[float]) -> dict[str, float]:
    if not values:
        return {}
    ordered = sorted(values)

    def q(p: float) -> float:
        return round(ordered[min(len(ordered) - 1, int(p * len(ordered)))], 2)

    return {
        "min": round(ordered[0], 2),
        "p10": q(0.10),
        "median": round(statistics.median(ordered), 2),
        "p90": q(0.90),
        "max": round(ordered[-1], 2),
        "mean": round(statistics.fmean(ordered), 2),
    }


def _conductor_phases(
    library: EquipmentLibrary, device_type: DeviceType, equipment_id: str | None
) -> int | None:
    etype = EquipmentType.for_device(device_type)
    if etype is None or equipment_id is None:
        return None
    item = library.get(etype, equipment_id)
    return item.phases if item else None


def feeder_metrics(net: FeederNetwork, library: EquipmentLibrary) -> dict[str, float]:
    installed_kva = 0.0
    length_3p = length_1p = 0.0
    for d in net.devices:
        if d.type is DeviceType.TRANSFORMER and d.equipment_id:
            item = library.get(EquipmentType.TRANSFORMER, d.equipment_id)
            installed_kva += (item.rated_kva or 0.0) if item else 0.0
        elif d.type.is_conductor:
            phases = _conductor_phases(library, d.type, d.equipment_id)
            if phases == 1:
                length_1p += d.length_m or 0.0
            else:
                length_3p += d.length_m or 0.0
    switching = [d for d in net.devices if d.type is DeviceType.SWITCH]
    return {
        "sections": len(net.sections),
        "transformers": len(net.devices_of_type(DeviceType.TRANSFORMER)),
        "installed_kva": round(installed_kva, 1),
        "connected_kva": round(sum(ld.kva for ld in net.loads), 1),
        "length_3p_m": round(length_3p, 1),
        "length_1p_m": round(length_1p, 1),
        "switches": len(switching),
        "open_points": sum(1 for d in net.devices if d.type.is_switching and d.is_open),
        "breakers": len(net.devices_of_type(DeviceType.BREAKER)),
    }


def build_design_profile(
    networks: list[FeederNetwork], library: EquipmentLibrary, source: str = "NET.mdb"
) -> dict[str, Any]:
    per_feeder = {n.feeder_code: feeder_metrics(n, library) for n in networks}
    metric_names = next(iter(per_feeder.values())).keys() if per_feeder else []
    envelope = {m: _quantiles([v[m] for v in per_feeder.values()]) for m in metric_names}

    usage: dict[str, Counter[str]] = defaultdict(Counter)
    section_patterns: Counter[str] = Counter()
    phase_usage: dict[str, Counter[str]] = defaultdict(Counter)
    protection_pairs: Counter[tuple[str, str]] = Counter()
    consumer_classes: dict[str, list[float]] = defaultdict(list)
    first_device_after_source: Counter[str] = Counter()

    for net in networks:
        by_section: dict[str, list[Any]] = defaultdict(list)
        for d in net.devices:
            by_section[d.section_id].append(d)
            if d.equipment_id:
                usage[d.type.value][d.equipment_id] += 1
        phase_of = {s.id: s.phase for s in net.sections}
        head_sections = [s.id for s in net.sections if net.head_node_id in (s.from_node, s.to_node)]
        for sid in head_sections:
            for d in by_section.get(sid, []):
                if not d.type.is_conductor:
                    first_device_after_source[f"{d.type.value}:{d.equipment_id}"] += 1
        for sid, devices in by_section.items():
            pattern = " + ".join(sorted(f"{d.type.value}@{d.location.value}" for d in devices))
            section_patterns[pattern] += 1
            section_phase = phase_of.get(sid)
            for d in devices:
                phase_usage[d.type.value][section_phase.value if section_phase else "?"] += 1
            fuses = [d for d in devices if d.type is DeviceType.FUSE]
            dts = [d for d in devices if d.type is DeviceType.TRANSFORMER]
            for f in fuses:
                for t in dts:
                    protection_pairs[(f.equipment_id or "?", t.equipment_id or "?")] += 1
        for ld in net.loads:
            consumer_classes[ld.consumer_class].append(ld.kva)

    total_sections = sum(section_patterns.values()) or 1
    return {
        "profile_version": PROFILE_VERSION,
        "source": source,
        "feeders": len(networks),
        "envelope": envelope,
        "equipment_usage": {k: dict(v.most_common(15)) for k, v in sorted(usage.items())},
        "section_patterns": [
            {"pattern": p, "count": c, "share": round(c / total_sections, 4)}
            for p, c in section_patterns.most_common(20)
        ],
        "phase_usage": {k: dict(v) for k, v in sorted(phase_usage.items())},
        "fuse_transformer_pairs": [
            {"fuse": f, "transformer": t, "count": c} for (f, t), c in protection_pairs.most_common(15)
        ],
        "feeder_head_devices": dict(first_device_after_source.most_common(10)),
        "consumer_classes": {
            k: {"count": len(v), "total_kva": round(sum(v), 1), **_quantiles(v)}
            for k, v in sorted(consumer_classes.items())
        },
        "practice": learn_practice(networks, library),
        "typical": _typical_choices(usage, library),
        "locations": {loc.value: loc.cyme_code for loc in DeviceLocation},
        "per_feeder": per_feeder,
    }


def learn_practice(networks: list[FeederNetwork], library: EquipmentLibrary) -> dict[str, Any]:
    """How the utility builds its feeders; keys without evidence are left out."""
    out: dict[str, Any] = {}
    sources = [n.source for n in networks if n.source]
    if sources:
        out["voltage_kv"] = Counter(s.kvll for s in sources).most_common(1)[0][0]
        out["frequency_hz"] = Counter(s.frequency_hz for s in sources).most_common(1)[0][0]
    metres: Counter[str] = Counter()
    phases: Counter[int] = Counter()
    ratios: list[float] = []
    for net in networks:
        fuses: dict[str, float] = {}
        for d in net.devices:
            if d.type.is_conductor:
                metres[d.type.value] += int(d.length_m or 0)
            elif d.type is DeviceType.FUSE and d.equipment_id:
                item = library.get(EquipmentType.FUSE, d.equipment_id)
                if item and item.rated_current_a:
                    fuses[d.section_id] = item.rated_current_a
        for d in net.devices_of_type(DeviceType.TRANSFORMER):
            item = library.get(EquipmentType.TRANSFORMER, d.equipment_id or "")
            if item is None:
                continue
            phases[item.phases or 3] += 1
            current = item.primary_full_load_current_a()
            if current and d.section_id in fuses:
                ratios.append(fuses[d.section_id] / current)
    if metres:
        overhead = metres[DeviceType.OVERHEAD_LINE.value] > metres[DeviceType.CABLE.value]
        out["construction"] = "overhead" if overhead else "underground"
    if phases:
        out["dt_strategy"] = "hvds_1p" if phases[1] > phases[3] else "three_phase"
    if len(ratios) >= MIN_FUSE_PAIRS:
        ratios.sort()
        out["fuse_ratio"] = {
            "p10": round(ratios[int(0.10 * len(ratios))], 2),
            "median": round(statistics.median(ratios), 2),
            "p90": round(ratios[int(0.90 * len(ratios))], 2),
            "pairs": len(ratios),
        }
    factors = Counter(ld.power_factor_pct for n in networks for ld in n.loads)
    if factors:
        out["power_factor_pct"] = factors.most_common(1)[0][0]
    return out


def _typical_choices(usage: dict[str, Counter[str]], library: EquipmentLibrary) -> dict[str, Any]:
    """Most used non-placeholder equipment per role: the defaults the designer agent starts from."""

    def top(device_type: DeviceType, predicate: Any = None) -> str | None:
        etype = EquipmentType.for_device(device_type)
        for equipment_id, _ in usage.get(device_type.value, Counter()).most_common():
            item = library.get(etype, equipment_id) if etype else None
            if item is None or item.is_placeholder or item.params.get("assumed"):
                continue
            if predicate is None or predicate(item):
                return equipment_id
        return None

    return {
        "trunk_cable_3p": top(DeviceType.CABLE, lambda e: e.phases == 3 and (e.rated_current_a or 0) >= 300),
        "lateral_cable_3p": top(DeviceType.CABLE, lambda e: e.phases == 3),
        "tap_cable_1p": top(DeviceType.CABLE, lambda e: e.phases == 1),
        "trunk_overhead": top(
            DeviceType.OVERHEAD_LINE, lambda e: e.phases == 3 and (e.rated_current_a or 0) >= 300
        ),
        "lateral_overhead": top(
            DeviceType.OVERHEAD_LINE, lambda e: e.phases == 3 and (e.rated_current_a or 0) < 300
        ),
        "tap_overhead_1p": top(DeviceType.OVERHEAD_LINE, lambda e: e.phases == 1),
        "busbar_jumper": top(DeviceType.OVERHEAD_LINE, lambda e: "BUSBAR" in e.id)
        or top(DeviceType.OVERHEAD_LINE, lambda e: e.phases == 3 and (e.rated_current_a or 0) >= 300)
        or top(DeviceType.OVERHEAD_LINE),
        "feeder_breaker": top(DeviceType.BREAKER, lambda e: (e.rated_current_a or 0) >= 1000)
        or top(DeviceType.BREAKER),
        "rmu_switch": top(DeviceType.SWITCH),
        "dt_fuse": top(DeviceType.FUSE),
        "dt_1p": top(DeviceType.TRANSFORMER, lambda e: e.phases == 1),
        "dt_3p": top(DeviceType.TRANSFORMER, lambda e: e.phases == 3),
    }
