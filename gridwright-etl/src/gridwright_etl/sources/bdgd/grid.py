"""The grid around the feeders: hierarchy, substations, high-voltage lines, low-voltage network and structures."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from typing import Any

from gridwright.domain.enums import DeviceType, SwitchState
from gridwright.domain.equipment import ParamValue
from gridwright.domain.geometry import haversine_m
from gridwright.domain.grid import (
    HvLine,
    HvSegment,
    LvSegment,
    PowerTransformer,
    Structure,
    StructureKind,
    SubstationEquipment,
    SubstationEquipmentKind,
)
from gridwright.domain.hierarchy import Substation
from gridwright.domain.network import SourceImpedance
from gridwright.importers.report import ImportReport, IssueSeverity

from gridwright_etl.gis import Point, Row, number
from gridwright_etl.sources.bdgd import codes
from gridwright_etl.sources.bdgd.equipment import EquipmentCatalogue
from gridwright_etl.sources.bdgd.network import switch_type

#: Not in the BDGD: typical short-circuit reactance of a 138 kV class transformer, on its natural cooling rating.
TRANSFORMER_X_PCT = 12.0
#: Not in the BDGD: short-circuit power of the high-voltage grid at the substation.
GRID_FAULT_MVA = 5000.0
#: A line that ends this close to a substation's fence is taken to enter it.
SUBSTATION_REACH_M = 50.0


def inside(point: Point, ring: list[Point]) -> bool:
    x, y = point
    hit = False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1], strict=True):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            hit = not hit
    return hit


def centroid(ring: list[Point]) -> Point:
    """Centre of a polygon; computed about its first point, which keeps the digits of small polygons."""
    x0, y0 = ring[0]
    area = cx = cy = 0.0
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1], strict=True):
        ax, ay, bx, by = x1 - x0, y1 - y0, x2 - x0, y2 - y0
        cross = ax * by - bx * ay
        area += cross
        cx += (ax + bx) * cross
        cy += (ay + by) * cross
    if not area:
        return (sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring))
    return (round(x0 + cx / (3 * area), 7), round(y0 + cy / (3 * area), 7))


def distance_to_ring_m(point: Point, ring: list[Point]) -> float:
    """Metres from a point to a polygon (0 inside), on a local plane."""
    if inside(point, ring):
        return 0.0
    kx, ky = 111_195 * math.cos(math.radians(point[1])), 111_195
    best = math.inf
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1], strict=True):
        ax, ay = (x1 - point[0]) * kx, (y1 - point[1]) * ky
        bx, by = (x2 - point[0]) * kx, (y2 - point[1]) * ky
        dx, dy = bx - ax, by - ay
        length = dx * dx + dy * dy
        t = 0.0 if not length else max(0.0, min(1.0, -(ax * dx + ay * dy) / length))
        best = min(best, math.hypot(ax + t * dx, ay + t * dy))
    return best


def structure(row: Row) -> Structure:
    """A PONNOT row (pole, tower, underground point) as a structure."""
    point: Point = row["geometry"][0]
    kind: StructureKind = codes.STRUCTURE_KIND.get(codes.text(row.get("TIP_PN")), "other")  # type: ignore[assignment]
    install = codes.text(row.get("TIP_INST"))
    return Structure(
        id=codes.text(row["COD_ID"]),
        kind=kind,
        lonlat=point,
        height_m=codes.HEIGHT_M.get(codes.text(row.get("ALT"))),
        material=codes.STRUCTURE_MATERIAL.get(codes.text(row.get("MAT"))),
        shape=codes.STRUCTURE_SHAPE.get(codes.text(row.get("ESTR"))),
        strength_dan=codes.STRENGTH_DAN.get(codes.text(row.get("ESF"))),
        attributes={"installation": install} if install else {},
    )


# --------------------------------------------------------------------------------------------- substations
def substation_name(row: Row) -> str:
    name = codes.text(row.get("NOME")).upper()
    short = name
    for prefix in ("SUBESTACAO ", "SUBESTAÇÃO ", "SE "):
        short = short.removeprefix(prefix).strip()
    return (name if short.isdigit() else short) or codes.text(row["COD_ID"])  # "SE 04" is no better as "04"


class StationBuilder:
    """Substations with their power transformers and equipment."""

    def __init__(self, catalogue: EquipmentCatalogue, report: ImportReport) -> None:
        self.catalogue = catalogue
        self.report = report

    def power_transformer(self, row: Row, eq: Row | None) -> PowerTransformer:
        eq = eq or {}
        tid = codes.text(row["COD_ID"])
        primary = codes.VOLTAGE_KV.get(codes.text(eq.get("TEN_PRI")), 0.0)
        secondary = codes.VOLTAGE_KV.get(codes.text(eq.get("TEN_SEC")), 0.0)
        tertiary = codes.VOLTAGE_KV.get(codes.text(eq.get("TEN_TER")))
        mva = number(row.get("POT_NOM"))
        no_load_pct, total_pct = number(row.get("PER_FER")), number(row.get("PER_TOT"))
        r_pct = round(max(0.0, total_pct - no_load_pct), 4)
        no_load_kw = round(no_load_pct * mva * 10, 3)
        hv, lv, vector = codes.WINDINGS.get(codes.text(eq.get("LIG")), ("D", "YG", "Dyn"))
        params: dict[str, ParamValue] = {
            "z1_pct": round(math.hypot(r_pct, TRANSFORMER_X_PCT), 4),
            "r1_pct": r_pct,
            "x1_pct": TRANSFORMER_X_PCT,
            "x_assumed": True,
            "no_load_loss_kw": no_load_kw,
            "load_loss_kw": round(r_pct * mva * 10, 3),
            "hv_connection": hv,
            "lv_connection": lv,
            "vector_group": vector,
        }
        forced = tuple(v for f in ("POT_F01", "POT_F02") if (v := number(row.get(f))) > mva)
        geometry: list[Point] = row.get("geometry") or []
        return PowerTransformer(
            id=tid,
            substation_code=codes.text(row["SUB"]),
            name=tid.removesuffix(f"_{codes.text(row['SUB'])}"),
            equipment_id=self.catalogue.power_transformer(primary, secondary, mva, params),
            lonlat=geometry[0] if geometry else None,
            primary_kv=primary,
            secondary_kv=secondary,
            tertiary_kv=tertiary,
            rated_mva=mva,
            forced_mva=forced,
            vector_group=vector,
            r_pct=r_pct,
            x_pct=TRANSFORMER_X_PCT,
            no_load_loss_kw=no_load_kw,
            primary_bus=codes.text(row.get("BARR_1")) or None,
            secondary_bus=codes.text(row.get("BARR_2")) or None,
            primary_node=codes.text(row.get("PAC_1")) or None,
            secondary_node=codes.text(row.get("PAC_2")) or None,
            in_service=codes.text(row.get("SIT_ATIV")) == "AT",
            attributes={"x_pct_assumed": True, "grid_fault_mva_assumed": GRID_FAULT_MVA},
        )

    def infeed(self, unit: PowerTransformer, kv: float) -> tuple[SourceImpedance, str]:
        """Impedance behind the busbar in ohms: the transformer plus the high-voltage grid.

        The transformer is delta on the high-voltage side, so earth faults see its own impedance only.
        """
        base = kv * kv / unit.rated_mva
        r = (unit.r_pct or 0) / 100 * base
        x = (unit.x_pct or TRANSFORMER_X_PCT) / 100 * base
        z = SourceImpedance(
            r1=round(r, 5), x1=round(x + kv * kv / GRID_FAULT_MVA, 5), r0=round(r, 5), x0=round(x, 5)
        )
        equipment = self.catalogue.infeed(
            unit.primary_kv,
            kv,
            unit.rated_mva,
            {"r1_ohm": z.r1, "x1_ohm": z.x1, "r0_ohm": z.r0, "x0_ohm": z.x0, "assumed_x": True},
        )
        return z, equipment

    def equipment(
        self,
        code: str,
        bars: Iterable[Row],
        bays: Iterable[Row],
        hv_switches: Iterable[Row],
        mv_switches: Iterable[tuple[Row, str, str]],
        capacitors: Iterable[Row],
        kv: float | None,
        location: Point | None,
    ) -> list[SubstationEquipment]:
        out: list[SubstationEquipment] = []
        for r in bars:
            volts = codes.VOLTAGE_KV.get(codes.text(r.get("TEN_NOM")))
            out.append(
                SubstationEquipment(
                    id=codes.text(r["COD_ID"]),
                    substation_code=code,
                    kind="busbar",
                    nominal_kv=volts,
                    lonlat=location,
                    from_node=codes.text(r.get("PAC")) or None,
                )
            )
        for r in bays:
            out.append(
                SubstationEquipment(
                    id=codes.text(r["COD_ID"]),
                    substation_code=code,
                    kind="bay",
                    name=codes.text(r.get("DESCR")) or None,
                    lonlat=location,
                    attributes={"voltage_group": codes.text(r.get("SUB_GRP"))},
                )
            )
        for r in hv_switches:
            out.append(self._switch(code, r, codes.text(r["PAC_1"]), codes.text(r["PAC_2"]), None))
        for r, a, b in mv_switches:
            out.append(self._switch(code, r, a, b, kv))
        for r in capacitors:
            geometry: list[Point] = r.get("geometry") or []
            kvar = codes.REACTIVE_POWER_KVAR.get(codes.text(r.get("POT_NOM")), 0.0)
            out.append(
                SubstationEquipment(
                    id=codes.text(r["COD_ID"]),
                    substation_code=code,
                    kind="capacitor_bank",
                    nominal_kv=kv,
                    lonlat=geometry[0] if geometry else location,
                    from_node=codes.text(r["PAC_1"]),
                    attributes={
                        "kvar": kvar,
                        "equipment_id": self.catalogue.capacitor(kv, 3, kvar) if kv else None,
                    },
                )
            )
        return out

    def _switch(self, code: str, r: Row, a: str, b: str, kv: float | None) -> SubstationEquipment:
        device, cim, label = switch_type(r, self.report)
        kind: SubstationEquipmentKind = "switch"
        if device in (DeviceType.BREAKER, DeviceType.RECLOSER):
            kind = "breaker"
        elif device is DeviceType.FUSE:
            kind = "fuse"
        elif cim == "Disconnector":
            kind = "disconnector"
        geometry: list[Point] = r.get("geometry") or []
        opened = codes.text(r.get("P_N_OPE")).upper() == "A"
        return SubstationEquipment(
            id=codes.text(r["COD_ID"]),
            substation_code=code,
            kind=kind,
            nominal_kv=kv,
            lonlat=geometry[0] if geometry else None,
            from_node=a,
            to_node=b,
            state=SwitchState.OPEN if opened else SwitchState.CLOSED,
            rated_current_a=codes.CURRENT_A.get(codes.text(r.get("COR_NOM"))),
            attributes={"type": label.lower()},
        )


def propagate_voltage(equipment: list[SubstationEquipment], transformers: list[PowerTransformer]) -> None:
    """Voltage of the high-voltage switches: from the busbars and transformer terminals they connect to."""
    volts: dict[str, float] = {}
    for item in equipment:
        if item.kind == "busbar" and item.nominal_kv and item.from_node:
            volts[item.from_node] = item.nominal_kv
    for t in transformers:
        if t.primary_node:
            volts.setdefault(t.primary_node, t.primary_kv)
        if t.secondary_node:
            volts.setdefault(t.secondary_node, t.secondary_kv)
    pending = [e for e in equipment if e.nominal_kv is None and e.from_node and e.to_node]
    changed = True
    while changed and pending:
        changed = False
        for item in list(pending):
            kv = volts.get(item.from_node or "") or volts.get(item.to_node or "")
            if kv:
                item.nominal_kv = kv
                volts.setdefault(item.from_node or "", kv)
                volts.setdefault(item.to_node or "", kv)
                pending.remove(item)
                changed = True


def substations(
    polygons: Iterable[Row],
    units: dict[str, list[PowerTransformer]],
    feeder_kv: dict[str, float],
    region_of: Callable[[str, Point], str],
) -> list[Substation]:
    out = []
    for row in polygons:
        code = codes.text(row["COD_ID"])
        place = centroid(row["geometry"])
        own = [t for t in units.get(code, []) if t.in_service]
        out.append(
            Substation(
                code=code,
                name=substation_name(row),
                sub_region_code=region_of(code, place),
                voltage_primary_kv=max((t.primary_kv for t in own), default=None),
                voltage_secondary_kv=feeder_kv.get(code) or min((t.secondary_kv for t in own), default=13.8),
                location=place,
                capacity_mva=round(sum(t.rated_mva for t in own), 3) or None,
            )
        )
    return out


# --------------------------------------------------------------------------------------------- lines
def _path(row: Row, structures: dict[str, Any]) -> list[Point]:
    points: list[Point] = row.get("geometry") or []
    first = structures.get(codes.text(row.get("PN_CON_1")))
    if first is not None and len(points) >= 2:
        place = first["geometry"][0]
        if haversine_m(place, points[0]) > haversine_m(place, points[-1]):
            points = points[::-1]
    return points


def _span(row: Row, poles: dict[str, Row]) -> dict[str, Any]:
    """The fields every span has in common."""
    a, b = codes.text(row.get("PN_CON_1")), codes.text(row.get("PN_CON_2"))
    return {
        "id": codes.text(row["COD_ID"]),
        "phase": codes.phase(row.get("FAS_CON")),
        "length_m": round(number(row.get("COMP")), 3),
        "path": _path(row, poles),
        "underground": "SUB" in codes.text(row.get("TIP_INST")).upper(),
        "from_node": codes.text(row["PAC_1"]),
        "to_node": codes.text(row["PAC_2"]),
        "from_structure": a if a in poles else None,
        "to_structure": b if b in poles else None,
    }


def hv_lines(
    circuits: Iterable[Row],
    spans: Iterable[Row],
    polygons: Iterable[Row],
    poles: dict[str, Row],
    catalogue: EquipmentCatalogue,
    report: ImportReport,
) -> tuple[list[HvLine], list[HvSegment]]:
    rings = {codes.text(p["COD_ID"]): p["geometry"] for p in polygons}
    by_line: dict[str, list[HvSegment]] = defaultdict(list)
    kv = {codes.text(c["COD_ID"]): codes.VOLTAGE_KV.get(codes.text(c.get("TEN_NOM")), 0.0) for c in circuits}
    names = {codes.text(c["COD_ID"]): codes.text(c.get("NOME")) for c in circuits}
    for row in spans:
        line = codes.text(row["CTAT"])
        fields = _span(row, poles)
        if line not in kv or len(fields["path"]) < 2:
            report.add(
                "HV_SPAN_SKIPPED", IssueSeverity.WARNING, "HV span without a line or path", fields["id"]
            )
            continue
        equipment = catalogue.conductor(row.get("TIP_CND"), kv[line], fields["underground"])
        by_line[line].append(HvSegment(line_id=line, equipment_id=equipment, **fields))
    lines = []
    for line, segments in sorted(by_line.items()):
        degree = Counter(n for s in segments for n in (s.from_node, s.to_node))
        ends = [
            p
            for s in segments
            for n, p in ((s.from_node, s.path[0]), (s.to_node, s.path[-1]))
            if degree[n] == 1
        ]
        reached = sorted(
            code
            for code, ring in rings.items()
            if any(distance_to_ring_m(p, ring) <= SUBSTATION_REACH_M for p in ends)
        )
        lines.append(
            HvLine(
                id=line,
                name=names[line] or line,
                nominal_kv=kv[line],
                substation_codes=tuple(reached),
                attributes={"length_m": round(sum(s.length_m for s in segments), 1)},
            )
        )
    return lines, [s for segments in by_line.values() for s in segments]


def lv_segments(
    spans: Iterable[Row],
    switches: Iterable[Row],
    feeder_codes: dict[str, str],
    secondary_kv: dict[str, float],
    poles: dict[str, Row],
    catalogue: EquipmentCatalogue,
    report: ImportReport,
) -> list[LvSegment]:
    out: list[LvSegment] = []
    for row in spans:
        circuit, transformer = codes.text(row["CTMT"]), codes.text(row["UNI_TR_MT"])
        fields = _span(row, poles)
        if circuit not in feeder_codes or transformer not in secondary_kv or len(fields["path"]) < 2:
            report.add(
                "LV_SPAN_SKIPPED",
                IssueSeverity.WARNING,
                "Low-voltage span without an imported transformer or a path left out",
                fields["id"],
            )
            continue
        kv = secondary_kv[transformer]
        out.append(
            LvSegment(
                feeder_code=feeder_codes[circuit],
                transformer_id=transformer,
                equipment_id=catalogue.conductor(row.get("TIP_CND"), kv, fields["underground"]),
                **fields,
            )
        )
    for row in switches:
        circuit, transformer = codes.text(row["CTMT"]), codes.text(row["UNI_TR_MT"])
        point: list[Point] = row.get("geometry") or []
        if circuit in feeder_codes and transformer in secondary_kv and point:
            opened = codes.text(row.get("P_N_OPE")).upper() == "A"
            out.append(
                LvSegment(
                    id=codes.text(row["COD_ID"]),
                    feeder_code=feeder_codes[circuit],
                    transformer_id=transformer,
                    phase=codes.phase(row.get("FAS_CON")),
                    length_m=0,
                    path=[point[0], point[0]],
                    from_node=codes.text(row["PAC_1"]),
                    to_node=codes.text(row["PAC_2"]),
                    attributes={"cim_type": "Switch", "state": "open" if opened else "closed"},
                )
            )
    return out
