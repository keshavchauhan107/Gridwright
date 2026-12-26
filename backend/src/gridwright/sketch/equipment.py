"""Match ratings written on a sketch to equipment-library items (docs/sld-sketch-import.md, step 4).

* A rating written on the drawing that identifies exactly one library item gives a ``read`` equipment id.
* Otherwise the closest item (or the utility's typical item when nothing is written) is a ``suggested`` id with
  its reason; the planner accepts or changes it during review.
* Values that cannot be derived (conductor lengths, load kVA) are never suggested: they stay ``missing``.
* Attributes the planner entered (``user``) or that were read are never overwritten.
"""

from __future__ import annotations

import re

from gridwright.design.builder import FALLBACK_DEFAULTS
from gridwright.domain.enums import EquipmentType
from gridwright.domain.equipment import Equipment, EquipmentLibrary
from gridwright.sketch.catalogue import Catalogue
from gridwright.sketch.ir import Attribute, AttrStatus, IrEquipment, SketchIR

PLATFORM_EQUIPMENT: dict[str, tuple[EquipmentType, str | None]] = {
    "breaker": (EquipmentType.BREAKER, "feeder_breaker"),
    "switch": (EquipmentType.SWITCH, "rmu_switch"),
    "rmu": (EquipmentType.SWITCH, "rmu_switch"),
    "fuse": (EquipmentType.FUSE, "dt_fuse"),
    "recloser": (EquipmentType.RECLOSER, None),
    "sectionalizer": (EquipmentType.SECTIONALIZER, None),
    "transformer": (EquipmentType.TRANSFORMER, "dt_3p"),
    "cable": (EquipmentType.CABLE, "trunk_cable_3p"),
    "overhead_line": (EquipmentType.OVERHEAD_LINE, "trunk_overhead"),
    "shunt_capacitor": (EquipmentType.SHUNT_CAPACITOR, None),
}


def _suggest(value: str, reason: str, confidence: float = 0.6) -> Attribute:
    return Attribute(value=value, status=AttrStatus.SUGGESTED, reason=reason, confidence=confidence)


def _read(value: str, reason: str) -> Attribute:
    return Attribute(value=value, status=AttrStatus.READ, reason=reason, confidence=0.9)


def _missing(reason: str) -> Attribute:
    return Attribute(value=None, status=AttrStatus.MISSING, reason=reason, confidence=0.0)


def _usable(library: EquipmentLibrary, etype: EquipmentType) -> list[Equipment]:
    return [e for e in library.of_type(etype) if not e.is_placeholder]


def _typical(
    library: EquipmentLibrary, etype: EquipmentType, key: str | None, defaults: dict[str, str]
) -> Equipment | None:
    if key:
        for candidate in (defaults.get(key), FALLBACK_DEFAULTS.get(key)):
            if candidate and (item := library.get(etype, candidate)) is not None:
                return item
    options = _usable(library, etype)
    return options[0] if options else None


def _match_transformer(eq: IrEquipment, items: list[Equipment]) -> tuple[Equipment, bool] | None:
    kva = eq.attr("kva")
    if not isinstance(kva, int | float) or not items:
        return None
    phases = eq.attr("phases")
    if phases is None:
        kv, kv2 = eq.attr("kv"), eq.attr("kv_secondary")
        if (isinstance(kv, int | float) and abs(kv - 6.35) < 0.5) or (
            isinstance(kv2, int | float) and kv2 < 0.3
        ):
            phases = 1
        elif isinstance(kv, int | float) and kv >= 10:  # 11 kV line-to-line primary: a 3-phase DT
            phases = 3
    pool = [e for e in items if e.rated_kva and (phases is None or e.phases == phases)] or [
        e for e in items if e.rated_kva
    ]
    if not pool:
        return None
    exact = [e for e in pool if abs((e.rated_kva or 0) - kva) < 1e-6]
    if len(exact) == 1:
        return exact[0], True
    if exact:  # several items of that kVA (e.g. 1P and 3P): prefer 3-phase above 25 kVA
        return sorted(exact, key=lambda e: (e.phases != (1 if kva <= 25 else 3), e.id))[0], False
    return min(pool, key=lambda e: (abs((e.rated_kva or 0) - kva), e.id)), False


def _match_conductor(eq: IrEquipment, items: list[Equipment]) -> tuple[Equipment, bool] | None:
    """Cable or line whose library id names the written cross-section and/or material."""
    size, material, phases = eq.attr("size_sqmm"), eq.attr("material"), eq.attr("phases")
    has_size = isinstance(size, int | float)
    has_material = isinstance(material, str)
    if not (has_size or has_material):
        return None
    scored: list[tuple[int, Equipment]] = []
    for e in items:
        text = e.id.upper()
        score = 0
        if has_size:
            if not re.search(rf"(?<![\d.]){size:g}(?![\d.])", text):
                continue
            score += 2
        if has_material and material in text:
            score += 1
        elif not has_size:
            continue
        if phases is not None and e.phases is not None:
            score += 1 if e.phases == phases else -2
        scored.append((score, e))
    if not scored:
        return None
    top = max(score for score, _ in scored)
    best = sorted((e for score, e in scored if score == top), key=lambda e: e.id)
    return best[0], len(best) == 1


def _match_rated(eq: IrEquipment, items: list[Equipment]) -> tuple[Equipment, bool] | None:
    amps = eq.attr("rated_a")
    if not isinstance(amps, int | float) or not items:
        return None
    rated = [e for e in items if e.rated_current_a]
    exact = [e for e in rated if abs((e.rated_current_a or 0) - amps) < 1e-6]
    if exact:
        return sorted(exact, key=lambda e: e.id)[0], len(exact) == 1
    above = [e for e in rated if (e.rated_current_a or 0) >= amps]
    if above:
        return min(above, key=lambda e: ((e.rated_current_a or 0), e.id)), False
    return None


