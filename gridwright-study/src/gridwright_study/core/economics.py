"""Cost / benefit of a recommendation: yearly benefit, installed cost, simple payback and NPV.

Every price is in ``defaults/assumptions.yaml#economics`` (an assumption, reported) and can be given per request in
``options.economics`` (``energy_price_per_kwh``, ``demand_charge_per_kw_month``, ``voll_per_kwh``, ``discount_rate``,
``lifetime_years``, ``loss_load_factor``, ``currency``, ``costs: {...}``).

Benefits come only from figures the study verified (its ``effect``):

* peak losses saved (kW)            -> kWh/yr = kW x loss_load_factor x 8760, x energy price
* energy saved per day (kWh/day)    -> x 365 x energy price (CVR, battery losses)
* peak demand saved (kW)            -> x demand charge x 12
* energy not supplied saved (kWh/yr) -> x value of lost load (reliability)

Installed cost from the recommendation's edits (kvar of capacitors, kWh of batteries, protective devices, laterals
moved; set-point changes cost nothing). A recommendation with no priced benefit (PV siting, volt-var) gets none.
"""

from __future__ import annotations

from typing import Any

from gridwright_study.config import load_defaults, region_at


def settings(options: dict[str, Any], lonlat: tuple[float, float] | None = None) -> tuple[dict[str, Any], bool]:
    """Prices to use (those of the region ``lonlat`` lies in), and whether any came from the defaults file."""
    d = dict(load_defaults().get("economics") or {})
    regional = region_at(lonlat).get("economics") or {}
    d |= {**regional, "costs": {**(d.get("costs") or {}), **(regional.get("costs") or {})}}
    given = dict(options.get("economics") or {})
    costs = {**(d.get("costs") or {}), **(given.get("costs") or {})}
    out = {**d, **given, "costs": costs}
    return out, any(k not in given for k in d)


def _capex(edits: list[dict[str, Any]], c: dict[str, float]) -> float:
    total = 0.0
    for e in edits:
        op = e.get("op")
        if op == "add_capacitor":
            total += float(e.get("kvar") or 0) * c.get("capacitor_per_kvar", 0)
            if e.get("switched"):
                total += c.get("switched_capacitor_extra", 0)
        elif op == "add_der" and e.get("kind") == "bess":
            total += float(e.get("kwh") or 0) * c.get("bess_per_kwh", 0)
        elif op == "add_protection":
            total += c.get(str(e.get("protection") or "fuse"), 0)
        elif op == "set_phase":
            total += c.get("phase_move", 0)
        elif op in ("set_source", "set_control"):
            total += c.get("set_point_change", 0)
    return total


def evaluate(rec: dict[str, Any], prices: dict[str, Any]) -> dict[str, Any] | None:
    """Economics of one recommendation, or None when nothing in its effect has a price."""
    eff = rec.get("effect") or {}
    edits = (rec.get("scenario") or {}).get("edits") or []
    price = float(prices.get("energy_price_per_kwh", 0))
    demand = float(prices.get("demand_charge_per_kw_month", 0))
    llf = float(prices.get("loss_load_factor", 0.35))
    parts: dict[str, float] = {}
    basis: list[str] = []
    if "losses_kw" in eff and float(eff["losses_kw"]) < 0:
        kwh = -float(eff["losses_kw"]) * llf * 8760
        parts["losses"] = kwh * price
        basis.append(f"{-float(eff['losses_kw']):.2f} kW peak losses x {llf:g} loss load factor x 8760 h")
    if "energy_kwh_per_day" in eff and float(eff["energy_kwh_per_day"]) < 0:
        kwh = -float(eff["energy_kwh_per_day"]) * 365
        parts["energy"] = kwh * price
        basis.append(f"{-float(eff['energy_kwh_per_day']):.0f} kWh/day x 365")
    if "losses_kwh" in eff and float(eff["losses_kwh"]) < 0:  # battery: daily losses change
        parts["losses"] = parts.get("losses", 0.0) - float(eff["losses_kwh"]) * 365 * price
        basis.append(f"{-float(eff['losses_kwh']):.1f} kWh/day of losses x 365")
    if "peak_kw" in eff and float(eff["peak_kw"]) < 0:
        parts["demand"] = -float(eff["peak_kw"]) * demand * 12
        basis.append(f"{-float(eff['peak_kw']):.0f} kW peak x demand charge x 12")
    if "ens_kwh" in eff and float(eff["ens_kwh"]) < 0:
        voll = float(prices.get("voll_per_kwh", 0))
        parts["reliability"] = -float(eff["ens_kwh"]) * voll
        basis.append(f"{-float(eff['ens_kwh']):.0f} kWh/yr less energy not supplied x value of lost load")
    if not parts:
        return None
    annual = sum(parts.values())
    capex = _capex(edits, prices["costs"])
    r = float(prices.get("discount_rate", 0.1))
    n = int(prices.get("lifetime_years", 15))
    annuity = n if r == 0 else (1 - (1 + r) ** -n) / r
    return {
        "currency": prices.get("currency", ""),
        "annual_benefit": round(annual),
        "benefit_by_kind": {k: round(v) for k, v in parts.items()},
        "capex": round(capex),
        "simple_payback_years": round(capex / annual, 1) if annual > 0 and capex > 0 else 0.0,
        "npv": round(annual * annuity - capex),
        "lifetime_years": n,
        "discount_rate": r,
        "basis": basis,
    }


def price_recommendations(recs: list[dict[str, Any]], options: dict[str, Any], feeder: Any = None) -> int:
    """Add ``economics`` to every recommendation that has a priced benefit; returns how many got one."""
    prices, assumed = settings(options, feeder.lonlat if feeder is not None else None)
    count = 0
    for rec in recs:
        if "economics" in rec:
            continue
        econ = evaluate(rec, prices)
        if econ is not None:
            rec["economics"] = econ
            count += 1
    if count and assumed and feeder is not None:
        feeder.assume(
            "feeder",
            "economics",
            {k: v for k, v in prices.items() if k != "costs"} | {"costs": prices["costs"]},
            "economics",
            "tariffs and installed costs were not given; typical values were used for the cost / benefit",
        )
    return count
