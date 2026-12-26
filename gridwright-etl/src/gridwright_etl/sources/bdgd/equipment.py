"""Equipment library built from the BDGD: only the types the imported network uses.

Ids say what the equipment is (``13.8KV_3P_AL_185MM2_COVERED``) and two records share an id only when every
electrical value agrees; otherwise the next one gets a ``_V2`` suffix. Values the BDGD does not hold are left out,
so a study that needs them reports its assumption instead of finding an invented number here.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Any

from gridwright.domain.enums import DeviceType, EquipmentType
from gridwright.domain.equipment import Equipment, EquipmentLibrary, ParamValue
from gridwright.importers.report import ImportReport, IssueSeverity

from gridwright_etl.gis import Row, number
from gridwright_etl.sources.bdgd import codes

SOURCE = "bdgd"
#: Datasheet of the feeder exits the BDGD draws as placeholders: 185 mm2 copper, XLPE, laid in ducts.
FEEDER_EXIT = {"r1_ohm_per_km": 0.128, "x1_ohm_per_km": 0.115, "rated_current_a": 600.0}


def kv_text(kv: float) -> str:
    return f"{round(kv, 3):g}"


def _size(row: Row) -> str:
    code = codes.text(row.get("BIT_FAS_1"))
    if code in codes.SIZE_AWG:
        return codes.SIZE_AWG[code]
    mm2 = codes.SIZE_MM2.get(code)
    return f"{mm2:g}MM2" if mm2 else ""


def _is_placeholder(row: Row) -> bool:
    return not codes.text(row.get("BIT_FAS_1")).strip("0") or number(row.get("R1")) <= 0


class EquipmentCatalogue:
    """Creates library records on first use and remembers which id each utility code got."""

    def __init__(self, segcon: Iterable[Row], report: ImportReport) -> None:
        self.library = EquipmentLibrary()
        self.report = report
        self._segcon = {codes.text(r["COD_ID"]): r for r in segcon}
        self._ids: dict[tuple[Any, ...], str] = {}

    def _store(self, item: Equipment) -> str:
        """Add the record, or reuse an identical one; a different record with the same id gets a suffix."""
        base, n = item.id, 1
        while (known := self.library.get(item.type, item.id)) is not None:
            if (known.params, known.rated_current_a, known.rated_kva) == (
                item.params,
                item.rated_current_a,
                item.rated_kva,
            ):
                codes_seen = known.raw.setdefault("codes", [])
                codes_seen += [c for c in item.raw.get("codes", []) if c not in codes_seen]
                return known.id
            n += 1
            item = item.model_copy(update={"id": f"{base}_V{n}"})
        self.library.add(item)
        return item.id

    # ------------------------------------------------------------------ conductors
    def conductor(self, code: object, kv: float, underground: bool, *, exit_link: bool = False) -> str | None:
        """Library id of a conductor arrangement (SEGCON) at a voltage."""
        code = codes.text(code)
        key = ("conductor", code, kv, underground, exit_link)
        if key not in self._ids:
            item = self._conductor(code, kv, underground, exit_link)
            if item is None:
                self.report.add(
                    "CONDUCTOR_UNKNOWN",
                    IssueSeverity.WARNING,
                    "Conductor code without a record in SEGCON: the sections have no equipment",
                    code,
                )
                return None
            self._ids[key] = self._store(item)
        return self._ids[key]

    def _conductor(self, code: str, kv: float, underground: bool, exit_link: bool) -> Equipment | None:
        row = self._segcon.get(code)
        if row is None:
            return None
        kind = EquipmentType.CABLE if underground else EquipmentType.OVERHEAD_LINE
        phases = max(1, sum(bool(codes.text(row.get(f"BIT_FAS_{i}")).strip("0")) for i in (1, 2, 3)))
        prefix = f"{kv_text(kv)}KV"
        if exit_link or _is_placeholder(row):
            self.report.add(
                "FEEDER_EXIT_ASSUMED",
                IssueSeverity.WARNING,
                "The source draws the feeder exit as a placeholder: a 185 mm2 copper cable is assumed",
                code,
            )
            return Equipment(
                type=kind,
                id=f"{prefix}_3P_FEEDER_EXIT_ASSUMED",
                description="Feeder exit drawn as a placeholder in the source; assumed 185 mm2 Cu XLPE",
                rated_kv=kv,
                phases=3,
                rated_current_a=FEEDER_EXIT["rated_current_a"],
                params={
                    "r1_ohm_per_km": FEEDER_EXIT["r1_ohm_per_km"],
                    "x1_ohm_per_km": FEEDER_EXIT["x1_ohm_per_km"],
                    "assumed": True,
                },
                raw={"codes": [code]},
                source=SOURCE,
            )
        material = codes.CONDUCTOR_MATERIAL.get(codes.text(row.get("MAT_FAS_1")), "")
        cover, insulation = codes.CONDUCTOR_INSULATION.get(codes.text(row.get("ISO_FAS_1")), ("", ""))
        size = _size(row)
        per_phase = int(number(row.get("CND_FAS"), 1)) or 1
        size_text = f"{per_phase}X{size}" if per_phase > 1 and size else size
        parts = [p for p in (prefix, f"{phases}P", material, size_text, cover) if p]
        params: dict[str, ParamValue] = {
            "r1_ohm_per_km": round(number(row.get("R1")), 6),
            "x1_ohm_per_km": round(number(row.get("X1")), 6),
        }
        for name, value in (
            ("material", material),
            ("size", size),
            ("insulation", insulation),
            ("geometry", codes.CONDUCTOR_GEOMETRY.get(codes.text(row.get("GEOM_CAB")), "")),
        ):
            if value:
                params[name] = value
        if per_phase > 1:
            params["conductors_per_phase"] = per_phase
        if maximum := number(row.get("CMAX")):
            params["rating_2_a"] = maximum
        neutral = codes.text(row.get("BIT_NEU"))
        if neutral.strip("0"):
            mm2 = codes.SIZE_MM2.get(neutral)
            params["neutral_size"] = codes.SIZE_AWG.get(neutral) or (f"{mm2:g}MM2" if mm2 else neutral)
        return Equipment(
            type=kind,
            id="_".join(parts),
            description=(codes.text(row.get("DESCR")).split("//")[0].strip() or None),
            rated_kv=kv,
            phases=phases,
            rated_current_a=number(row.get("CNOM")) or None,
            params=params,
            raw={"codes": [code]},
            source=SOURCE,
        )

    # ------------------------------------------------------------------ transformers
    def distribution_transformer(self, row: Row, eq: Row | None, primary_kv: float) -> str:
        """Library id of a distribution transformer (UNTRMT with its EQTRMT record)."""
        eq = eq or {}
        single = len(codes.phase(row.get("FAS_CON_P")).conductors) == 1
        kva = number(row.get("POT_NOM"))
        secondary = number(row.get("TEN_LIN_SE")) or codes.VOLTAGE_KV.get(codes.text(eq.get("TEN_SEC")), 0.0)
        hv, lv, vector = codes.WINDINGS.get(
            codes.text(eq.get("LIG")), ("YG", "YG", "Ii") if single else ("D", "YG", "Dyn")
        )
        # A single-phase unit is wound for phase to neutral when it is connected to one phase only.
        kv = round(primary_kv / math.sqrt(3), 3) if single else primary_kv
        r, x = number(eq.get("R")), number(eq.get("XHL"))
        no_load = number(row.get("PER_FER"))
        total = number(row.get("PER_TOT"))
        params: dict[str, ParamValue] = {
            "primary_kv": kv,
            "secondary_kv": secondary,
            "hv_connection": hv,
            "lv_connection": lv,
            "vector_group": vector,
        }
        if x > 0:
            params |= {
                "z1_pct": round(math.hypot(r, x), 4),
                "r1_pct": r,
                "x1_pct": x,
                "xr_ratio": round(x / r, 3) if r else 0.0,
            }
        if no_load > 0:
            params["no_load_loss_kw"] = round(no_load / 1000, 4)
        if total > no_load > 0:
            params["load_loss_kw"] = round((total - no_load) / 1000, 4)
            # The iron and copper losses of a 500 kVA unit cannot be those of a 75 kVA one.
            if kva and (total - no_load) / (10 * kva) < 0.3:
                self.report.add(
                    "TRANSFORMER_LOSS_LOW",
                    IssueSeverity.WARNING,
                    "Transformer losses are implausibly low for the rating (kept as in the source)",
                    f"{kva:g} kVA",
                )
        return self._store(
            Equipment(
                type=EquipmentType.TRANSFORMER,
                id=f"{1 if single else 3}P_{kv_text(kv)}/{kv_text(secondary)}KV_{kva:g}KVA",
                rated_kv=kv,
                phases=1 if single else 3,
                rated_kva=kva or None,
                params=params,
                source=SOURCE,
            )
        )

    def power_transformer(
        self, primary_kv: float, secondary_kv: float, mva: float, params: dict[str, ParamValue]
    ) -> str:
        return self._store(
            Equipment(
                type=EquipmentType.TRANSFORMER,
                id=f"PT_3P_{kv_text(primary_kv)}/{kv_text(secondary_kv)}KV_{mva:g}MVA",
                rated_kv=primary_kv,
                phases=3,
                rated_kva=mva * 1000,
                params={"primary_kv": primary_kv, "secondary_kv": secondary_kv, **params},
                source=SOURCE,
            )
        )

    def infeed(self, primary_kv: float, kv: float, mva: float, params: dict[str, ParamValue]) -> str:
        """The substation transformer and the grid behind it, as seen from the medium-voltage busbar."""
        return self._store(
            Equipment(
                type=EquipmentType.SOURCE,
                id=f"{kv_text(primary_kv)}/{kv_text(kv)}KV_{mva:g}MVA",
                rated_kv=kv,
                phases=3,
                params={"capacity_mva": mva, "desired_kv": kv, **params},
                source=SOURCE,
            )
        )

    # ------------------------------------------------------------------ switchgear and shunts
    def switchgear(
        self, device: DeviceType, label: str, kv: float, holder_a: float | None, link: str = ""
    ) -> str:
        """Library id of a switching device; a fuse is rated by its link, not by its holder."""
        kind = EquipmentType.for_device(device)
        assert kind is not None
        amps, text = holder_a, ""
        params: dict[str, ParamValue] = {}
        if device is DeviceType.FUSE and (size := link_amps(link)) is not None:
            amps = size
            params = {"tcc_rating": link, "fuse_type": link[-1]}
            if holder_a:
                params["holder_a"] = holder_a
            text = f"_{link}"
        elif holder_a:
            text = f"_{holder_a:g}A"
        return self._store(
            Equipment(
                type=kind,
                id=f"{kv_text(kv)}KV_{label}{text}",
                rated_kv=kv,
                rated_current_a=amps,
                params=params,
                source=SOURCE,
            )
        )

    def capacitor(self, kv: float, phases: int, kvar: float) -> str:
        return self._store(
            Equipment(
                type=EquipmentType.SHUNT_CAPACITOR,
                id=f"{kv_text(kv)}KV_{phases}P_{kvar:g}KVAR",
                rated_kv=kv,
                phases=phases,
                params={"kvar": kvar},
                source=SOURCE,
            )
        )

    def regulator(self, kv: float, phases: int, eq: Row | None) -> str:
        eq = eq or {}
        kva = codes.APPARENT_POWER_KVA.get(codes.text(eq.get("POT_NOM")))
        amps = codes.CURRENT_A.get(codes.text(eq.get("COR_NOM")))
        text = f"_{kva:g}KVA" if kva else ""
        return self._store(
            Equipment(
                type=EquipmentType.REGULATOR,
                id=f"{kv_text(kv)}KV_{phases}P_REGULATOR{text}",
                rated_kv=round(kv / math.sqrt(3), 3),
                phases=phases,
                rated_kva=kva,
                rated_current_a=amps,
                params={"max_boost_pct": 10.0, "max_buck_pct": 10.0, "taps": 32},
                source=SOURCE,
            )
        )


def link_amps(link: str) -> float | None:
    """Rated current of a fuse link: ``6K`` -> 6, ``05H`` -> 0.5; None for a solid blade or no link."""
    if len(link) < 2 or link[-1] not in "HKT" or not link[:-1].isdigit():
        return None
    digits = link[:-1]
    return float(f"0.{digits[1:]}") if digits.startswith("0") and len(digits) > 1 else float(digits)
