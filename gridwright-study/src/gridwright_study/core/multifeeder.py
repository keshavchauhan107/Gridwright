"""Several feeders of one substation as one network (roadmap phase 8).

:func:`merge` turns the platform networks of several feeders into one ``network.schema.json`` network that
:func:`gridwright_study.core.feeder.build_feeder` and :func:`gridwright_study.core.export.export_feeder` take unchanged:

* a new head node for the substation bus, carrying the only source of the circuit;
* a short link section from the bus to each feeder's head node: a jumper, or a breaker ``LINK-<feeder>`` when the
  feeder has no switching device at its head (so N-1 can still trip the whole feeder);
* each feeder's own source is dropped: every one of them was an equivalent of the same grid;
* platform ids are kept, so overlays join on the map. An id two feeders use for different things gets the prefix
  ``<feeder_code>/``; an id that is the same physical thing in both (a node at the same place, or reached by the
  same section, as in a switch cabinet two feeders share) is merged once, so a normally-open tie switch between the
  feeders really connects them and ``contingency_n1`` can restore across feeders.

:func:`feeder_figures` reads per-feeder figures from the engine right after a solve and :func:`split_result` puts
them, with violations and contingencies, under ``result["by_feeder"]``. Method and id rules:
``docs/multi-feeder.md``.
"""

from __future__ import annotations

import copy
import math
from collections import deque
from typing import Any

from gridwright_study.config import load_defaults
from gridwright_study.errors import InvalidRequest

SWITCHING = {"breaker", "switch", "fuse", "recloser", "sectionalizer"}
SEP = "/"  # prefix separator for renamed ids: "<feeder_code>/<id>"
SAME_PLACE_M = 5.0  # two nodes with the same id within this distance are one node
SUBSTATION_KEY = "_substation"  # feeder_of value of the bus, the substation transformer and its HV node
SOURCE = "gridwright_study.core.multifeeder"


# ---------------------------------------------------------------------------------------------- helpers
def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _dist_m(a: Any, b: Any) -> float:
    dx = (float(a[0]) - float(b[0])) * 111_320 * math.cos(math.radians((float(a[1]) + float(b[1])) / 2))
    dy = (float(a[1]) - float(b[1])) * 110_540
    return math.hypot(dx, dy)


def _assume(out: list[dict[str, Any]], element: str, field: str, value: Any, source: str, reason: str) -> None:
    out.append({"element": element, "field": field, "value": value, "source": source, "reason": reason})


def _z1_ohm(src: dict[str, Any], eq: dict[tuple[str, str], dict[str, Any]]) -> float | None:
    """Positive-sequence source impedance at the bus (ohm): the impedance, else from the fault level."""
    z = src.get("impedance") or {}
    r, x = _num(z.get("r1")), _num(z.get("x1"))
    if r or x:
        return math.hypot(r or 0.0, x or 0.0)
    item = eq.get(("source", src.get("equipment_id") or "")) or {}
    sc = _num((item.get("params") or {}).get("short_circuit_mva"))
    kv = _num(src.get("kvll"))
    return kv * kv / sc if sc and kv else None


def _rx(z: float, x_r: float) -> tuple[float, float]:
    r = z / math.sqrt(1 + x_r * x_r)
    return r, r * x_r


class _Ids:
    """Unique ids across the merged network: a taken id gets ``<code>/`` (and a counter if even that is taken)."""

    def __init__(self) -> None:
        self.taken: set[str] = set()

    def fresh(self, code: str, raw: str) -> str:
        cand, i = f"{code}{SEP}{raw}", 2
        while cand in self.taken:
            cand, i = f"{code}{SEP}{raw}~{i}", i + 1
        self.taken.add(cand)
        return cand


