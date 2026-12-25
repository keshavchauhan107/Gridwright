"""Import the CYME equipment library (EQP.mdb) into :class:`EquipmentLibrary`."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from gridwright.domain.enums import EquipmentType
from gridwright.domain.equipment import Equipment, EquipmentLibrary, ParamValue
from gridwright.importers.cyme.naming import parse_voltage_kv
from gridwright.importers.cyme.report import ImportReport, IssueSeverity
from gridwright.importers.cyme.source import Row, TableSource

_PHASE_IN_ID = re.compile(r"(?:^|[_\-\s])([13])P(?:[_\-\s]|$)", re.IGNORECASE)
_DROP_RAW = frozenset({"ComponentMask", "Flags", "Favorite"})


def _num(row: Row, column: str) -> float | None:
    value = row.get(column)
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _phases_from_id(equipment_id: str) -> int | None:
    match = _PHASE_IN_ID.search(equipment_id)
    return int(match.group(1)) if match else None


@dataclass(frozen=True)
class _Spec:
    """How to read one CYMEQ* table."""

    type: EquipmentType
    rated_kv: str | None = None
    rated_current: str | None = None
    rated_kva: str | None = None
    params: dict[str, str] = field(default_factory=dict)
    phases: Callable[[Row, str], int | None] | None = None


def _cable_phases(row: Row, eid: str) -> int | None:
    level = _num(row, "LevelKV")
    if level is not None and level < 10 and "3P" not in eid.upper():
        return 1
    return _phases_from_id(eid) or 3


def _phase_type(row: Row, eid: str) -> int | None:
    phase_type = row.get("PhaseType")
    if phase_type == 1:
        return 1
    if phase_type in (2, 3):
        return 3
    return _phases_from_id(eid)


_SEQUENCE = {
    "r1_ohm_per_km": "PositiveSequenceResistance",
    "x1_ohm_per_km": "PositiveSequenceReactance",
    "r0_ohm_per_km": "ZeroSequenceResistance",
    "x0_ohm_per_km": "ZeroSequenceReactance",
    "b1_us_per_km": "PosSeqShuntSusceptance",
    "b0_us_per_km": "ZeroSequenceShuntSusceptance",
}
_SEASONAL = {
    "rating_1_a": "FirstRating",
    "rating_2_a": "SecondRating",
    "rating_3_a": "ThirdRating",
    "rating_4_a": "FourthRating",
}
_SWITCHGEAR = {
    "interrupting_ka": "InterruptingRating",
    "remote_controlled": "RemoteControlled",
    "automated": "Automated",
}

TABLE_SPECS: dict[str, _Spec] = {
    "CYMEQCABLE": _Spec(
        EquipmentType.CABLE,
        rated_kv="LevelKV",
        rated_current="NominalRating",
        params={
            **_SEQUENCE,
            **_SEASONAL,
            "withstand_a": "WithstandRating",
            "cable_type": "CableType",
            "temperature_c": "Temperature",
        },
        phases=_cable_phases,
    ),
    "CYMEQOVERHEADLINE": _Spec(
        EquipmentType.OVERHEAD_LINE,
        rated_current="NominalRating",
        params={
            **_SEQUENCE,
            **_SEASONAL,
            "phase_conductor": "PhaseConductorId",
            "neutral_conductor": "NeutralConductorId",
            "spacing": "ConductorSpacingId",
        },
        phases=lambda _row, eid: _phases_from_id(eid) or (1 if eid.upper().startswith("6.35KV") else 3),
    ),
    "CYMEQOVERHEADLINEUNBALANCED": _Spec(EquipmentType.OVERHEAD_LINE_UNBALANCED),
    "CYMEQCONDUCTOR": _Spec(
        EquipmentType.CONDUCTOR,
        rated_current="NominalRating",
        params={
            "size_mm2": "Size_mm2",
            "diameter_cm": "Diameter",
            "gmr_cm": "GMR",
            "r25_ohm_per_km": "R25",
            "r50_ohm_per_km": "R50",
            "material": "MaterialId",
            "code_word": "CodeWord",
            **_SEASONAL,
        },
    ),
    "CYMEQCABLECONDUCTOR": _Spec(
        EquipmentType.CABLE_CONDUCTOR,
        params={
            "material": "MaterialID",
            "size_mm2": "Size_mm2",
            "diameter_mm": "Diameter",
            "strands": "NumberOfStrands",
        },
    ),
    "CYMEQCABLEINSULATION": _Spec(EquipmentType.CABLE_INSULATION),
    "CYMEQCABLECONCENTRICNEUTRAL": _Spec(EquipmentType.CABLE_CONCENTRIC_NEUTRAL),
    "CYMEQOVERHEADSPACINGOFCOND": _Spec(EquipmentType.SPACING),
    "CYMEQTRANSFORMER": _Spec(
        EquipmentType.TRANSFORMER,
        rated_kva="NominalRatingKVA",
        params={
            "primary_kv": "PrimaryVoltageKVLL",
            "secondary_kv": "SecondaryVoltageKVLL",
            "z1_pct": "PosSeqImpedancePercent",
            "z0_pct": "ZeroSeqImpedancePercent",
            "xr_ratio": "XRRatio",
            "no_load_loss_kw": "NoLoadLossesKW",
            "connection": "TransformerConnection",
            "phase_shift": "PhaseShift",
            "loading_limit_1_kva": "FirstLoadingLimitKVA",
            "loading_limit_2_kva": "SecondLoadingLimitKVA",
            "insulation_type": "InsulationType",
        },
        phases=_phase_type,
    ),
    "CYMEQFUSE": _Spec(
        EquipmentType.FUSE,
        rated_kv="RatedVoltage",
        rated_current="RatedCurrent",
        params={
            "interrupting_ka": "InterruptingRating",
            "tcc_rating": "TCCRating",
            "manufacturer": "Manufacturer",
            "model": "Model",
        },
    ),
    "CYMEQBREAKER": _Spec(
        EquipmentType.BREAKER,
        rated_kv="RatedVoltage",
        rated_current="RatedCurrent",
        params={
            **_SWITCHGEAR,
            "interrupting_time_s": "InterruptingTime",
            "manufacturer": "Manufacturer",
            "model": "Model",
        },
    ),
    "CYMEQSWITCH": _Spec(
        EquipmentType.SWITCH, rated_kv="RatedVoltage", rated_current="RatedCurrent", params=dict(_SWITCHGEAR)
    ),
    "CYMEQRECLOSER": _Spec(
        EquipmentType.RECLOSER,
        rated_kv="RatedVoltage",
        rated_current="RatedCurrent",
        params={**_SWITCHGEAR, "recloser_type": "RecloserType", "model": "Model"},
    ),
    "CYMEQSECTIONALIZER": _Spec(
        EquipmentType.SECTIONALIZER,
        rated_kv="RatedVoltage",
        rated_current="RatedCurrent",
        params=dict(_SWITCHGEAR),
    ),
    "CYMEQSOURCE": _Spec(
        EquipmentType.SOURCE,
        rated_kv="NominalKVLL",
        params={
            "capacity_mva": "NominalCapacityMVA",
            "desired_kv": "DesiredKVLL",
            "r1_ohm": "FirstLevelR1",
            "x1_ohm": "FirstLevelX1",
            "r0_ohm": "FirstLevelR0",
            "x0_ohm": "FirstLevelX0",
        },
    ),
    "CYMEQSHUNTCAPACITOR": _Spec(
        EquipmentType.SHUNT_CAPACITOR,
        rated_kv="RatedVoltageKVLL",
        params={"kvar": "RatedKVAR", "losses_kw": "LossesKW"},
        phases=_phase_type,
    ),
    "CYMEQREGULATOR": _Spec(
        EquipmentType.REGULATOR,
        rated_kv="RatedKVLN",
        rated_kva="RatedKVA",
        params={"max_boost_pct": "MaximumBoost", "max_buck_pct": "MaximumBuck", "taps": "NumberOfTaps"},
        phases=_phase_type,
    ),
}


def _clean_raw(row: Row) -> dict[str, Any]:
    return {k: v for k, v in row.items() if v not in (None, "") and k not in _DROP_RAW}


def equipment_from_row(table: str, row: Row) -> Equipment | None:
    spec = TABLE_SPECS.get(table)
    equipment_id = str(row.get("EquipmentId") or "").strip()
    if spec is None or not equipment_id:
        return None
    params: dict[str, ParamValue] = {}
    for name, column in spec.params.items():
        value = row.get(column)
        if isinstance(value, bool | int | float | str) and value != "":
            params[name] = value
    rated_kv = _num(row, spec.rated_kv) if spec.rated_kv else None
    if rated_kv is None:
        rated_kv = parse_voltage_kv(equipment_id)
    if spec.type is EquipmentType.TRANSFORMER and rated_kv is None:
        rated_kv = _num(row, "PrimaryVoltageKVLL")
    phases = spec.phases(row, equipment_id) if spec.phases else _phases_from_id(equipment_id)
    comments = row.get("Comments")
    return Equipment(
        type=spec.type,
        id=equipment_id,
        description=comments if isinstance(comments, str) and comments else None,
        rated_kv=rated_kv,
        phases=phases,
        rated_current_a=_num(row, spec.rated_current) if spec.rated_current else None,
        rated_kva=_num(row, spec.rated_kva) if spec.rated_kva else None,
        params=params,
        raw=_clean_raw(row),
    )


def import_equipment(source: TableSource, report: ImportReport | None = None) -> EquipmentLibrary:
    """Read every supported CYMEQ* table into an equipment library."""
    library = EquipmentLibrary()
    available = set(source.tables())
    for table in TABLE_SPECS:
        if table not in available:
            continue
        for row in source.rows(table):
            item = equipment_from_row(table, row)
            if item is None:
                if report:
                    report.add(
                        "EQUIPMENT_WITHOUT_ID",
                        IssueSeverity.WARNING,
                        "Equipment row without an EquipmentId was skipped",
                        table,
                    )
                continue
            if report and item.key in library:
                report.add(
                    "EQUIPMENT_DUPLICATE",
                    IssueSeverity.WARNING,
                    "Duplicate equipment id; the last record wins",
                    f"{item.type}:{item.id}",
                )
            library.add(item)
    if report:
        for etype in EquipmentType:
            n = len(library.of_type(etype))
            if n:
                report.counts[f"equipment.{etype.value}"] = n
        skipped = sorted(
            t
            for t in available
            if t.startswith("CYMEQ") and t not in TABLE_SPECS and any(True for _ in source.rows(t))
        )
        for table in skipped:
            report.add(
                "EQUIPMENT_TABLE_NOT_IMPORTED",
                IssueSeverity.INFO,
                "Populated equipment table not used by Gridwright yet (kept for later phases)",
                table,
            )
    return library
