"""Deterministic feeder builder: FeederDesignSpec -> complete, valid feeder network.

What a spec leaves out (construction, transformer strategy, equipment, power factor) comes from the practice and
typical equipment in the design profile, which is learned from the imported network:

    source bus --[feeder breaker + trunk cable]--> RMU 1 --> ... --> RMU n [--open tie--> other feeder]
    trunk tap stations --[1P tap + fuse@from + 1P DT@to]--> load      (HVDS strategy)
    RMU bus --[breaker@from + busbar]--[3P lateral + DT@to]--> load          (3-phase strategy)

The LLM never invents topology: it fills a spec, and this module produces the commands.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any

from gridwright.core.errors import ValidationFailedError
from gridwright.design.spec import Construction, DtStrategy, FeederDesignSpec
from gridwright.domain.commands import AddDevice, AddLoad, AddNode, AddSection, Editor, SetSource, _Cmd
from gridwright.domain.enums import (
    DesignStatus,
    DeviceLocation,
    DeviceType,
    EquipmentType,
    NetworkMode,
    Phase,
    SwitchState,
)
from gridwright.domain.equipment import Equipment, EquipmentLibrary
from gridwright.domain.geometry import LonLat, haversine_m
from gridwright.domain.hierarchy import UNASSIGNED, Feeder, Substation
from gridwright.domain.network import CustomerLoad, Device, FeederNetwork, Node, Section, Source
from gridwright.geo.polyline import Polyline, offset

#: Used only when the design profile names nothing (an empty workspace with an 11 kV library).
FALLBACK_DEFAULTS: dict[str, str] = {
    "trunk_cable_3p": "11KV_3P_300_AL_XLPE",
    "trunk_overhead": "3P_11KV_DOG_AL",
    "lateral_cable_3p": "11KV_3P_150_AL_HTABC",
    "tap_cable_1p": "6.35KV_1P_1C X 95 SQ.MM",
    "busbar_jumper": "11KV_BUSBAR_AL",
    "feeder_breaker": "11KV_3P_1250A",
    "rmu_switch": "11KV_3P_400A",
    "dt_fuse": "11KV_3P_10A",
    "dt_1p": "1P_6.35/0.24KV_25KVA",
    "dt_3p": "3P_11/0.415KV_400KVA",
}
_PHASE_ROTATION = (Phase.A, Phase.B, Phase.C)


@dataclass
class BuildResult:
    feeder: Feeder
    network: FeederNetwork
    commands: list[_Cmd]
    bill_of_quantities: dict[str, Any]
    warnings: list[str] = field(default_factory=list)


class _Builder:
    def __init__(
        self,
        spec: FeederDesignSpec,
        library: EquipmentLibrary,
        substation: Substation,
        feeder_code: str,
        defaults: dict[str, str],
        practice: dict[str, Any],
    ) -> None:
        self.spec, self.library, self.substation, self.code = spec, library, substation, feeder_code
        self.defaults = {**FALLBACK_DEFAULTS, **{k: v for k, v in defaults.items() if v}}
        self.practice = practice
        self.warnings: list[str] = []
        self.commands: list[_Cmd] = []
        self.counters: Counter[str] = Counter()
        self.geo = spec.mode is NetworkMode.GEO
        self.editor: Editor | None = None

    # ------------------------------------------------------------------ equipment
    def _equipment(self, etype: EquipmentType, requested: str | None, default_key: str) -> Equipment:
        for candidate in (requested, self.defaults.get(default_key)):
            if candidate:
                item = self.library.get(etype, candidate)
                if item is not None:
                    return item
                if candidate == requested:
                    raise ValidationFailedError(
                        f"Equipment {etype.value} {candidate!r} is not in the library"
                    )
        options = [e for e in self.library.of_type(etype) if not e.is_placeholder]
        if not options:
            raise ValidationFailedError(f"The library has no usable {etype.value} equipment")
        kv = self.substation.voltage_secondary_kv
        options = [e for e in options if e.rated_kv and 0.5 * kv <= e.rated_kv <= 1.6 * kv] or options
        self.warnings.append(f"Default {default_key} not found; using {options[0].id}")
        return options[0]

    def _line(self, requested: str | None, cable_key: str, overhead_key: str) -> tuple[DeviceType, Equipment]:
        """Conductor for a run: the requested one of either kind, else the typical one for the construction."""
        cable, overhead = EquipmentType.CABLE, EquipmentType.OVERHEAD_LINE
        if requested:
            is_overhead = (
                self.library.get(cable, requested) is None
                and self.library.get(overhead, requested) is not None
            )
        else:
            known = self.library.get(overhead, self.defaults.get(overhead_key) or "") is not None
            is_overhead = self.spec.construction is Construction.OVERHEAD and known
        if is_overhead:
            return DeviceType.OVERHEAD_LINE, self._equipment(overhead, requested, overhead_key)
        return DeviceType.CABLE, self._equipment(cable, requested, cable_key)

    def _transformer(self) -> Equipment:
        spec = self.spec
        phases = 1 if spec.dt_strategy is DtStrategy.HVDS_1P else 3
        if spec.dt_equipment:
            return self._equipment(EquipmentType.TRANSFORMER, spec.dt_equipment, "dt_1p")
        if spec.dt_kva is None:
            return self._equipment(EquipmentType.TRANSFORMER, None, "dt_1p" if phases == 1 else "dt_3p")
        options = sorted(
            (
                e
                for e in self.library.of_type(EquipmentType.TRANSFORMER)
                if e.phases == phases and e.rated_kva and not e.is_placeholder
            ),
            key=lambda e: e.rated_kva or 0,
        )
        if not options:
            raise ValidationFailedError(f"No {phases}-phase transformer in the library")
        chosen = next((e for e in options if (e.rated_kva or 0) >= spec.dt_kva), options[-1])
        if (chosen.rated_kva or 0) < spec.dt_kva:
            self.warnings.append(
                f"Largest {phases}-phase DT is {chosen.rated_kva} kVA (asked {spec.dt_kva} kVA)"
            )
        return chosen

    # ------------------------------------------------------------------ primitives
    def _id(self, kind: str) -> str:
        self.counters[kind] += 1
        return f"{self.code}:{kind}{self.counters[kind]}"

    def _apply(self, cmd: _Cmd) -> None:
        assert self.editor is not None
        self.editor.apply(cmd)
        self.commands.append(cmd)

    def node(self, lonlat: LonLat | None, label: str | None = None) -> str:
        node_id = self._id("N")
        self._apply(AddNode(node=Node(id=node_id, lonlat=lonlat if self.geo else None, label=label)))
        return node_id

    def section(self, a: str, b: str, phase: Phase, vertices: list[LonLat] | None = None) -> str:
        sid = self._id("S")
        self._apply(
            AddSection(
                section=Section(
                    id=sid, from_node=a, to_node=b, phase=phase, vertices=(vertices or []) if self.geo else []
                )
            )
        )
        return sid

    def device(
        self,
        sid: str,
        dtype: DeviceType,
        equipment: Equipment | None,
        *,
        location: DeviceLocation = DeviceLocation.BODY,
        length_m: float | None = None,
        phase: Phase | None = None,
        state: SwitchState = SwitchState.CLOSED,
        label: str | None = None,
        device_id: str | None = None,
    ) -> str:
        did = device_id or (sid if dtype.is_conductor else self._id(_PREFIX[dtype]))
        self._apply(
            AddDevice(
                device=Device(
                    id=did,
                    type=dtype,
                    section_id=sid,
                    location=location,
                    equipment_id=equipment.id if equipment else None,
                    phase=phase,
                    state=state,
                    length_m=round(length_m, 2) if length_m is not None else None,
                    label=label,
                )
            )
        )
        return did

    # ------------------------------------------------------------------ build
    def run(self) -> BuildResult:
        spec = self.spec
        conductor_type, trunk_eq = self._line(spec.trunk_equipment, "trunk_cable_3p", "trunk_overhead")
        busbar = self._equipment(EquipmentType.OVERHEAD_LINE, spec.busbar_equipment, "busbar_jumper")
        breaker = self._equipment(EquipmentType.BREAKER, spec.breaker_equipment, "feeder_breaker")
        switch = self._equipment(EquipmentType.SWITCH, spec.switch_equipment, "rmu_switch")
        transformer = self._transformer() if spec.dt_count else None
        hvds = spec.dt_strategy is DtStrategy.HVDS_1P
        tap = self._line(spec.tap_equipment, "tap_cable_1p", "tap_overhead_1p") if hvds else None
        lateral = None if hvds else self._line(spec.lateral_equipment, "lateral_cable_3p", "lateral_overhead")
        fuse = self._equipment(EquipmentType.FUSE, spec.fuse_equipment, "dt_fuse")

        line = self._trunk_line()
        length = line.length_m if line else spec.trunk_length_m

        # --- head node and source
        origin = line.point_at(0) if line else None
        head = f"{self.code}:SRC"
        self.editor = Editor(FeederNetwork(feeder_code=self.code, head_node_id=head))
        self._apply(
            AddNode(
                node=Node(
                    id=head,
                    lonlat=origin if self.geo else None,
                    label=self.substation.name
                    if self.substation.code != UNASSIGNED
                    else f"{spec.name.upper()} START",
                )
            )
        )
        source_eq = self.substation.source_equipment_ids[0] if self.substation.source_equipment_ids else None
        self._apply(
            SetSource(
                source=Source(
                    id=f"{self.code}:SOURCE",
                    node_id=head,
                    equipment_id=source_eq,
                    kvll=self.substation.voltage_secondary_kv,
                    frequency_hz=float(self.practice.get("frequency_hz") or 50.0),
                )
            )
        )

        # --- stations along the trunk: RMUs and (HVDS) tap points
        stations: list[tuple[float, str, int]] = []
        for k in range(1, spec.rmu_count + 1):
            # HVDS: RMUs inside the trunk (taps continue to the end); 3-phase: last RMU at the end hosts DTs.
            stations.append((length * k / (spec.rmu_count + 1 if hvds else spec.rmu_count), "rmu", k))
        if hvds and spec.dt_count:
            stations += [(length * (i + 1) / spec.dt_count, "tap", i) for i in range(spec.dt_count)]
        if not stations:  # no RMUs and no taps: a plain trunk to the end point
            stations.append((length, "end", 0))
        stations.sort(key=lambda s: (s[0], s[1] != "tap"))

        dt_slots: list[str] = []  # RMU bus nodes able to host 3-phase DTs
        prev_node, prev_dist, first = head, 0.0, True
        for dist, kind, idx in stations:
            point = line.point_at(dist) if line else None
            trunk_node = self.node(point, label=f"RMU-{idx}" if kind == "rmu" else None)
            seg_len = max(dist - prev_dist, 1.0)
            sid = self.section(
                prev_node, trunk_node, Phase.ABC, line.vertices_between(prev_dist, dist) if line else None
            )
            self.device(sid, conductor_type, trunk_eq, length_m=seg_len)
            if first:
                self.device(
                    sid,
                    DeviceType.BREAKER,
                    breaker,
                    location=DeviceLocation.FROM,
                    phase=Phase.ABC,
                    label=f"{spec.name} feeder breaker",
                )
                first = False
            prev_node, prev_dist = trunk_node, dist
            if kind == "rmu":
                last = idx == spec.rmu_count and spec.tie is None and dist >= length
                prev_node = self._rmu(
                    trunk_node,
                    point,
                    line.bearing_at(dist) if line else 90.0,
                    busbar,
                    switch,
                    idx,
                    ring_out=not last,
                )
                dt_slots.append(prev_node)
            elif kind == "tap" and transformer and tap:
                self._hvds_tap(
                    trunk_node, point, line.bearing_at(dist) if line else 90.0, idx, tap, fuse, transformer
                )

        if not hvds and transformer and lateral:
            slots = dt_slots or [prev_node]
            for i in range(spec.dt_count):
                self._three_phase_dt(slots[i % len(slots)], i, busbar, breaker, fuse, lateral, transformer)

        if spec.tie is not None:
            self._tie(prev_node, busbar, switch)

        assert self.editor is not None
        network = self.editor.network()
        feeder = Feeder(
            code=self.code,
            name=spec.name.upper(),
            substation_code=self.substation.code,
            voltage_kv=self.substation.voltage_secondary_kv,
            mode=spec.mode,
            status=DesignStatus.DRAFT,
        )
        return BuildResult(feeder, network, self.commands, bill_of_quantities(network), self.warnings)

    def _trunk_line(self) -> Polyline | None:
        spec = self.spec
        if not self.geo:
            return None
        if len(spec.route) >= 2:
            return Polyline(list(spec.route))
        start = spec.start or self.substation.location or (spec.route[0] if spec.route else None)
        if start is None:
            raise ValidationFailedError("Geo mode needs a route, a start point or a substation location")
        end = spec.destination or offset(start, 90.0, spec.trunk_length_m)
        return Polyline([start, end])

    def _rmu(
        self,
        trunk_node: str,
        point: LonLat | None,
        heading: float,
        busbar: Equipment,
        switch: Equipment,
        idx: int,
        *,
        ring_out: bool = True,
    ) -> str:
        """RMU: ring-in switch -> bus -> ring-out switch. Returns the ring-out node (or the bus at the end)."""
        bus = self.node(offset(point, heading, 2) if point else None, label=f"RMU-{idx} bus")
        s_in = self.section(trunk_node, bus, Phase.ABC)
        self.device(s_in, DeviceType.OVERHEAD_LINE, busbar, length_m=2.0)
        self.device(
            s_in,
            DeviceType.SWITCH,
            switch,
            location=DeviceLocation.FROM,
            phase=Phase.ABC,
            label=f"RMU-{idx} ring-in",
        )
        if not ring_out:
            return bus
        out = self.node(offset(point, heading, 4) if point else None)
        s_out = self.section(bus, out, Phase.ABC)
        self.device(s_out, DeviceType.OVERHEAD_LINE, busbar, length_m=2.0)
        self.device(
            s_out,
            DeviceType.SWITCH,
            switch,
            location=DeviceLocation.TO,
            phase=Phase.ABC,
            label=f"RMU-{idx} ring-out",
        )
        return out

    def _load(self, at: str, point: LonLat | None, phase: Phase, heading: float, kva: float) -> None:
        spec = self.spec
        load_node = self.node(offset(point, heading, 8) if point else None)
        sid = self.section(at, load_node, phase)
        device_id = self.device(sid, DeviceType.SPOT_LOAD, None, phase=phase)
        self._apply(
            AddLoad(
                load=CustomerLoad(
                    device_id=device_id,
                    customer_id=f"{device_id}-C1",
                    consumer_class=spec.load_class,
                    kva=round(kva, 3),
                    power_factor_pct=spec.power_factor_pct,
                    phase=phase,
                )
            )
        )

    def _per_dt_kva(self, transformer: Equipment) -> float:
        spec = self.spec
        if spec.target_load_kva is not None and spec.dt_count:
            return spec.target_load_kva / spec.dt_count
        return (transformer.rated_kva or 0) * 0.5

    def _hvds_tap(
        self,
        trunk_node: str,
        point: LonLat | None,
        heading: float,
        i: int,
        tap: tuple[DeviceType, Equipment],
        fuse: Equipment,
        transformer: Equipment,
    ) -> None:
        phase = _PHASE_ROTATION[i % 3]
        side = heading + (90 if i % 2 == 0 else -90)
        tap_point = offset(point, side, self.spec.tap_length_m) if point else None
        dt_node = self.node(tap_point, label=f"DT-{i + 1}")
        sid = self.section(trunk_node, dt_node, phase)
        self.device(sid, *tap, length_m=self.spec.tap_length_m)
        self.device(sid, DeviceType.FUSE, fuse, location=DeviceLocation.FROM, phase=phase)
        self.device(
            sid,
            DeviceType.TRANSFORMER,
            transformer,
            location=DeviceLocation.TO,
            label=f"TRF-{i + 1}:{self.spec.name.upper()}",
        )
        self._load(dt_node, tap_point, phase, side, self._per_dt_kva(transformer))

    def _three_phase_dt(
        self,
        bus: str,
        i: int,
        busbar: Equipment,
        breaker: Equipment,
        fuse: Equipment,
        lateral: tuple[DeviceType, Equipment],
        transformer: Equipment,
    ) -> None:
        editor = self.editor
        assert editor is not None
        bus_point = editor.nodes[bus].lonlat
        side = 0.0 + (i * 47) % 360  # spread laterals around the RMU
        tee = self.node(offset(bus_point, side, 3) if bus_point else None)
        s_tee = self.section(bus, tee, Phase.ABC)
        self.device(s_tee, DeviceType.OVERHEAD_LINE, busbar, length_m=1.0)
        dt_fuse = self._fuse_for(transformer, fuse)
        if dt_fuse is not None:
            self.device(s_tee, DeviceType.FUSE, dt_fuse, location=DeviceLocation.FROM, phase=Phase.ABC)
        else:
            self.device(s_tee, DeviceType.BREAKER, breaker, location=DeviceLocation.FROM, phase=Phase.ABC)
        dt_point = offset(bus_point, side, self.spec.lateral_length_m) if bus_point else None
        dt_node = self.node(dt_point, label=f"DT-{i + 1}")
        s_lat = self.section(tee, dt_node, Phase.ABC)
        self.device(s_lat, *lateral, length_m=self.spec.lateral_length_m)
        self.device(
            s_lat,
            DeviceType.TRANSFORMER,
            transformer,
            location=DeviceLocation.TO,
            label=f"TRF-{i + 1}:{self.spec.name.upper()}",
        )
        self._load(dt_node, dt_point, Phase.ABC, side, self._per_dt_kva(transformer))

    def _fuse_for(self, transformer: Equipment, preferred: Equipment) -> Equipment | None:
        """A fuse rated within the usual multiple (1.5-3x unless learned) of the transformer full-load current (preferred first), or None."""
        fl = transformer.primary_full_load_current_a() or 0.0
        if fl <= 0:
            return preferred
        kv = self.substation.voltage_secondary_kv

        low, high = self.practice.get("fuse_window") or (1.5, 3.0)

        def fits(f: Equipment) -> bool:
            return low * fl <= (f.rated_current_a or 0) <= high * fl and (f.rated_kv or kv) >= kv * 0.9

        if fits(preferred):
            return preferred
        options = [f for f in self.library.of_type(EquipmentType.FUSE) if fits(f) and not f.is_placeholder]
        return min(options, key=lambda f: abs((f.rated_current_a or 0) - 2 * fl), default=None)

    def _tie(self, at: str, busbar: Equipment, switch: Equipment) -> None:
        tie = self.spec.tie
        assert tie is not None
        assert self.editor is not None
        node_id = tie.to_node or f"{tie.to_feeder}:TIE"
        point = self.editor.nodes[at].lonlat
        tie_point = tie.to_lonlat or (offset(point, 0, 5) if point else None)
        self._apply(
            AddNode(
                node=Node(id=node_id, lonlat=tie_point if self.geo else None, label=f"Tie to {tie.to_feeder}")
            )
        )
        sid = self.section(at, node_id, Phase.ABC)
        length = haversine_m(point, tie_point) if (self.geo and point and tie_point) else 5.0
        run = (DeviceType.OVERHEAD_LINE, busbar)
        if length > 20:
            run = self._line(self.spec.trunk_equipment, "trunk_cable_3p", "trunk_overhead")
        self.device(
            sid,
            *run,
            length_m=max(length, 1.0),
        )
        self.device(
            sid,
            DeviceType.SWITCH,
            switch,
            location=DeviceLocation.TO,
            phase=Phase.NONE,
            state=SwitchState.OPEN,
            label=f"NOP to {tie.to_feeder}",
        )


_PREFIX = {
    DeviceType.BREAKER: "CB",
    DeviceType.SWITCH: "SW",
    DeviceType.FUSE: "FU",
    DeviceType.TRANSFORMER: "DT",
    DeviceType.SPOT_LOAD: "LD",
    DeviceType.RECLOSER: "RC",
    DeviceType.SECTIONALIZER: "SC",
    DeviceType.SHUNT_CAPACITOR: "CP",
    DeviceType.REGULATOR: "RG",
    DeviceType.PV: "PV",
    DeviceType.BESS: "BESS",
    DeviceType.GENERATOR: "GEN",
}


def bill_of_quantities(net: FeederNetwork) -> dict[str, Any]:
    counts: Counter[str] = Counter()
    lengths: defaultdict[str, float] = defaultdict(float)
    for d in net.devices:
        if d.type.is_conductor:
            lengths[d.equipment_id or "?"] += d.length_m or 0.0
        elif d.type.is_der:
            counts[f"{d.type.value}:{d.attributes.get('kw') or '?'} kW"] += 1
        elif d.type is not DeviceType.SPOT_LOAD:
            counts[f"{d.type.value}:{d.equipment_id}"] += 1
    return {
        "items": dict(sorted(counts.items())),
        "conductor_m": {k: round(v, 1) for k, v in sorted(lengths.items())},
        "connected_kva": round(sum(ld.kva for ld in net.loads), 1),
    }


def next_feeder_code(substation_code: str, existing: set[str], kv: float = 11.0) -> str:
    kv_text = f"{int(kv)}" if float(kv).is_integer() else f"{kv}"
    numbers = [
        int(c.rsplit("-", 1)[1])
        for c in existing
        if c.startswith(f"{substation_code}-{kv_text}KV-") and c.rsplit("-", 1)[1].isdigit()
    ]
    return f"{substation_code}-{kv_text}KV-{(max(numbers, default=900_000) + 1):06d}"


def build_feeder(
    spec: FeederDesignSpec,
    library: EquipmentLibrary,
    substation: Substation,
    existing_codes: set[str] | None = None,
    defaults: dict[str, str] | None = None,
    practice: dict[str, Any] | None = None,
) -> BuildResult:
    practice = practice or {}
    spec = spec.model_copy(
        update={
            "construction": spec.construction or Construction(practice.get("construction", "underground")),
            "dt_strategy": spec.dt_strategy or DtStrategy(practice.get("dt_strategy", "hvds_1p")),
            "power_factor_pct": spec.power_factor_pct or float(practice.get("power_factor_pct", 98.0)),
        }
    )
    # Feeder codes follow <SS>-<kV>KV-<6 digits>; the prefix is a short alphanumeric form of the substation code.
    prefix = (
        "FDR"
        if substation.code == UNASSIGNED
        else (re.sub(r"[^A-Z0-9]", "", substation.code.upper())[:6] or "FDR")
    )
    code = spec.feeder_code or next_feeder_code(
        prefix, existing_codes or set(), substation.voltage_secondary_kv
    )
    if existing_codes and code in existing_codes:
        raise ValidationFailedError(f"Feeder {code!r} already exists")
    if math.isnan(spec.trunk_length_m):
        raise ValidationFailedError("Invalid trunk length")
    return _Builder(spec, library, substation, code, defaults or {}, practice).run()
