"""``reliability``: yearly interruptions (SAIFI, SAIDI, CAIDI, ENS) from failure rates and the protection layout.

Analytic radial model (no OpenDSS solve needed beyond the loads):

* Every section fails at a rate from its parts: conductors per km, transformers and switching devices per unit
  (``defaults/assumptions.yaml#reliability``, an assumption unless given), each with a repair time.
* A fault on a section is cleared by the nearest protective device (breaker, recloser, fuse) at or upstream of it:
  every supply point downstream of that device is interrupted once.
* The fault is then isolated by the nearest switching device between that protective device and the fault: supply
  points upstream of it are back after ``switching_time_h``; those downstream wait for the repair.
* Temporary faults (``temporary_share`` of each part: overhead lines 70 %) clear after a reclose. With a reclosing
  device (recloser, or a breaker whose ``reclosing`` attribute is set) at or above the fault, they are momentary for
  everyone below it (MAIFI) when that device protects the zone or fuse-saving is on; with fuse-saving off the fuse
  blows (sustained, ``switching_time_h``). With no reclosing device they are sustained for the zone for
  ``switching_time_h``. Permanent faults are as above.
* Indices are per customer: customers behind each supply point come from the load's device attribute
  ``customers``, ``options.customers`` (by device id), or are estimated from its kVA and consumer class
  (``kva_per_customer``, an assumption). ``options.basis = "supply_points"`` counts each load once. ENS weighs each
  supply point by its average load (peak x ``load_factor``). Ties to other feeders are not used.

Recommendation: protection at the start of the lateral that lowers SAIDI most, greedily, up to ``max_devices``: a
recloser where it would cover more than a third of the supply points, a fuse elsewhere (or ``protection_kind``);
``max_devices``; each is an ``add_protection`` edit, applicable to the stored network after approval.
"""

from __future__ import annotations

from typing import Any

from gridwright_study.config import load_defaults
from gridwright_study.core.feeder import Feeder
from gridwright_study.core.overlay import marker
from gridwright_study.studies.microgrid_island.islanding import Island, der_by_node, find_islands, relieved_islands

PROTECTIVE = {"breaker", "recloser", "fuse"}
ISOLATING = PROTECTIVE | {"switch", "sectionalizer"}
CONDUCTORS = {"cable", "overhead_line"}


class _Tree:
    """Energised radial tree with an Euler tour, so a subtree is a contiguous range."""

    def __init__(self, feeder: Feeder) -> None:
        self.f = feeder
        self.children: dict[str, list[tuple[str, str]]] = {}
        self.edge_of: dict[str, str] = {}  # downstream node -> section
        for s in feeder.sections.values():
            if s.energised and s.upstream and s.downstream:
                self.children.setdefault(s.upstream, []).append((s.id, s.downstream))
                self.edge_of[s.downstream] = s.id
        self.tin: dict[str, int] = {}
        self.tout: dict[str, int] = {}
        self.order: list[str] = []
        stack: list[tuple[str, bool]] = [(feeder.head, False)]
        while stack:
            n, done = stack.pop()
            if done:
                self.tout[n] = len(self.order) - 1
                continue
            self.tin[n] = len(self.order)
            self.order.append(n)
            stack.append((n, True))
            for _, c in reversed(self.children.get(n, [])):
                stack.append((c, False))


def _flag(value: Any) -> bool:
    return str(value).strip().lower() in ("1", "true", "yes", "y", "on")