# ---------------------------------------------------------------------------------------------- merge
def merge(
    networks: list[dict[str, Any]],
    equipment: list[dict[str, Any]] | list[list[dict[str, Any]]],
    substation: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Several feeder networks -> one network with a substation bus, plus the id map.

    ``equipment`` is one catalogue for all feeders (the platform's ids are global) or one list per feeder, in the
    order of ``networks``. ``substation`` (all keys optional): ``id``, ``name``, ``code``, ``lonlat``, ``kvll``,
    ``mva_sc`` (three-phase fault level), ``mva_sc1``, ``x_r``, ``impedance`` {r1,x1,r0,x0 ohm at the bus},
    ``operating_kv_ln`` [3] or ``pu``, ``transformer`` {``kva``, ``z_pct``, ``x_r``, ``hv_kv``, ``count``,
    ``no_load_loss_kw``, ``as_element``, ``tap_changer`` (default true: the bus is held at its set point)}.

    The id map: ``code``, ``feeders``, ``bus``, ``links`` (feeder -> link section), ``feeder_of`` (``node:<id>``,
    ``section:<id>``, ``<type>:<id>`` -> feeder code, by which feeder's head supplies it with switches as they are),
    ``renamed`` (feeder -> {original key: merged key}), ``original`` (merged key -> [feeder, original key]),
    ``shared`` (merged once, listed by several feeders), ``ties`` (switching device id -> the feeders it joins),
    ``synthetic`` (keys that are not platform elements), ``equipment`` (the merged catalogue to send with the
    network), ``assumptions`` (``result.assumptions`` entries) and ``conflicts``.
    """
    if not networks:
        raise InvalidRequest("networks is empty")
    sub = dict(substation or {})
    codes = [str(n.get("feeder_code") or f"F{i + 1}") for i, n in enumerate(networks)]
    if len(set(codes)) != len(codes):
        raise InvalidRequest("Two networks have the same feeder_code", {"feeder_codes": codes})
    assumptions: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    renamed: dict[str, dict[str, str]] = {c: {} for c in codes}
    original: dict[str, list[str]] = {}
    listed_by: dict[str, list[str]] = {}  # merged key -> feeders that list it

    def note(code: str, kind: str, raw: str, new: str) -> None:
        key_new = f"{kind}:{new}" if kind in ("node", "section") else new
        key_old = f"{kind}:{raw}" if kind in ("node", "section") else raw
        if new != raw:
            renamed[code][key_old] = key_new
        original[key_new] = [code, key_old]
        listed_by.setdefault(key_new, [])
        if code not in listed_by[key_new]:
            listed_by[key_new].append(code)

    # ---------------------------------------------------------------- equipment
    per_feeder = bool(equipment) and isinstance(equipment[0], list)
    eq_lists: list[list[dict[str, Any]]] = (
        [list(x) for x in equipment] if per_feeder else [list(equipment)] * len(networks)  # type: ignore[arg-type]
    )
    if per_feeder and len(eq_lists) != len(networks):
        raise InvalidRequest("equipment per feeder must have one list per network")
    merged_eq: dict[tuple[str, str], dict[str, Any]] = {}
    eq_rename: dict[str, dict[tuple[str, str], str]] = {c: {} for c in codes}
    for code, items in zip(codes, eq_lists, strict=True):
        for it in items:
            k = (it.get("type"), it.get("id"))
            if k not in merged_eq:
                merged_eq[k] = it
                continue
            if merged_eq[k] == it:
                continue
            if per_feeder:  # same id, other data: the later feeder's item is renamed
                new_id = f"{code}{SEP}{it['id']}"
                eq_rename[code][k] = new_id
                merged_eq[(it["type"], new_id)] = {**it, "id": new_id}
                renamed[code][f"equipment:{k[0]}:{k[1]}"] = f"equipment:{k[0]}:{new_id}"
            else:
                conflicts.append({"kind": "equipment", "id": f"{k[0]}:{k[1]}", "kept": "first item in the list"})
    eq_index = dict(merged_eq)

    # ---------------------------------------------------------------- voltage level
    kvs = [_num((n.get("source") or {}).get("kvll")) or 11.0 for n in networks]
    if max(kvs) - min(kvs) > 0.01 * max(kvs):
        raise InvalidRequest(
            "Feeders at different voltage levels cannot share one bus", {"kvll": dict(zip(codes, kvs, strict=True))}
        )
    kv = _num(sub.get("kvll")) or kvs[0]
    if abs(kv - kvs[0]) > 0.01 * kv:
        raise InvalidRequest(f"The substation bus is at {kv:g} kV but the feeders are at {kvs[0]:g} kV")

    # ---------------------------------------------------------------- nodes
    ids = _Ids()
    node_map: list[dict[str, str]] = [{} for _ in networks]
    canon: dict[str, tuple[int, Any, set[str]]] = {}  # raw id -> (feeder index, lonlat, section ids touching it)
    out_nodes: dict[str, dict[str, Any]] = {}
    for i, (code, net) in enumerate(zip(codes, networks, strict=True)):
        touching: dict[str, set[str]] = {}
        for s in net.get("sections", []):
            touching.setdefault(s["from_node"], set()).add(s["id"])
            touching.setdefault(s["to_node"], set()).add(s["id"])
        entries = {n["id"]: n for n in net.get("nodes", [])}
        for nid in list(entries) + [x for x in touching if x not in entries]:
            node = entries.get(nid, {"id": nid})
            ll = node.get("lonlat")
            if nid not in canon:
                canon[nid] = (i, ll, touching.get(nid, set()))
                ids.taken.add(nid)
                node_map[i][nid] = nid
                out_nodes[nid] = copy.deepcopy(node)
                note(code, "node", nid, nid)
                continue
            _, ll0, secs0 = canon[nid]
            # same place, or (no coordinates) reached by a section both feeders list
            same = _dist_m(ll, ll0) <= SAME_PLACE_M if ll and ll0 else bool(touching.get(nid, set()) & secs0)
            if same:
                node_map[i][nid] = nid
                if ll and not out_nodes[nid].get("lonlat"):
                    out_nodes[nid]["lonlat"] = ll
                canon[nid][2].update(touching.get(nid, set()))
                note(code, "node", nid, nid)
            else:
                new = ids.fresh(code, nid)
                node_map[i][nid] = new
                out_nodes[new] = {**copy.deepcopy(node), "id": new}
                note(code, "node", nid, new)

    # ---------------------------------------------------------------- sections
    sec_map: list[dict[str, str]] = [{} for _ in networks]
    sec_ends: dict[str, frozenset[str]] = {}
    out_secs: dict[str, dict[str, Any]] = {}
    sec_taken: set[str] = set()
    sec_ids = _Ids()
    for i, (code, net) in enumerate(zip(codes, networks, strict=True)):
        nm = node_map[i]
        for s in net.get("sections", []):
            a, b = nm[s["from_node"]], nm[s["to_node"]]
            sid = s["id"]
            if sid in sec_ends and sec_ends[sid] == frozenset((a, b)):
                sec_map[i][sid] = sid  # the same section, listed by both feeders
                note(code, "section", sid, sid)
                continue
            new = sid if sid not in sec_taken else sec_ids.fresh(code, sid)
            sec_taken.add(new)
            sec_ids.taken.add(new)
            sec_map[i][sid] = new
            sec_ends[new] = frozenset((a, b))
            out_secs[new] = {**copy.deepcopy(s), "id": new, "from_node": a, "to_node": b}
            note(code, "section", sid, new)

    # ---------------------------------------------------------------- devices and loads
    dev_map: list[dict[tuple[str, str], str]] = [{} for _ in networks]
    out_devs: dict[tuple[str, str], dict[str, Any]] = {}
    dev_ids = _Ids()
    for i, (code, net) in enumerate(zip(codes, networks, strict=True)):
        for d in net.get("devices", []):
            k = (d["type"], d["id"])
            sec = sec_map[i][d["section_id"]]
            dd = copy.deepcopy(d)
            dd["section_id"] = sec
            if dd.get("equipment_id") and (d["type"], dd["equipment_id"]) in eq_rename[code]:
                dd["equipment_id"] = eq_rename[code][(d["type"], dd["equipment_id"])]
            if dd.get("normal_feeding_node"):
                dd["normal_feeding_node"] = node_map[i].get(dd["normal_feeding_node"], dd["normal_feeding_node"])
            if k in out_devs and out_devs[k]["section_id"] == sec:
                dev_map[i][k] = d["id"]
                first = out_devs[k]
                if first.get("state", "closed") != dd.get("state", "closed"):
                    conflicts.append(
                        {
                            "kind": "device_state",
                            "id": f"{k[0]}:{k[1]}",
                            "kept": first.get("state", "closed"),
                            "other": dd.get("state", "closed"),
                            "feeder": code,
                        }
                    )
                note(code, "device", f"{k[0]}:{k[1]}", f"{k[0]}:{k[1]}")
                continue
            new_id = d["id"] if k not in out_devs else dev_ids.fresh(code, d["id"])
            while (d["type"], new_id) in out_devs:
                new_id = dev_ids.fresh(code, new_id)
            dd["id"] = new_id
            dev_map[i][k] = new_id
            out_devs[(d["type"], new_id)] = dd
            note(code, "device", f"{k[0]}:{k[1]}", f"{k[0]}:{new_id}")

    out_loads: list[dict[str, Any]] = []
    load_keys: set[tuple[str, str]] = set()
    customers: dict[str, str] = {}  # customer id -> spot_load device id
    for i, (code, net) in enumerate(zip(codes, networks, strict=True)):
        for ld in net.get("loads", []):
            dev = dev_map[i].get(("spot_load", ld["device_id"]), ld["device_id"])
            cust = str(ld.get("customer_id") or dev)
            if (dev, cust) in load_keys:
                continue  # the same customer on a shared spot load
            new = dict(ld, device_id=dev)
            if cust in customers and customers[cust] != dev:
                new["customer_id"] = f"{code}{SEP}{cust}"
                renamed[code][f"customer:{cust}"] = f"customer:{new['customer_id']}"
            customers.setdefault(str(new["customer_id"]), dev)
            load_keys.add((dev, cust))
            out_loads.append(new)

    # ---------------------------------------------------------------- substation bus, source, links
    bus_raw = str(sub.get("id") or sub.get("name") or "SUBSTATION")
    bus = bus_raw if bus_raw not in out_nodes else ids.fresh("SUB", bus_raw)
    heads = [
        node_map[i][n.get("head_node_id") or (n.get("source") or {}).get("node_id")] for i, n in enumerate(networks)
    ]
    head_ll = [out_nodes[h]["lonlat"] for h in heads if out_nodes.get(h, {}).get("lonlat")]
    ll = sub.get("lonlat") or (
        [round(sum(p[0] for p in head_ll) / len(head_ll), 7), round(sum(p[1] for p in head_ll) / len(head_ll), 7)]
        if head_ll
        else None
    )
    bus_node: dict[str, Any] = {"id": bus, "label": sub.get("name") or bus}
    if ll:
        bus_node["lonlat"] = ll
    synthetic = [f"node:{bus}"]
    defaults = load_defaults()
    x_r_default = float(defaults["source"]["x_r"])

    source, extra_secs, extra_devs, extra_nodes = _source(
        sub, networks, codes, eq_index, kv, bus, x_r_default, assumptions, merged_eq
    )
    synthetic += [f"node:{n['id']}" for n in extra_nodes]
    synthetic += [f"section:{s['id']}" for s in extra_secs]
    synthetic += [f"{d['type']}:{d['id']}" for d in extra_devs]

    links: dict[str, str] = {}
    link_secs: list[dict[str, Any]] = []
    link_devs: list[dict[str, Any]] = []
    linked: dict[str, str] = {}
    for code, head in zip(codes, heads, strict=True):
        if head in linked:  # two feeders start at the same physical node: one link
            links[code] = linked[head]
            continue
        sid = f"LINK-{code}"
        while sid in out_secs:
            sid += "_"
        link_secs.append({"id": sid, "from_node": bus, "to_node": head, "phase": "ABC", "vertices": []})
        has_cb = any(
            d["type"] in SWITCHING
            and d.get("state", "closed") != "open"
            and head in (out_secs[d["section_id"]]["from_node"], out_secs[d["section_id"]]["to_node"])
            for d in out_devs.values()
            if d["section_id"] in out_secs
        )
        if not has_cb:  # nothing at the head can trip the whole feeder: the link gets a breaker
            link_devs.append({"id": sid, "type": "breaker", "section_id": sid, "location": "from", "state": "closed"})
            synthetic.append(f"breaker:{sid}")
        links[code] = sid
        linked[head] = sid
        synthetic.append(f"section:{sid}")
        _assume(
            assumptions,
            f"section:{sid}",
            "link",
            {"from": bus, "to": head},
            SOURCE,
            f"feeder {code} joined to the substation bus by a zero-impedance link"
            + ("" if has_cb else " with a breaker (no switching device at the feeder head)"),
        )

    sections_out = list(out_secs.values()) + extra_secs + link_secs
    devices_out = list(out_devs.values()) + extra_devs + link_devs
    nodes_out = [bus_node, *extra_nodes, *out_nodes.values()]
    head = extra_nodes[0]["id"] if extra_nodes else bus
    merged_code = str(sub.get("code") or sub.get("name") or "+".join(codes))
    network = {
        "feeder_code": merged_code,
        "head_node_id": head,
        "source": {**source, "node_id": head},
        "nodes": nodes_out,
        "sections": sections_out,
        "devices": devices_out,
        "loads": out_loads,
    }

    feeder_of, ties = _ownership(network, codes, links, original, extra_nodes, extra_secs, extra_devs, bus)
    shared = {k: v for k, v in listed_by.items() if len(v) > 1}
    for c in conflicts:
        _assume(
            assumptions,
            c["id"],
            c["kind"],
            c.get("kept"),
            SOURCE,
            "two feeders disagree on this element; the first one listed is kept",
        )
    id_map = {
        "code": merged_code,
        "feeders": codes,
        "bus": bus,
        "head": head,
        "links": links,
        "feeder_of": feeder_of,
        "renamed": {c: v for c, v in renamed.items() if v},
        "original": {k: v for k, v in original.items() if v[1] != k},
        "shared": shared,
        "ties": ties,
        "synthetic": synthetic,
        "equipment": list(merged_eq.values()),
        "assumptions": assumptions,
        "conflicts": conflicts,
    }
    return network, id_map


def _source(
    sub: dict[str, Any],
    networks: list[dict[str, Any]],
    codes: list[str],
    eq: dict[tuple[str, str], dict[str, Any]],
    kv: float,
    bus: str,
    x_r_default: float,
    assumptions: list[dict[str, Any]],
    merged_eq: dict[tuple[str, str], dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """The one source of the merged circuit, and the substation transformer when it is an element."""
    srcs = [n.get("source") or {} for n in networks]
    zs = [_z1_ohm(s, eq) for s in srcs]
    tx = sub.get("transformer") or None
    x_r = _num(sub.get("x_r")) or x_r_default
    z_given = sub.get("impedance") or {}
    sc3 = _num(sub.get("mva_sc"))
    sc1 = _num(sub.get("mva_sc1"))
    name = str(sub.get("name") or sub.get("id") or "substation")

    # the grid behind the bus (or behind the transformer's HV side)
    if tx:  # a feeder's source impedance already holds the transformer: only the HV fault level is used
        src = {"id": f"SRC-{bus}", "kvll": kv}
        origin = "request.substation.transformer"
    elif _num(z_given.get("r1")) or _num(z_given.get("x1")):
        src: dict[str, Any] = {"id": f"SRC-{bus}", "kvll": kv, "impedance": dict(z_given)}
        origin = "request.substation.impedance"
    elif sc3:
        src = {"id": f"SRC-{bus}", "kvll": kv}
        origin = "request.substation.mva_sc"
    else:
        known = [(z, i) for i, z in enumerate(zs) if z]
        if known:
            _, i = min(known)
            src = copy.deepcopy(srcs[i])
            src["id"] = f"SRC-{bus}"
            _assume(
                assumptions,
                "source",
                "substation_source",
                codes[i],
                SOURCE,
                f"no substation data: the strongest feeder source ({codes[i]}, |Z1| {known[0][0]:.4g} ohm) stands "
                "for the substation bus"
                + (
                    "; the feeders' source impedances differ"
                    if len({round(z, 6) for z, _ in known}) > 1
                    else "; all feeders give the same source impedance"
                ),
            )
        else:
            src = {"id": f"SRC-{bus}", "kvll": kv, "equipment_id": srcs[0].get("equipment_id")}
            _assume(
                assumptions,
                "source",
                "substation_source",
                None,
                SOURCE,
                "no substation data and no feeder source impedance: the default fault level applies",
            )
        origin = "feeder source"
    for code, s in zip(codes, srcs, strict=True):
        if s:
            _assume(
                assumptions,
                f"source:{code}",
                "dropped",
                s.get("id"),
                SOURCE,
                f"the source of {code} is replaced by the substation bus ({origin}); it modelled the same grid",
            )

    if hz := next((s["frequency_hz"] for s in srcs if s.get("frequency_hz")), None):
        src["frequency_hz"] = hz
    hv = _num((tx or {}).get("hv_kv"))
    if sub.get("operating_kv_ln"):
        src["operating_kv_ln"] = list(sub["operating_kv_ln"])
    elif _num(sub.get("pu")):
        base = (hv if tx and sub.get("transformer", {}).get("as_element") else kv) / math.sqrt(3)
        src["operating_kv_ln"] = [base * float(sub["pu"])] * 3

    if not tx:
        if sc3:
            r1, x1 = _rx(kv * kv / sc3, x_r)
            src["impedance"] = {"r1": round(r1, 6), "x1": round(x1, 6)}
            if sc1:
                z0 = max(3 * kv * kv / sc1 - 2 * kv * kv / sc3, 1e-6)
                r0, x0 = _rx(z0, x_r)
                src["impedance"].update(r0=round(r0, 6), x0=round(x0, 6))
            if not _num(sub.get("x_r")):
                _assume(assumptions, "source", "x_r", x_r, "defaults/assumptions.yaml#source.x_r", "X/R not given")
        return src, [], [], []

    # ---- a substation transformer
    kva = (_num(tx.get("kva")) or 0.0) * max(1, int(_num(tx.get("count")) or 1))
    z_pct = _num(tx.get("z_pct"))
    if not kva:
        raise InvalidRequest("substation.transformer needs kva")
    if not z_pct:
        bands = load_defaults()["transformer"]["x_pct"]
        band = min((int(k) for k in bands), key=lambda k: abs(k - kva))
        z_pct = float(bands[band])
        _assume(
            assumptions,
            f"transformer:{bus}-TX",
            "z_pct",
            z_pct,
            f"defaults/assumptions.yaml#transformer.x_pct.{band}",
            "substation transformer impedance not given",
        )
    tx_xr = _num(tx.get("x_r")) or x_r
    if not hv:
        hv = kv
        _assume(assumptions, f"transformer:{bus}-TX", "hv_kv", hv, SOURCE, "HV voltage not given: 1:1 assumed")
    if not tx.get("as_element"):
        # Equivalent: the transformer's impedance (referred to the bus) in series with the grid behind it
        zt = z_pct / 100 * kv * kv / (kva / 1000)
        rt, xt = _rx(zt, tx_xr)
        if sc3:  # fault level on the HV side, referred to the bus: kV_bus^2 / MVA
            rs, xs = _rx(kv * kv / sc3, x_r)
        else:
            rs = xs = 0.0
            _assume(
                assumptions,
                "source",
                "fault_level",
                "infinite",
                SOURCE,
                "no fault level on the HV side of the substation transformer: the HV grid is taken as stiff",
            )
        src["kvll"] = kv
        # Dyn: the delta winding blocks the grid's zero sequence, so Z0 at the bus is the transformer's
        src["impedance"] = {
            "r1": round(rs + rt, 6),
            "x1": round(xs + xt, 6),
            "r0": round(rt, 6),
            "x0": round(xt, 6),
        }
        _assume(
            assumptions,
            "source",
            "substation_transformer",
            {"kva": kva, "z_pct": z_pct, "x_r": tx_xr, "z_ohm": round(zt, 5)},
            SOURCE,
            f"the {name} transformer is folded into the source impedance (no element, its own losses not counted)",
        )
        if not src.get("operating_kv_ln"):
            known_kv = [sum(op) / len(op) for s in srcs if (op := [v for v in s.get("operating_kv_ln") or [] if v])]
            if known_kv:
                src["operating_kv_ln"] = [round(sum(known_kv) / len(known_kv), 5)] * 3
        if tx.get("tap_changer", True):
            rng = float(_num(tx.get("tap_range_pct")) or load_defaults()["transformer"]["tap_range_pct"])
            src["tap_changer"] = {"kva": kva, "range_pct": rng}
            nominal_ln = kv / math.sqrt(3)
            operating: Any = src.get("operating_kv_ln") or [nominal_ln]
            pu = sum(operating) / len(operating) / nominal_ln
            _assume(
                assumptions,
                "source",
                "tap_changer",
                {"set_point_pu": round(pu, 4), "range_pct": rng},
                SOURCE,
                f"the on-load tap changer of {name} holds the bus at {pu:.3f} pu, the feeders' operating voltage",
            )
        return src, [], [], []

    # As an element: the source sits on the HV side, the transformer feeds the bus
    hv_node = f"{bus}{SEP}HV"
    sc_hv = sc3
    if sc_hv:
        r1, x1 = _rx(hv * hv / sc_hv, x_r)
        src["impedance"] = {"r1": round(r1, 6), "x1": round(x1, 6)}
    else:
        src.pop("impedance", None)
        _assume(
            assumptions,
            "source",
            "fault_level",
            None,
            "defaults/assumptions.yaml#source.mva_sc3",
            "no fault level on the HV side of the substation transformer: the default applies",
        )
    src["kvll"] = hv
    src.pop("equipment_id", None)
    if not sub.get("operating_kv_ln") and not _num(sub.get("pu")):
        src.pop("operating_kv_ln", None)
    eid = f"SUBSTATION_TX_{bus}"
    merged_eq[("transformer", eid)] = {
        "type": "transformer",
        "id": eid,
        "rated_kva": kva,
        "phases": 3,
        "params": {
            "primary_kv": hv,
            "secondary_kv": kv,
            "z1_pct": z_pct,
            "xr_ratio": tx_xr,
            "hv_connection": "D",
            **({"no_load_loss_kw": tx["no_load_loss_kw"]} if _num(tx.get("no_load_loss_kw")) else {}),
        },
    }
    sec = {"id": f"{bus}-TX", "from_node": hv_node, "to_node": bus, "phase": "ABC", "vertices": []}
    dev = {
        "id": f"{bus}-TX",
        "type": "transformer",
        "section_id": sec["id"],
        "location": "body",
        "equipment_id": eid,
        "state": "closed",
        "normal_feeding_node": hv_node,
    }
    _assume(
        assumptions,
        f"transformer:{bus}-TX",
        "tap",
        1.0,
        SOURCE,
        "the substation transformer is at nominal ratio; no on-load tap changer is modelled",
    )
    return src, [sec], [dev], [{"id": hv_node, "label": f"{name} HV"}]


def _ownership(
    network: dict[str, Any],
    codes: list[str],
    links: dict[str, str],
    original: dict[str, list[str]],
    extra_nodes: list[dict[str, Any]],
    extra_secs: list[dict[str, Any]],
    extra_devs: list[dict[str, Any]],
    bus: str,
) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
    """Which feeder supplies each element (switches as they are), and the switching devices between feeders."""
    secs = {s["id"]: s for s in network["sections"]}
    open_secs = {d["section_id"] for d in network["devices"] if d["type"] in SWITCHING and d.get("state") == "open"}
    adj: dict[str, list[str]] = {}
    for s in network["sections"]:
        adj.setdefault(s["from_node"], []).append(s["id"])
        adj.setdefault(s["to_node"], []).append(s["id"])
    owner: dict[str, str] = {bus: SUBSTATION_KEY}
    for n in extra_nodes:
        owner[n["id"]] = SUBSTATION_KEY
    queue: deque[str] = deque()
    for code in codes:  # multi-source BFS: each link's far end starts with its feeder
        s = secs[links[code]]
        h = s["to_node"]
        if h not in owner:
            owner[h] = code
            queue.append(h)
    while queue:
        n = queue.popleft()
        for sid in adj.get(n, []):
            if sid in open_secs:
                continue
            s = secs[sid]
            o = s["to_node"] if s["from_node"] == n else s["from_node"]
            if o not in owner:
                owner[o] = owner[n]
                queue.append(o)
    supplied = set(owner)
    for nd in network["nodes"]:  # not supplied: the feeder that lists it
        if nd["id"] not in owner:
            owner[nd["id"]] = original.get(f"node:{nd['id']}", [codes[0]])[0]
    for s in network["sections"]:
        for n in (s["from_node"], s["to_node"]):
            owner.setdefault(n, original.get(f"node:{n}", [codes[0]])[0])

    feeder_of: dict[str, str] = {f"node:{n}": c for n, c in owner.items()}
    link_of = {v: k for k, v in links.items()}
    extra_sec_ids = {s["id"] for s in extra_secs}
    for s in network["sections"]:
        sid = s["id"]
        if sid in link_of:
            feeder_of[f"section:{sid}"] = link_of[sid]
        elif sid in extra_sec_ids:
            feeder_of[f"section:{sid}"] = SUBSTATION_KEY
        else:
            a, b = owner[s["from_node"]], owner[s["to_node"]]
            listed = original.get(f"section:{sid}", [a])[0]
            feeder_of[f"section:{sid}"] = a if a == b else listed
    ties: dict[str, dict[str, Any]] = {}
    extra_dev_ids = {(d["type"], d["id"]) for d in extra_devs}
    for d in network["devices"]:
        uid = f"{d['type']}:{d['id']}"
        s = secs[d["section_id"]]
        if (d["type"], d["id"]) in extra_dev_ids:
            feeder_of[uid] = SUBSTATION_KEY
            continue
        feeder_of[uid] = feeder_of[f"section:{s['id']}"]
        a, b = owner[s["from_node"]], owner[s["to_node"]]
        live = s["from_node"] in supplied and s["to_node"] in supplied  # not a stub to a feeder not in the data
        if d["type"] in SWITCHING and live and a != b and SUBSTATION_KEY not in (a, b):
            ties[d["id"]] = {
                "uid": uid,
                "section": s["id"],
                "state": d.get("state", "closed"),
                "feeders": [a, b],
            }
    return feeder_of, ties


def original_id(key: str, id_map: dict[str, Any]) -> tuple[str | None, str]:
    """A merged key (``node:<id>``, ``section:<id>``, ``<type>:<id>``) -> (feeder code, the platform's key)."""
    if key in id_map.get("original", {}):
        code, raw = id_map["original"][key]
        return code, raw
    return id_map.get("feeder_of", {}).get(key), key


# ---------------------------------------------------------------------------------------------- results
def feeder_figures(engine: Any, snap: Any, feeder_of: dict[str, str]) -> dict[str, dict[str, Any]]:
    """Per-feeder figures of the solve the engine holds now (call it right after ``engine.solve`` of ``snap``)."""
    import opendssdirect as dss

    from gridwright_study.core.engine import section_losses_kw

    out: dict[str, dict[str, Any]] = {}

    def fig(code: str | None) -> dict[str, Any] | None:
        if not code:
            return None
        return out.setdefault(code, {"losses_kw": 0.0, "load_kw": 0.0, "nodes": 0})

    for nid, v in snap.node_vmin_pu.items():
        f = fig(feeder_of.get(f"node:{nid}"))
        if f is None:
            continue
        f["nodes"] += 1
        if v > 0.05 and v < f.get("min_voltage_pu", 9.0):
            f.update(min_voltage_pu=round(v, 5), min_voltage_node=nid)
        vmax = snap.node_vmax_pu.get(nid, v)
        if v > 0.05 and vmax > f.get("max_voltage_pu", 0.0):
            f.update(max_voltage_pu=round(vmax, 5), max_voltage_node=nid)
    for nid in snap.dead_nodes:
        f = fig(feeder_of.get(f"node:{nid}"))
        if f is not None:
            f["dead_nodes"] = f.get("dead_nodes", 0) + 1
    for sid, pct in snap.section_loading_pct.items():
        f = fig(feeder_of.get(f"section:{sid}"))
        if f is not None and pct > f.get("max_line_loading_pct", -1.0):
            f.update(max_line_loading_pct=round(pct, 2), max_line_loading_section=sid)
    for uid, pct in snap.transformer_loading_pct.items():
        f = fig(feeder_of.get(uid))
        if f is not None and pct > f.get("max_transformer_loading_pct", -1.0):
            f.update(max_transformer_loading_pct=round(pct, 2), max_transformer_loading_device=uid)
    for sid, kw in section_losses_kw(engine).items():
        f = fig(feeder_of.get(f"section:{sid}"))
        if f is not None:
            f["losses_kw"] += kw
    for name, info in engine.names.loads.items():
        f = fig(feeder_of.get(f"node:{info['node']}"))
        if f is None:
            continue
        dss.Circuit.SetActiveElement(f"load.{name}")
        f["load_kw"] += sum(dss.CktElement.Powers()[0::2])
    for f in out.values():
        f["losses_kw"] = round(f["losses_kw"], 3)
        f["load_kw"] = round(f["load_kw"], 3)
    return out


def split_result(
    result: dict[str, Any],
    feeder_of: dict[str, str],
    figures: dict[str, dict[str, Any]] | None = None,
    ties: dict[str, dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Per-feeder summaries for ``result["by_feeder"]``.

    Violations are counted on the feeder of their first element id; ``figures`` (from :func:`feeder_figures`)
    add min/max voltage, max loading, losses and load; a ``contingency_n1`` result adds the outages of each feeder
    and which of them another feeder restores through a tie (``ties`` from the id map).
    """
    codes = sorted({c for c in feeder_of.values() if c != SUBSTATION_KEY})
    out: dict[str, dict[str, Any]] = {c: {"violations": 0, "violations_by_rule": {}} for c in codes}
    if any(v == SUBSTATION_KEY for v in feeder_of.values()):
        out[SUBSTATION_KEY] = {"violations": 0, "violations_by_rule": {}}
    for code, f in (figures or {}).items():
        out.setdefault(code, {"violations": 0, "violations_by_rule": {}}).update(f)
    for v in result.get("violations") or []:
        ids = v.get("element_ids") or []
        code = next((feeder_of[i] for i in ids if i in feeder_of), None)
        if code is None:
            continue
        b = out.setdefault(code, {"violations": 0, "violations_by_rule": {}})
        b["violations"] += 1
        b["violations_by_rule"][v["rule_id"]] = b["violations_by_rule"].get(v["rule_id"], 0) + 1
    cont = ((result.get("details") or {}).get("contingency_n1") or {}).get("contingencies") or []
    ties = ties or {}
    for r in cont:
        code = feeder_of.get(f"section:{r['section']}")
        if code is None or code not in out:
            continue
        b = out[code]
        b["contingencies"] = b.get("contingencies", 0) + 1
        b["worst_unserved_kw"] = max(b.get("worst_unserved_kw", 0.0), float(r.get("unserved_kw") or 0.0))
        tie = r.get("tie")
        if tie and tie in ties:
            other = [c for c in ties[tie]["feeders"] if c != code]
            b.setdefault("backfed_by", []).append(
                {
                    "outage": r["section"],
                    "tie": tie,
                    "from_feeder": other[0] if other else code,
                    "restored_kw": r.get("restored_kw"),
                    "unserved_kw": r.get("unserved_kw"),
                }
            )
    return out
