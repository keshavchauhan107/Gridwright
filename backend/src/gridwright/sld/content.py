"""What a diagram shows of a network: which devices are drawn, and the fields rendered from the network.

A ref'd element carries ``kind``, ``name``, ``state``, ``equipment`` and ``params`` rendered from the device
and its library record (docs/sld-document.md, section 3). They are written on every render; on save only
``name``, ``state``, ``equipment`` and ``kind`` are read back, ``params`` never.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from gridwright.domain.enums import DeviceLocation, DeviceType, EquipmentType
from gridwright.domain.equipment import Equipment, EquipmentLibrary
from gridwright.domain.network import Device, FeederNetwork, Node, Section
from gridwright.sld.document import (
    SHUNT_PINS,
    SOURCE_KIND,
    STATE_KEYS,
    Element,
    EquipmentRef,
    device_kind,
    source_ref,
    symbols,
)

_ORDER = {DeviceLocation.FROM: 0, DeviceLocation.BODY: 1, DeviceLocation.TO: 2}


class Drawn:
    """The part of a network a diagram draws: valid sections and, per section, their symbols.

    Sections that start and end at the same node or refer to unknown nodes, devices on unknown sections,
    and conductors are not drawn; a save carries them over untouched.
    """

    def __init__(self, net: FeederNetwork) -> None:
        nodes = {n.id for n in net.nodes}
        self.sections: dict[str, Section] = {}
        for s in {s.id: s for s in net.sections}.values():  # a repeated id: the last one, as edits keep
            if s.from_node != s.to_node and s.from_node in nodes and s.to_node in nodes:
                self.sections[s.id] = s
        self.series: dict[str, list[Device]] = defaultdict(list)
        self.shunts: dict[str, list[Device]] = defaultdict(list)
        self.devices: dict[str, Device] = {}
        self.kinds: dict[str, str] = {}
        for d in {d.uid: d for d in net.devices}.values():
            kind = device_kind(d)
            if kind is None or d.section_id not in self.sections:
                continue
            self.devices[d.uid] = d
            self.kinds[d.uid] = kind
            (self.shunts if kind in SHUNT_PINS else self.series)[d.section_id].append(d)
        for devices in self.series.values():
            devices.sort(key=lambda d: _ORDER.get(d.location, 1))  # stable: CYME order within a location

    def symbols_of(self, section_id: str) -> list[Device]:
        return [*self.series.get(section_id, ()), *self.shunts.get(section_id, ())]


def short(identifier: str) -> str:
    return identifier.rsplit(":", 1)[-1]


def device_name(device: Device) -> str:
    return device.label or short(device.id)


def node_name(node: Node) -> str:
    return node.label or node.id


def _number(value: Any) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    rounded = round(float(value), 6)
    return int(rounded) if rounded.is_integer() else rounded


def _set(params: dict[str, Any], declared: tuple[str, ...], key: str, value: Any) -> None:
    if key in declared and value is not None and value != "":
        params[key] = value


class Content:
    """Rendered fields of the elements of one network."""

    def __init__(self, net: FeederNetwork, library: EquipmentLibrary | None = None) -> None:
        self.net = net
        self.library = library
        self.kva: dict[str, float] = defaultdict(float)
        self.kw: dict[str, float] = defaultdict(float)
        for ld in net.loads:
            self.kva[ld.device_id] += ld.kva
            self.kw[ld.device_id] += ld.kva * ld.power_factor_pct / 100.0

    def _record(self, device: Device) -> Equipment | None:
        etype = EquipmentType.for_device(device.type)
        if self.library is None or etype is None or not device.equipment_id:
            return None
        return self.library.get(etype, device.equipment_id)

    def params(self, device: Device, kind: str) -> dict[str, Any]:
        """Display values for the symbol's on-canvas label, in the units the symbol declares."""
        spec = symbols().get(kind)
        declared = spec.params if spec else ()
        out: dict[str, Any] = {}
        record = self._record(device)
        if device.type is DeviceType.SPOT_LOAD and device.id in self.kva:
            kva, kw = self.kva[device.id], self.kw[device.id]
            _set(out, declared, "P", _number(kw / 1000.0))
            _set(out, declared, "cosphi", _number(kw / kva) if kva else None)
        if (
            device.type.is_der
        ):  # ratings are attributes (gridwright.domain.der); symbol units: genset P kW, battery E kWh
            _set(out, declared, "P", _number(device.attributes.get("kw")))
            _set(out, declared, "E", _number(device.attributes.get("kwh")))
        if record is None:
            return out
        p = record.params
        _set(out, declared, "In", _number(record.rated_current_a))
        _set(out, declared, "Icu", _number(p.get("interrupting_ka")))
        if device.type is DeviceType.TRANSFORMER:
            rated = _number(record.rated_kva)
            _set(out, declared, "S", _number(rated / 1000.0) if rated is not None else None)
            hv, lv = _number(p.get("primary_kv")), _number(p.get("secondary_kv"))
            _set(out, declared, "ratio", f"{hv:g}/{lv:g}" if hv is not None and lv is not None else None)
        elif device.type is DeviceType.REGULATOR:
            boost, buck = _number(p.get("max_boost_pct")), _number(p.get("max_buck_pct"))
            if boost is not None and buck is not None:
                _set(out, declared, "ratio", f"+{boost:g}/-{buck:g}%")
        elif device.type is DeviceType.SHUNT_CAPACITOR:
            kvar = _number(p.get("kvar"))
            _set(out, declared, "Q", _number(kvar / 1000.0) if kvar is not None else None)
        return out

    def fields(self, device: Device) -> dict[str, Any]:
        """``kind``, ``name``, ``ref``, ``state``, ``equipment`` and ``params`` of a device's element."""
        kind = device_kind(device) or "load-switch"
        etype = EquipmentType.for_device(device.type)
        state_key = STATE_KEYS.get(kind)
        return {
            "kind": kind,
            "name": device_name(device),
            "ref": device.uid,
            "state": {state_key: device.is_open} if state_key else None,
            "equipment": (
                EquipmentRef(type=etype.value, id=device.equipment_id)
                if etype and device.equipment_id
                else None
            ),
            "params": self.params(device, kind) or None,
        }

    def element(self, device: Device, element_id: str) -> Element:
        return Element(id=element_id, **self.fields(device))

    def source_fields(self) -> dict[str, Any]:
        source = self.net.source
        assert source is not None
        return {
            "kind": SOURCE_KIND,
            "name": f"{source.kvll:g} kV source",
            "ref": source_ref(source.id),
            "state": None,
            "equipment": (
                EquipmentRef(type=EquipmentType.SOURCE.value, id=source.equipment_id)
                if source.equipment_id
                else None
            ),
            "params": None,
        }
