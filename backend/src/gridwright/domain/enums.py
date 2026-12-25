"""Enumerations for the network model.

Codes mirror the CYME/CYMDIST 9.0 code tables so that import and export stay lossless.
Serialised values are readable strings; the CYME integer code is available through ``.cyme_code`` (``None`` for a
type CYME has no section-device code for).
"""

from __future__ import annotations

from enum import StrEnum


class DeviceType(StrEnum):
    CABLE = "cable"
    OVERHEAD_LINE = "overhead_line"
    TRANSFORMER = "transformer"
    BREAKER = "breaker"
    SWITCH = "switch"
    FUSE = "fuse"
    RECLOSER = "recloser"
    SECTIONALIZER = "sectionalizer"
    SHUNT_CAPACITOR = "shunt_capacitor"
    REGULATOR = "regulator"
    SPOT_LOAD = "spot_load"
    PV = "pv"  # photovoltaic system (inverter-connected), ratings in attributes (gridwright.domain.der)
    BESS = "bess"  # battery energy storage system
    GENERATOR = "generator"  # synchronous generator (diesel set, small hydro, CHP)

    @property
    def cyme_code(self) -> int | None:
        return _DEVICE_TO_CYME.get(self)

    @classmethod
    def from_cyme(cls, code: int) -> DeviceType:
        try:
            return _CYME_TO_DEVICE[code]
        except KeyError as exc:
            raise ValueError(f"Unsupported CYME device type code: {code}") from exc

    @property
    def is_conductor(self) -> bool:
        return self in (DeviceType.CABLE, DeviceType.OVERHEAD_LINE)

    @property
    def is_protective(self) -> bool:
        return self in (DeviceType.BREAKER, DeviceType.FUSE, DeviceType.RECLOSER, DeviceType.SECTIONALIZER)

    @property
    def is_switching(self) -> bool:
        return self.is_protective or self is DeviceType.SWITCH

    @property
    def is_der(self) -> bool:
        """Distributed energy resource: a shunt device that injects power at its node."""
        return self in (DeviceType.PV, DeviceType.BESS, DeviceType.GENERATOR)


# CYME DeviceType codes (CYMSECTIONDEVICE.DeviceType). Photovoltaic 45 and BESS 80 as CYME writes them (NREL DiTTo's
# CYME writer uses the same codes); the synchronous generator has no code here: its CYME number could not be
# confirmed, so a generator is not given one (cyme_code is None) and a CYME import never produces one.
_DEVICE_TO_CYME: dict[DeviceType, int] = {
    DeviceType.CABLE: 1,
    DeviceType.OVERHEAD_LINE: 2,
    DeviceType.REGULATOR: 4,
    DeviceType.TRANSFORMER: 5,
    DeviceType.BREAKER: 8,
    DeviceType.RECLOSER: 10,
    DeviceType.SECTIONALIZER: 12,
    DeviceType.SWITCH: 13,
    DeviceType.FUSE: 14,
    DeviceType.SHUNT_CAPACITOR: 17,
    DeviceType.SPOT_LOAD: 20,
    DeviceType.PV: 45,
    DeviceType.BESS: 80,
}
_CYME_TO_DEVICE = {v: k for k, v in _DEVICE_TO_CYME.items()}


class Phase(StrEnum):
    """Phase set of a section or device (CYME codes 0..7)."""

    NONE = "NONE"
    A = "A"
    B = "B"
    C = "C"
    AB = "AB"
    AC = "AC"
    BC = "BC"
    ABC = "ABC"

    @property
    def cyme_code(self) -> int:
        return _PHASE_TO_CYME[self]

    @classmethod
    def from_cyme(cls, code: int | None) -> Phase:
        return _CYME_TO_PHASE.get(code or 0, Phase.NONE)

    @classmethod
    def from_conductors(cls, phases: set[str] | frozenset[str]) -> Phase:
        return Phase("".join(sorted(phases))) if phases else Phase.NONE

    @property
    def conductors(self) -> frozenset[str]:
        return frozenset() if self is Phase.NONE else frozenset(self.value)

    @property
    def size(self) -> int:
        return len(self.conductors)

    def issubset(self, other: Phase) -> bool:
        return self.conductors <= other.conductors


_PHASE_TO_CYME: dict[Phase, int] = {
    Phase.NONE: 0,
    Phase.A: 1,
    Phase.B: 2,
    Phase.C: 3,
    Phase.AB: 4,
    Phase.AC: 5,
    Phase.BC: 6,
    Phase.ABC: 7,
}
_CYME_TO_PHASE = {v: k for k, v in _PHASE_TO_CYME.items()}


class DeviceLocation(StrEnum):
    """Where a device sits on its section (CYMSECTIONDEVICE.Location)."""

    BODY = "body"
    FROM = "from"
    TO = "to"

    @property
    def cyme_code(self) -> int:
        return {DeviceLocation.BODY: 0, DeviceLocation.FROM: 1, DeviceLocation.TO: 2}[self]

    @classmethod
    def from_cyme(cls, code: int | None) -> DeviceLocation:
        return {1: DeviceLocation.FROM, 2: DeviceLocation.TO}.get(code or 0, DeviceLocation.BODY)


class SwitchState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"


class EquipmentType(StrEnum):
    """Catalogue of the equipment library. Values are stable identifiers used in files and APIs."""

    CABLE = "cable"
    CABLE_CONDUCTOR = "cable_conductor"
    CABLE_INSULATION = "cable_insulation"
    CABLE_CONCENTRIC_NEUTRAL = "cable_concentric_neutral"
    OVERHEAD_LINE = "overhead_line"
    OVERHEAD_LINE_UNBALANCED = "overhead_line_unbalanced"
    CONDUCTOR = "conductor"
    SPACING = "spacing"
    TRANSFORMER = "transformer"
    FUSE = "fuse"
    BREAKER = "breaker"
    SWITCH = "switch"
    RECLOSER = "recloser"
    SECTIONALIZER = "sectionalizer"
    SOURCE = "source"
    SHUNT_CAPACITOR = "shunt_capacitor"
    REGULATOR = "regulator"
    OTHER = "other"

    @classmethod
    def for_device(cls, device_type: DeviceType) -> EquipmentType | None:
        return _DEVICE_TO_EQUIPMENT.get(device_type)


_DEVICE_TO_EQUIPMENT: dict[DeviceType, EquipmentType] = {
    DeviceType.CABLE: EquipmentType.CABLE,
    DeviceType.OVERHEAD_LINE: EquipmentType.OVERHEAD_LINE,
    DeviceType.TRANSFORMER: EquipmentType.TRANSFORMER,
    DeviceType.BREAKER: EquipmentType.BREAKER,
    DeviceType.SWITCH: EquipmentType.SWITCH,
    DeviceType.FUSE: EquipmentType.FUSE,
    DeviceType.RECLOSER: EquipmentType.RECLOSER,
    DeviceType.SECTIONALIZER: EquipmentType.SECTIONALIZER,
    DeviceType.SHUNT_CAPACITOR: EquipmentType.SHUNT_CAPACITOR,
    DeviceType.REGULATOR: EquipmentType.REGULATOR,
}


class NetworkMode(StrEnum):
    GEO = "geo"
    SCHEMATIC = "schematic"


class DesignStatus(StrEnum):
    DRAFT = "draft"
    APPROVED = "approved"
    IMPORTED = "imported"


class HierarchyLevel(StrEnum):
    CIRCLE = "circle"
    DIVISION = "division"
    SUB_DIVISION = "sub_division"
    SUBSTATION = "substation"
    FEEDER = "feeder"
