"""Distributed energy resources (PV, battery storage, generators) as network devices: the attribute convention.

A DER is a shunt device: it sits at a node, normally at the ``to`` end of a short section of its own (as a shunt
capacitor does), and carries its ratings in ``Device.attributes`` (there is no equipment library record):

* every DER: ``kw`` - active power rating, kW AC (> 0); ``kva`` - apparent power rating (inverter or machine,
  optional); ``pf`` - power factor set point (-1..1, default 1)
* ``pv``: ``control_mode`` - ``fixed_pf`` (default), ``volt_var`` (IEEE 1547-2018 category B curve) or
  ``volt_watt``
* ``bess``: ``kwh`` - energy capacity (> 0); ``soc_min_pct`` / ``soc_max_pct`` - usable state-of-charge window
  (default 10 / 100); ``soc_initial_pct`` (default 50); ``efficiency_pct`` - round-trip efficiency (optional);
  ``dispatch_mode`` - ``discharge``, ``charge``, ``idle`` (default) or ``schedule``; ``schedule`` - 24 hourly kW
  values (+ discharge, - charge) for ``schedule``
* ``generator``: nothing else (``kva`` / ``pf`` as above)

``added_by`` records where a DER came from (``gridwright-study`` for an applied study recommendation).
The Gridwright Study service exports these attributes to OpenDSS exactly as a what-if ``add_der`` edit
(``gridwright-study/src/gridwright_study/core/export.py``), so a stored DER and the same DER added by a what-if give the
same results.
"""

from __future__ import annotations

import math
from typing import Any

from gridwright.domain.enums import DeviceType
from gridwright.domain.network import Device

DER_TYPES = frozenset({DeviceType.PV, DeviceType.BESS, DeviceType.GENERATOR})
PV_CONTROL_MODES = ("fixed_pf", "volt_var", "volt_watt")
BESS_DISPATCH_MODES = ("discharge", "charge", "idle", "schedule")
LABELS = {DeviceType.PV: "PV", DeviceType.BESS: "battery", DeviceType.GENERATOR: "generator"}
#: Device id prefix of each DER type (builder, study recommendations).
ID_PREFIX = {DeviceType.PV: "PV", DeviceType.BESS: "BESS", DeviceType.GENERATOR: "GEN"}


def number(value: Any) -> float | None:
    """A finite number, or None (booleans and text are not numbers)."""
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        f = float(value)
    except ValueError:
        return None
    return f if math.isfinite(f) else None


def der_kw(device: Device) -> float:
    """Active power rating (kW, 0 when missing)."""
    return max(0.0, number(device.attributes.get("kw")) or 0.0)


def der_kva(device: Device) -> float:
    """Apparent power rating (kVA): the ``kva`` attribute, else the kW rating."""
    return max(0.0, number(device.attributes.get("kva")) or der_kw(device))


def rating_problems(device: Device) -> list[str]:
    """What is wrong with the ratings of a DER device (empty when it can be studied)."""
    a = device.attributes
    out: list[str] = []
    kw = number(a.get("kw"))
    if kw is None or kw <= 0:
        out.append("kW rating (attribute kw) must be a positive number")
    kva = number(a.get("kva"))
    if a.get("kva") is not None and (kva is None or kva <= 0):
        out.append("kVA rating must be a positive number")
    elif kva is not None and kw is not None and kw > 0 and kva < kw:
        out.append(f"kVA rating {kva:g} is below the kW rating {kw:g}")
    pf = number(a.get("pf"))
    if a.get("pf") is not None and (pf is None or not 0 < abs(pf) <= 1):
        out.append("power factor must be within -1..1 and not 0")
    if device.type is DeviceType.PV:
        mode = a.get("control_mode")
        if mode is not None and mode not in PV_CONTROL_MODES:
            out.append(f"control mode {mode!r} is not one of {', '.join(PV_CONTROL_MODES)}")
    if device.type is DeviceType.BESS:
        kwh = number(a.get("kwh"))
        if kwh is None or kwh <= 0:
            out.append("energy capacity (attribute kwh) must be a positive number")
        lo, hi = number(a.get("soc_min_pct")), number(a.get("soc_max_pct"))
        lo = 10.0 if lo is None else lo
        hi = 100.0 if hi is None else hi
        if not 0 <= lo < hi <= 100:
            out.append(f"state-of-charge window {lo:g}-{hi:g} % is not within 0-100 % with min below max")
        eff = number(a.get("efficiency_pct"))
        if a.get("efficiency_pct") is not None and (eff is None or not 0 < eff <= 100):
            out.append("round-trip efficiency must be within 0-100 %")
        mode = a.get("dispatch_mode")
        if mode is not None and mode not in BESS_DISPATCH_MODES:
            out.append(f"dispatch mode {mode!r} is not one of {', '.join(BESS_DISPATCH_MODES)}")
        schedule = a.get("schedule")
        if mode == "schedule" and not (
            isinstance(schedule, list)
            and len(schedule) == 24
            and all(number(v) is not None for v in schedule)
        ):
            out.append("a scheduled battery needs 24 hourly kW values (attribute schedule)")
    return out