def _rates(
    feeder: Feeder, options: dict[str, Any]
) -> tuple[dict[str, float], dict[str, float], dict[str, float], float]:
    """Failure rate per section (failures/yr), its temporary part, and the mean repair time of the permanent part."""
    d = load_defaults()["reliability"]
    given = options.get("rates") or {}
    rates = {k: dict(v, **given.get(k, {})) for k, v in d["rates"].items()}
    temp_share = {**d["temporary_share"], **(options.get("temporary_share") or {})}
    if not given:
        feeder.assume("feeder", "failure_rates", rates, "reliability.rates",
                      "failure rates and repair times are not in the data; typical values were used")  # fmt: skip
    if not options.get("temporary_share"):
        feeder.assume("feeder", "temporary_fault_share", temp_share, "reliability.temporary_share",
                      "the share of temporary faults is not in the data; typical values were used")  # fmt: skip
    lam: dict[str, float] = {}
    lam_t: dict[str, float] = {}
    rep: dict[str, float] = {}
    for s in feeder.sections.values():
        if not s.energised:
            continue
        total, temp, weighted = 0.0, 0.0, 0.0
        for dev in s.devices:
            t = dev["type"]
            if t in CONDUCTORS:
                key, x = t, rates[t]["per_km"] * float(dev.get("length_m") or 0) / 1000
            elif t == "transformer":
                key, x = "transformer", rates["transformer"]["per_unit"]
            elif t in ISOLATING:
                key, x = "switching_device", rates["switching_device"]["per_unit"]
            else:
                continue
            xt = x * float(temp_share.get(key, 0.0))
            total += x
            temp += xt
            weighted += (x - xt) * rates[key]["repair_h"]
        if total > 0:
            lam[s.id] = total
            lam_t[s.id] = temp
            rep[s.id] = weighted / (total - temp) if total - temp > 0 else 0.0
    return lam, lam_t, rep, float(options.get("switching_time_h") or d["switching_time_h"])


def _indices(
    tree: _Tree,
    lam: dict[str, float],
    lam_t: dict[str, float],
    rep: dict[str, float],
    t_sw: float,
    protective: set[str],
    isolating: set[str],
    reclosing: set[str],
    fuse_saving: bool,
    cust: dict[str, float],
    kw: dict[str, float],
    islands: list[Island] | None = None,
) -> dict[str, Any]:
    """System indices and per-node yearly interruptions for a given protection layout. ``islands``: parts that run
    on their own DER while an upstream fault is repaired (options.islanding)."""
    n = len(tree.order)
    freq_d = [0.0] * (n + 1)
    hours_d = [0.0] * (n + 1)
    mom_d = [0.0] * (n + 1)

    def add(arr: list[float], root: str, v: float) -> None:
        arr[tree.tin[root]] += v
        arr[tree.tout[root] + 1] -= v

    contrib: dict[str, float] = {}
    sub_c = _subtree_sums(tree, cust)
    head = tree.f.head
    # walk down carrying: protective zone root, last isolating point, last reclosing device (None = none above)
    stack: list[tuple[str, str, str, str | None]] = [(head, head, head, None)]
    while stack:
        node, prot_root, iso_root, rec_root = stack.pop()
        for sid, child in tree.children.get(node, []):
            p, i, r = prot_root, iso_root, rec_root
            if sid in protective:
                p, i = child, child
                if sid in reclosing:
                    r = child
            elif sid in isolating:
                i = child
            if sid in lam:
                lt = lam_t.get(sid, 0.0)
                lp = lam[sid] - lt
                # permanent: zone out until isolated; the part below the isolating point waits for the repair
                add(freq_d, p, lp)
                add(hours_d, p, lp * t_sw)
                add(hours_d, i, lp * max(rep[sid] - t_sw, 0.0))
                hours = lp * (sub_c[i] * rep[sid] + (sub_c[p] - sub_c[i]) * t_sw)
                if islands:  # islands below the isolating point run on their DER until the repair
                    wait = max(rep[sid] - t_sw, 0.0)
                    for isl in relieved_islands(tree, islands, sid, i, wait):
                        add(hours_d, isl.root, -lp * wait)
                        hours -= lp * sub_c[isl.root] * wait
                # temporary: momentary below the reclosing device, or a sustained zone outage until re-closed
                if lt > 0:
                    if r is not None and (p == r or fuse_saving):
                        add(mom_d, r, lt)
                    else:
                        add(freq_d, p, lt)
                        add(hours_d, p, lt * t_sw)
                        hours += lt * sub_c[p] * t_sw
                contrib[sid] = hours
            stack.append((child, p, i, r))
    freq, hours_n, mom = {}, {}, {}
    run_f = run_h = run_m = 0.0
    for k, node in enumerate(tree.order):
        run_f += freq_d[k]
        run_h += hours_d[k]
        run_m += mom_d[k]
        freq[node], hours_n[node], mom[node] = run_f, run_h, run_m
    total_c = sum(cust.values())

    def avg(v: dict[str, float]) -> float:
        return sum(cust.get(x, 0) * v[x] for x in tree.order) / total_c if total_c else 0.0

    saifi, saidi = avg(freq), avg(hours_n)
    return {
        "saifi": saifi,
        "saidi": saidi,
        "caidi": saidi / saifi if saifi else 0.0,
        "maifi": avg(mom),
        "ens_kwh": sum(kw.get(x, 0.0) * hours_n[x] for x in tree.order),
        "asai": 1 - saidi / 8760,
        "freq": freq,
        "hours": hours_n,
        "momentary": mom,
        "contrib": contrib,
    }


