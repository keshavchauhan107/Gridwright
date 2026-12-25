"""Equipment datasheets (CIM AssetInfo) derived from the attributes of the exported terminals.

The export carries ratings and impedances per equipment instance, not a catalogue. Instances with identical
parameters share one library entry whose id spells out the parameters, e.g. ``CIM-OH-280A-R0.7084-X0.5032-3P``.
"""

from __future__ import annotations

from gridwright.domain.enums import EquipmentType
from gridwright.domain.equipment import Equipment, EquipmentLibrary, ParamValue
from gridwright.importers.cim.source import TerminalRow, phases

SOURCE = "cim"


def _phase_count(value: str | None) -> int | None:
    p = phases(value)
    return len(p) if p else None


def _clean(params: dict[str, ParamValue | None]) -> dict[str, ParamValue]:
    return {k: v for k, v in params.items() if v is not None}


def _amps(row: TerminalRow, column: str) -> float | None:
    ka = row.num(column)
    return round(ka * 1000, 1) if ka is not None else None


class EquipmentCatalogue:
    """Collects the distinct datasheets of an import."""

    def __init__(self) -> None:
        self.library = EquipmentLibrary()

    def _add(self, item: Equipment) -> str:
        if self.library.get(item.type, item.id) is None:
            self.library.add(item)
        return item.id

    def line(self, row: TerminalRow, etype: EquipmentType) -> str:
        r1, x1 = row.num("aclinesegment_r_value_ohm_per_km"), row.num("aclinesegment_x_value_ohm_per_km")
        amps = _amps(row, "aclinesegment_ratedcurrent_value_ka")
        n = _phase_count(row.get("line_connected_phase")) or 3
        tag = "UG" if etype is EquipmentType.CABLE else "OH"
        eid = f"CIM-{tag}-{amps or 0:g}A-R{r1 or 0:.4f}-X{x1 or 0:.4f}-{n}P"
        return self._add(
            Equipment(
                type=etype,
                id=eid,
                description=f"{'Underground cable' if tag == 'UG' else 'Overhead line'} from the CIM export",
                phases=n,
                rated_current_a=amps,
                params=_clean(
                    {
                        "r1_ohm_per_km": r1,
                        "x1_ohm_per_km": x1,
                        "r0_ohm_per_km": row.num("aclinesegment_r0_value_ohm_per_km"),
                        "x0_ohm_per_km": row.num("aclinesegment_x0_value_ohm_per_km"),
                        "c1_nf_per_km": row.num("aclinesegment_c_nf_value_ohm_per_km"),
                        "c0_nf_per_km": row.num("aclinesegment_c0_nf_value_ohm_per_km"),
                        "model": row.get("line_model_type"),
                    }
                ),
                source=SOURCE,
            )
        )

    def transformer(self, row: TerminalRow) -> str:
        kva = round((row.num("xfrmrassetinfo_normalmva") or 0) * 1000, 3)
        hv, lv = row.num("xfrmrassetinfo_highsideu_value"), row.num("xfrmrassetinfo_lowsideu_value")
        n = _phase_count(row.get("xfrmr_connected_phase")) or 3
        group = row.get("xfrmr_vector_group") or ""
        eid = f"CIM-XF-{kva:g}KVA-{hv or 0:g}/{(lv or 0) * 1000:g}V-{n}P{('-' + group) if group else ''}"
        return self._add(
            Equipment(
                type=EquipmentType.TRANSFORMER,
                id=eid,
                description=f"{kva:g} kVA {n}-phase distribution transformer from the CIM export",
                rated_kv=hv,
                phases=n,
                rated_kva=kva or None,
                params=_clean(
                    {
                        "primary_kv": hv,
                        "secondary_kv": lv,
                        "z1_pct": row.num("xfrmropinfo_vsc"),
                        "r1_pct": row.num("xfrmropinfo_vscr"),
                        "z0_pct": row.num("xfrmreend_z0_value"),
                        "xr_ratio": row.num("xfrmreend_x1r1_ratio"),
                        "phase_shift": row.num("xfrmr_shift_degree"),
                        "vector_group": group or None,
                        "hv_connection": row.get("xfrmr_hv_connection_type"),
                        "lv_connection": row.get("xfrmr_lv_connection_type"),
                    }
                ),
                source=SOURCE,
            )
        )

    def switchgear(self, row: TerminalRow, etype: EquipmentType, default_a: float | None = None) -> str:
        amps = _amps(row, "switch_ratedcurrent_value") or default_a
        n = _phase_count(row.get("switch_connected_phase")) or 3
        tag = {
            EquipmentType.FUSE: "FU",
            EquipmentType.RECLOSER: "RC",
            EquipmentType.BREAKER: "BRK",
            EquipmentType.REGULATOR: "REG",
        }.get(etype, "SW")
        eid = f"CIM-{tag}-{amps or 0:g}A-{n}P"
        return self._add(
            Equipment(
                type=etype,
                id=eid,
                description=f"{etype.value.replace('_', ' ')} from the CIM export",
                phases=n,
                rated_current_a=amps,
                params=_clean({"switch_type": row.get("switch_type")}),
                source=SOURCE,
            )
        )

    def regulator(self, row: TerminalRow, kv: float) -> str:
        amps = _amps(row, "switch_ratedcurrent_value")
        return self._add(
            Equipment(
                type=EquipmentType.REGULATOR,
                id=f"CIM-REG-{amps or 0:g}A-{kv:g}KV",
                description="Line voltage regulator (1:1 with a ratio tap changer) from the CIM export",
                rated_kv=kv,
                phases=3,
                rated_current_a=amps,
                params={"primary_kv": kv, "secondary_kv": kv},
                source=SOURCE,
            )
        )

    def capacitor(self, row: TerminalRow) -> str:
        kvar = round((row.num("capacitorbankassetinfo_assetinfodetail_rating_mvar") or 0) * 1000, 1)
        kv = row.num("shunt_vn_kv")
        eid = f"CIM-CAP-{kvar:g}KVAR-{kv or 0:g}KV"
        return self._add(
            Equipment(
                type=EquipmentType.SHUNT_CAPACITOR,
                id=eid,
                description="Capacitor bank from the CIM export",
                rated_kv=kv,
                phases=_phase_count(row.get("shunt_connected_phase")) or 3,
                params=_clean({"kvar": kvar, "connection": row.get("shunt_connection_type")}),
                source=SOURCE,
            )
        )

    def source(self, row: TerminalRow, kv: float) -> str:
        return self._add(
            Equipment(
                type=EquipmentType.SOURCE,
                id=f"CIM-SRC-{kv:g}KV",
                description="External grid equivalent at the circuit head (CIM export)",
                rated_kv=kv,
                phases=3,
                params=_clean({"short_circuit_mva": row.num("externalgrid_sc_mva")}),
                source=SOURCE,
            )
        )