def _primary_suits(item: Equipment, feeder_kv: float) -> bool:
    """Primary voltage within 10 % of the feeder's line voltage (or its phase voltage for single-phase items)."""
    kv = item.params.get("primary_kv")
    if not isinstance(kv, int | float) or kv <= 0:
        return True  # unknown: not excluded
    expected = (feeder_kv, feeder_kv / 3**0.5) if item.phases == 1 else (feeder_kv,)
    return any(abs(kv - e) / e <= 0.1 for e in expected)


MAX_RATING_MISMATCH = 0.25  # a library item more than 25 % off the written rating is not suggested


def _too_far(eq: IrEquipment, item: Equipment, platform: str) -> bool:
    """The closest item differs too much from what is written (e.g. a 25 kVA DT for '250 kVA')."""
    if platform == "transformer":
        written, rated = eq.attr("kva"), item.rated_kva
    elif platform in PLATFORM_EQUIPMENT and platform not in ("cable", "overhead_line"):
        written, rated = eq.attr("rated_a"), item.rated_current_a
        if isinstance(written, int | float) and isinstance(rated, int | float) and rated >= written:
            return rated > written * 4  # a larger switch is safe; an absurdly larger one is not a match
    else:
        return False
    if not isinstance(written, int | float) or not isinstance(rated, int | float) or written <= 0:
        return False
    return abs(rated - written) / written > MAX_RATING_MISMATCH


def enrich_equipment(
    eq: IrEquipment,
    library: EquipmentLibrary,
    catalogue: Catalogue,
    defaults: dict[str, str],
    voltage_kv: float | None,
    *,
    assume: bool = False,
    nominal_kv: float = 11.0,
) -> None:
    """(Re)compute the derived attributes of one equipment; read and user values are left alone.

    ``assume`` (auto-complete): suggest the closest library item even when it is far from the written rating.
    ``nominal_kv``: the utility's feeder voltage, suggested for a source when the sheet names none.
    """
    sym = catalogue.get(eq.symbol)
    if sym is None:
        return
    current = eq.attributes.get("equipment_id")
    replaceable = current is None or current.status in (AttrStatus.SUGGESTED, AttrStatus.MISSING)
    if sym.platform in PLATFORM_EQUIPMENT and replaceable:
        etype, default_key = PLATFORM_EQUIPMENT[sym.platform]
        items = _usable(library, etype)
        match = None
        if sym.platform == "transformer" and voltage_kv:
            suited = [e for e in items if _primary_suits(e, voltage_kv)]
            if suited:
                items = suited
            elif assume:
                eq.attributes["equipment_id"] = _missing(
                    f"the library has no transformer for a {voltage_kv:g} kV feeder"
                )
                return
        if sym.platform == "transformer":
            match = _match_transformer(eq, items)
            written = f"{eq.attr('kva'):g} kVA" if isinstance(eq.attr("kva"), int | float) else None
        elif sym.platform in ("cable", "overhead_line"):
            match = _match_conductor(eq, items)
            written = " ".join(str(v) for v in (eq.attr("size_sqmm"), eq.attr("material")) if v) or None
        else:
            match = _match_rated(eq, items)
            written = f"{eq.attr('rated_a'):g} A" if isinstance(eq.attr("rated_a"), int | float) else None
        far = match is not None and _too_far(eq, match[0], sym.platform)
        if match is not None and far and assume:
            eq.attributes["equipment_id"] = _suggest(
                match[0].id, f"closest library item to '{written}', although it differs (auto-complete)", 0.3
            )
        elif match is not None and far:
            eq.attributes["equipment_id"] = _missing(
                f"no library item close to '{written}' (closest: {match[0].id}); choose one"
            )
        elif match is not None:
            item, unique = match
            eq.attributes["equipment_id"] = (
                _read(item.id, f"only library item matching '{written}'")
                if unique
                else _suggest(item.id, f"closest library item to '{written}'", 0.75)
            )
        elif (typical := _typical(library, etype, default_key, defaults)) is not None:
            reason = (
                "typical utility equipment; no rating written"
                if not written
                else f"no library item matches '{written}'; typical item"
            )
            eq.attributes["equipment_id"] = _suggest(typical.id, reason, 0.5)
        else:
            eq.attributes["equipment_id"] = _missing(f"the library has no {etype.value} equipment")
    if sym.platform == "source" and not _settled_or_read(eq, "kv"):
        kv = voltage_kv or nominal_kv
        eq.attributes["kv"] = Attribute(
            value=kv, unit="kV", status=AttrStatus.SUGGESTED, confidence=0.6,
            reason="feeder voltage written on the sheet" if voltage_kv else f"nominal {nominal_kv:g} kV feeder",
        )  # fmt: skip
    for key in sym.required:
        if key == "equipment_id" or key in eq.attributes:
            continue
        reason = {
            "length_m": "write the length of this line or cable",
            "kva": "write the load (kVA or kW)",
            "kv": "write the voltage",
        }.get(key, f"{key} is required")
        eq.attributes[key] = _missing(reason)


def _settled_or_read(eq: IrEquipment, key: str) -> bool:
    a = eq.attributes.get(key)
    return a is not None and a.known and a.status in (AttrStatus.READ, AttrStatus.USER)


def enrich(
    ir: SketchIR,
    library: EquipmentLibrary,
    catalogue: Catalogue,
    defaults: dict[str, str] | None = None,
    nominal_kv: float = 11.0,
) -> SketchIR:
    for eq in ir.equipment:
        enrich_equipment(eq, library, catalogue, defaults or {}, ir.meta.voltage_kv, nominal_kv=nominal_kv)
    return ir