def _subtree_sums(tree: _Tree, val: dict[str, float]) -> dict[str, float]:
    out = dict.fromkeys(tree.order, 0.0)
    for node in reversed(tree.order):
        out[node] += val.get(node, 0.0)
        sid = tree.edge_of.get(node)
        if sid is not None:
            up = tree.f.sections[sid].upstream
            if up in out:
                out[up] += out[node]
    return out


def _customers(feeder: Feeder, tree: _Tree, options: dict[str, Any]) -> tuple[dict[str, float], dict[str, Any]]:
    """Customers per node: given (device attribute or options.customers), else estimated from kVA and class."""
    d = load_defaults()["reliability"]
    per_kva = {str(k).lower(): float(v) for k, v in {**d["kva_per_customer"],
                                                     **(options.get("kva_per_customer") or {})}.items()}  # fmt: skip
    given = {str(k): float(v) for k, v in (options.get("customers") or {}).items()}
    supply_points = options.get("basis") == "supply_points"
    cust: dict[str, float] = {}
    counted: set[str] = set()
    info = {"supply_points": 0, "customers_given": 0, "customers_estimated": 0}
    for ld in feeder.loads:
        node = feeder.load_node(ld)
        if node not in tree.tin:
            continue
        info["supply_points"] += 1
        attrs = (feeder.device(ld["device_id"], "spot_load") or {}).get("attributes") or {}
        # A device total (option or attribute) covers all its load records; a record can also carry its own count.
        n = given.get(ld["device_id"])
        if n is None:
            n = ld.get("customers")
        elif ld["device_id"] in counted:
            continue
        if n is None and ld["device_id"] not in counted:
            n = attrs.get("customers") or attrs.get("customer_count")
        elif n is None:
            n = 0.0 if attrs.get("customers") or attrs.get("customer_count") else None
        counted.add(ld["device_id"])
        if supply_points:
            n = 1.0
        elif n is not None:
            info["customers_given"] += 1
        else:
            cls = str(ld.get("consumer_class") or "default").lower()
            n = max(1.0, round(float(ld.get("kva") or 0) / per_kva.get(cls, per_kva["default"])))
            info["customers_estimated"] += 1
        cust[node] = cust.get(node, 0.0) + float(n)
    if info["customers_estimated"]:
        feeder.assume("loads", "customers", {"estimated": info["customers_estimated"], "kva_per_customer": per_kva},
                      "reliability.kva_per_customer", "customer counts per supply point are not in the data; "
                      "estimated from kVA and consumer class")  # fmt: skip
    info["customers"] = round(sum(cust.values()))
    info["basis"] = "supply points" if supply_points else (
        "customers (estimated from kVA)" if info["customers_estimated"] and not info["customers_given"]
        else "customers")  # fmt: skip
    return cust, info


