"""Importer for the BDGD, the distribution network database Brazilian utilities file with their regulator (ANEEL).

A BDGD is an Esri File Geodatabase with the whole network of one distributor: high, medium and low voltage, poles,
customers' energy and load curves. :func:`import_bdgd` reads the high-voltage grid of the distributor and the
feeders of the substations asked for. Customer records are only ever added up: no customer identifier, address or
registration leaves this package.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from gridwright.core.errors import NotFoundError
from gridwright.core.logging import get_logger
from gridwright.domain.enums import DesignStatus, EquipmentType, NetworkMode, Phase
from gridwright.domain.equipment import EquipmentLibrary
from gridwright.domain.geometry import haversine_m
from gridwright.domain.grid import GridModel, LoadProfile, LvLoad
from gridwright.domain.hierarchy import Feeder, Hierarchy, Region, SubRegion
from gridwright.domain.network import FeederNetwork
from gridwright.importers.report import ImportReport, IssueSeverity

from gridwright_etl.gis import (
    Point,
    Row,
    RowSource,
    VectorSource,
    number,
)
from gridwright_etl.naming import feeder_code, free_code, slug
from gridwright_etl.sources.bdgd import codes, grid
from gridwright_etl.sources.bdgd.equipment import EquipmentCatalogue
from gridwright_etl.sources.bdgd.loads import (
    POWER_FACTOR_PCT,
    LoadCurves,
    LoadGroup,
    LoadKey,
    Peak,
    class_profiles,
    feeder_peak,
    feeder_profiles,
    kw_at,
)
from gridwright_etl.sources.bdgd.network import (
    FeederBuilder,
    FeederRows,
    StationSide,
    bus_names,
    join_ties,
    switch_edge,
)

__all__ = ["BdgdImportResult", "import_bdgd"]

log = get_logger(__name__)

FREQUENCY_HZ = 60.0  # the Brazilian grid
DISTRIBUTORS = {"5160": "Neoenergia Brasília"}
#: Clear-sky irradiance by hour of the day (0-23), the shape the study service uses for a day.
IRRADIANCE = (
    0, 0, 0, 0, 0, 0.05, 0.18, 0.38, 0.58, 0.75, 0.88, 0.96, 1.0, 0.96, 0.88, 0.75, 0.58, 0.36, 0.12, 0, 0, 0, 0, 0,
)  # fmt: skip


@dataclass
class BdgdImportResult:
    hierarchy: Hierarchy
    networks: list[FeederNetwork]
    library: EquipmentLibrary
    grid: GridModel
    report: ImportReport
    peaks: dict[str, Peak] = field(default_factory=dict)


def _by(rows: Iterable[Row], column: str) -> dict[str, list[Row]]:
    out: dict[str, list[Row]] = defaultdict(list)
    for r in rows:
        out[codes.text(r.get(column))].append(r)
    return out


def _in_service(rows: Iterable[Row], report: ImportReport) -> list[Row]:
    kept = []
    for r in rows:
        if codes.text(r.get("SIT_ATIV")) in ("", "AT"):
            kept.append(r)
        else:
            report.add(
                "OUT_OF_SERVICE",
                IssueSeverity.INFO,
                "Element marked out of service left out",
                codes.text(r["COD_ID"]),
            )
    return kept


class _Importer:
    def __init__(
        self,
        source: RowSource,
        substations: Sequence[str],
    ) -> None:
        self.source = source
        self.wanted = list(dict.fromkeys(substations))
        self.report = ImportReport(source=source.name)
        self.catalogue = EquipmentCatalogue(source.rows("SEGCON", geometry=False), self.report)
        self.poles: dict[str, Row] = {}
        self.lamps: dict[str, Counter[tuple[str, float]]] = defaultdict(Counter)

    # ------------------------------------------------------------------ reading
    def _of(self, layer: str, *, geometry: bool = True, columns: list[str] | None = None) -> list[Row]:
        """Rows of the wanted substations."""
        rows: list[Row] = []
        for code in self.wanted:
            rows += self.source.rows(layer, where=f"SUB = '{code}'", geometry=geometry, columns=columns)
        return rows

    def _references(self, layer: str, column: str, wanted: Iterable[str]) -> dict[str, Row]:
        ids = set(wanted)
        return {
            codes.text(r[column]): r
            for r in self.source.rows(layer, geometry=False)
            if codes.text(r.get(column)) in ids
        }

    # ------------------------------------------------------------------ run
    def run(self) -> BdgdImportResult:
        polygons = self.source.rows("SUB")
        known = {codes.text(p["COD_ID"]) for p in polygons}
        for code in self.wanted:
            if code not in known:
                raise NotFoundError(f"Substation {code!r} is not in {self.source.name}")
        base = (self.source.rows("BASE", geometry=False) or [{}])[0]
        self.year = int(codes.text(base.get("DAT_FNL"))[-4:] or 2025)
        distributor = codes.text(base.get("DIST"))

        lines, lv_spans = self._of("SSDMT"), self._of("SSDBT")
        hv_spans = self.source.rows("SSDAT")
        used = {
            codes.text(r.get(c)) for rows in (lines, lv_spans, hv_spans) for r in rows for c in ("PN_CON_1", "PN_CON_2")
        }  # fmt: skip
        self.poles = {
            codes.text(r["COD_ID"]): r
            for r in self.source.rows("PONNOT")
            if codes.text(r["COD_ID"]) in used and r.get("geometry")
        }

        # The grid above the feeders covers the whole distributor.
        stations = grid.StationBuilder(self.catalogue, self.report)
        units_rows = self.source.rows("UNTRAT")
        datasheets = self._references("EQTRAT", "UNI_TR_AT", (codes.text(r["COD_ID"]) for r in units_rows))
        units = []
        for r in units_rows:
            sheet = datasheets.get(codes.text(r["COD_ID"]))
            if sheet is None or number(r.get("POT_NOM")) <= 0:
                self.report.add(
                    "POWER_TRANSFORMER_WITHOUT_DATASHEET",
                    IssueSeverity.WARNING,
                    "Power transformer without voltages or rating left out",
                    codes.text(r["COD_ID"]),
                )
                continue
            units.append(stations.power_transformer(r, sheet))
        by_station: dict[str, list[Any]] = defaultdict(list)
        for u in units:
            by_station[u.substation_code].append(u)

        circuits = self._of("CTMT", geometry=False)
        kv_of = {
            codes.text(c["COD_ID"]): codes.VOLTAGE_KV.get(codes.text(c.get("TEN_NOM")), 13.8)
            for c in circuits
        }
        feeder_kv = {
            code: Counter(kv_of[codes.text(c["COD_ID"])] for c in rows).most_common(1)[0][0]
            for code, rows in _by(circuits, "SUB").items()
        }
        regions = self.source.rows("CONJ")
        votes: dict[str, Counter[str]] = defaultdict(Counter)
        for r in units_rows:
            votes[codes.text(r["SUB"])][codes.text(r.get("CONJ"))] += 1
        region_ids = {codes.text(r["COD_ID"]) for r in regions}

        def region_of(code: str, place: Point) -> str:
            top = votes[code].most_common(1)
            if top and top[0][0] in region_ids:
                return f"CONJ-{top[0][0]}"
            nearest = min(regions, key=lambda r: grid.distance_to_ring_m(place, r["geometry"]))
            return f"CONJ-{codes.text(nearest['COD_ID'])}"

        name = DISTRIBUTORS.get(distributor) or f"Distributor {distributor}"
        region = Region(code=slug(name)[:64], name=name, aliases=(distributor,) if distributor else ())
        hierarchy = Hierarchy(
            regions=[region],
            sub_regions=[
                SubRegion(
                    code=f"CONJ-{codes.text(r['COD_ID'])}",
                    name=codes.text(r.get("NOME")).upper(),
                    region_code=region.code,
                )
                for r in regions
            ],
            substations=grid.substations(polygons, by_station, feeder_kv, region_of),
        )
        places = {s.code: s.location for s in hierarchy.substations}
        hv, hv_parts = grid.hv_lines(
            self.source.rows("CTAT", geometry=False),
            hv_spans,
            polygons,
            self.poles,
            self.catalogue,
            self.report,
        )

        # Inside the wanted substations, and their feeders.
        networks, equipment = self._feeders(circuits, lines, kv_of, by_station, stations, places, hierarchy)
        grid.propagate_voltage(equipment, units)
        secondary_kv = {
            d.id: float(item.params["secondary_kv"])
            for net in networks
            for d in net.devices
            if d.type.value == "transformer" and d.equipment_id
            if (item := self.catalogue.library.get(EquipmentType.TRANSFORMER, d.equipment_id))
        }
        lv = grid.lv_segments(
            lv_spans,
            self._of("UNSEBT"),
            self.codes,
            secondary_kv,
            self.poles,
            self.catalogue,
            self.report,
        )
        lv_loads, profiles = self._loads(lv_spans)
        joined = join_ties(networks, self._circuits_at_pole(), self.codes, self.report)

        model = GridModel(
            structures=self._structures(networks, hv_parts, lv, lv_loads),
            power_transformers=units,
            substation_equipment=equipment,
            hv_lines=hv,
            hv_segments=hv_parts,
            lv_segments=lv,
            lv_loads=lv_loads,
            load_profiles=profiles,
        )
        self.report.counts = {
            "substations": len(hierarchy.substations),
            "feeders": len(networks),
            "nodes": sum(len(n.nodes) for n in networks),
            "sections": sum(len(n.sections) for n in networks),
            "devices": sum(len(n.devices) for n in networks),
            "equipment": len(self.catalogue.library),
            "ties_joined": joined,
            **model.counts(),
        }
        return BdgdImportResult(hierarchy, networks, self.catalogue.library, model, self.report, self.peaks)

    # ------------------------------------------------------------------ feeders
    def _feeders(
        self,
        circuits: list[Row],
        lines: list[Row],
        kv_of: dict[str, float],
        by_station: dict[str, list[Any]],
        stations: grid.StationBuilder,
        places: dict[str, Any],
        hierarchy: Hierarchy,
    ) -> tuple[list[FeederNetwork], list[Any]]:
        switches = _in_service(self._of("UNSEMT"), self.report)
        transformers = _in_service(self._of("UNTRMT"), self.report)
        capacitors = _in_service(self._of("UNCRMT"), self.report)
        regulators = _in_service(self._of("UNREMT"), self.report)
        records = self._references("EQTRMT", "UNI_TR_MT", (codes.text(r["COD_ID"]) for r in transformers))
        records |= self._references("EQRE", "UN_RE", (codes.text(r["COD_ID"]) for r in regulators))
        grouped = {
            "lines": _by(lines, "CTMT"),
            "switches": _by(switches, "CTMT"),
            "transformers": _by(transformers, "CTMT"),
            "capacitors": _by(capacitors, "CTMT"),
            "regulators": _by(regulators, "CTMT"),
        }
        self.builders: dict[str, FeederBuilder] = {}
        self.codes: dict[str, str] = {}
        networks: list[FeederNetwork] = []
        equipment: list[Any] = []
        bars, bays = _by(self._of("BAR", geometry=False), "SUB"), _by(self._of("BAY", geometry=False), "SUB")
        hv_switches = _by(_in_service(self._of("UNSEAT"), self.report), "SUB")
        for code in self.wanted:
            own = sorted(
                (c for c in circuits if codes.text(c["SUB"]) == code), key=lambda c: codes.text(c["COD_ID"])
            )
            if not own:
                continue
            kv = kv_of[codes.text(own[0]["COD_ID"])]
            buses = bus_names(bars[code], kv)
            line_points = {
                codes.text(r[c]) for circuit in own for r in grouped["lines"][codes.text(circuit["COD_ID"])]
                for c in ("PAC_1", "PAC_2")
            } - {codes.text(c["PAC_INI"]) for c in own}  # fmt: skip
            # Switches that touch no line except at a feeder exit are inside the substation.
            inside = [
                r
                for r in switches
                if codes.text(r["SUB"]) == code
                and not ({codes.text(r["PAC_1"]), codes.text(r["PAC_2"])} & line_points)
                and self._near(r, places[code])
            ]
            edges = [switch_edge(r, buses) for r in inside]
            station = StationSide(edges, buses, self._station_points(edges, buses, places[code]))
            for circuit in own:
                cid = codes.text(circuit["COD_ID"])
                fcode = free_code(feeder_code(code, kv_of[cid], cid), self.codes.values())
                self.codes[cid] = fcode
                rows = FeederRows(circuit, fcode, **{k: v[cid] for k, v in grouped.items()})
                builder = FeederBuilder(
                    rows, station, kv_of[cid], self.catalogue, records, self.poles, self.report
                )
                net = builder.build()
                self.builders[cid] = builder
                unit = next(
                    (u for u in by_station[code] if u.id == codes.text(circuit.get("UNI_TR_AT"))), None
                )
                assert net.source is not None
                net.source.frequency_hz = FREQUENCY_HZ
                pu = number(circuit.get("TEN_OPE"), 1.0) or 1.0
                ln = round(kv_of[cid] * pu / math.sqrt(3), 5)
                net.source.operating_kv_ln = (ln, ln, ln)
                if unit is not None:
                    net.source.impedance, net.source.equipment_id = stations.infeed(unit, kv_of[cid])
                networks.append(net)
                hierarchy.feeders.append(
                    Feeder(
                        code=fcode,
                        name=codes.text(circuit.get("NOME")) or cid,
                        aliases=(cid,),
                        substation_code=code,
                        voltage_kv=kv_of[cid],
                        power_transformer_id=unit.id if unit else None,
                        mode=NetworkMode.GEO,
                        status=DesignStatus.IMPORTED,
                    )
                )
            in_feeders = {d.id for b in self.builders.values() for d in b.devices}
            equipment += stations.equipment(
                code,
                bars[code],
                bays[code],
                hv_switches[code],
                [(e.row, e.a, e.b) for e in edges if e.id not in station.used],
                [
                    r
                    for r in capacitors
                    if codes.text(r["SUB"]) == code and codes.text(r["COD_ID"]) not in in_feeders
                ],
                kv,
                places[code],
            )
        return networks, equipment

    @staticmethod
    def _near(row: Row, place: Any) -> bool:
        points: list[Point] = row.get("geometry") or []
        return not points or place is None or haversine_m(points[0], place) < 500

    @staticmethod
    def _station_points(edges: list[Any], buses: dict[str, str], place: Any) -> dict[str, Point]:
        """One position for every connection point inside the substation: the mean of the switches there."""
        found: dict[str, list[Point]] = defaultdict(list)
        for e in edges:
            for node in (e.a, e.b):
                found[node] += (e.row.get("geometry") or [])[:1]
        out = {
            n: (round(sum(p[0] for p in ps) / len(ps), 8), round(sum(p[1] for p in ps) / len(ps), 8))
            for n, ps in found.items()
            if ps
        }
        for bus in buses.values():
            if place is not None:
                out.setdefault(bus, place)
        return out

    def _circuits_at_pole(self) -> dict[str, set[str]]:
        """Feeders of the whole distributor that touch each pole (to name the other side of a tie)."""
        out: dict[str, set[str]] = defaultdict(set)
        poles = {n.structure_id for b in self.builders.values() for n in b.nodes.values() if n.structure_id}
        rows = self.source.rows("SSDMT", columns=["PN_CON_1", "PN_CON_2", "CTMT"], geometry=False)
        for r in rows:
            for c in ("PN_CON_1", "PN_CON_2"):
                if (pole := codes.text(r.get(c))) in poles:
                    out[pole].add(codes.text(r["CTMT"]))
        return out

    # ------------------------------------------------------------------ loads
    def _loads(self, lv_spans: list[Row]) -> tuple[list[LvLoad], list[LoadProfile]]:
        curves = LoadCurves(self.source.rows("CRVCRG", geometry=False), self.year)
        lv_nodes = {codes.text(r[c]) for r in lv_spans for c in ("PAC_1", "PAC_2")}
        for b in self.builders.values():
            lv_nodes |= {node for node, _ in b.secondary.values()}
        drops = {
            codes.text(r["COD_ID"]): codes.text(r["PAC_1"])
            for r in self._of("RAMLIG", geometry=False, columns=["COD_ID", "PAC_1"])
        }
        groups: dict[str, dict[LoadKey, LoadGroup]] = defaultdict(dict)
        months = [f"ENE_{m:02d}" for m in range(1, 13)]
        common = ["CTMT", "PAC", "FAS_CON", "SIT_ATIV", "TIP_CC", "CLAS_SUB", *months]
        customers = self._of("UCBT_tab", geometry=False, columns=["RAMAL", "UNI_TR_MT", *common])
        lamps = self._of(
            "PIP", geometry=False, columns=["UNI_TR_MT", "PN_CON", "TIPO_LAMP", "POT_LAMP", *common]
        )
        for lamp, rows in ((False, customers), (True, lamps)):
            for r in rows:
                self._add_lv(r, lamp, groups, lv_nodes, drops)
        for r in self._of("UCMT_tab", geometry=False, columns=common):
            builder = self.builders.get(codes.text(r["CTMT"]))
            node = builder.at(codes.text(r["PAC"])) if builder else ""
            if builder is None or node not in builder.feeding:
                self._lost("customer", codes.text(r["CTMT"]))
                continue
            key = LoadKey("", node, _supply_class(r), Phase.ABC)
            groups[codes.text(r["CTMT"])].setdefault(key, LoadGroup(key)).add(r)

        generation = self._generation(drops, lv_nodes)
        loads: list[LvLoad] = []
        profiles: list[LoadProfile] = []
        self.peaks: dict[str, Peak] = {}
        for cid, builder in self.builders.items():
            own = list(groups[cid].values())
            irradiance = 0.0
            if own and sum(g.energy_kwh for g in own):
                peak, demand = feeder_peak(own, curves)
                self.peaks[builder.rows.code] = peak
                irradiance = float(IRRADIANCE[peak.step // 4])
                builder.add_loads(own, peak, curves, self.year)
                profiles += feeder_profiles(builder.rows.code, demand, peak)
            else:
                peak = None
            mv_pv, lv_pv = generation[0][cid], generation[1][cid]
            totals: dict[str, list[float]] = defaultdict(lambda: [0.0, 0])
            for (transformer, _node), (kw, n) in lv_pv.items():
                totals[transformer][0] += kw
                totals[transformer][1] += n
            for node, (kw, n) in mv_pv.items():
                totals[node][0] += kw
                totals[node][1] += n
            builder.add_generation(((p, kw, int(n)) for p, (kw, n) in totals.items()), irradiance)
            loads += self._lv_loads(builder, own, peak, curves, lv_pv)
        everyone = [g for own in groups.values() for g in own.values()]
        profiles = class_profiles(everyone, curves) + profiles
        # The builders filled their lists after the networks were made: hand them over.
        for builder in self.builders.values():
            builder.network.devices = builder.devices
            builder.network.loads = builder.loads
        return loads, profiles

    def _lost(self, what: str, circuit: str) -> None:
        self.report.add(
            "SUPPLY_POINT_NOT_CONNECTED",
            IssueSeverity.WARNING,
            "Customer, lamp or generator without a connection to an imported network left out",
            f"{what} on {circuit}",
        )

    def _add_lv(
        self,
        r: Row,
        lamp: bool,
        groups: dict[str, dict[LoadKey, LoadGroup]],
        lv_nodes: set[str],
        drops: dict[str, str],
    ) -> None:
        cid, transformer = codes.text(r["CTMT"]), codes.text(r["UNI_TR_MT"])
        builder = self.builders.get(cid)
        if builder is None or transformer not in builder.secondary:
            self._lost("lamp" if lamp else "customer", cid)
            return
        node = codes.text(r["PAC"]) if lamp else drops.get(codes.text(r.get("RAMAL")), codes.text(r["PAC"]))
        if node not in lv_nodes:
            node = builder.secondary[transformer][0]
        phase = builder.load_phase(transformer, codes.phase(r.get("FAS_CON")))
        name = "STREET_LIGHTING" if lamp else codes.consumer_class(r.get("TIP_CC"))
        key = LoadKey(transformer, node, name, phase)
        groups[cid].setdefault(key, LoadGroup(key)).add(r, lamp=lamp)
        if lamp and (pole := codes.text(r.get("PN_CON"))):
            kind = codes.LAMP_TYPE.get(codes.text(r.get("TIPO_LAMP")), "unknown")
            self.lamps[pole][(kind, number(r.get("POT_LAMP")))] += 1

    def _generation(
        self, drops: dict[str, str], lv_nodes: set[str]
    ) -> tuple[dict[str, dict[str, list[float]]], dict[str, dict[tuple[str, str], list[float]]]]:
        """Generators in service: by feeder and MV node, and by feeder, transformer and LV node."""
        mv: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(lambda: [0.0, 0]))
        lv: dict[str, dict[tuple[str, str], list[float]]] = defaultdict(lambda: defaultdict(lambda: [0.0, 0]))
        columns = ["CTMT", "PAC", "SIT_ATIV", "POT_INST"]
        for r in self._of("UGMT_tab", geometry=False, columns=columns):
            builder, node = self.builders.get(codes.text(r["CTMT"])), codes.text(r["PAC"])
            if codes.text(r["SIT_ATIV"]) != "AT" or number(r["POT_INST"]) <= 0:
                continue
            node = builder.at(node) if builder else node
            if builder is None or node not in builder.feeding:
                self._lost("generator", codes.text(r["CTMT"]))
                continue
            place = mv[codes.text(r["CTMT"])][node]
            place[0] += number(r["POT_INST"])
            place[1] += 1
        for r in self._of("UGBT_tab", geometry=False, columns=["UNI_TR_MT", *columns]):
            builder, transformer = self.builders.get(codes.text(r["CTMT"])), codes.text(r["UNI_TR_MT"])
            if codes.text(r["SIT_ATIV"]) != "AT" or number(r["POT_INST"]) <= 0:
                continue
            if builder is None or transformer not in builder.secondary:
                self._lost("generator", codes.text(r["CTMT"]))
                continue
            node = drops.get(codes.text(r["PAC"]), codes.text(r["PAC"]))
            if node not in lv_nodes:
                node = builder.secondary[transformer][0]
            place = lv[codes.text(r["CTMT"])][(transformer, node)]
            place[0] += number(r["POT_INST"])
            place[1] += 1
        return mv, lv

    def _lv_loads(
        self,
        builder: FeederBuilder,
        groups: list[LoadGroup],
        peak: Peak | None,
        curves: LoadCurves,
        pv: dict[tuple[str, str], list[float]],
    ) -> list[LvLoad]:
        out: list[LvLoad] = []
        left = {k: v[0] for k, v in pv.items()}
        for g in sorted(
            groups, key=lambda g: (g.key.transformer, g.key.node, g.key.consumer_class, g.key.phase)
        ):
            if not g.key.transformer:
                continue
            place = (g.key.transformer, g.key.node)
            out.append(
                LvLoad(
                    feeder_code=builder.rows.code,
                    transformer_id=g.key.transformer,
                    node=g.key.node,
                    consumer_class=g.key.consumer_class,
                    phase=g.key.phase,
                    customers=g.customers,
                    energy_kwh_year=round(g.energy_kwh, 1),
                    kva=round(kw_at(g, peak, curves) / (POWER_FACTOR_PCT / 100), 4) if peak else 0.0,
                    generation_kw=round(left.pop(place, 0.0), 3),
                    structure_id=self._pole_of_lv(g.key.node, builder),
                    attributes={"lamps": g.lamps} if g.lamps else {},
                )
            )
        for (transformer, node), kw in sorted(left.items()):  # generation where nothing is billed
            out.append(
                LvLoad(
                    feeder_code=builder.rows.code,
                    transformer_id=transformer,
                    node=node,
                    consumer_class="GENERATION",
                    generation_kw=round(kw, 3),
                    structure_id=self._pole_of_lv(node, builder),
                )
            )
        return out

    def _pole_of_lv(self, node: str, builder: FeederBuilder) -> str | None:
        """LV connection points are ``<transformer>_<pole>``."""
        if node in builder.pole_of:
            return builder.pole_of[node]
        pole = node.split("_", 1)[1] if "_" in node else ""
        return pole if pole in self.poles else None

    # ------------------------------------------------------------------ structures
    def _structures(
        self, networks: list[FeederNetwork], hv: list[Any], lv: list[Any], loads: list[LvLoad]
    ) -> list[Any]:
        used = {n.structure_id for net in networks for n in net.nodes}
        used |= {i for s in (*hv, *lv) for i in (s.from_structure, s.to_structure)}
        used |= {ld.structure_id for ld in loads}
        out = []
        for sid in sorted(i for i in used if i):
            item = grid.structure(self.poles[sid])
            if lamps := self.lamps.get(sid):
                item.attributes["lamps"] = [
                    {"type": kind, "watts": watts, "count": n} for (kind, watts), n in sorted(lamps.items())
                ]
            out.append(item)
        return out


def _supply_class(row: Row) -> str:
    """Consumer class of a medium-voltage customer: its tariff class, as its load curve does not tell."""
    code = codes.text(row.get("CLAS_SUB")).upper()
    for prefix, name in (
        ("RE", "RESIDENTIAL"),
        ("CO", "COMMERCIAL"),
        ("IN", "INDUSTRIAL"),
        ("RU", "RURAL"),
        ("IP", "STREET_LIGHTING"),
        ("PP", "PUBLIC_SERVICE"),
        ("SP", "PUBLIC_SERVICE"),
        ("CS", "PUBLIC_SERVICE"),
        ("CP", "PUBLIC_SERVICE"),
    ):
        if code.startswith(prefix):
            return name
    return "OTHER"


def import_bdgd(source: RowSource | Path, substations: Sequence[str]) -> BdgdImportResult:
    """Import the high-voltage grid of a distributor and the feeders of ``substations``."""
    opened: RowSource = VectorSource(source) if isinstance(source, Path) else source
    return _Importer(opened, substations).run()
