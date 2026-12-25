"""Exports of a FeederNetwork (network.schema.json) to generic formats other tools can ingest.

CYME and ETAP use proprietary formats; the generic routes into them (and into open tools) are:

* ``csv``        a plain netlist: ``buses.csv``, ``branches.csv``, ``loads.csv``
* ``cim``        CIM RDF/XML (IEC 61970 CIM16 classes: ConnectivityNode, Terminal, Breaker, LoadBreakSwitch,
                 Disconnector, Fuse, Recloser, Sectionaliser, PowerTransformer + ends, ACLineSegment,
                 EnergyConsumer, LinearShuntCompensator, EnergySource, BaseVoltage)
* ``pandapower`` a pandapower network saved as JSON (``pip install 'gridwright_vision[pandapower]'``), ready for a load flow

The input is the validated network JSON, so every export says the same as the platform file. Values the drawing
does not give (impedances, transformer short-circuit voltage) are typical placeholders; each export lists them as
assumptions, and the bus voltages are carried from the source through the transformer ratios.
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections import defaultdict, deque
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

FORMATS = ("csv", "cim", "pandapower")
# placeholders for what a single-line diagram does not say
LINE_R_X_C = (0.30, 0.35, 10.0)  # ohm/km, ohm/km, nF/km (11 kV cable/overhead order of magnitude)
DEFAULT_LINE_KM = 0.01
TX_VK, TX_VKR = 4.5, 1.0  # % for distribution transformers up to 1 MVA (8 / 0.6 above)


def _by_section(network: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for d in network.get("devices", []):
        out[d["section_id"]].append(d)
    return out


def _lv_of(hv: float) -> float:
    return 0.433 if hv <= 22 else 11.0 if hv <= 66 else 33.0


def bus_voltages(network: dict[str, Any]) -> tuple[dict[str, float], list[str]]:
    """kV per node. Everything joined without a transformer is one voltage zone; a zone takes the voltage written
    on its bus labels ("11 kV BUS"), else the one carried from the source through the transformer ratios."""
    from gridwright_vision.ratings import parse

    notes: list[str] = []
    head = network["head_node_id"]
    src_kv = float((network.get("source") or {}).get("kvll") or 11.0)
    if not network.get("source"):
        notes.append(f"no source: the head is taken at {src_kv:g} kV")
    devs = _by_section(network)
    parent: dict[str, str] = {n["id"]: n["id"] for n in network.get("nodes", [])}

    def find(a: str) -> str:
        parent.setdefault(a, a)
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    tx_sections = []
    for s in network.get("sections", []):
        tx = next((d for d in devs.get(s["id"], []) if d["type"] == "transformer"), None)
        if tx is None:
            parent[find(s["from_node"])] = find(s["to_node"])
        else:
            tx_sections.append((s, tx))
    written: dict[str, list[float]] = defaultdict(list)
    for n in network.get("nodes", []):
        v = parse(n.get("label") or "").get("kv")
        if v:
            written[find(n["id"])].append(float(v))
    zone_kv: dict[str, float] = {z: max(set(vs), key=vs.count) for z, vs in written.items()}
    hz = find(head)
    level = {hz: zone_kv.get(hz, src_kv)}
    adj: dict[str, list[tuple[str, dict[str, Any], bool]]] = defaultdict(list)
    for s, tx in tx_sections:
        a, b = find(s["from_node"]), find(s["to_node"])
        adj[a].append((b, tx, True))
        adj[b].append((a, tx, False))
    queue = deque([hz])
    while queue:
        z = queue.popleft()
        for other, tx, forward in adj[z]:
            if other in level:
                continue
            if other in zone_kv:
                level[other] = zone_kv[other]
            else:
                ratio = (tx.get("attributes") or {}).get("kv_ratio")
                if isinstance(ratio, list) and len(ratio) == 2 and all(isinstance(x, int | float) for x in ratio):
                    hv, lv = max(ratio), min(ratio)
                else:
                    hv, lv = level[z], _lv_of(level[z])
                    notes.append(f"{tx['id']}: no ratio written, {hv:g}/{lv:g} kV assumed")
                level[other] = lv if forward else hv
            queue.append(other)
    kv = {}
    for n in network.get("nodes", []):
        z = find(n["id"])
        kv[n["id"]] = level.get(z, zone_kv.get(z, src_kv))
    if network.get("source") and abs(kv[network["source"]["node_id"]] - src_kv) > 1e-9:
        notes.append(f"source written as {src_kv:g} kV; its bus is labelled {kv[network['source']['node_id']]:g} kV, "
                     "which is used")  # fmt: skip
    return kv, notes


# ------------------------------------------------------------------------------------------------------ CSV
def to_csv(network: dict[str, Any], positions: dict[str, Any] | None = None) -> dict[str, str]:
    """Bus, branch and load tables; ``positions`` (node -> SLD position) fills the bus x/y columns."""
    pos = positions or {}
    kv, notes = bus_voltages(network)
    devs = _by_section(network)

    def table(header: list[str], rows: list[list[Any]]) -> str:
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)
        return buf.getvalue()

    buses = [[n["id"], n.get("label") or "", *(pos.get(n["id"]) or ["", ""]), kv[n["id"]],
              n["id"] == network["head_node_id"]] for n in network.get("nodes", [])]  # fmt: skip
    branches, loads = [], []
    load_of = {ld["device_id"]: ld for ld in network.get("loads", [])}
    sections = {s["id"]: s for s in network.get("sections", [])}
    for s in network.get("sections", []):
        for d in devs.get(s["id"]) or [{}]:
            a = d.get("attributes") or {}
            branches.append([s["id"], s["from_node"], s["to_node"], s.get("phase", ""), d.get("id", ""),
                             d.get("type", "wire"), d.get("state", ""), d.get("label") or "", d.get("length_m") or "",
                             a.get("kva", ""), "/".join(map(str, a.get("kv_ratio") or [])), a.get("kvar", ""),
                             a.get("confidence", "")])  # fmt: skip
    for d in network.get("devices", []):
        if d["type"] == "spot_load" and d["id"] in load_of:
            ld = load_of[d["id"]]
            branches_sec = sections[d["section_id"]]
            loads.append([d["id"], ld["customer_id"], branches_sec["from_node"], ld["kva"], ld.get("power_factor_pct", ""),
                          ld.get("consumer_class", ""), d.get("label") or ""])  # fmt: skip
    out = {
        "buses.csv": table(["node_id", "label", "x", "y", "kv", "is_head"], buses),
        "branches.csv": table(["section_id", "from_node", "to_node", "phase", "device_id", "type", "state", "label",
                               "length_m", "kva", "kv_ratio", "kvar", "confidence"], branches),  # fmt: skip
        "loads.csv": table(["device_id", "customer_id", "node_id", "kva", "power_factor_pct", "consumer_class", "label"], loads),
    }
    if notes:
        out["assumptions.txt"] = "\n".join(notes) + "\n"
    return out


# ------------------------------------------------------------------------------------------------------ CIM
_CIM_NS = "http://iec.ch/TC57/2013/CIM-schema-cim16#"
_SWITCH_CIM = {"breaker": "Breaker", "fuse": "Fuse", "recloser": "Recloser", "sectionalizer": "Sectionaliser"}


def _rid(s: str) -> str:
    return "_" + re.sub(r"[^A-Za-z0-9_.-]", "_", s)


def to_cim(network: dict[str, Any]) -> str:
    kv, notes = bus_voltages(network)
    devs = _by_section(network)
    sections = {s["id"]: s for s in network.get("sections", [])}
    out: list[str] = []
    add = out.append
    base: dict[float, str] = {}

    def bv(v: float) -> str:
        if v not in base:
            base[v] = _rid(f"BV_{v:g}kV")
            add(f'  <cim:BaseVoltage rdf:ID="{base[v]}"><cim:IdentifiedObject.name>{v:g} kV</cim:IdentifiedObject.name>'
                f"<cim:BaseVoltage.nominalVoltage>{v:g}</cim:BaseVoltage.nominalVoltage></cim:BaseVoltage>")  # fmt: skip
        return base[v]

    def obj(cls: str, rid: str, name: str | None, body: str = "") -> None:
        nm = f"<cim:IdentifiedObject.name>{escape(name)}</cim:IdentifiedObject.name>" if name else ""
        add(f'  <cim:{cls} rdf:ID="{rid}">{nm}<cim:IdentifiedObject.mRID>{rid[1:]}</cim:IdentifiedObject.mRID>{body}</cim:{cls}>')

    def terminal(eq: str, node: str, seq: int) -> None:
        obj("Terminal", f"{eq}_T{seq}", None, f'<cim:Terminal.ConductingEquipment rdf:resource="#{eq}"/>'
            f'<cim:Terminal.ConnectivityNode rdf:resource="#{_rid(node)}"/><cim:ACDCTerminal.sequenceNumber>{seq}'
            f"</cim:ACDCTerminal.sequenceNumber>")  # fmt: skip

    for n in network.get("nodes", []):
        obj("ConnectivityNode", _rid(n["id"]), n.get("label"))
    src = network.get("source")
    if src:
        eq = _rid(src["id"])
        obj("EnergySource", eq, "SOURCE", f'<cim:ConductingEquipment.BaseVoltage rdf:resource="#{bv(kv[src["node_id"]])}"/>'
            f"<cim:EnergySource.nominalVoltage>{src['kvll']:g}</cim:EnergySource.nominalVoltage>")  # fmt: skip
        terminal(eq, src["node_id"], 1)
    loads = {ld["device_id"]: ld for ld in network.get("loads", [])}
    for d in network.get("devices", []):
        s = sections[d["section_id"]]
        a = d.get("attributes") or {}
        eq = _rid(d["id"] if d["type"] not in ("cable", "overhead_line") else f"LINE_{d['id']}")
        v = kv[s["from_node"]]
        bvr = f'<cim:ConductingEquipment.BaseVoltage rdf:resource="#{bv(v)}"/>'
        label = d.get("label")
        t = d["type"]
        if t in ("breaker", "fuse", "recloser", "sectionalizer", "switch"):
            cls = _SWITCH_CIM.get(t) or ("Disconnector" if a.get("sld_class") == "disconnector" else "LoadBreakSwitch")
            is_open = "true" if d.get("state") == "open" else "false"
            obj(cls, eq, label, bvr + f"<cim:Switch.normalOpen>{is_open}</cim:Switch.normalOpen>")
            terminal(eq, s["from_node"], 1)
            terminal(eq, s["to_node"], 2)
        elif t in ("cable", "overhead_line"):
            length = d.get("length_m") or DEFAULT_LINE_KM * 1000
            r, x, _ = LINE_R_X_C
            obj("ACLineSegment", eq, label, bvr + f"<cim:Conductor.length>{length:g}</cim:Conductor.length>"
                f"<cim:ACLineSegment.r>{r * length / 1000:.6g}</cim:ACLineSegment.r><cim:ACLineSegment.x>{x * length / 1000:.6g}"
                "</cim:ACLineSegment.x>")  # fmt: skip
            terminal(eq, s["from_node"], 1)
            terminal(eq, s["to_node"], 2)
        elif t == "transformer":
            obj("PowerTransformer", eq, label)
            kva = a.get("kva")
            for k, node in ((1, s["from_node"]), (2, s["to_node"])):
                terminal(eq, node, k)
                rated_s = f"<cim:PowerTransformerEnd.ratedS>{float(kva) / 1000:g}</cim:PowerTransformerEnd.ratedS>" if kva else ""
                obj("PowerTransformerEnd", f"{eq}_E{k}", None,
                    f'<cim:PowerTransformerEnd.PowerTransformer rdf:resource="#{eq}"/>'
                    f'<cim:TransformerEnd.Terminal rdf:resource="#{eq}_T{k}"/><cim:TransformerEnd.endNumber>{k}'
                    f'</cim:TransformerEnd.endNumber><cim:TransformerEnd.BaseVoltage rdf:resource="#{bv(kv[node])}"/>'
                    f"<cim:PowerTransformerEnd.ratedU>{kv[node]:g}</cim:PowerTransformerEnd.ratedU>{rated_s}")  # fmt: skip
        elif t == "shunt_capacitor":
            kvar = a.get("kvar") or 0
            obj("LinearShuntCompensator", eq, label, bvr + f"<cim:ShuntCompensator.nomU>{v:g}</cim:ShuntCompensator.nomU>"
                f"<cim:LinearShuntCompensator.bPerSection>{float(kvar) / 1000 / (v * v):.6g}"
                "</cim:LinearShuntCompensator.bPerSection><cim:ShuntCompensator.normalSections>1"
                "</cim:ShuntCompensator.normalSections>")  # fmt: skip
            terminal(eq, s["from_node"], 1)
        elif t == "spot_load":
            ld = loads.get(d["id"])
            pf = (ld or {}).get("power_factor_pct", 95.0) / 100
            kva = (ld or {}).get("kva") or a.get("kva") or 0
            cls = "EnergyConsumer"
            if a.get("der"):
                cls = "SynchronousMachine"
            obj(cls, eq, label, bvr + (f"<cim:EnergyConsumer.p>{kva * pf / 1000:.6g}</cim:EnergyConsumer.p>"
                                       f"<cim:EnergyConsumer.q>{kva * (1 - pf * pf) ** 0.5 / 1000:.6g}</cim:EnergyConsumer.q>"
                                       if cls == "EnergyConsumer" else ""))  # fmt: skip
            terminal(eq, s["from_node"], 1)
    notes_xml = "".join(f"\n<!-- assumption: {escape(n)} -->" for n in notes)
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n<!-- gridwright-vision export of feeder {escape(network["feeder_code"])}; '
            f"line impedances are placeholders -->{notes_xml}\n"
            f'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns:cim="{_CIM_NS}">\n'
            + "\n".join(out) + "\n</rdf:RDF>\n")  # fmt: skip


# ------------------------------------------------------------------------------------------------ pandapower
_PP_SWITCH = {"breaker": "CB", "recloser": "CB", "switch": "LBS", "fuse": "LS", "sectionalizer": "LS"}


def to_pandapower(network: dict[str, Any], positions: dict[str, Any] | None = None):
    try:
        import pandapower as pp
    except ImportError as exc:  # pragma: no cover - optional extra
        raise RuntimeError("the pandapower export needs the 'pandapower' extra: uv sync --extra pandapower") from exc
    kv, notes = bus_voltages(network)
    net = pp.create_empty_network(name=network["feeder_code"])
    bus: dict[str, int] = {}
    for n in network.get("nodes", []):
        xy = (positions or {}).get(n["id"])
        bus[n["id"]] = pp.create_bus(net, vn_kv=kv[n["id"]], name=n.get("label") or n["id"],
                                     geodata=tuple(xy) if xy else None)  # fmt: skip
    src = network.get("source")
    pp.create_ext_grid(net, bus[src["node_id"] if src else network["head_node_id"]], vm_pu=1.0, name="SOURCE")
    devs = _by_section(network)
    loads = {ld["device_id"]: ld for ld in network.get("loads", [])}
    r, x, c = LINE_R_X_C
    for s in network.get("sections", []):
        a_bus, b_bus = bus[s["from_node"]], bus[s["to_node"]]
        for d in devs.get(s["id"], []):
            at = d.get("attributes") or {}
            t, name = d["type"], d.get("label") or d["id"]
            if t in _PP_SWITCH:
                kind = "DS" if at.get("sld_class") == "disconnector" else _PP_SWITCH[t]
                pp.create_switch(net, a_bus, b_bus, et="b", closed=d.get("state") != "open", type=kind, name=name)
            elif t in ("cable", "overhead_line"):
                km = (d.get("length_m") or DEFAULT_LINE_KM * 1000) / 1000
                if not d.get("length_m"):
                    notes.append(f"{d['id']}: no length written, {km * 1000:g} m assumed")
                pp.create_line_from_parameters(net, a_bus, b_bus, length_km=km, r_ohm_per_km=r, x_ohm_per_km=x,
                                               c_nf_per_km=c, max_i_ka=0.4, name=name)  # fmt: skip
            elif t == "transformer":
                kva = at.get("kva")
                if not kva:
                    kva = 250.0
                    notes.append(f"{d['id']}: no kVA written, 250 kVA assumed")
                hv, lv = kv[s["from_node"]], kv[s["to_node"]]
                big = kva > 1000
                pp.create_transformer_from_parameters(
                    net, a_bus, b_bus, sn_mva=kva / 1000, vn_hv_kv=max(hv, lv), vn_lv_kv=min(hv, lv),
                    vkr_percent=0.6 if big else TX_VKR, vk_percent=8.0 if big else TX_VK, pfe_kw=0.0, i0_percent=0.0,
                    name=name)  # fmt: skip
            elif t == "shunt_capacitor":
                pp.create_shunt(net, a_bus, q_mvar=-(at.get("kvar") or 0) / 1000, p_mw=0.0, name=name)
            elif t == "spot_load":
                ld = loads.get(d["id"])
                if at.get("der"):
                    pp.create_sgen(net, a_bus, p_mw=(at["der"].get("kva") or 0) * 0.9 / 1000, name=name)
                elif ld:
                    pf = ld.get("power_factor_pct", 95.0) / 100
                    pp.create_load(net, a_bus, p_mw=ld["kva"] * pf / 1000, q_mvar=ld["kva"] * (1 - pf * pf) ** 0.5 / 1000,
                                   name=name)  # fmt: skip
    notes.append(f"line impedance placeholder r={r} x={x} ohm/km; transformer vk={TX_VK}% vkr={TX_VKR}%")
    net["gridwright_vision_assumptions"] = notes
    return net


def write(
    network: dict[str, Any], fmt: str, out_dir: str | Path, stem: str, sld: dict[str, Any] | None = None
) -> list[Path]:
    """Write one export next to the network file; returns the files written. Bus positions come from ``sld``."""
    from gridwright_vision.sld import node_positions

    positions = node_positions(sld, network) if sld else None
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    if fmt == "csv":
        files = []
        for name, text in to_csv(network, positions).items():
            p = out / f"{stem}.{name}"
            p.write_text(text, encoding="utf-8")
            files.append(p)
        return files
    if fmt == "cim":
        p = out / f"{stem}.cim.xml"
        p.write_text(to_cim(network), encoding="utf-8")
        return [p]
    if fmt == "pandapower":
        import pandapower as pp

        net = to_pandapower(network, positions)
        notes = net.pop("gridwright_vision_assumptions")
        p = out / f"{stem}.pandapower.json"
        pp.to_json(net, str(p))
        (out / f"{stem}.pandapower.assumptions.json").write_text(json.dumps(notes, indent=2), encoding="utf-8")
        return [p]
    raise ValueError(f"unknown export format {fmt!r}; choose from {', '.join(FORMATS)}")
