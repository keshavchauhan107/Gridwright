"""Equipment properties: what a device shows and what can be set on it (docs/sld-document.md, section 6).

A property belongs to one of two groups:

* **nameplate** - a fact of the equipment type, read from the library record (:class:`Equipment` typed fields
  and ``params``). Read-only on a device: to change it, pick another library record.
* **setting** - chosen per installed device, stored in ``Device.attributes["settings"]``, editable, with a
  default. Written with the ``update_device`` command's ``settings`` (a ``null`` value removes the key).

The registry lists them per equipment type, in display order. It is published as
``docs/nahb-schema/equipment-properties.json`` (``gridwright schemas``) and served by
``GET /api/v1/equipment/properties``.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from gridwright.domain.enums import DeviceType, EquipmentType
from gridwright.domain.equipment import Equipment

SETTINGS_KEY = "settings"  # key of Device.attributes that holds the settings

PropertyGroup = Literal["nameplate", "setting"]
PropertyType = Literal["number", "integer", "string", "boolean", "enum"]


class PropertyDef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str
    label: str
    group: PropertyGroup
    type: PropertyType
    unit: str | None = None
    source: str | None = None  # nameplate: field of the library record, "rated_kva" or "params.z1_pct"
    default: float | int | str | bool | None = None
    minimum: float | None = None
    maximum: float | None = None
    options: list[str] | None = None
    help: str | None = None


class SettingsError(ValueError):
    """A setting that cannot be written (unknown key, nameplate key, wrong type, out of range)."""


def _plate(
    key: str,
    label: str,
    type_: PropertyType = "number",
    unit: str | None = None,
    *,
    source: str | None = None,
) -> PropertyDef:
    typed = key in ("rated_kv", "rated_kva", "rated_current_a", "phases", "description")
    return PropertyDef(
        key=key, label=label, group="nameplate", type=type_, unit=unit, source=source or (key if typed else f"params.{key}")
    )  # fmt: skip


def _setting(
    key: str,
    label: str,
    type_: PropertyType = "number",
    unit: str | None = None,
    *,
    default: float | int | str | bool | None = None,
    minimum: float | None = None,
    maximum: float | None = None,
    options: list[str] | None = None,
    help: str | None = None,
) -> PropertyDef:
    return PropertyDef(
        key=key, label=label, group="setting", type=type_, unit=unit, default=default,
        minimum=minimum, maximum=maximum, options=options, help=help,
    )  # fmt: skip


_RATED_KV = _plate("rated_kv", "Rated voltage", unit="kV")
_RATED_A = _plate("rated_current_a", "Rated current", unit="A")
_INTERRUPTING = _plate("interrupting_ka", "Interrupting rating", unit="kA")
_REMOTE = _plate("remote_controlled", "Remote controlled", "boolean")
_AUTOMATED = _plate("automated", "Automated", "boolean")
_MAKER = _plate("manufacturer", "Manufacturer", "string")
_MODEL = _plate("model", "Model", "string")
_PICKUP = _setting("pickup_a", "Pickup current", unit="A", minimum=0, help="Phase overcurrent pickup")
_SEQUENCE = [
    _plate("r1_ohm_per_km", "R1", unit="ohm/km"),
    _plate("x1_ohm_per_km", "X1", unit="ohm/km"),
    _plate("r0_ohm_per_km", "R0", unit="ohm/km"),
    _plate("x0_ohm_per_km", "X0", unit="ohm/km"),
    _plate("b1_us_per_km", "B1", unit="uS/km"),
    _plate("b0_us_per_km", "B0", unit="uS/km"),
    _plate("rated_current_a", "Ampacity", unit="A"),
]

REGISTRY: dict[EquipmentType, list[PropertyDef]] = {
    EquipmentType.TRANSFORMER: [
        _plate("rated_kva", "Rated power", unit="kVA"),
        _plate("primary_kv", "Primary voltage", unit="kV"),
        _plate("secondary_kv", "Secondary voltage", unit="kV"),
        _plate("phases", "Phases", "integer"),
        _plate("z1_pct", "Positive-sequence impedance Z1", unit="%"),
        _plate("z0_pct", "Zero-sequence impedance Z0", unit="%"),
        _plate("xr_ratio", "X/R ratio"),
        _plate("no_load_loss_kw", "No-load loss", unit="kW"),
        _plate("connection", "Connection", "string"),
        _plate("vector_group", "Vector group", "string"),
        _plate("phase_shift", "Phase shift", unit="deg"),
        _plate("insulation_type", "Insulation", "string"),
        _setting("tap_count", "Number of taps", "integer", default=5, minimum=1, maximum=65),
        _setting("tap_step_pct", "Tap step", unit="%", default=2.5, minimum=0, maximum=10),
        _setting(
            "tap_position",
            "Tap position",
            "integer",
            default=0,
            help="0 = nominal; within +/-(number of taps - 1)/2",
        ),
        _setting("tap_side", "Tap side", "enum", default="primary", options=["primary", "secondary"]),
    ],
    EquipmentType.REGULATOR: [
        _RATED_KV,
        _plate("rated_kva", "Rated power", unit="kVA"),
        _plate("max_boost_pct", "Maximum boost", unit="%"),
        _plate("max_buck_pct", "Maximum buck", unit="%"),
        _plate("taps", "Number of taps", "integer"),
        _setting("tap_position", "Tap position", "integer", default=0, minimum=-32, maximum=32),
        _setting("target_voltage_pu", "Target voltage", unit="pu", default=1.0, minimum=0.8, maximum=1.2),
        _setting("bandwidth_pct", "Bandwidth", unit="%", default=2.0, minimum=0, maximum=10),
        _setting("control_mode", "Control mode", "enum", default="auto", options=["auto", "manual"]),
    ],
    EquipmentType.BREAKER: [
        _RATED_KV,
        _RATED_A,
        _INTERRUPTING,
        _plate("interrupting_time_s", "Interrupting time", unit="s"),
        _REMOTE,
        _AUTOMATED,
        _MAKER,
        _MODEL,
        _PICKUP,
        _setting("time_dial", "Time dial", default=1.0, minimum=0.01, maximum=100),
        _setting("instantaneous_a", "Instantaneous pickup", unit="A", minimum=0),
        _setting("reclose_enabled", "Auto-reclose", "boolean", default=False),
    ],
    EquipmentType.RECLOSER: [
        _RATED_KV,
        _RATED_A,
        _INTERRUPTING,
        _plate("interrupting_time_s", "Interrupting time", unit="s"),
        _REMOTE,
        _AUTOMATED,
        _plate("recloser_type", "Recloser type", "string"),
        _MAKER,
        _MODEL,
        _PICKUP,
        _setting("shots_to_lockout", "Shots to lockout", "integer", default=4, minimum=1, maximum=5),
        _setting("fast_curve_ops", "Fast-curve operations", "integer", default=2, minimum=0, maximum=4),
        _setting("reclose_interval_s", "Reclose interval", unit="s", default=2.0, minimum=0, maximum=600),
    ],
    EquipmentType.SECTIONALIZER: [
        _RATED_KV,
        _RATED_A,
        _INTERRUPTING,
        _setting("counts_to_open", "Counts to open", "integer", default=3, minimum=1, maximum=5),
        _setting("reset_time_s", "Reset time", unit="s", default=30, minimum=0, maximum=3600),
    ],
    EquipmentType.SWITCH: [_RATED_KV, _RATED_A, _INTERRUPTING, _REMOTE, _AUTOMATED],
    EquipmentType.FUSE: [
        _RATED_KV,
        _RATED_A,
        _INTERRUPTING,
        _plate("tcc_rating", "TCC rating", "string"),
        _MAKER,
        _MODEL,
    ],
    EquipmentType.SHUNT_CAPACITOR: [
        _RATED_KV,
        _plate("kvar", "Rated reactive power", unit="kvar"),
        _plate("losses_kw", "Losses", unit="kW"),
        _setting("steps_in_service", "Steps in service", "integer", default=1, minimum=0, maximum=32),
        _setting(
            "control_mode",
            "Control mode",
            "enum",
            default="fixed",
            options=["fixed", "voltage", "var", "time"],
        ),
        _setting("on_setpoint", "Switch-on setpoint", help="In the unit of the control mode"),
        _setting("off_setpoint", "Switch-off setpoint", help="In the unit of the control mode"),
    ],
    EquipmentType.CABLE: [
        *_SEQUENCE,
        _RATED_KV,
        _plate("phases", "Phases", "integer"),
        _plate("cable_type", "Type", "string"),
    ],
    EquipmentType.OVERHEAD_LINE: [
        *_SEQUENCE,
        _plate("phases", "Phases", "integer"),
        _plate("phase_conductor", "Phase conductor", "string"),
        _plate("neutral_conductor", "Neutral conductor", "string"),
        _plate("spacing", "Conductor spacing", "string"),
    ],
    EquipmentType.SOURCE: [
        _RATED_KV,
        _plate("capacity_mva", "Capacity", unit="MVA"),
        _plate("r1_ohm", "R1", unit="ohm"),
        _plate("x1_ohm", "X1", unit="ohm"),
        _plate("r0_ohm", "R0", unit="ohm"),
        _plate("x0_ohm", "X0", unit="ohm"),
        _setting(
            "operating_voltage_pu", "Operating voltage", unit="pu", default=1.0, minimum=0.8, maximum=1.2
        ),
    ],
}


def properties_of(equipment_type: EquipmentType | None) -> list[PropertyDef]:
    return REGISTRY.get(equipment_type, []) if equipment_type is not None else []


def registry_json() -> dict[str, list[dict[str, Any]]]:
    """The registry as served and published: ``{"<equipment type>": PropertyDef[]}``."""
    return {etype.value: [p.model_dump(mode="json") for p in props] for etype, props in REGISTRY.items()}


def _nameplate_value(prop: PropertyDef, equipment: Equipment | None) -> Any:
    if equipment is None or prop.source is None:
        return None
    if prop.source.startswith("params."):
        return equipment.params.get(prop.source.removeprefix("params."))
    return getattr(equipment, prop.source, None)


def resolve(
    equipment_type: EquipmentType | None, equipment: Equipment | None, settings: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """The properties of one device: ``[{...PropertyDef, value, editable, is_default}]``.

    Nameplate values come from the library record (``null`` when the record has none); settings from the
    device, else their default.
    """
    stored = settings or {}
    out: list[dict[str, Any]] = []
    for prop in properties_of(equipment_type):
        row = prop.model_dump(mode="json")
        if prop.group == "nameplate":
            row |= {"value": _nameplate_value(prop, equipment), "editable": False, "is_default": False}
        else:
            is_default = prop.key not in stored
            row |= {
                "value": prop.default if is_default else stored[prop.key],
                "editable": True,
                "is_default": is_default,
            }
        out.append(row)
    return out


def _check(prop: PropertyDef, value: Any) -> Any:
    numeric = isinstance(value, int | float) and not isinstance(value, bool)
    match prop.type:
        case "boolean":
            if not isinstance(value, bool):
                raise SettingsError(f"{prop.key} must be true or false")
        case "integer":
            if not numeric or float(value) != int(value):
                raise SettingsError(f"{prop.key} must be a whole number")
            value = int(value)
        case "number":
            if not numeric:
                raise SettingsError(f"{prop.key} must be a number")
        case "enum":
            if value not in (prop.options or []):
                raise SettingsError(f"{prop.key} must be one of {', '.join(prop.options or [])}")
        case "string":
            if not isinstance(value, str):
                raise SettingsError(f"{prop.key} must be text")
    if numeric and prop.type in ("integer", "number"):
        if prop.minimum is not None and value < prop.minimum:
            raise SettingsError(f"{prop.key} must be at least {prop.minimum:g}")
        if prop.maximum is not None and value > prop.maximum:
            raise SettingsError(f"{prop.key} must be at most {prop.maximum:g}")
    return value


def merge_settings(
    device_type: DeviceType, current: dict[str, Any], changes: dict[str, Any]
) -> dict[str, Any]:
    """``current`` settings of a device with ``changes`` merged in (``None`` removes a key).

    Raises :class:`SettingsError` for unknown keys, nameplate keys and values of the wrong type or out of range.
    """
    props = {p.key: p for p in properties_of(EquipmentType.for_device(device_type))}
    merged = dict(current)
    for key, value in changes.items():
        prop = props.get(key)
        if prop is None:
            raise SettingsError(f"{device_type.value} has no setting {key!r}")
        if prop.group != "setting":
            raise SettingsError(
                f"{key} is a nameplate value of the equipment type; pick another library record"
            )
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = _check(prop, value)
    if "tap_count" in props and ("tap_position" in changes or "tap_count" in changes):
        count = merged.get("tap_count", props["tap_count"].default) or 1
        position = merged.get("tap_position", props["tap_position"].default) or 0
        limit = (int(count) - 1) // 2
        if abs(int(position)) > limit:
            raise SettingsError(f"tap_position must be within -{limit}..{limit} for {count} taps")
    return merged