def run(
    feeder: Feeder,
    options: dict[str, Any],
    node_kw: dict[str, float],
    extra_protection: list[tuple[str, str]],
    der: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    d = load_defaults()["reliability"]
    tree = _Tree(feeder)
    lam, lam_t, rep, t_sw = _rates(feeder, options)
    fuse_saving = _flag(options["fuse_saving"]) if "fuse_saving" in options else bool(d["fuse_saving"])
    load_factor = float(options.get("load_factor") or d["load_factor"])
    cust, cinfo = _customers(feeder, tree, options)
    kw = {n: v * load_factor for n, v in node_kw.items() if n in tree.tin}
    protective, isolating, reclosing = set(), set(), set()
    for s in feeder.sections.values():
        live = [dv for dv in s.devices if dv.get("state") != "open"]
        if any(dv["type"] in PROTECTIVE for dv in live):
            protective.add(s.id)
        if any(dv["type"] in ISOLATING for dv in live):
            isolating.add(s.id)
        if any(dv["type"] == "recloser" or (dv["type"] == "breaker" and _flag((dv.get("attributes") or {})
               .get("reclosing"))) for dv in live):  # fmt: skip
            reclosing.add(s.id)
    for sid, kind in extra_protection:
        protective.add(sid)
        isolating.add(sid)
        if kind == "recloser":
            reclosing.add(sid)

    der_map = None
    if der and _flag(options.get("islanding", False)):
        bc = load_defaults()["bess"]["container"]
        der_map = der_by_node(der, float(bc["soc_max"]) - float(bc["soc_min"]))

    def indices(prot: set[str], iso: set[str], rec: set[str]) -> dict[str, Any]:
        isl = find_islands(tree, iso, kw, der_map) if der_map else None
        return _indices(tree, lam, lam_t, rep, t_sw, prot, iso, rec, fuse_saving, cust, kw, isl)

    base = indices(protective, isolating, reclosing)

    # recommendation: protection at lateral starts, greedily; a recloser where it would cover over a third
    fixed_kind = options.get("protection_kind")
    sub_c = _subtree_sums(tree, cust)
    total_c = sum(cust.values()) or 1.0

    def kind_of(sid: str) -> str:
        return fixed_kind or ("recloser" if sub_c[feeder.sections[sid].downstream] > total_c / 3 else "fuse")

    cands = []
    for node, kids in tree.children.items():
        if len(kids) < 2 and node != feeder.head:
            continue
        for sid, child in kids:
            if sid not in protective and sub_c.get(child, 0) > 0:
                cands.append((sub_c[child], sid))
    cands = [sid for _, sid in sorted(cands, reverse=True)[: int(options.get("max_candidates") or 60)]]
    chosen: list[str] = []
    cur, cur_prot, cur_iso, cur_rec = base, set(protective), set(isolating), set(reclosing)
    for _ in range(int(options.get("max_devices") or 2)):
        best = None
        for sid in cands:
            if sid in chosen:
                continue
            rec = cur_rec | {sid} if kind_of(sid) == "recloser" else cur_rec
            trial = indices(cur_prot | {sid}, cur_iso | {sid}, rec)
            if best is None or trial["saidi"] < best[1]["saidi"]:
                best = (sid, trial)
        if (
            best is None
            or cur["saidi"] - best[1]["saidi"] < float(options.get("min_gain_pct") or 2) / 100 * cur["saidi"]
        ):
            break
        sid = best[0]
        chosen.append(sid)
        cur, cur_prot, cur_iso = best[1], cur_prot | {sid}, cur_iso | {sid}
        if kind_of(sid) == "recloser":
            cur_rec = cur_rec | {sid}

    def r3(x: float) -> float:
        return round(x, 4)

    summary = {
        "supply_points": cinfo["supply_points"],
        "customers": cinfo["customers"],
        "basis": cinfo["basis"],
        "saifi": r3(base["saifi"]),
        "saidi_h": r3(base["saidi"]),
        "caidi_h": r3(base["caidi"]),
        "maifi": r3(base["maifi"]),
        "ens_kwh": round(base["ens_kwh"], 1),
        "asai": round(base["asai"], 6),
        "protective_devices": len(protective),
        "reclosing_devices": len(reclosing),
        "fuse_saving": fuse_saving,
        "sections_with_rates": len(lam),
        "islands": len(find_islands(tree, isolating, kw, der_map)) if der_map else 0,
    }
    kinds = {sid: kind_of(sid) for sid in chosen}
    recs = []
    if chosen:
        summary.update(
            saifi_after=r3(cur["saifi"]), saidi_after_h=r3(cur["saidi"]), maifi_after=r3(cur["maifi"]),
            ens_after_kwh=round(cur["ens_kwh"], 1),
        )  # fmt: skip
        what = " and ".join(f"a {kinds[s]} at the start of {s}" for s in chosen)
        recs.append(
            {
                "title": f"Add {what}",
                "rank": 1,
                "effect": {
                    "saidi_h": r3(cur["saidi"] - base["saidi"]),
                    "saifi": r3(cur["saifi"] - base["saifi"]),
                    "maifi": r3(cur["maifi"] - base["maifi"]),
                    "ens_kwh": round(cur["ens_kwh"] - base["ens_kwh"], 1),
                },
                "scenario": {
                    "name": "Add protection",
                    "edits": [{"op": "add_protection", "section": s, "protection": kinds[s]} for s in chosen],
                },
            }
        )
    total = sum(base["contrib"].values()) or 1.0
    rows = []
    for sid, v in sorted(base["contrib"].items(), key=lambda kv: -kv[1])[:20]:
        mk = marker(feeder, f"section:{sid}", "worst", "")
        rows.append(
            {
                "cells": [sid, round(lam[sid], 4), round(lam_t.get(sid, 0.0), 4), round(rep[sid], 1),
                          round(v / total * 100, 1), "proposed" if sid in chosen else ""],
                "ref": f"section:{sid}",
                "lonlat": mk["geometry"]["coordinates"] if mk else None,
            }
        )  # fmt: skip
    hours = base["hours"]
    values = [{"id": f"node:{n}", "value": round(h, 3), "label": f"{h:.2f} h/yr"} for n, h in hours.items()]
    values += [
        {"id": f"section:{tree.edge_of[n]}", "value": round(h, 3), "label": f"{h:.2f} h/yr"}
        for n, h in hours.items()
        if n in tree.edge_of
    ]
    worst_n = max(hours, key=hours.__getitem__) if hours else None
    marks = [marker(feeder, f"section:{s}", "placement", f"new {kinds[s]}") for s in chosen]
    if worst_n:
        marks.append(marker(feeder, f"node:{worst_n}", "worst", f"{hours[worst_n]:.1f} h/yr"))
    return {
        "summary": summary,
        "violations": [],
        "details": {
            "chosen": chosen,
            "switching_time_h": t_sw,
            "load_factor": load_factor,
            "customers": cinfo,
            "per_node": {
                n: {
                    "interruptions_per_year": r3(base["freq"][n]),
                    "hours_per_year": r3(hours[n]),
                    "momentary_per_year": r3(base["momentary"][n]),
                }
                for n in sorted(hours, key=lambda k: -hours[k])[:200]
            },
        },
        "table": {
            "title": "Sections causing the most customer-hours",
            "columns": ["Section", "Failures/yr", "Temporary/yr", "Repair (h)", "Share (%)", ""],
            "rows": rows,
        },
        "recommendations": recs,
        "overlays": {"interruptions": {"values": values, "markers": [m for m in marks if m]}},
        "primary": "interruptions",
        "level": 1.0,
    }
